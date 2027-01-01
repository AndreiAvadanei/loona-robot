"""Romanian & English Spatial Chat & Command Engine + LLM Context Hook.

Understands natural user requests about rooms, location, navigation, patrol, tagging, and
learning mode, with full diacritic normalization and fuzzy room/landmark matching.

Used by the voice and web chat through ``try_handle_utterance()`` and ``get_llm_context()``.
"""
from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from ..languages import resolve_lang_code
from ..locale_loader import get_locale_pack
from ..text_norm import normalize_for_match

if TYPE_CHECKING:
    from .manager import SpatialManager


def normalize_text(text: str) -> str:
    """Lowercase, fold Latin strokes & diacritics, preserve Unicode scripts, collapse punctuation."""
    return normalize_for_match(text)


# Common Romanian inflected room aliases -> canonical stem tokens
_ROOM_ALIASES: Dict[str, List[str]] = {
    "sufragerie": ["sufragerie", "sufrageria", "living", "living room", "camera de zi", "salon"],
    "bucatarie": ["bucatarie", "bucataria", "kitchen"],
    "dormitor": ["dormitor", "dormitorul", "bedroom"],
    "hol": ["hol", "holul", "coridor", "coridorul", "intrare", "hall", "hallway"],
    "birou": ["birou", "biroul", "office", "study"],
    "baie": ["baie", "baia", "bathroom", "toaleta"],
    "balcon": ["balcon", "balconul", "balcony"],
}
_DOCK_WORDS = ("statie", "statia", "incarcat", "incarcare", "dock", "baza", "charger", "charging")
# Words that make "aici e X" / "this is X" the name of a room rather than small talk ("aici e frig")
_PLACE_WORDS = {
    "camera", "camara", "room", "garaj", "garajul", "garage", "debara", "debaraua", "terasa", "terrace", "mansarda",
    "attic", "pivnita", "beci", "basement", "dressing", "dressingul", "closet", "spalatorie", "laundry", "vestibul",
    "pantry", "nursery", "atelier", "atelierul", "workshop", "bucatarioara", "sala", "gym", "biblioteca", "library",
}
_FILLER = {
    "in", "la", "spre", "catre", "pana", "to", "the", "please", "te", "rog", "acum", "now", "si", "apoi", "and", "then", "loona",
}


# YOLO class -> how people call it, and its name in the answers: "spre canapea", "canapeaua e", "the sofa"
_FURNITURE: Dict[str, Tuple[str, str, str, str]] = {
    "couch": (r"canape\w*|sofa\w*|couch", "canapea", "canapeaua", "the sofa"),
    "bed": (r"pat|patul|patului|the bed", "pat", "patul", "the bed"),  # "go to bed" is about sleeping
    "refrigerator": (r"frigider\w*|fridge|refrigerator", "frigider", "frigiderul", "the fridge"),
    "tv": (r"televizor\w*|tv|television", "televizor", "televizorul", "the TV"),
    "toilet": (r"toalet\w*|wc|toilet", "toaletă", "toaleta", "the toilet"),
    "dining table": (r"masa|mesei|dining table|table", "masă", "masa", "the table"),
    "oven": (r"cuptor\w*|aragaz\w*|oven|stove", "cuptor", "cuptorul", "the oven"),
    "sink": (r"chiuvet\w*|sink", "chiuvetă", "chiuveta", "the sink"),
    "potted plant": (r"planta|plantei|floare|floarea|ghiveci\w*|plant|potted plant", "plantă", "planta", "the plant"),
}


def _pack_spatial(lang: str) -> Dict[str, Any]:
    code = resolve_lang_code(lang, default="ro")
    if code in ("ro", "en"):
        return {}
    return get_locale_pack(code).spatial or {}


def _merged_room_aliases(lang: str = "ro") -> Dict[str, List[str]]:
    merged: Dict[str, List[str]] = {k: list(v) for k, v in _ROOM_ALIASES.items()}
    sp = _pack_spatial(lang)
    loc_aliases = sp.get("room_aliases")
    if isinstance(loc_aliases, dict):
        canon_keys = list(_ROOM_ALIASES.keys())
        loc_items = list(loc_aliases.items())
        for idx, (lk, vals) in enumerate(loc_items):
            norm_vals = [normalize_text(str(x)) for x in (vals or []) if str(x).strip()]
            lk_n = normalize_text(str(lk))
            if lk_n and lk_n not in norm_vals:
                norm_vals.insert(0, lk_n)
            if not norm_vals:
                continue
            if idx < len(canon_keys):
                target = merged[canon_keys[idx]]
                for nv in norm_vals:
                    if nv not in target:
                        target.append(nv)
            else:
                merged[lk_n or str(lk)] = norm_vals
    return merged


