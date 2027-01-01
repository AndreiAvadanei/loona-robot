"""Choreographies: routines of speech, tricks, moves, lights, eyes and cards, started from the app or by voice.

A step is written in units a person can picture (centimetres, degrees, "head up 60%"), not in motor numbers. ``LIMITS``
is the single list of what each step can do: the editor draws its sliders from it, the AI is told it, and
``check_macro`` enforces it and says what it had to change.
"""

from __future__ import annotations

import json
import math
import pathlib
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from loona_core.json_store import load_json, save_json
from loona_core.languages import LANGUAGE_REGISTRY, resolve_lang_code
from loona_core.locale_loader import language_prompt_label
from loona_core.text_norm import fold_diacritics, normalize_for_match

VALID_EYE_PACKS = ("", "classic", "cyber_visor", "kawaii_star", "neon_fox", "pixel_arcade", "spider_hero", "super_kitty")
VALID_EYE_PALETTES = ("", "original", "turquoise", "crimson", "violet", "sakura", "emerald", "solar", "rainbow")
VALID_SCREEN_THEMES = ("cyan", "violet", "amber", "emerald", "rose")
SPEEDS = ("slow", "normal", "fast")
GESTURES = ("wiggle", "nod", "sway", "ears", "flap")
LED_EFFECTS = ("steady", "blink", "pulse", "alternate")

DRIVE_MPS = {"slow": 0.15, "normal": 0.25, "fast": 0.40}
TURN_RADPS = {"slow": 1.0, "normal": 1.8, "fast": 2.8}
GESTURE_MS = {"slow": 900, "normal": 640, "fast": 440}  # one there-and-back
DRIVE_ACC, TURN_ACC = 0.7, 6.0  # how gently ManualDrive speeds up

# number: [least, most, default]; list: the choices, the first is the default
LIMITS: Dict[str, Dict[str, Any]] = {
    "say": {"text": 300, "lang": ["", *LANGUAGE_REGISTRY.keys()]},
    "intent": {"name": "trick", "cut_after_ms": [0, 45000, 0]},
    "gesture": {"kind": list(GESTURES), "times": [1, 12, 3], "speed": ["normal", "slow", "fast"]},
    "turn": {"degrees": [-720, 720, 180], "speed": ["normal", "slow", "fast"]},
    "drive": {"cm": [-30, 60, 15], "speed": ["normal", "slow", "fast"]},
    "pose": {"head": [-100, 100, 0], "tilt": [-100, 100, 0], "ear_l": [0, 100, 50], "ear_r": [0, 100, 50], "duration_ms": [200, 3000, 500]},
    "leds": {"left": [0, 100, 100], "right": [0, 100, 100], "effect": list(LED_EFFECTS), "duration_ms": [200, 10000, 1000]},
    "eyes": {"pack": list(VALID_EYE_PACKS), "palette": list(VALID_EYE_PALETTES), "mode": ["", "random"]},
    "screen": {"title": 48, "body": 140, "theme": list(VALID_SCREEN_THEMES), "duration_ms": [1000, 10000, 3000]},
    "wait": {"duration_ms": [100, 10000, 1000]},
}
MAX_STEPS = 40
# What a step keeps busy: two steps can only happen at the same time when they do not need the same thing
_BUSY = {
    "say": {"voice"}, "intent": {"voice", "wheels", "head", "ears", "leds", "face"}, "turn": {"wheels"},
    "drive": {"wheels", "head"}, "pose": {"head", "ears"}, "leds": {"leds"}, "eyes": {"face"}, "screen": {"face"}, "wait": set(),
}
_GESTURE_BUSY = {"wiggle": {"wheels"}, "nod": {"head"}, "sway": {"head"}, "ears": {"ears"}, "flap": {"ears"}}

_ALIASES = {"dans": "Dance", "danseaza": "Dance", "greeting": "Welcome", "greet": "Welcome", "salut": "Welcome", "cute": "ActCute",
            "spinaround": "TurnAround", "spin": "TurnAround", "goback": "BackUp"}
_FORWARD = ("comeforward", "comehere", "goforward")


def _load_tricks() -> Dict[str, Dict[str, Any]]:
    """name -> event, sec [shortest, longest], cm, turn, clips, labels (made by tools/trick_table.py)."""
    raw = load_json(pathlib.Path(__file__).resolve().parent / "data" / "tricks.json")
    return raw if isinstance(raw, dict) else {}


TRICKS = _load_tricks()
_TRICK_BY_FOLD = {name.lower(): name for name in TRICKS}


def trick_name(raw: Any) -> str:
    low = str(raw or "").strip().lower()
    return _TRICK_BY_FOLD.get(low) or _ALIASES.get(low, "")


def _fold(text: str) -> str:
    s = fold_diacritics(str(text or "")).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.sub(r"[^a-z0-9\s]", " ", s.lower()).split())


def _match_fold(text: str) -> str:
    return normalize_for_match(str(text or ""))


def slugify_macro_id(name_or_id: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "", str(name_or_id or "").lower() if re.fullmatch(r"[a-z0-9_-]+", str(name_or_id or "")) else _fold(name_or_id).replace(" ", "_"))
    return (slug.strip("_-") or f"macro_{int(time.time())}")[:40]


# ── What a step may contain ──────────────────────────────────────────────────


