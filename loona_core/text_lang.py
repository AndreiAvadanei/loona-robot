"""Detect which of Loona's supported languages a short text is written in.

A reply should follow the words a person used, not the language their phone shows
the page in; that one only decides when the text itself gives no hint ("Loona 2").
Supports all 36 full-pack languages + Tier-3 script detection with zero regressions
on Romanian/English detection.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Iterable, List, Optional, Sequence

from .languages import LANGUAGE_REGISTRY, get_language, resolve_lang_code
from .locale_loader import available_locale_packs, get_locale_pack
from .text_norm import fold_latin_strokes, script_bucket

# Baseline RO/EN hint sets (words that exist in both languages like "in", "are", "am", "an" are excluded)
_RO = frozenset(
    "si este sunt esti suntem ce cum unde cand cat cati cate cine care de cu pe un unei unui nu da ma te imi iti "
    "vreau vrei poti pot spune spunemi zi zimi fa du mi ti ne va le lui ei salut buna bine mai din pentru despre azi "
    "maine ieri ora rog multumesc hai haide sa se asta acum aici casa camera poveste gluma dimineata seara noapte "
    "e o al ale cel cea sau dar iar cand la".split()
)
_EN = frozenset(
    "the is what what's how where when who why which you your you're me my i i'm we our they it it's to and of can could "
    "do does did don't please hello hi hey tell go come this that these those with for good morning night want play "
    "say show find look like be was were will would have has she he her his about today there".split()
)
_WORD_LATIN = re.compile(r"[a-z']+")
_WORD_CYRILLIC = re.compile(r"[\u0400-\u052f]+")

# Unique / strongly diagnostic script & diacritic patterns (evaluated before folding!)
# Note: excludes õ (shared with pt/et) and ý (shared with cs/sk/is)!
_VI_UNIQUE_RE = re.compile(
    r"[ơưạảằắẳẵặầấẩẫậẹẻẽềếểễệỉịọỏồốổỗộờớởỡợụủũừứửữựỳỷỹỵ]"
)
_RO_STRONG_RE = re.compile(r"[ășțţ]")
_RO_CIRC_RE = re.compile(r"[âî]")
_RO_CEDILLA_S_RE = re.compile(r"ş")
_FR_PT_CHARS_RE = re.compile(r"[éèêëçàùœãõ]")
_TR_STRONG_RE = re.compile(r"(?:[ğıİ]|i\u0307)")
_TR_COMPANION_RE = re.compile(r"[çöü]")
_PL_STRONG_RE = re.compile(r"[łńśźż]")
_PL_NASAL_RE = re.compile(r"[ąćę]")
_LT_UNIQUE_RE = re.compile(r"[ėįų]")
_LV_UNIQUE_RE = re.compile(r"[āēīūģķļņ]")
_HU_UNIQUE_RE = re.compile(r"[őű]")
_CS_UNIQUE_RE = re.compile(r"[řěů]")
_SK_UNIQUE_RE = re.compile(r"[ľĺŕ]")
_HR_UNIQUE_RE = re.compile(r"[đ]")
_ES_UNIQUE_RE = re.compile(r"[ñ¿¡]")
_PT_UNIQUE_RE = re.compile(r"[ãõ]")
_DE_SS_RE = re.compile(r"ß")
_NORDIC_AE_O_RE = re.compile(r"[æø]")
_SWEDISH_A_RE = re.compile(r"å")
_UMLAUT_RE = re.compile(r"[äöü]")

_UK_UNIQUE_RE = re.compile(r"[іїєґ]")
_BE_UNIQUE_RE = re.compile(r"[ў]")
_SR_UNIQUE_RE = re.compile(r"[јљњћђџ]")
_MK_UNIQUE_RE = re.compile(r"[ѓќѕ]")
_FA_UNIQUE_RE = re.compile(r"[پچژگ]")
_UR_UNIQUE_RE = re.compile(r"[ٹڈڑںے]")

# Fallback Cyrillic hints when locale packs aren't loaded yet
_BG_HINTS = frozenset(
    "здравей благодаря моля какво къде кога защо искам можеш съм си сме сте са ще това тук днес времето колко "
    "батерия приказка музика радио танцувай спри чао довиждане".split()
)
_RU_HINTS = frozenset(
    "привет спасибо пожалуйста что где когда почему хочу можешь я ты мы вы он она это здесь сегодня погода сколько "
    "батарея сказка музыка радио танцуй стоп пока до свидания".split()
)
_UK_HINTS = frozenset(
    "привіт дякую будь ласка що де коли чому хочу можеш це тут сьогодні погода скільки батарея казка музика "
    "танцюй стоп бувай".split()
)


def _resolve_strict(raw: object) -> str:
    """Resolve ``raw`` to a registered language code, or ``""`` if unrecognized."""
    s = str(raw or "").strip().lower()
    if not s:
        return ""
    a = resolve_lang_code(s, default="ro")
    b = resolve_lang_code(s, default="en")
    return a if a == b else ""


def norm_lang(lang: object, default: str = "ro") -> str:
    """Normalize any supported language code via ``LANGUAGE_REGISTRY`` (falls back to ``default``)."""
    fb = _resolve_strict(default) or "ro"
    return _resolve_strict(lang) or fb


def _hints_for(code: str) -> frozenset:
    if code == "ro":
        return _RO
    if code == "en":
        return _EN
    pack = get_locale_pack(code)
    if not pack.is_fallback and pack.word_hints:
        return pack.word_hints
    if code == "bg":
        return _BG_HINTS
    if code == "ru":
        return _RU_HINTS
    if code == "uk":
        return _UK_HINTS
    return frozenset()


def _fold_latin_words(raw: str) -> List[str]:
    # Fold Polish ł, Croatian đ, German ß, Nordic ø, Turkish ı BEFORE NFD + regex tokenization
    # so stroke characters never split words into fragments.
    s = fold_latin_strokes(raw).lower()
    folded = "".join(ch for ch in unicodedata.normalize("NFKD", s) if unicodedata.category(ch) != "Mn")
    return _WORD_LATIN.findall(folded)


def _detect_cyrillic(raw: str, default_norm: str, allowed_set: Optional[Sequence[str]]) -> str:
    if _UK_UNIQUE_RE.search(raw):
        return "uk"
    if _BE_UNIQUE_RE.search(raw) and (default_norm == "be" or (allowed_set and "be" in allowed_set)):
        return "be"
    if _MK_UNIQUE_RE.search(raw) and (default_norm == "mk" or (allowed_set and "mk" in allowed_set)):
        return "mk"
    if _SR_UNIQUE_RE.search(raw) and (default_norm == "sr" or (allowed_set and "sr" in allowed_set)):
        return "sr"

    words = _WORD_CYRILLIC.findall(raw)
    cands: List[str] = []
    for c in [default_norm] + list(allowed_set or []) + ["ru", "bg", "uk"]:
        if c not in cands and c in LANGUAGE_REGISTRY and get_language(c).script == "cyrillic":
            cands.append(c)

    scores = {c: sum(w in _hints_for(c) for w in words) for c in cands}
    # Bulgarian uses ъ frequently inside stems (съм, ще, български, тръгни)
    if "bg" in scores and "ъ" in raw:
        scores["bg"] += 1
    best_code = ""
    best_score = 0
    tied = False
    for c in cands:
        sc = scores.get(c, 0)
        if sc > best_score:
            best_score = sc
            best_code = c
            tied = False
        elif sc == best_score and sc > 0:
            tied = True
    if best_score > 0 and not tied:
        return best_code
    if get_language(default_norm).script == "cyrillic":
        return default_norm
    return best_code or "ru"


def text_lang(text: str, default: str = "ro", allowed: Optional[Iterable[str]] = None) -> str:
    """Detect the language of ``text`` across scripts and Latin locale packs; ``default`` if undecided."""
    default_norm = norm_lang(default, default="ro")
    raw_orig = str(text or "").strip()
    raw = raw_orig.lower().replace("\u2019", "'").replace("\u2018", "'")
    if not raw:
        return default_norm

    allowed_list: List[str] = []
    if allowed is not None:
        for item in allowed:
            c = _resolve_strict(item)
            if c and c not in allowed_list:
                allowed_list.append(c)

    # 1. Fast non-Latin script classification
    bucket = script_bucket(raw)
    if bucket == "hangul":
        return "ko"
    if bucket == "kana":
        return "ja"
    if bucket == "cjk":
        return default_norm if default_norm in ("zh", "yue") else "zh"
    if bucket == "hebrew":
        return "he"
    if bucket == "greek":
        return "el"
    if bucket == "devanagari":
        return default_norm if default_norm in ("hi", "mr", "ne") else "hi"
    if bucket == "thai":
        return "th"
    if bucket == "arabic":
        if _UR_UNIQUE_RE.search(raw) and (default_norm == "ur" or "ur" in allowed_list):
            return "ur"
        if _FA_UNIQUE_RE.search(raw) and (default_norm == "fa" or "fa" in allowed_list):
            return "fa"
        if get_language(default_norm).script == "arabic":
            return default_norm
        return "ar"
    if bucket == "cyrillic":
        return _detect_cyrillic(raw, default_norm, allowed_list or None)

    # 2. Latin unique diacritic signatures (pre-folding)
    if _VI_UNIQUE_RE.search(raw):
        return "vi"
    if _RO_STRONG_RE.search(raw):
        return "ro"
    if _TR_STRONG_RE.search(raw) or "\u0130" in raw_orig:
        return "tr"
    if _RO_CEDILLA_S_RE.search(raw):
        if _TR_COMPANION_RE.search(raw) or default_norm == "tr":
            return "tr"
        return "ro"
    if _PL_STRONG_RE.search(raw):
        return "pl"
    if _LT_UNIQUE_RE.search(raw):
        return "lt"
    if _LV_UNIQUE_RE.search(raw):
        return "lv"
    if _HU_UNIQUE_RE.search(raw):
        return "hu"
    if _CS_UNIQUE_RE.search(raw):
        return "cs"
    if _SK_UNIQUE_RE.search(raw):
        return "sk"
    if _HR_UNIQUE_RE.search(raw):
        return "hr"
    if _DE_SS_RE.search(raw):
        return "de"
    if _ES_UNIQUE_RE.search(raw):
        return "es"
    if _PT_UNIQUE_RE.search(raw):
        if "õ" in raw and "ã" not in raw:
            if default_norm == "et" or "et" in allowed_list or _UMLAUT_RE.search(raw):
                return "et"
            w_et = _fold_latin_words(raw)
            et_sc = sum(w in _hints_for("et") for w in w_et)
            pt_sc = sum(w in _hints_for("pt") for w in w_et)
            if et_sc > pt_sc:
                return "et"
        return "pt"
    if _PL_NASAL_RE.search(raw) and not re.search(r"[čšž]", raw):
        if "ć" in raw:
            return "pl"
        w_pl = _fold_latin_words(raw)
        lt_sc = sum(w in _hints_for("lt") for w in w_pl)
        pl_sc = sum(w in _hints_for("pl") for w in w_pl)
        if lt_sc > pl_sc or (lt_sc == pl_sc and (default_norm == "lt" or "lt" in allowed_list)):
            return "lt"
        return "pl"
    if _RO_CIRC_RE.search(raw) and not _FR_PT_CHARS_RE.search(raw) and default_norm not in ("fr", "pt", "tr", "vi"):
        return "ro"

    # 3. Latin word_hints scoring (with stroke folding BEFORE tokenization!)
    words = _fold_latin_words(raw)
    if not words:
        return default_norm

    primary_cands: List[str] = []
    for c in [default_norm] + allowed_list + ["ro", "en"]:
        if c not in primary_cands and c in LANGUAGE_REGISTRY and get_language(c).script == "latin":
            primary_cands.append(c)

    # Extra diacritic hints for shared umlauts / Nordic letters
    diac_bonus: dict = {}
    if _NORDIC_AE_O_RE.search(raw):
        for c in ("da", "nb"):
            diac_bonus[c] = diac_bonus.get(c, 0) + 2
            if c not in primary_cands:
                primary_cands.append(c)
    if _SWEDISH_A_RE.search(raw):
        for c in ("sv", "da", "nb"):
            diac_bonus[c] = diac_bonus.get(c, 0) + (2 if c == "sv" and re.search(r"[äö]", raw) else 1)
            if c not in primary_cands:
                primary_cands.append(c)
    if _UMLAUT_RE.search(raw):
        if "ä" in raw:
            for c in ("de", "sv", "fi", "et"):
                diac_bonus[c] = diac_bonus.get(c, 0) + 1
        if "ö" in raw:
            for c in ("de", "sv", "fi", "et", "hu", "tr"):
                diac_bonus[c] = diac_bonus.get(c, 0) + 1
        if "ü" in raw:
            for c in ("de", "hu", "tr", "et"):
                diac_bonus[c] = diac_bonus.get(c, 0) + 1
        if "de" not in primary_cands:
            primary_cands.append("de")

    scores = {c: sum(w in _hints_for(c) for w in words) + diac_bonus.get(c, 0) for c in primary_cands}

    # Also check other loaded Latin packs ONLY when they strongly outscore primary candidates
    # (prevents short RO/EN phrases like "Ce vezi?" or "Pisica se cheama Luna" from colliding with FR/ES!)
    base_max = max(scores.values()) if scores else 0
    for code in available_locale_packs():
        if code in scores or code not in LANGUAGE_REGISTRY:
            continue
        if get_language(code).script != "latin":
            continue
        hints = _hints_for(code)
        if not hints:
            continue
        sc = sum(w in hints for w in words) + diac_bonus.get(code, 0)
        if sc >= 2 and sc >= base_max + 2:
            scores[code] = sc

    if not scores:
        return default_norm

    top_score = max(scores.values())
    if top_score <= 0:
        return default_norm
    winners = [c for c, sc in scores.items() if sc == top_score]
    if len(winners) == 1:
        return winners[0]
    if default_norm in winners:
        return default_norm
    # Umlaut tie-breaker favors German unless a Nordic/HU/TR/FI/ET language won outright
    if _UMLAUT_RE.search(raw) and "de" in winners:
        return "de"
    # If closely related languages tie at strong confidence while default_norm scored 0,
    # prefer an allowed language or the first winner instead of falling back to an unrelated default.
    if top_score >= 2 and scores.get(default_norm, 0) == 0:
        for c in allowed_list:
            if c in winners:
                return c
        return winners[0]
    return default_norm
