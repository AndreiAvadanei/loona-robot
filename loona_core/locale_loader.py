"""Declarative per-language locale pack loader (``loona_core/locales/<code>.json``).

Provides one fast, thread-safe, cached access layer for every subsystem:
  - ``text_lang`` (``unique_chars``, ``word_hints``)
  - ``intent_engine`` (``wrappers``, ``exit_exact``, ``exit_patterns``, ``chat_only``, ``draw_patterns``,
    ``visual_patterns``, ``charge_setting_patterns``, ``intents``, ``command_patterns``)
  - ``intent_mapper`` (``negations``, ``shortcuts``)
  - ``extra_acts`` (``extra_acts`` phrases & patterns, ``not_a_request``, ``question_words``)
  - ``loona_intentd`` (``messages``, ``wmo``, ``weekdays``, ``months``, ``time_format``, ``offline_on/off``, ``macro_stop``)
  - ``spatial_chat`` (``spatial`` room aliases, furniture, commands, replies)
  - ``music_service`` & ``radio_service`` (``music``, ``radio_presets``)
  - ``story_service``, ``choreography``, ``object_curiosity``, ``proactive_loop``, ``family_store``,
    ``chat_gemini`` (``live_search_patterns``), ``native_live_voice``, ``stt_elevenlabs`` (``stt_keyterms``).

When a Tier-3 language has no dedicated JSON pack yet, every helper falls back cleanly to ``"en"``
(or LLM/semantic layers) without crashing.
"""
from __future__ import annotations

import datetime
import json
import pathlib
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

from .languages import get_language, resolve_lang_code

LOCALES_DIR = pathlib.Path(__file__).resolve().parent / "locales"

_CACHE_LOCK = threading.Lock()
_CACHE: Dict[str, "LocalePack"] = {}


def _compile_patterns(items: Any) -> Tuple[re.Pattern, ...]:
    out: List[re.Pattern] = []
    if isinstance(items, str):
        items = [items]
    for raw in items or []:
        if not raw:
            continue
        try:
            out.append(re.compile(str(raw), re.UNICODE))
        except re.error:
            continue
    return tuple(out)


class LocalePack:
    """Loaded, pre-compiled locale pack for a single language code."""

    def __init__(self, code: str, raw: Dict[str, Any], *, is_fallback: bool = False) -> None:
        self.code = code
        self.raw = raw
        self.is_fallback = is_fallback

        self.unique_chars_re: Optional[re.Pattern] = None
        uc = str(raw.get("unique_chars") or "").strip()
        if uc:
            try:
                self.unique_chars_re = re.compile(uc, re.UNICODE)
            except re.error:
                self.unique_chars_re = None

        self.word_hints: frozenset = frozenset(str(w).lower() for w in (raw.get("word_hints") or []) if w)
        wrappers = raw.get("wrappers") or {}
        self.prefix_wrappers: Tuple[str, ...] = tuple(str(x) for x in (wrappers.get("prefixes") or []) if x)
        self.suffix_wrappers: Tuple[str, ...] = tuple(str(x) for x in (wrappers.get("suffixes") or []) if x)

        self.exit_exact: frozenset = frozenset(str(x) for x in (raw.get("exit_exact") or []) if x)
        self.chat_only: frozenset = frozenset(str(x) for x in (raw.get("chat_only") or []) if x)
        self.exit_patterns = _compile_patterns(raw.get("exit_patterns"))
        self.draw_patterns = _compile_patterns(raw.get("draw_patterns"))
        self.visual_patterns = _compile_patterns(raw.get("visual_patterns"))
        self.charge_setting_patterns = _compile_patterns(raw.get("charge_setting_patterns"))
        self.live_search_patterns = _compile_patterns(raw.get("live_search_patterns"))
        self.negation_patterns = _compile_patterns(raw.get("negations"))
        self.offline_on_patterns = _compile_patterns(raw.get("offline_on_patterns"))
        self.offline_off_patterns = _compile_patterns(raw.get("offline_off_patterns"))
        self.macro_stop_patterns = _compile_patterns(raw.get("macro_stop_patterns"))
        self.story_voice_patterns = _compile_patterns(raw.get("story_voice_patterns"))
        self.not_a_request_patterns = _compile_patterns(raw.get("not_a_request_patterns"))
        self.question_patterns = _compile_patterns(raw.get("question_patterns"))

        cmd_pats: List[Tuple[re.Pattern, str]] = []
        for entry in raw.get("command_patterns") or []:
            if isinstance(entry, (list, tuple)) and len(entry) == 2:
                try:
                    cmd_pats.append((re.compile(str(entry[0]), re.UNICODE), str(entry[1])))
                except re.error:
                    continue
        self.command_patterns: Tuple[Tuple[re.Pattern, str], ...] = tuple(cmd_pats)

        self.intents: Dict[str, List[str]] = {
            str(k): [str(p) for p in v]
            for k, v in (raw.get("intents") or {}).items()
            if isinstance(v, list)
        }
        self.extra_acts: Dict[str, Dict[str, Any]] = dict(raw.get("extra_acts") or {})
        self.shortcuts: Dict[str, Any] = dict(raw.get("shortcuts") or {})
        self.messages: Dict[str, str] = {str(k): str(v) for k, v in (raw.get("messages") or {}).items()}
        self.wmo: Dict[str, str] = {str(k): str(v) for k, v in (raw.get("wmo") or {}).items()}
        self.weekdays: List[str] = [str(x) for x in (raw.get("weekdays") or [])]
        self.months: List[str] = [str(x) for x in (raw.get("months") or [])]
        self.spatial: Dict[str, Any] = dict(raw.get("spatial") or {})
        self.music: Dict[str, Any] = dict(raw.get("music") or {})
        self.radio_presets: List[Dict[str, Any]] = [
            dict(p) for p in (raw.get("radio_presets") or []) if isinstance(p, dict)
        ]
        self.stt_keyterms: List[str] = [str(k) for k in (raw.get("stt_keyterms") or []) if k]
        self.tinyasr_context: str = str(raw.get("tinyasr_context") or "")
        self.personality: Dict[str, str] = {str(k): str(v) for k, v in (raw.get("personality") or {}).items()}
        self.family_roles: List[str] = [str(x) for x in (raw.get("family_roles") or [])]
        self.objects: Dict[str, Dict[str, Any]] = dict(raw.get("objects") or {})
        self.story: Dict[str, Any] = dict(raw.get("story") or {})
        self.builtin_en_prompts: Dict[str, str] = {
            str(k): str(v) for k, v in (raw.get("builtin_en_prompts") or {}).items()
        }

    def msg(self, key: str, default: str = "", **kwargs: Any) -> str:
        tmpl = self.messages.get(key)
        if not tmpl:
            en = get_locale_pack("en")
            tmpl = en.messages.get(key) or default
        if not tmpl:
            return default
        if kwargs:
            try:
                return tmpl.format(**kwargs)
            except Exception:
                return tmpl
        return tmpl

    def wmo_text(self, cond_en: str) -> str:
        return self.wmo.get(cond_en, cond_en.lower())

    def format_time(self, now: datetime.datetime) -> str:
        wd = self.weekdays[now.weekday()] if len(self.weekdays) == 7 else now.strftime("%A")
        mo = self.months[now.month] if len(self.months) == 13 else now.strftime("%B")
        tmpl = self.messages.get("time_full")
        if tmpl:
            try:
                return tmpl.format(
                    hhmm=f"{now:%H:%M}",
                    hour=now.hour,
                    minute=now.minute,
                    weekday=wd,
                    day=now.day,
                    month=mo,
                )
            except Exception:
                pass
        return f"It's {now:%H:%M}, {wd}, {now.day} {mo}."

    def format_distance(self, mm: int) -> str:
        if mm >= 950:
            m_str = f"{mm / 1000:.1f}"
            if self.messages.get("decimal_comma") == "1":
                m_str = m_str.replace(".", ",")
            return self.msg("dist_meters", default=f"about {m_str} meters away", m=m_str)
        cm = max(10, int(round(mm / 100.0)) * 10)
        return self.msg("dist_cm", default=f"about {cm} centimeters away", cm=cm)

    def family_role_name(self, role_index: int) -> str:
        if 0 <= role_index < len(self.family_roles):
            return self.family_roles[role_index]
        en = get_locale_pack("en")
        if 0 <= role_index < len(en.family_roles):
            return en.family_roles[role_index]
        return ("Dad", "Mum", "Child", "Buddy", "Friend")[max(0, min(4, role_index))]

    def object_name(self, coco_label: str) -> str:
        entry = self.objects.get(coco_label)
        if isinstance(entry, dict) and entry.get("name"):
            return str(entry["name"])
        return coco_label

    def object_quips(self, coco_label: str) -> List[str]:
        entry = self.objects.get(coco_label)
        if isinstance(entry, dict) and isinstance(entry.get("quips"), list):
            return [str(q) for q in entry["quips"] if q]
        return []