def _legacy(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Steps saved before 2027 carried raw motor numbers."""
    t = raw.get("type")

    def num(key: str, default: float) -> float:
        try:
            return float(raw.get(key, default))
        except (TypeError, ValueError):
            return default

    if t == "move":
        left, right, sec = num("wheel_l", 0), num("wheel_r", 0), num("duration_ms", 600) / 1000
        mps = [2.1 * math.tanh(v / 560) for v in (left, right)]
        if left * right < 0 or not (left and right):
            return {"type": "turn", "degrees": max(-360, min(360, math.degrees((mps[1] - mps[0]) / 0.16 * sec)))}
        return {"type": "drive", "cm": max(-30, min(60, (mps[0] + mps[1]) * 50 * sec))}
    if t == "pose" and any(k in raw for k in ("waist_l", "waist_r")) or t == "pose" and num("ear_l", 0) > 100:
        wl, wr = num("waist_l", 750), num("waist_r", num("waist_l", 750))
        mean = (wl + wr) / 2
        return {"type": "pose", "duration_ms": raw.get("duration_ms", 500), "head": (mean - 750) / (3.1 if mean > 750 else 6.7),
                "tilt": (wr - wl) / 2.6, "ear_l": (num("ear_l", 1625) - 600) / 20.5, "ear_r": (num("ear_r", 1625) - 600) / 20.5}
    if t == "intent" and str(raw.get("name") or "").strip().lower() in _FORWARD:
        return {"type": "drive", "cm": 20}
    return raw


def _amount(key: str, n: int) -> str:
    if key.endswith("_ms"):
        return f"{n / 1000:g} s"
    return f"{n} cm" if key == "cm" else f"{n}°" if key == "degrees" else f"{n}×" if key == "times" else f"{n}%"


def _note(notes: Optional[List[Dict[str, Any]]], step: int, ro: str, en: str) -> None:
    if notes is not None:
        notes.append({"step": step, "ro": ro, "en": en})


def validate_step(raw: Any, notes: Optional[List[Dict[str, Any]]] = None, step_no: int = 0) -> Dict[str, Any]:
    """The step with every value inside its limits. ValueError when nothing sensible is left of it."""
    if not isinstance(raw, dict):
        raise ValueError("step must be an object")
    raw = {**_legacy({**raw, "type": str(raw.get("type") or "").strip().lower()}), "with_prev": raw.get("with_prev")}
    kind = str(raw.get("type"))
    if kind not in LIMITS:
        raise ValueError(f"unsupported step type: {kind!r}")
    out: Dict[str, Any] = {"type": kind}
    for key, lim in LIMITS[kind].items():
        val = raw.get(key)
        if lim == "trick":
            out[key] = trick_name(val)
            if not out[key]:
                raise ValueError(f"unknown trick: {str(val or '')[:64]!r}")
        elif isinstance(lim, int):
            txt = " ".join(str(val or "").split())
            if len(txt) > lim:
                _note(notes, step_no, f"textul a fost scurtat la {lim} de litere", f"the text was shortened to {lim} letters")
                txt = txt[:lim].rsplit(" ", 1)[0] if " " in txt[:lim] else txt[:lim]
            out[key] = txt
        elif isinstance(lim[0], str):
            v = str(val or "").strip().lower()
            if v not in lim:
                if v:
                    _note(notes, step_no, f"„{v[:24]}” nu există, am pus ce e obișnuit", f"“{v[:24]}” does not exist, the usual one is used")
                v = lim[0]
            out[key] = v
        else:
            lo, hi, default = lim
            try:
                n = int(round(float(val)))
            except (TypeError, ValueError, OverflowError):
                n = default
            out[key] = max(lo, min(hi, n))
            if n != out[key]:
                was, now = _amount(key, n), _amount(key, out[key])
                _note(notes, step_no, f"{was} e prea mult pentru ea, am pus {now}", f"{was} is too much for her, {now} is used")
    if kind == "say" and not out["text"]:
        raise ValueError("say step requires non-empty text")
    if kind == "screen" and not (out["title"] or out["body"]):
        out["title"] = "LOONA"
    if raw.get("with_prev") is True:
        out["with_prev"] = True
    return out


def busy(step: Dict[str, Any]) -> Set[str]:
    return _GESTURE_BUSY[step["kind"]] if step["type"] == "gesture" else _BUSY[step["type"]]


def groups(steps: List[Dict[str, Any]]) -> List[List[int]]:
    """Which steps happen at the same time, as lists of their numbers."""
    out: List[List[int]] = []
    for i, s in enumerate(steps):
        if s.get("with_prev") and out:
            out[-1].append(i)
        else:
            out.append([i])
    return out


def _ramp(way: float, speed: float, acc: float) -> float:
    """Seconds for a distance (or angle) with a gentle start and a quick stop."""
    return way / speed + speed / (2 * acc) if way > speed * speed / (2 * acc) else math.sqrt(2 * way / acc)


def step_seconds(step: Dict[str, Any]) -> float:
    """About how long a step takes (the editor shows it, the AI plans with it)."""
    kind = step["type"]
    if kind == "say":
        return round(0.7 + len(step["text"]) * 0.068, 2)
    if kind == "intent":
        lo, hi = TRICKS[step["name"]]["sec"]
        cut = step["cut_after_ms"] / 1000
        return round(min((lo + hi) / 2, cut) if cut else (lo + hi) / 2, 2)
    if kind == "gesture":
        return round(step["times"] * GESTURE_MS[step["speed"]] / 1000, 2)
    if kind == "turn":
        return round(_ramp(math.radians(abs(step["degrees"])), TURN_RADPS[step["speed"]], TURN_ACC), 2)
    if kind == "drive":
        return round(0.4 + _ramp(abs(step["cm"]) / 100, DRIVE_MPS[step["speed"]], DRIVE_ACC), 2)
    if kind == "eyes":
        return 0.3
    return step["duration_ms"] / 1000


def total_seconds(steps: List[Dict[str, Any]]) -> float:
    return round(sum(max(step_seconds(steps[i]) for i in g) for g in groups(steps)), 1)


def check_macro(raw: Any) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """A macro that can run, and what had to be changed for that. ValueError when there is no name or no step left."""
    if not isinstance(raw, dict):
        raise ValueError("macro must be an object")
    name = " ".join(str(raw.get("name") or "").split()).strip()[:64]
    if not name:
        raise ValueError("macro name is required")
    steps_raw = raw.get("steps")
    if not isinstance(steps_raw, list) or not steps_raw:
        raise ValueError("macro must include at least one step")
    notes: List[Dict[str, Any]] = []
    if len(steps_raw) > MAX_STEPS:
        _note(notes, 0, f"am păstrat primii {MAX_STEPS} de pași", f"the first {MAX_STEPS} steps were kept")
    steps: List[Dict[str, Any]] = []
    taken: Set[str] = set()
    for item in steps_raw[:MAX_STEPS]:
        no = len(steps) + 1
        try:
            s = validate_step(item, notes, no)
        except ValueError as exc:
            what = str((item.get("name") or item.get("type") or "?") if isinstance(item, dict) else "?")[:40]
            _note(notes, no, f"am scos un pas care nu se poate face ({what})", f"a step she cannot do was left out ({what}: {exc})")
            continue
        need = busy(s)
        if s.get("with_prev") and (not steps or need & taken):
            s.pop("with_prev")
            if steps:
                _note(notes, no, "nu poate fi în același timp cu pasul dinainte, vine după el",
                      "it cannot happen at the same time as the step before, so it comes after it")
        taken = taken | need if s.get("with_prev") else set(need)
        steps.append(s)
    if not steps:
        raise ValueError("macro must include at least one step she can do")
    try:
        updated = round(float(raw.get("updated_at") or 0.0), 2)
    except (TypeError, ValueError):
        updated = 0.0
    macro = {
        "id": slugify_macro_id(str(raw.get("id") or name)),
        "name": name,
        "icon": str(raw.get("icon") or "🎬").strip()[:8] or "🎬",
        "voice_trigger": " ".join(str(raw.get("voice_trigger") or "").split()).strip()[:64],
        "steps": steps,
        "updated_at": updated,
    }
    return macro, notes


def validate_macro(raw: Any) -> Dict[str, Any]:
    return check_macro(raw)[0]


# ── The ones she comes with ──────────────────────────────────────────────────


def default_macros() -> List[Dict[str, Any]]:
    """Starter choreographies (fully editable and deletable); the app also offers them as examples."""
    t = True
    raw = [
        {"id": "happy_birthday", "name": "La mulți ani!", "icon": "🎂", "voice_trigger": "la multi ani", "steps": [
            {"type": "eyes", "pack": "kawaii_star", "palette": "rainbow"},
            {"type": "say", "text": "La mulți ani! Să ai o zi minunată, plină de zâmbete și bucurii!", "lang": "ro"},
            {"type": "gesture", "kind": "ears", "times": 6, "speed": "normal", "with_prev": t},
            {"type": "leds", "left": 100, "right": 100, "effect": "alternate", "duration_ms": 4000, "with_prev": t},
            {"type": "turn", "degrees": 360, "speed": "fast"},
            {"type": "screen", "title": "LA MULTI ANI!", "body": "Sa ai o zi plina de bucurie!", "theme": "violet", "duration_ms": 3000},
            {"type": "gesture", "kind": "wiggle", "times": 4, "speed": "normal", "with_prev": t},
            {"type": "intent", "name": "Kiss"}]},
        {"id": "good_morning", "name": "Bună dimineața!", "icon": "☀️", "voice_trigger": "buna dimineata", "steps": [
            {"type": "eyes", "pack": "classic", "palette": "solar"},
            {"type": "pose", "head": -80, "tilt": 0, "ear_l": 5, "ear_r": 5, "duration_ms": 800},
            {"type": "wait", "duration_ms": 900},
            {"type": "pose", "head": 60, "tilt": 0, "ear_l": 95, "ear_r": 95, "duration_ms": 1200},
            {"type": "say", "text": "Bună dimineața! M-am trezit plină de energie și sunt gata de o nouă zi împreună!", "lang": "ro"},
            {"type": "gesture", "kind": "sway", "times": 4, "speed": "slow", "with_prev": t},
            {"type": "intent", "name": "ActCute"}]},
        {"id": "party_time", "name": "Mod Petrecere!", "icon": "🎉", "voice_trigger": "hai la petrecere", "steps": [
            {"type": "eyes", "pack": "neon_fox", "palette": "rainbow"},
            {"type": "say", "text": "Este timpul pentru petrecere! Hai să dansăm!", "lang": "ro"},
            {"type": "leds", "left": 100, "right": 100, "effect": "blink", "duration_ms": 3000, "with_prev": t},
            {"type": "gesture", "kind": "wiggle", "times": 5, "speed": "fast", "with_prev": t},
            {"type": "intent", "name": "BBOX"},
            {"type": "turn", "degrees": -360, "speed": "fast"},
            {"type": "gesture", "kind": "flap", "times": 4, "speed": "fast", "with_prev": t}]},
    ]
    return [validate_macro(m) for m in raw]


_OLD_DEFAULT_STEPS = {"happy_birthday": 10, "good_morning": 5, "party_time": 7}


def _is_old_default(raw: Dict[str, Any]) -> bool:
    steps = raw.get("steps") or []
    return _OLD_DEFAULT_STEPS.get(str(raw.get("id"))) == len(steps) and any(
        isinstance(s, dict) and (s.get("type") == "move" or "waist_l" in s) for s in steps)


class ChoreographyStore:
    """Thread-safe persistent JSON store of the choreographies."""

    def __init__(self, path: pathlib.Path):
        self.path = pathlib.Path(path)
        self._lock = threading.Lock()
        self._macros: Dict[str, Dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        raw = load_json(self.path)
        defaults = {m["id"]: m for m in default_macros()}
        if isinstance(raw, dict) and isinstance(raw.get("macros"), list):
            for item in raw["macros"]:
                try:
                    m = defaults[item["id"]] if _is_old_default(item) else validate_macro(item)
                    self._macros[m["id"]] = m
                except Exception:
                    continue
        if not self._macros and not self.path.exists():
            self._macros = defaults
            self._save_locked()

    def _save_locked(self) -> None:
        save_json(self.path, {"version": 2, "macros": list(self._macros.values())})

    def list_macros(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [{**m, "seconds": total_seconds(m["steps"])} for m in self._macros.values()]

    def get(self, macro_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            m = self._macros.get(str(macro_id or "").strip())
            return dict(m) if m is not None else None

    def save(self, raw_macro: Dict[str, Any]) -> Dict[str, Any]:
        m = validate_macro(raw_macro)
        with self._lock:
            if not str(raw_macro.get("id") or "").strip():  # a new one never replaces another with the same name
                base, n = m["id"], 2
                while m["id"] in self._macros:
                    m["id"], n = f"{base[:36]}_{n}", n + 1
            m["updated_at"] = round(time.time(), 2)
            self._macros[m["id"]] = m
            self._save_locked()
            return dict(m)

    def delete(self, macro_id: str) -> bool:
        mid = str(macro_id or "").strip()
        with self._lock:
            if mid not in self._macros:
                return False
            del self._macros[mid]
            self._save_locked()
            return True

    def match_voice_command(self, text: str) -> Optional[Dict[str, Any]]:
        """Match either explicit 'rulează coregrafia X' or a macro's voice_trigger phrase."""
        folded = _match_fold(text)
        if not folded:
            return None

        explicit_m = re.search(
            r"\b(?:ruleaza|porneste|fa|executa|joaca|run|play|start)\s+"
            r"(?:coregrafia|sceneta|macro(?:ul)?|rutina|choreography|routine)\s+(.+)$",
            folded,
        )
        explicit_target = explicit_m.group(1).strip() if explicit_m else ""

        with self._lock:
            macros = list(self._macros.values())

        if explicit_target:
            for m in macros:
                m_name = _match_fold(m["name"])
                m_trig = _match_fold(m.get("voice_trigger", ""))
                m_id = _match_fold(m["id"].replace("_", " "))
                if explicit_target in (m_name, m_trig, m_id) or (m_name and m_name in explicit_target) or (
                    m_trig and m_trig in explicit_target
                ):
                    return dict(m)

        # Her own phrase, alone or with a few words around it: "the party was nice yesterday" is not a request
        for m in macros:
            trig = _match_fold(m.get("voice_trigger", ""))
            if len(trig) < 2 or len(folded.split()) > len(trig.split()) + 4:
                continue
            if len(trig) < 4 and trig.isascii():
                continue
            if folded == trig or re.search(r"(?:^|\s)" + re.escape(trig) + r"(?:$|\s)", folded):
                return dict(m)
        return None


# ── Written by the AI from a description ─────────────────────────────────────


def ai_messages(prompt: str, *, mode: str = "new", current: Optional[Dict[str, Any]] = None, lang: str = "ro") -> List[Dict[str, str]]:
    """What the language model is asked. ``mode``: new, change (the whole of ``current``) or add (more steps after it)."""
    code = resolve_lang_code(lang, default="ro")
    if code == "ro":
        lang_desc = "Romanian with correct diacritics"
        say_lang_hint = "ro|en"
    elif code == "en":
        lang_desc = "English"
        say_lang_hint = "en|ro"
    else:
        lang_desc = f"{language_prompt_label(code)} with proper native spelling"
        say_lang_hint = f"{code}|en"
    tricks = "\n".join(
        f"{n} | {t.get('label_en') or n} | {t['sec'][0]:g}-{t['sec'][1]:g}s" + (f" | moves {t['cm']} cm" if t["cm"] >= 10 else "")
        for n, t in TRICKS.items())
    system = f"""You are the choreographer of Loona, a small two-wheeled pet robot with a screen for a face, two motorised ears with lights,
a head that goes up, down and sideways, and a cute voice. She lives in a home with adults and children aged 4 to 10.
Turn the user's description into a routine she can really perform. First think: what is the story, what is its high point, how does it end?

Answer ONLY with JSON:
{{"idea": "one or two sentences for the user: what she will do and why it fits", "name": "short title", "icon": "one emoji", "voice_trigger": "2-4 word phrase that starts it", "steps": [...]}}

STEP TYPES (numbers are [least, most, usual]; never go outside them; every value not needed may be left out):
- say: {{"type":"say","text":"up to 300 letters, no emoji","lang":"{say_lang_hint}"}} about 14 letters a second
- intent: {{"type":"intent","name":"<exact name from TRICKS>","cut_after_ms":0}} a ready-made performance with its own face, sound and moves. cut_after_ms {LIMITS['intent']['cut_after_ms']}: 0 = until it ends
- gesture: {{"type":"gesture","kind":"wiggle|nod|sway|ears|flap","times":{LIMITS['gesture']['times']},"speed":"slow|normal|fast"}} wiggle = hips left-right on the spot, nod = head down-up, sway = head side to side, ears = ears in turn, flap = both ears together
- turn: {{"type":"turn","degrees":{LIMITS['turn']['degrees']},"speed":"slow|normal|fast"}} on the spot; + is to her left, 360 is a full spin
- drive: {{"type":"drive","cm":{LIMITS['drive']['cm']},"speed":"slow|normal|fast"}} + forward, - back. She may be on a small space: keep close to where she started and come back
- pose: {{"type":"pose","head":{LIMITS['pose']['head']},"tilt":{LIMITS['pose']['tilt']},"ear_l":{LIMITS['pose']['ear_l']},"ear_r":{LIMITS['pose']['ear_r']},"duration_ms":{LIMITS['pose']['duration_ms']}}} head -100 bowed down, 0 level, 100 looking up; tilt -100 to her left, 100 to her right; ears 0 droopy, 100 straight up; duration = how long the move takes; she keeps the pose afterwards
- leds: {{"type":"leds","left":{LIMITS['leds']['left']},"right":{LIMITS['leds']['right']},"effect":"steady|blink|pulse|alternate","duration_ms":{LIMITS['leds']['duration_ms']}}} ear lights, brightness in %. Their colour cannot be changed: never promise coloured lights; colour is possible only for the eyes and the card
- eyes: {{"type":"eyes","pack":"{'|'.join(p for p in VALID_EYE_PACKS if p)}","palette":"{'|'.join(p for p in VALID_EYE_PALETTES if p)}"}} the style of her eyes until the end; her usual eyes come back afterwards
- screen: {{"type":"screen","title":"up to 48","body":"up to 140","theme":"{'|'.join(VALID_SCREEN_THEMES)}","duration_ms":{LIMITS['screen']['duration_ms']}}} a card with text instead of her eyes. No emoji
- wait: {{"type":"wait","duration_ms":{LIMITS['wait']['duration_ms']}}}

AT THE SAME TIME: a step with "with_prev": true starts together with the step before it. Use it a lot, it makes her look alive: talk while the ears move and the lights pulse.
Not possible together: two steps that need the same part (say+say, turn+drive+wiggle, nod+sway+pose+drive, ears+flap+pose, eyes+screen). An intent uses everything and is always alone.

RULES: at most {MAX_STEPS} steps, usually 5 to 14. 15 to 60 seconds in total unless asked otherwise; tricks are long, one or two are enough.
Use only what is listed here. If she cannot do something asked for (jump on a table, pick things up, other light colours), do the closest thing she can and say so in "idea".
Speak and write in {lang_desc} unless the user asks for another language. Warm, funny, safe for small children.

TRICKS (name | what it is | length):
{tricks}"""
    text = f"Description: {prompt}"
    if current and mode in ("change", "add"):
        cur = json.dumps({k: current.get(k) for k in ("name", "icon", "voice_trigger", "steps")}, ensure_ascii=False)
        what = ("Change it as described and answer with the whole routine, keeping what was not mentioned." if mode == "change"
                else "In \"steps\" put ONLY the new steps: they are added after the ones above, which must not be repeated.")
        text = f"The routine now: {cur}\n{what}\n{text}"
    return [{"role": "system", "content": system}, {"role": "user", "content": text}]


def macro_from_ai(answer: str, *, current: Optional[Dict[str, Any]] = None, mode: str = "") -> Tuple[Dict[str, Any], List[Dict[str, Any]], str]:
    """(macro, what had to be changed, the idea in words) out of the model's answer."""
    m = re.search(r"\{.*\}", answer or "", re.S)
    raw = json.loads(m.group(0)) if m else None
    if not isinstance(raw, dict):
        raise ValueError("the answer is not a routine")
    raw.setdefault("name", (current or {}).get("name") or "Loona")
    raw.pop("id", None)
    macro, notes = check_macro(raw)
    if mode == "add" and current and current.get("steps"):  # asked for the new steps only, it sometimes repeats the old ones
        old = check_macro({**current, "name": "x"})[0]["steps"]
        n = len(old)
        if len(macro["steps"]) > n and macro["steps"][:n] == old:
            macro["steps"] = macro["steps"][n:]
            macro["steps"][0].pop("with_prev", None)
            notes = [{**x, "step": x["step"] - n} for x in notes if x["step"] > n]
    return macro, notes, " ".join(str(raw.get("idea") or "").split())[:600]


# ── Performing ───────────────────────────────────────────────────────────────

NEUTRAL = {"waist_l": 750, "waist_r": 750, "ear_l": 1625, "ear_r": 1625}
_LOOK_AHEAD = {"waist_l": 400, "waist_r": 400}  # as when driven by hand: the edge sensor sees the floor in front
_BLOCKED = {
    "edge": ("era la margine", "she was at an edge"),
    "lifted": ("era ridicată de jos", "she was lifted up"),
    "obstacle": ("avea ceva în față", "something was in her way"),
    "charging": ("e la încărcat și nu pleacă de pe stație", "she is charging and does not leave the dock"),
}


def head_motors(head: float, tilt: float) -> Dict[str, int]:
    mean, lean = 750 + head * (3.1 if head > 0 else 6.7), -tilt * 1.3
    return {"waist_l": int(max(90, min(1070, mean + lean))), "waist_r": int(max(90, min(1070, mean - lean)))}


def ear_motor(up: float) -> int:
    return int(600 + max(0, min(100, up)) * 20.5)


class ChoreographyRunner:
    """Performs one choreography at a time; stops at once when told to.

    While it runs she stands still by herself (hald's "stay"), so her own animations do not move the same motors.
    """

    def __init__(
        self,
        *,
        hald: Any,
        say_fn: Callable[..., Dict[str, Any]],
        intent_fn: Callable[[str], Dict[str, Any]],
        screen_fn: Callable[[str, str, str], Dict[str, Any]],
        clear_screen_fn: Optional[Callable[[], Any]] = None,
        prepare_fn: Optional[Callable[[str, Optional[str]], bytes]] = None,
        clearance_fn: Optional[Callable[[], Optional[int]]] = None,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
    ):
        self._hald = hald
        self._say_fn = say_fn
        self._intent_fn = intent_fn
        self._screen_fn = screen_fn
        self._clear_screen_fn = clear_screen_fn
        self._prepare_fn = prepare_fn
        self._clearance_fn = clearance_fn
        self._log_cb = log_cb
        self._lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False
        self._macro: Dict[str, Any] = {}
        self._active: List[int] = []
        self._started_at = 0.0
        self._last_error = ""
        self._notes: List[Dict[str, Any]] = []
        self._held = self._charging = self._speaking = self._stay_after = False
        self._pose: Dict[str, float] = dict(NEUTRAL)
        self._speech: Dict[int, "threading.Event"] = {}
        self._pcm: Dict[int, bytes] = {}

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb:
            try:
                self._log_cb(level, "macro", msg)
            except Exception:
                pass

    @property
    def is_running(self) -> bool:
        with self._lock:
            return bool(self._running)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "running": bool(self._running),
                "macro_id": self._macro.get("id", ""),
                "macro_name": self._macro.get("name", ""),
                "step_index": self._active[0] if self._active else -1,
                "active_steps": list(self._active),
                "total_steps": len(self._macro.get("steps", ())),
                "started_at": round(self._started_at, 2),
                "last_error": self._last_error,
                "notes": list(self._notes),
            }

    def start(self, macro: Dict[str, Any], *, blocking: bool = False) -> Dict[str, Any]:
        clean = validate_macro(macro)
        with self._start_lock:
            self.stop(reason="restart")
            with self._lock:
                self._cancel = threading.Event()  # one that did not stop in time keeps its own, set for good
                self._running = True
                self._macro = clean
                self._active = []
                self._started_at = time.time()
                self._last_error = ""
                self._notes = []
                self._stay_after = False
                t = threading.Thread(target=self._run_worker, args=(clean, self._cancel), name=f"macro-{clean['id'][:16]}", daemon=True)
                self._thread = t
                t.start()
        if blocking:
            t.join(timeout=300.0)
        return self.status()

    def stop(self, reason: str = "stop", *, stay: bool = False) -> Dict[str, Any]:
        """``stay``: somebody told her to stand still meanwhile, so she does not go wandering afterwards."""
        with self._lock:
            self._stay_after = self._stay_after or stay
            thr, cancel, was_running, speaking = self._thread, self._cancel, self._running, self._speaking
        cancel.set()
        if speaking:
            self._try(self._hald.stop_audio)
        if thr is not None and thr.is_alive() and thr is not threading.current_thread():
            thr.join(timeout=2.5)
        if was_running:
            self._log("INFO", f"Stopped choreography ({reason})")
        return self.status()

    # ── Pieces ──

    def _try(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except Exception as exc:
            self._log("WARN", f"{getattr(fn, '__name__', fn)}: {exc}")
            return None

    def _blocked(self, idx: int, why: str) -> None:
        ro, en = _BLOCKED.get(why, ("nu s-a putut", "it did not work"))
        with self._lock:
            _note(self._notes, idx + 1, ro, en)
        self._log("INFO", f"Step {idx + 1}: {why}")

    def _glide(self, cancel: threading.Event, target: Dict[str, float], ms: float) -> None:
        """Motors move to ``target`` softly, never faster than in the factory animations."""
        start = {k: self._pose[k] for k in target}
        fastest = max((abs(target[k] - start[k]) / (3.0 if k.startswith("waist") else 8.0) for k in target), default=0)
        ms = max(ms, fastest, 40)
        t0 = time.monotonic()
        while not cancel.is_set():
            k = min(1.0, (time.monotonic() - t0) * 1000 / ms)
            ease = k * k * (3 - 2 * k)
            now = {m: start[m] + (target[m] - start[m]) * ease for m in target}
            self._hald.set_motors(**{m: int(v) for m, v in now.items()})
            self._pose.update(now)
            if k >= 1.0:
                return
            cancel.wait(0.033)

    def _roll(self, cancel: threading.Event, v: float, w: float, sec: float) -> str:
        """Wheels at ``v`` m/s and ``w`` rad/s for ``sec``; the reason if something stopped her."""
        end = time.monotonic() + sec
        while not cancel.is_set():
            left = end - time.monotonic()
            if left <= 0:
                break
            if v > 0 and self._clearance_fn is not None:
                clear = self._try(self._clearance_fn)
                if clear is not None and clear < 150:
                    return "obstacle"
            rep = self._hald.manual_drive(v, w, 500)
            if isinstance(rep, dict) and not rep.get("ok", True):
                return str(rep.get("err") or "refused")
            cancel.wait(min(0.2, max(0.0, end - time.monotonic())))
        return ""

    def _wheels(self, idx: int, cancel: threading.Event, moves: List[Tuple[float, float, float]]) -> None:
        if self._charging:
            self._blocked(idx, "charging")
            return
        why = ""
        try:
            for v, w, sec in moves:
                why = self._roll(cancel, v, w, sec)
                if why or cancel.is_set():
                    break
        finally:
            self._try(self._hald.manual_drive, 0.0, 0.0)
        if why:
            self._blocked(idx, why)

    def _do_gesture(self, idx: int, s: Dict[str, Any], cancel: threading.Event) -> None:
        kind, half = s["kind"], GESTURE_MS[s["speed"]] / 2
        if kind == "wiggle":
            sec = half / 1000
            swings = [(0.0, 2.6 if i % 2 else -2.6, sec) for i in range(2 * s["times"] - 1)]
            self._wheels(idx, cancel, [(0.0, 2.6, sec / 2), *swings, (0.0, 2.6, sec / 2)])
            return
        keys = ("waist_l", "waist_r") if kind in ("nod", "sway") else ("ear_l", "ear_r")
        home = {k: self._pose[k] for k in keys}
        ends = {
            "nod": (head_motors(-45, 0), head_motors(15, 0)),
            "sway": (head_motors(-5, -75), head_motors(-5, 75)),
            "ears": ({"ear_l": ear_motor(92), "ear_r": ear_motor(12)}, {"ear_l": ear_motor(12), "ear_r": ear_motor(92)}),
            "flap": ({"ear_l": ear_motor(10), "ear_r": ear_motor(10)}, {"ear_l": ear_motor(95), "ear_r": ear_motor(95)}),
        }[kind]
        for i in range(2 * s["times"]):
            last = i == 2 * s["times"] - 1
            self._glide(cancel, home if last else ends[i % 2], half)
            if cancel.is_set():
                return

    def _do_leds(self, s: Dict[str, Any], cancel: threading.Event) -> None:
        left, right, effect = s["left"], s["right"], s["effect"]
        end = time.monotonic() + s["duration_ms"] / 1000
        n = 0
        while not cancel.is_set():
            if effect == "blink":
                k, j = (1.0, 1.0) if n % 2 == 0 else (0.0, 0.0)
            elif effect == "alternate":
                k, j = (1.0, 0.1) if n % 2 == 0 else (0.1, 1.0)
            elif effect == "pulse":
                k = j = 0.5 - 0.5 * math.cos(2 * math.pi * n / 12)
            else:
                k = j = 1.0
            self._hald.set_leds(int(left * k), int(right * j))
            n += 1
            rest = end - time.monotonic()
            if rest <= 0 or cancel.wait(rest if effect == "steady" else min(rest, 0.1 if effect == "pulse" else 0.25)):
                break
        if effect != "steady" and not cancel.is_set():
            self._hald.set_leds(left, right)

    def _do_intent(self, idx: int, s: Dict[str, Any], cancel: threading.Event) -> None:
        rep = self._intent_fn(s["name"]) or {}
        if not rep.get("ok", True) or rep.get("handled") is False:
            self._blocked(idx, "refused")
            return
        state = int(rep.get("state_id") or 0)
        cut = s["cut_after_ms"] / 1000
        end = time.monotonic() + (cut or TRICKS[s["name"]]["sec"][1] + 5.0)
        over = 0
        while over < 2 and not cancel.wait(0.15):
            if time.monotonic() >= end:
                break
            st = self._try(self._hald.get_state) or {}
            over = over + 1 if int(st.get("state_id") or 0) != state else 0
        if self._held and over < 2:
            st = self._try(self._hald.get_state) or {}
            if int(st.get("state_id") or 0) == state:  # not when somebody called her in the meantime
                self._try(self._hald.stay, True)
        self._read_pose()

    def _read_pose(self) -> None:
        st = self._try(self._hald.get_state) or {}
        for k in self._pose:
            v = st.get(k)
            if isinstance(v, (int, float)) and v > 0:
                self._pose[k] = float(v)

    def _do_step(self, idx: int, s: Dict[str, Any], cancel: threading.Event) -> None:
        kind = s["type"]
        if kind == "say":
            pcm = b""
            if idx in self._speech:
                self._speech[idx].wait(20.0)
                pcm = self._pcm.pop(idx, b"")
            if cancel.is_set():
                return
            with self._lock:
                self._speaking = True
            try:
                rep = self._say_fn(s["text"], s["lang"] or None, pcm) if self._prepare_fn else self._say_fn(s["text"], s["lang"] or None)
            finally:
                with self._lock:
                    self._speaking = False
            if isinstance(rep, dict) and rep.get("ok") is False and not cancel.is_set():
                self._blocked(idx, "refused")
        elif kind == "intent":
            self._do_intent(idx, s, cancel)
        elif kind == "gesture":
            self._do_gesture(idx, s, cancel)
        elif kind == "turn":
            w = math.copysign(TURN_RADPS[s["speed"]], s["degrees"])
            if s["degrees"]:
                self._wheels(idx, cancel, [(0.0, w, _ramp(math.radians(abs(s["degrees"])), abs(w), TURN_ACC))])
        elif kind == "drive":
            v = math.copysign(DRIVE_MPS[s["speed"]], s["cm"])
            if s["cm"] and not self._charging:
                self._glide(cancel, _LOOK_AHEAD, 400)
            if s["cm"]:
                self._wheels(idx, cancel, [(v, 0.0, _ramp(abs(s["cm"]) / 100, abs(v), DRIVE_ACC))])
        elif kind == "pose":
            self._glide(cancel, {**head_motors(s["head"], s["tilt"]), "ear_l": ear_motor(s["ear_l"]), "ear_r": ear_motor(s["ear_r"])},
                        s["duration_ms"])
        elif kind == "leds":
            self._do_leds(s, cancel)
        elif kind == "eyes":
            if s["mode"] == "random":
                self._hald.randomize_face_theme(keep_locked=False)
            else:
                want = {k: s[k] for k in ("pack", "palette") if s[k]}
                if want:
                    self._hald.set_face_theme(mode="manual", **want)
            cancel.wait(0.3)
        elif kind == "screen":
            self._screen_fn(s["title"], s["body"], s["theme"])
            cancel.wait(s["duration_ms"] / 1000)
            if self._clear_screen_fn is not None:
                self._try(self._clear_screen_fn)
        else:
            cancel.wait(s["duration_ms"] / 1000)

    def _prepare_speech(self, steps: List[Dict[str, Any]], ready: Dict[int, threading.Event], cancel: threading.Event) -> None:
        for idx, ev in ready.items():
            try:
                if not cancel.is_set() and self._prepare_fn is not None:
                    self._pcm[idx] = self._prepare_fn(steps[idx]["text"], steps[idx]["lang"] or None) or b""
            except Exception as exc:
                self._log("WARN", f"speech of step {idx + 1}: {exc}")
            ev.set()

    def _run_worker(self, macro: Dict[str, Any], cancel: threading.Event) -> None:
        steps = macro["steps"]
        self._log("INFO", f"Starting choreography '{macro['name']}' ({len(steps)} steps)")
        eyes: Optional[Dict[str, Any]] = None
        stayed_before = False
        self._held = self._charging = False
        self._pcm = {}
        self._speech = {i: threading.Event() for i, s in enumerate(steps) if s["type"] == "say"} if self._prepare_fn else {}
        if self._speech:
            threading.Thread(target=self._prepare_speech, args=(steps, dict(self._speech), cancel), name="macro-speech", daemon=True).start()
        try:
            st = self._try(self._hald.get_state) or {}
            stayed_before = bool(st.get("stay") is True)
            self._charging = int(st.get("charge_type") or 0) > 0
            if not self._charging:
                rep = self._try(self._hald.stay, True)
                self._held = bool(isinstance(rep, dict) and rep.get("ok"))
                cancel.wait(0.25)
            self._read_pose()
            if not self._charging and steps[0]["type"] != "intent":
                self._glide(cancel, dict(NEUTRAL), 450)
            if any(s["type"] == "eyes" for s in steps):
                eyes = (self._try(self._hald.get_face_theme) or {}).get("theme")
            for group in groups(steps):
                for i in group:  # everything of a group starts together, so also not before she knows what to say
                    if i in self._speech and len(group) > 1:
                        self._speech[i].wait(20.0)
                if cancel.is_set():
                    break
                with self._lock:
                    self._active = list(group)
                errors: List[Exception] = []

                def run(i: int) -> None:
                    try:
                        self._do_step(i, steps[i], cancel)
                    except Exception as exc:
                        errors.append(exc)
                    with self._lock:
                        if i in self._active and len(self._active) > 1:
                            self._active.remove(i)

                rest = [threading.Thread(target=run, args=(i,), name=f"macro-step-{i}", daemon=True) for i in group[1:]]
                for t in rest:
                    t.start()
                run(group[0])
                for t in rest:
                    t.join(timeout=60.0)
                if errors:
                    raise errors[0]
        except Exception as exc:
            self._log("WARN", f"Choreography '{macro['name']}' error: {exc}")
            with self._lock:
                self._last_error = str(exc)
        finally:
            self._try(self._hald.manual_drive, 0.0, 0.0)
            if any(s["type"] == "screen" for s in steps) and self._clear_screen_fn is not None:
                self._try(self._clear_screen_fn)
            if isinstance(eyes, dict) and eyes.get("pack"):
                self._try(self._hald.set_face_theme, **{k: eyes[k] for k in ("pack", "palette", "mode") if k in eyes})
            if self._held and not stayed_before and not self._stay_after:
                self._try(self._hald.stay, False)
            with self._lock:
                self._running = False
                self._active = []
            self._log("INFO", f"Finished choreography '{macro['name']}'")
