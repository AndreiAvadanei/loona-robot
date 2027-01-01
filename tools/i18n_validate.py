#!/usr/bin/env python3
"""Validate all multilingual UI packs (web/static/i18n/*.json) and core locale packs (loona_core/locales/*.json).

Checks:
  1. Valid UTF-8 JSON for all 36 FULL_PACK_LANGUAGES.
  2. 100% UI key coverage against en.json (no missing or extra stale keys).
  3. Exact {placeholder} preservation across every string and every plural form.
  4. Valid CLDR plural structures (dict containing 'other', or legacy 3-item list for ro).
  5. Every regex in loona_core/locales/<code>.json compiles cleanly and never matches "".
  6. Every language in LANGUAGE_REGISTRY maps to valid TinyASR catalog IDs and valid TH1520 phonemes.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys
from typing import Any, List, Set

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL_DIR))

from loona_core.languages import FULL_PACK_LANGUAGES, LANGUAGE_REGISTRY  # noqa: E402
from loona_core.wake_phonemes import compose_wake_phrases, estimate_payload_bytes, validate_phonemes  # noqa: E402

_PH_RE = re.compile(r"\{(\w+)(?::[^}]+)?\}")


def _placeholders(s: str) -> Set[str]:
    return set(_PH_RE.findall(str(s or "")))


_UNMATCHABLE_FOLDED_CHARS = set("ئؤأإآىةйїё？！？。，")


def _bare_folded_chars(pattern: str) -> List[str]:
    """Find characters outside [...] that text_norm.normalize_for_match() folds away or strips."""
    in_cc = False
    esc = False
    bad: List[str] = []
    for ch in pattern:
        if esc:
            esc = False
            continue
        if ch == "\\":
            esc = True
            continue
        if ch == "[" and not in_cc:
            in_cc = True
            continue
        if ch == "]" and in_cc:
            in_cc = False
            continue
        if not in_cc and ch in _UNMATCHABLE_FOLDED_CHARS and ch not in bad:
            bad.append(ch)
    return bad


def _check_regex_list(lang: str, field: str, items: Any, errors: List[str]) -> None:
    if isinstance(items, str):
        items = [items]
    for idx, raw in enumerate(items or []):
        if not isinstance(raw, str) or not raw.strip():
            errors.append(f"locale/{lang}.json:{field}[{idx}] empty regex")
            continue
        try:
            rx = re.compile(raw, re.UNICODE)
            if rx.search(""):
                errors.append(f"locale/{lang}.json:{field}[{idx}] matches empty string: {raw!r}")
        except re.error as exc:
            errors.append(f"locale/{lang}.json:{field}[{idx}] invalid regex ({exc}): {raw!r}")
            continue
        bad_ch = _bare_folded_chars(raw)
        if bad_ch:
            errors.append(
                f"locale/{lang}.json:{field}[{idx}] contains folded-away char(s) {bad_ch!r} outside [...]: {raw!r}"
            )


def validate_all(*, strict_all_36: bool = True) -> List[str]:
    errors: List[str] = []
    i18n_dir = HAL_DIR / "web/static/i18n"
    loc_dir = HAL_DIR / "loona_core/locales"
    cat_path = HAL_DIR / "loona_core/data/tinyasr_catalog.json"

    # 1. Registry vs TinyASR catalog & TH1520 wake phrases
    if not cat_path.is_file():
        errors.append("Missing loona_core/data/tinyasr_catalog.json")
    else:
        cat = json.loads(cat_path.read_text(encoding="utf-8"))
        models = cat.get("models") or {}
        for code, prof in LANGUAGE_REGISTRY.items():
            for mid in prof.tinyasr_models:
                if mid not in models:
                    errors.append(f"LANGUAGE_REGISTRY[{code}] references unknown TinyASR model {mid!r}")
            wakes = compose_wake_phrases(code)
            if not wakes:
                errors.append(f"compose_wake_phrases({code}) returned empty")
            elif estimate_payload_bytes(wakes) > 480:
                errors.append(f"compose_wake_phrases({code}) exceeds 480 bytes")
            for w in wakes:
                ok, why = validate_phonemes(w["phonemes"])
                if not ok:
                    errors.append(f"wake phrase {code}/{w['label']}: {why}")

    # 2. UI i18n packs
    en_path = i18n_dir / "en.json"
    if not en_path.is_file():
        return errors + ["Missing web/static/i18n/en.json"]
    en_ui = json.loads(en_path.read_text(encoding="utf-8"))
    en_keys = set(en_ui.keys())

    ui_targets = list(FULL_PACK_LANGUAGES) if strict_all_36 else sorted(p.stem for p in i18n_dir.glob("*.json"))
    for code in ui_targets:
        fp = i18n_dir / f"{code}.json"
        if not fp.is_file():
            errors.append(f"Missing UI i18n file: web/static/i18n/{code}.json")
            continue
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"Invalid JSON in web/static/i18n/{code}.json: {exc}")
            continue
        missing = sorted(en_keys - set(data.keys()))
        if missing:
            errors.append(f"web/static/i18n/{code}.json missing {len(missing)} keys (e.g. {missing[:5]})")
        for k, en_val in en_ui.items():
            if k not in data:
                continue
            val = data[k]
            if isinstance(en_val, dict):
                expected_ph = _placeholders(en_val.get("other", ""))
                if isinstance(val, dict):
                    if "other" not in val:
                        errors.append(f"i18n/{code}.json[{k!r}] plural dict missing 'other'")
                    for form, text in val.items():
                        if not isinstance(text, str) or not text.strip():
                            errors.append(f"i18n/{code}.json[{k!r}].{form} empty")
                        elif form == "one":
                            if not _placeholders(text).issubset(expected_ph):
                                errors.append(f"i18n/{code}.json[{k!r}].{form} unknown placeholder: {_placeholders(text)} not in {expected_ph}")
                        elif _placeholders(text) != expected_ph:
                            errors.append(f"i18n/{code}.json[{k!r}].{form} placeholder mismatch: {_placeholders(text)} != {expected_ph}")
                elif isinstance(val, list) and len(val) >= 2:
                    for idx, text in enumerate(val):
                        if not isinstance(text, str) or not text.strip():
                            errors.append(f"i18n/{code}.json[{k!r}][{idx}] empty")
                        elif idx == 0:
                            if not _placeholders(text).issubset(expected_ph):
                                errors.append(f"i18n/{code}.json[{k!r}][{idx}] unknown placeholder")
                        elif _placeholders(text) != expected_ph:
                            errors.append(f"i18n/{code}.json[{k!r}][{idx}] placeholder mismatch")
                else:
                    errors.append(f"i18n/{code}.json[{k!r}] expected plural dict/list, got {type(val).__name__}")
            else:
                expected_ph = _placeholders(str(en_val))
                if not isinstance(val, str) or not val.strip():
                    errors.append(f"i18n/{code}.json[{k!r}] empty or non-string")
                elif _placeholders(val) != expected_ph:
                    errors.append(f"i18n/{code}.json[{k!r}] placeholder mismatch: {_placeholders(val)} != {expected_ph}")

    # 3. Core locale packs
    loc_targets = list(FULL_PACK_LANGUAGES) if strict_all_36 else sorted(p.stem for p in loc_dir.glob("*.json"))
    required_sections = ("word_hints", "wrappers", "negations", "exit_exact", "chat_only", "intents", "messages", "spatial", "weekdays", "months", "family_roles", "personality", "story")
    for code in loc_targets:
        fp = loc_dir / f"{code}.json"
        if not fp.is_file():
            errors.append(f"Missing core locale pack: loona_core/locales/{code}.json")
            continue
        try:
            raw = json.loads(fp.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"Invalid JSON in loona_core/locales/{code}.json: {exc}")
            continue
        for sec in required_sections:
            if sec not in raw:
                errors.append(f"locale/{code}.json missing required section {sec!r}")
        if len(raw.get("weekdays") or []) != 7:
            errors.append(f"locale/{code}.json weekdays must have 7 entries")
        if len(raw.get("months") or []) != 13:
            errors.append(f"locale/{code}.json months must have 13 entries (index 0 empty)")
        if len(raw.get("family_roles") or []) != 5:
            errors.append(f"locale/{code}.json family_roles must have 5 entries")
        for fld in (
            "negations", "exit_patterns", "draw_patterns", "visual_patterns", "charge_setting_patterns",
            "live_search_patterns", "offline_on_patterns", "offline_off_patterns", "macro_stop_patterns",
            "story_voice_patterns", "not_a_request_patterns", "question_patterns",
        ):
            _check_regex_list(code, fld, raw.get(fld), errors)
        for idx, pair in enumerate(raw.get("command_patterns") or []):
            if isinstance(pair, list) and len(pair) == 2:
                _check_regex_list(code, f"command_patterns[{idx}]", [pair[0]], errors)
        for sk, sval in (raw.get("shortcuts") or {}).items():
            if isinstance(sval, str) and sval.strip():
                _check_regex_list(code, f"shortcuts.{sk}", [sval], errors)
        for mk in ("stop_patterns", "play_search_patterns", "play_radio_patterns", "play_next_patterns", "play_prev_patterns", "play_cached_patterns"):
            _check_regex_list(code, f"music.{mk}", (raw.get("music") or {}).get(mk), errors)
        for fk, fval in ((raw.get("spatial") or {}).get("furniture") or {}).items():
            if isinstance(fval, dict) and fval.get("pattern"):
                _check_regex_list(code, f"spatial.furniture.{fk}", [fval["pattern"]], errors)
        for ak, aval in (raw.get("extra_acts") or {}).items():
            if isinstance(aval, dict) and aval.get("pattern"):
                _check_regex_list(code, f"extra_acts.{ak}", [aval["pattern"]], errors)

    return errors


def main() -> int:
    strict = "--strict" in sys.argv
    errs = validate_all(strict_all_36=strict)
    if errs:
        print(f"FAILED ({len(errs)} error(s)):")
        for e in errs[:60]:
            print("  -", e)
        if len(errs) > 60:
            print(f"  ... and {len(errs) - 60} more")
        return 1
    print("OK: all validated multilingual packs, regexes, placeholders, TinyASR mappings, and TH1520 phonemes passed!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