def _merged_dock_words(lang: str = "ro") -> Tuple[str, ...]:
    sp = _pack_spatial(lang)
    extra = [normalize_text(str(w)) for w in (sp.get("dock_words") or []) if str(w).strip()]
    if not extra:
        return _DOCK_WORDS
    return tuple(dict.fromkeys(list(_DOCK_WORDS) + extra))


def _merged_place_words(lang: str = "ro") -> set:
    sp = _pack_spatial(lang)
    extra = {normalize_text(str(w)) for w in (sp.get("place_words") or []) if str(w).strip()}
    return _PLACE_WORDS | extra if extra else _PLACE_WORDS


def _merged_filler(lang: str = "ro") -> set:
    sp = _pack_spatial(lang)
    extra = {normalize_text(str(w)) for w in (sp.get("filler_words") or []) if str(w).strip()}
    return _FILLER | extra if extra else _FILLER


def _furniture_entry(label: str, lang: str = "ro") -> Tuple[str, str, str, str]:
    base = _FURNITURE[label]
    sp = _pack_spatial(lang)
    loc_f = (sp.get("furniture") or {}).get(label)
    if isinstance(loc_f, dict):
        pat = str(loc_f.get("pattern") or "").strip()
        to_loc = str(loc_f.get("to") or base[3])
        the_loc = str(loc_f.get("the") or base[3])
        comb_pat = f"{base[0]}|{pat}" if pat else base[0]
        return comb_pat, to_loc, the_loc, base[3]
    return base


def furniture_asked(norm_text: str, lang: str = "ro") -> Optional[Tuple[str, str]]:
    """("go", class) for "du-te la canapea", ("where", class) for "unde e patul", None for anything else."""
    code = resolve_lang_code(lang, default="ro")
    go = re.search(r"\b(du te|mergi|vino|navigheaza|go|come|navigate|drive|head)\b", norm_text)
    for label, (words, *_names) in _FURNITURE.items():
        if go and re.search(rf"\b(?:la|in|spre|catre|langa|to|near|by|at) (?:the )?(?:{words})\b", norm_text[go.end():]):
            return "go", label
        if re.fullmatch(rf"(?:loona )?(?:stii )?(?:unde (?:e|este|se afla|ai vazut)|where is|where s|where did you see) (?:the )?(?:{words})", norm_text):
            return "where", label

    if code not in ("ro", "en"):
        pack = get_locale_pack(code)
        loc_furn = (pack.spatial or {}).get("furniture") or {}
        if isinstance(loc_furn, dict):
            is_q = any(p.search(norm_text) for p in pack.question_patterns)
            is_neg = any(p.search(norm_text) for p in pack.negation_patterns)
            for label, meta in loc_furn.items():
                if label not in _FURNITURE or not isinstance(meta, dict):
                    continue
                pat = str(meta.get("pattern") or "").strip()
                if not pat:
                    continue
                try:
                    hit = re.search(pat, norm_text, re.UNICODE)
                except re.error:
                    continue
                if hit:
                    if is_q:
                        return "where", label
                    if not is_neg and len(norm_text.split()) <= 7:
                        return "go", label
    return None


def display_name(name: str, lang: str) -> str:
    """Default names are stored in Romanian; show them in the reader's language. User-given names stay untouched."""
    code = resolve_lang_code(lang, default="ro")
    if code == "ro":
        return name
    if code == "en":
        m = re.fullmatch(r"Camera (\d+)", name)
        if m:
            return f"Room {m.group(1)}"
        if normalize_text(name) == "statie incarcare":
            return "the charging dock"
        return name
    reps = (_pack_spatial(code).get("replies") or {})
    m = re.fullmatch(r"Camera (\d+)", name)
    if m:
        tmpl = str(reps.get("room_default") or "Room {n}")
        try:
            return tmpl.format(n=m.group(1))
        except Exception:
            return f"Room {m.group(1)}"
    if normalize_text(name) == "statie incarcare":
        return str(reps.get("dock_name") or "the charging dock")
    return name