def clear_locale_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


def available_locale_packs() -> List[str]:
    if not LOCALES_DIR.is_dir():
        return []
    return sorted(p.stem for p in LOCALES_DIR.glob("*.json") if p.is_file())


def get_locale_pack(lang: Any, *, fallback: str = "en") -> LocalePack:
    """Return cached ``LocalePack`` for ``lang`` (falling back to ``fallback`` if no JSON file exists)."""
    code = resolve_lang_code(lang, default="ro")
    with _CACHE_LOCK:
        hit = _CACHE.get(code)
        if hit is not None:
            return hit

    fp = LOCALES_DIR / f"{code}.json"
    if fp.is_file():
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                pack = LocalePack(code, raw, is_fallback=False)
                with _CACHE_LOCK:
                    _CACHE[code] = pack
                return pack
        except Exception:
            pass

    # Fallback pack (still retains requested code metadata when generating dynamic prompts)
    fb_code = resolve_lang_code(fallback, default="en")
    fb_fp = LOCALES_DIR / f"{fb_code}.json"
    raw_fb: Dict[str, Any] = {}
    if fb_fp.is_file():
        try:
            loaded = json.loads(fb_fp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw_fb = loaded
        except Exception:
            raw_fb = {}
    pack = LocalePack(code, raw_fb, is_fallback=True)
    with _CACHE_LOCK:
        _CACHE[code] = pack
    return pack


def loaded_packs_for_languages(langs: List[str]) -> List[LocalePack]:
    """Return distinct non-fallback locale packs for the given language codes (always includes ro + en if present)."""
    seen: set = set()
    out: List[LocalePack] = []
    for raw in list(langs or []) + ["en", "ro"]:
        c = resolve_lang_code(raw, default="")
        if not c or c in seen:
            continue
        seen.add(c)
        fp = LOCALES_DIR / f"{c}.json"
        if fp.is_file():
            out.append(get_locale_pack(c))
    return out


def language_prompt_label(lang: str) -> str:
    prof = get_language(lang)
    if prof.native_name and prof.native_name.lower() != prof.english_name.lower():
        return f"{prof.english_name} ({prof.native_name})"
    return prof.english_name