def _room_candidates(room: Dict[str, Any], lang: str = "ro") -> List[str]:
    rname = normalize_text(str(room.get("name", "")))
    if not rname:
        return []
    out = [rname]
    m = re.fullmatch(r"camera (\d+)", rname)
    if m:
        cands = [rname, f"room {m.group(1)}"]
        if resolve_lang_code(lang, default="ro") not in ("ro", "en"):
            tmpl = str((_pack_spatial(lang).get("replies") or {}).get("room_default") or "")
            if tmpl:
                try:
                    cands.append(normalize_text(tmpl.format(n=m.group(1))))
                except Exception:
                    pass
        return [c for c in cands if c]
    if rname[-1].isdigit():
        return out  # "Dormitor 2" must never answer to "dormitor 1"
    if len(rname) >= 5 and rname[-1] in "aeiu":
        out.append(rname[:-1])  # bucatarie -> bucatari(a)
    for canon, aliases in _merged_room_aliases(lang).items():
        if rname == canon or any(_find_name(a, rname) for a in aliases if len(a) >= 2):
            out.extend(aliases)
    return out


def _find_name(cand: str, norm_text: str) -> Optional["re.Match[str]"]:
    if not cand:
        return None
    if cand.isascii():
        tail = r"\b" if cand[-1].isdigit() else r"[a-z]{0,3}\b(?! \d)"
        return re.search(r"\b" + re.escape(cand) + tail, norm_text)
    return re.search(re.escape(cand), norm_text, re.UNICODE)


def _match_room_names_in_text(norm_text: str, rooms: List[Dict[str, Any]], lang: str = "ro") -> List[Dict[str, Any]]:
    """Find all rooms referenced in ``norm_text``, preserving order of mention."""
    exact: List[Tuple[int, int, Dict[str, Any]]] = []
    for room in rooms:
        hits = [m for m in (_find_name(c, norm_text) for c in set(_room_candidates(room, lang=lang)) if len(c) >= 2) if m]
        if hits:
            first = min(hits, key=lambda m: (m.start(), -len(m.group(0))))
            exact.append((first.start(), -len(first.group(0)), room))
    exact.sort(key=lambda it: (it[0], it[1]))
    out: List[Dict[str, Any]] = []
    last_pos = -1
    for pos, _neg, room in exact:
        if pos != last_pos:  # two rooms claiming the same words: the longer name wins
            out.append(room)
            last_pos = pos
    return out


def _only_names_rooms(norm_text: str, rooms: List[Dict[str, Any]], lang: str = "ro") -> bool:
    """True for a bare "bucatarie" / "kitchen please", false for a sentence that merely mentions a room."""
    rest = norm_text
    for room in rooms:
        for cand in sorted(set(_room_candidates(room, lang=lang)), key=len, reverse=True):
            m = _find_name(cand, rest)
            if m:
                rest = rest[: m.start()] + " " + rest[m.end():]
    filler = _merged_filler(lang)
    return all(w in filler for w in rest.split())


def _match_landmark_in_text(norm_text: str, landmarks: List[Dict[str, Any]], lang: str = "ro") -> Optional[Dict[str, Any]]:
    for lm in landmarks:
        lname = normalize_text(str(lm.get("name", "")))
        if lname and _find_name(lname, norm_text):
            return lm
    words = set(norm_text.split())
    dock_words = _merged_dock_words(lang)
    for lm in landmarks:
        if lm.get("kind") == "dock" and (words.intersection(dock_words) or any((not dw.isascii()) and dw in norm_text for dw in dock_words)):
            return lm
    return None


class SpatialChatEngine:
    """Interprets Romanian & English spatial commands and generates concise, helpful replies."""

    def __init__(self, manager: "SpatialManager") -> None:
        self.manager = manager

    def get_llm_context(self) -> Dict[str, Any]:
        """Structured spatial summary ready to inject into Gemini system prompts."""
        snap = self.manager.get_summary()
        cur_room = snap.get("current_room")
        return {
            "map_name": snap["map_name"],
            "mode": snap["mode"],
            "pose": snap["pose"],
            "localization_confidence": snap["localization_confidence"],
            "current_room": cur_room["name"] if cur_room else "necunoscută",
            "explored_area_m2": snap["stats"]["area_m2"],
            "rooms": [
                {"id": r["room_id"], "name": r["name"], "area_m2": r["area_m2"], "neighbors": r["neighbors"]}
                for r in snap["rooms"]
            ],
            "landmarks": [
                {"name": lm["name"], "kind": lm["kind"], "x": lm["x"], "y": lm["y"]}
                for lm in snap["landmarks"]
            ],
        }

    @staticmethod
    def _why(res: Dict[str, Any], lang: str) -> str:
        """Plain-language reason of a refused command."""
        code = resolve_lang_code(lang, default="ro")
        reason = str(res.get("reason") or "")
        table = {
            "control_refused": ("nu primesc controlul roților acum", "I can't use the wheels right now"),
            "no_map": ("nu am încă o hartă", "I don't have a map yet"),
            "empty_map": ("nu am încă o hartă", "I don't have a map yet"),
            "no_path": ("nu găsesc un drum liber până acolo", "I can't find a clear way there"),
            "no_valid_rooms": ("nu cunosc camerele acelea", "I don't know those rooms"),
            "no_reachable_patrol_room": ("nu pot ajunge în niciuna dintre camere", "I can't reach any of those rooms"),
            "no_dock_landmark": ("nu știu unde e stația de încărcare", "I don't know where the charging dock is"),
        }
        ro, en = table.get(reason, ("ceva nu a mers", "something went wrong"))
        if code == "ro":
            text = ro
        elif code == "en":
            text = en
        else:
            why_map = (_pack_spatial(code).get("replies") or {}).get("why") or {}
            text = str(why_map.get(reason) or why_map.get("default") or en)
        detail = str(res.get("error") or "")
        return f"{text} ({detail})" if detail else text

    @staticmethod
    def _fmt_reply(reps: Dict[str, Any], key: str, fallback: str, **kwargs: Any) -> str:
        tmpl = str(reps.get(key) or fallback)
        if kwargs:
            try:
                return tmpl.format(**kwargs)
            except Exception:
                return fallback.format(**kwargs) if kwargs else fallback
        return tmpl

    def handle_message(self, text: str, lang: str = "ro") -> Dict[str, Any]:
        """Parse and execute a user chat message / voice command (any active language is understood).

        ``lang`` picks the language of the reply. Returns ``{"handled": bool, "intent": str, "reply": str,
        "action": dict}``; an intent ending in ``_failed`` means that nothing was started.
        """
        code = resolve_lang_code(lang, default="ro")
        ro = code == "ro"
        en = code == "en"
        reps: Dict[str, Any] = {} if (ro or en) else dict(_pack_spatial(code).get("replies") or {})

        def out(
            intent: str,
            ro_text: str,
            en_text: str,
            action: Optional[Dict[str, Any]] = None,
            handled: bool = True,
            loc_text: Optional[str] = None,
        ) -> Dict[str, Any]:
            if ro:
                reply = ro_text
            elif en:
                reply = en_text
            else:
                reply = loc_text if loc_text is not None else en_text
            return {"handled": handled, "intent": intent, "reply": reply, "action": action or {}}

        def shown(name: str) -> str:
            return display_name(name, code)

        raw = (text or "").strip()
        norm = normalize_text(raw)
        if not norm:
            return out(
                "empty",
                "Spune-mi o comandă despre casă sau camere.",
                "Tell me something about the house or its rooms.",
                handled=False,
                loc_text=self._fmt_reply(reps, "empty", "Tell me something about the house or its rooms."),
            )

        summary = self.manager.get_summary()
        rooms = summary["rooms"]
        landmarks = summary["landmarks"]
        cur_room = summary.get("current_room")

        # 1. Stop / Pause ("opreste muzica" is somebody else's job)
        if re.search(r"\b(opreste|opreste te|stop|pauza|pause|stai pe loc|anuleaza|cancel)\b", norm) and not re.search(
            r"\b(muzica|melodia|cantecul|piesa|music|song|radio|timer|alarma|alarm)\b", norm
        ):
            self.manager.stop_all()
            return out("stop", "M-am oprit.", "I've stopped.", {"type": "stop"}, loc_text=self._fmt_reply(reps, "stop", "I've stopped."))

        # 2. Tag / Name current room by voice/chat ("aici este bucataria", "marcheaza camera asta ca birou")
        m_tag = re.search(
            r"(aici este|aici e|suntem in|camera asta e(?:ste)?|numeste camera(?: asta)?|marcheaza(?: camera asta)? ca"
            r"|(?:tag|name|call)(?: this room)(?: as)?|this room is(?: the)?|this is(?: the)?|we are in(?: the)?)\s+([\w\s]{2,28})$",
            norm,
        )
        if m_tag:
            lead, tail = m_tag.group(1), m_tag.group(2).strip()
            explicit = bool(re.search(r"camera|numeste|marcheaza|room", lead))
            place_words = _merged_place_words(code)
            room_aliases = _merged_room_aliases(code)
            names_a_place = bool(place_words.intersection(tail.split())) or any(
                _find_name(a, tail) for aliases in room_aliases.values() for a in aliases
            )
            if explicit or names_a_place:
                return self._tag_room(raw, tail, cur_room, out, reps)

        # 3. Where are you? / Position query
        if re.search(r"\b(unde esti|unde te afli|in ce camera|pozitia|pozitie|where are you|which room|what room|location)\b", norm):
            return self._where(summary, landmarks, cur_room, shown, out, reps)

        # 4. List known rooms / map status
        if re.search(
            r"\b(ce camere|lista camere|cat ai mapat|cat ai explorat|stare harta|starea hartii|list rooms|which rooms|what rooms|map status|how much have you (?:mapped|explored))\b",
            norm,
        ):
            area = summary["stats"]["area_m2"]
            if not rooms:
                return out(
                    "map_status",
                    f"Am explorat {area:.1f} m², dar încă nu am împărțit harta pe camere.",
                    f"I've explored {area:.1f} m², but I haven't split the map into rooms yet.",
                    {"type": "map_status"},
                    loc_text=self._fmt_reply(reps, "map_no_rooms", "I've explored {area:.1f} m², but I haven't split the map into rooms yet.", area=area),
                )
            names = ", ".join(f"{shown(r['name'])} ({r['area_m2']:.1f} m²)" for r in rooms)
            n = len(rooms)
            return out(
                "map_status",
                f"Știu {'o cameră' if n == 1 else f'{n} camere'} ({area:.1f} m² în total): {names}.",
                f"I know {n} {'room' if n == 1 else 'rooms'} ({area:.1f} m² in total): {names}.",
                {"type": "map_status", "rooms": rooms},
                loc_text=self._fmt_reply(reps, "map_rooms", "I know {n} rooms ({area:.1f} m² in total): {names}.", n=n, area=area, names=names),
            )

        # 5. Start / Continue Learning Mode (including additive/partial!)
        if re.search(
            r"\b(invata casa|invata camera|incepe explorarea|continua explorarea|continua invatarea|exploreaza|extinde harta"
            r"|learning mode|start mapping|keep mapping|continue mapping|start exploring|keep exploring|continue exploring"
            r"|explore|map the (?:house|room|home)|extend the map|additive)\b",
            norm,
        ):
            wants_more = bool(re.search(r"\b(continua|extinde|additive|aditiv|camera|continue|keep|extend|room)\b", norm))
            additive = wants_more and summary["slam"]["keyframes"] > 0
            res = self.manager.start_learning(auto_explore=True, additive=additive)
            if not res.get("ok"):
                why = self._why(res, code)
                return out(
                    "learning_failed",
                    f"Nu pot începe explorarea: {why}.",
                    f"I can't start exploring: {why}.",
                    {"type": "learning_failed", "result": res},
                    loc_text=self._fmt_reply(reps, "learning_failed", "I can't start exploring: {why}.", why=why),
                )
            if additive:
                return out(
                    "learning_additive",
                    "Continui harta: păstrez camerele pe care le știu și explorez ce lipsește.",
                    "Extending the map: I'll keep the rooms I know and explore what's missing.",
                    {"type": "learning_additive", "result": res},
                    loc_text=self._fmt_reply(reps, "learning_additive", "Extending the map: I'll keep the rooms I know and explore what's missing."),
                )
            return out(
                "learning_start",
                "Încep să explorez casa și să fac harta.",
                "I'm starting to explore the house and draw the map.",
                {"type": "learning_start", "result": res},
                loc_text=self._fmt_reply(reps, "learning_start", "I'm starting to explore the house and draw the map."),
            )

        # 6. Relocalize
        if re.search(r"\b(relocalizeaza|gaseste te|unde m am trezit|relocalize|find yourself|find your place)\b", norm):
            res = self.manager.relocalize()
            if not res.get("ok"):
                why = self._why(res, code)
                return out(
                    "relocalize_failed",
                    f"Nu pot să-mi caut locul pe hartă: {why}.",
                    f"I can't look for my place on the map: {why}.",
                    {"type": "relocalize_failed", "result": res},
                    loc_text=self._fmt_reply(reps, "relocalize_failed", "I can't look for my place on the map: {why}.", why=why),
                )
            return out(
                "relocalize",
                "Mă rotesc ca să-mi găsesc locul pe hartă.",
                "Turning around to find my place on the map.",
                {"type": "relocalize", "result": res},
                loc_text=self._fmt_reply(reps, "relocalize", "Turning around to find my place on the map."),
            )

        mentioned = _match_room_names_in_text(norm, rooms, lang=code)

        # 7. Patrol / Multi-room tour
        if re.search(r"\b(patruleaza|patrol|fa o tura|tura prin|verifica casa|verifica camerele|tour|check the (?:house|home|rooms))\b", norm):
            ids = [r["room_id"] for r in (mentioned or rooms)]
            if not ids:
                return out(
                    "patrol_failed",
                    "Nu am camere pe hartă de patrulat. Pornește mai întâi explorarea.",
                    "There are no rooms on the map to patrol. Start exploring first.",
                    loc_text=self._fmt_reply(reps, "patrol_no_rooms", "There are no rooms on the map to patrol. Start exploring first."),
                )
            return self._patrol(ids, rooms, code, shown, out, reps)

        # 8. Furniture recognised by the camera. A pin the user has put on the map under that name comes first.
        wanted = furniture_asked(norm, lang=code)
        lm = _match_landmark_in_text(norm, landmarks, lang=code)
        if wanted and (lm is None or wanted[0] == "where"):
            known = self.manager.furniture(wanted[1])
            here = [f for f in known if f["room_id"] in {r["room_id"] for r in mentioned}]
            if known or not mentioned or wanted[0] == "where":
                return self._furniture(wanted, here or known, summary, code, shown, out, reps)

        # 9. Navigate to Room or Landmark / Charging Dock
        wants_to_go = re.search(
            r"\b(du te|mergi|mergem|vino|hai|treci|navigheaza|verifica|go|come|navigate|move|drive|head|check)\b", norm
        )
        loc_nav_short = bool(
            (not ro and not en)
            and (mentioned or lm is not None)
            and len(norm.split()) <= 6
            and not any(p.search(norm) for p in get_locale_pack(code).negation_patterns)
        )
        if wants_to_go or loc_nav_short or (mentioned and _only_names_rooms(norm, rooms, lang=code)):
            if len(mentioned) >= 2:
                return self._patrol([r["room_id"] for r in mentioned], rooms, code, shown, out, reps)
            if len(mentioned) == 1:
                target = mentioned[0]
                res = self.manager.navigate_to_room(target["room_id"])
                return self._going(res, shown(target["name"]), code, out, "navigate_room", {"type": "navigate_room", "room_id": target["room_id"], "result": res}, reps)
            if lm is not None:
                res = self.manager.navigate_to_xy(lm["x"], lm["y"], label=lm["name"], is_dock=lm.get("kind") == "dock")
                return self._going(res, shown(lm["name"]), code, out, "navigate_landmark", {"type": "navigate_landmark", "landmark": lm, "result": res}, reps)

        return out(
            "unknown",
            "Nu am înțeles. Poți încerca: «Unde ești?», «Du-te în bucătărie», «Patrulează casa», «Aici este biroul», «Continuă explorarea» sau «Oprește-te».",
            "I didn't get that. You can try: «Where are you?», «Go to the kitchen», «Patrol the house», «This is the office», «Keep exploring» or «Stop».",
            handled=False,
            loc_text=self._fmt_reply(
                reps,
                "unknown",
                "I didn't get that. You can try: «Where are you?», «Go to the kitchen», «Patrol the house», «This is the office», «Keep exploring» or «Stop».",
            ),
        )

    # ---- one method per longer answer ----

    def _tag_room(self, raw: str, tail: str, cur_room: Optional[Dict[str, Any]], out: Any, reps: Dict[str, Any]) -> Dict[str, Any]:
        tokens = re.sub(r"[.!?]+$", "", raw).split()
        # Keep the user's own capitals and diacritics: take the words whose normalized form is the matched tail
        pretty = next((" ".join(tokens[-k:]) for k in range(1, len(tokens) + 1) if normalize_text(" ".join(tokens[-k:])) == tail), tail)
        label = pretty[0].upper() + pretty[1:]
        if cur_room is None:
            self.manager.auto_segment_rooms()
            cur_room = self.manager.get_summary().get("current_room")
        if cur_room is None:
            return out(
                "tag_room_failed",
                "Nu am explorat destul aici ca să pot numi camera. Pornește mai întâi explorarea.",
                "I haven't explored enough here to name this room. Start exploring first.",
                loc_text=self._fmt_reply(reps, "tag_failed", "I haven't explored enough here to name this room. Start exploring first."),
            )
        updated = self.manager.rename_room(cur_room["room_id"], label)
        return out(
            "tag_room",
            f"Am notat: aici este «{updated['name']}» ({updated['area_m2']:.1f} m²).",
            f"Got it: this is «{updated['name']}» ({updated['area_m2']:.1f} m²).",
            {"type": "rename_room", "room_id": updated["room_id"], "name": updated["name"]},
            loc_text=self._fmt_reply(reps, "tag_ok", "Got it: this is «{name}» ({area:.1f} m²).", name=updated["name"], area=updated["area_m2"]),
        )

    def _where(self, summary: Dict[str, Any], landmarks: List[Dict[str, Any]], cur_room: Any, shown: Any, out: Any, reps: Dict[str, Any]) -> Dict[str, Any]:
        p = summary["pose"]
        action = {"type": "report_pose", "room": cur_room, "pose": p}
        if not summary["slam"]["keyframes"]:
            return out(
                "where_am_i",
                "Nu am încă o hartă, deci nu știu unde sunt.",
                "I don't have a map yet, so I don't know where I am.",
                action,
                loc_text=self._fmt_reply(reps, "where_no_map", "I don't have a map yet, so I don't know where I am."),
            )
        near_ro = near_en = near_loc = ""
        if landmarks:
            closest = min(landmarks, key=lambda lm: math.hypot(lm["x"] - p["x"], lm["y"] - p["y"]))
            d = math.hypot(closest["x"] - p["x"], closest["y"] - p["y"])
            if d < 1.8:
                near_ro = f", la vreo {d:.1f} m de {closest['name']}"
                near_en = f", about {d:.1f} m from {shown(closest['name'])}"
                near_loc = self._fmt_reply(reps, "near", ", about {d:.1f} m from {name}", d=d, name=shown(closest["name"]))
        pct = int(round(summary["localization_confidence"] * 100))
        if not summary.get("pose_trusted", True):
            place = f"**{shown(cur_room['name'])}**" if cur_room else ""
            loc_t = (
                self._fmt_reply(reps, "where_unsure_room", "I'm not sure. Last time I was in **{room}**{near}.", room=shown(cur_room["name"]), near=near_loc)
                if cur_room
                else self._fmt_reply(reps, "where_unsure", "I'm not sure where I am on the map.")
            )
            return out(
                "where_am_i",
                f"Nu sunt sigur. Ultima dată eram în {place}{near_ro}." if place else "Nu sunt sigur unde sunt pe hartă.",
                f"I'm not sure. Last time I was in {place}{near_en}." if place else "I'm not sure where I am on the map.",
                action,
                loc_text=loc_t,
            )
        if cur_room:
            name = f"**{shown(cur_room['name'])}**"
            return out(
                "where_am_i",
                f"Sunt în {name}{near_ro} (siguranță {pct}%).",
                f"I'm in {name}{near_en} ({pct}% sure).",
                action,
                loc_text=self._fmt_reply(reps, "where_room", "I'm in **{room}**{near} ({pct}% sure).", room=shown(cur_room["name"]), near=near_loc, pct=pct),
            )
        return out(
            "where_am_i",
            f"Sunt într-o zonă fără nume{near_ro} (siguranță {pct}%).",
            f"I'm in an area without a name{near_en} ({pct}% sure).",
            action,
            loc_text=self._fmt_reply(reps, "where_unnamed", "I'm in an area without a name{near} ({pct}% sure).", near=near_loc, pct=pct),
        )

    def _furniture(self, wanted: Tuple[str, str], known: List[Dict[str, Any]], summary: Dict[str, Any], lang: str, shown: Any, out: Any, reps: Dict[str, Any]) -> Dict[str, Any]:
        kind, label = wanted
        _words, to_ro, the_ro, the_en = _FURNITURE[label]
        _, to_loc, the_loc, _ = _furniture_entry(label, lang)
        if not known:
            if not summary["slam"]["keyframes"]:
                how_ro, how_en = "Nu am încă o hartă a casei.", "I don't have a map of the home yet."
                how_loc = self._fmt_reply(reps, "furniture_no_map", how_en)
            elif summary["slam_options"]["objects"]:
                how_ro, how_en = "Lasă-mă să mai explorez.", "Let me explore some more."
                how_loc = self._fmt_reply(reps, "furniture_explore_more", how_en)
            else:
                how_ro = "Pornește «Recunoaște mobila» în pagina hărții, apoi lasă-mă să explorez."
                how_en = "Turn on «Recognise furniture» on the map page, then let me explore."
                how_loc = self._fmt_reply(reps, "furniture_enable_objects", how_en)
            return out(
                "furniture_unknown",
                f"Nu știu încă unde e {the_ro}. {how_ro}",
                f"I don't know yet where {the_en} is. {how_en}",
                loc_text=self._fmt_reply(reps, "furniture_unknown", "I don't know yet where {the} is. {how}", the=the_loc, how=how_loc),
            )
        f = known[0]
        if kind == "go":
            name = to_ro if lang == "ro" else (the_en if lang == "en" else to_loc)
            res = self.manager.navigate_to_xy(f["x"], f["y"], label=to_ro)
            return self._going(res, name, lang, out, "navigate_landmark", {"type": "navigate_landmark", "furniture": f, "result": res}, reps)
        where_ro = f" în **{f['room']}**" if f["room"] else " pe hartă"
        where_en = f" in **{shown(f['room'])}**" if f["room"] else " on the map"
        where_loc = (
            self._fmt_reply(reps, "in_room", "in **{room}**", room=shown(f["room"]))
            if f["room"]
            else self._fmt_reply(reps, "on_map", "on the map")
        )
        if summary.get("pose_trusted", True):
            where_ro += f", cam la {f['distance_m']:.1f} m de mine".replace(".", ",")
            where_en += f", about {f['distance_m']:.1f} m from me"
            d_str = f"{f['distance_m']:.1f}"
            if get_locale_pack(lang).messages.get("decimal_comma") == "1":
                d_str = d_str.replace(".", ",")
            where_loc += self._fmt_reply(reps, "about_dist", ", about {d} m from me", d=d_str)
        the_cap = (the_loc[0].upper() + the_loc[1:]) if the_loc else the_en.capitalize()
        return out(
            "where_furniture",
            f"{the_ro.capitalize()} e{where_ro}.",
            f"{the_en[0].upper()}{the_en[1:]} is{where_en}.",
            {"type": "where_furniture", "furniture": f},
            loc_text=self._fmt_reply(reps, "where_furniture", "{the_cap} is {where}.", the_cap=the_cap, where=where_loc),
        )

    def _patrol(self, ids: List[int], rooms: List[Dict[str, Any]], lang: str, shown: Any, out: Any, reps: Dict[str, Any]) -> Dict[str, Any]:
        res = self.manager.start_patrol(ids)
        if not res.get("ok"):
            why = self._why(res, lang)
            return out(
                "patrol_failed",
                f"Nu pot porni patrula: {why}.",
                f"I can't start the patrol: {why}.",
                {"type": "patrol_failed", "room_ids": ids, "result": res},
                loc_text=self._fmt_reply(reps, "patrol_failed", "I can't start the patrol: {why}.", why=why),
            )
        by_id = {r["room_id"]: shown(r["name"]) for r in rooms}
        names = " → ".join(by_id.get(rid, str(rid)) for rid in res["room_ids"])
        skipped = ", ".join(by_id.get(rid, str(rid)) for rid in res.get("skipped") or [])
        loc_t = self._fmt_reply(reps, "patrol_start", "Starting the patrol: {names}.", names=names)
        if skipped:
            loc_t += self._fmt_reply(reps, "patrol_skipped", " I can't reach: {skipped}.", skipped=skipped)
        return out(
            "patrol",
            f"Pornesc patrula: {names}." + (f" Nu pot ajunge în: {skipped}." if skipped else ""),
            f"Starting the patrol: {names}." + (f" I can't reach: {skipped}." if skipped else ""),
            {"type": "patrol", "room_ids": res["room_ids"], "result": res},
            loc_text=loc_t,
        )

    def _going(self, res: Dict[str, Any], name: str, lang: str, out: Any, intent: str, action: Dict[str, Any], reps: Dict[str, Any]) -> Dict[str, Any]:
        if not res.get("ok"):
            why = self._why(res, lang)
            return out(
                "navigate_failed",
                f"Nu pot merge spre **{name}**: {why}.",
                f"I can't go to **{name}**: {why}.",
                {**action, "type": "navigate_failed"},
                loc_text=self._fmt_reply(reps, "going_failed", "I can't go to **{name}**: {why}.", name=name, why=why),
            )
        if res.get("relocalizing"):
            return out(
                intent,
                f"Mă uit întâi în jur ca să știu unde sunt, apoi merg spre **{name}**.",
                f"I'll look around first to see where I am, then head to **{name}**.",
                action,
                loc_text=self._fmt_reply(reps, "going_relocalizing", "I'll look around first to see where I am, then head to **{name}**.", name=name),
            )
        return out(
            intent,
            f"Pornesc spre **{name}**.",
            f"On my way to **{name}**.",
            action,
            loc_text=self._fmt_reply(reps, "going", "On my way to **{name}**.", name=name),
        )
