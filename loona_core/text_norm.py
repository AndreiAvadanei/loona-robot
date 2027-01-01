"""Universal multi-script Unicode normalization & diacritic folding (Python 3.8+ stdlib).

Handles Latin stroke/ligature letters that Unicode NFD/NFKD does NOT decompose
(Polish ``ł/Ł``, Croatian ``đ/Đ``, Nordic ``ø/Ø``, German ``ß``, Turkish ``ı``,
French/Danish ``æ/œ``, Icelandic ``þ/ð``), while keeping non-Latin scripts
(Cyrillic, Greek, Arabic, Hebrew, CJK, Kana, Hangul, Devanagari, Thai) intact.
"""
from __future__ import annotations

import re
import unicodedata

# Latin letters that stay intact under Unicode NFD/NFKD and would otherwise be
# dropped or turned into spaces by ASCII/regex matchers (e.g. Polish "głośność" -> "g osnosc").
_LATIN_STROKE_TABLE = str.maketrans(
    {
        "\u0142": "l",   # ł -> l
        "\u0141": "L",   # Ł -> L
        "\u0111": "d",   # đ -> d
        "\u0110": "D",   # Đ -> D
        "\u00f8": "o",   # ø -> o
        "\u00d8": "O",   # Ø -> O
        "\u00df": "ss",  # ß -> ss
        "\u1e9e": "SS",  # ẞ -> SS
        "\u00e6": "ae",  # æ -> ae
        "\u00c6": "AE",  # Æ -> AE
        "\u0153": "oe",  # œ -> oe
        "\u0152": "OE",  # Œ -> OE
        "\u00fe": "th",  # þ -> th
        "\u00de": "TH",  # Þ -> TH
        "\u00f0": "d",   # ð -> d
        "\u00d0": "D",   # Ð -> D
        "\u0131": "i",   # ı (Turkish dotless i) -> i
        "\u0130": "I",   # İ (Turkish dotted I) -> I
        "\u0127": "h",   # ħ -> h
        "\u0126": "H",   # Ħ -> H
        "\u014b": "ng",  # ŋ -> ng
        "\u014a": "NG",  # Ŋ -> NG
        "\u2019": "'",   # right single quote
        "\u2018": "'",   # left single quote
    }
)

# Preserve all Unicode word characters + non-Latin scripts; turn punctuation into spaces.
_PUNCT_RE = re.compile(
    r"[^\w\s\u0370-\u03ff\u0400-\u052f\u0590-\u06ff\u0900-\u097f"
    r"\u0e00-\u0e7f\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]+",
    re.UNICODE,
)
# Script-internal punctuation that falls inside the Unicode blocks above (Arabic ،؛؟, Devanagari ।॥, Japanese ・)
_SCRIPT_PUNCT_RE = re.compile(r"[\u060c\u061b\u061f\u0964\u0965\u30fb]+")
_HALFWIDTH_KANA_RE = re.compile(r"[\uff65-\uff9f]+")
_SPACE_RE = re.compile(r"\s+")
# Arabic tashkeel / vowel diacritics & tatweel (strip when matching Arabic commands)
_ARABIC_MARKS_RE = re.compile(r"[\u0610-\u061a\u064b-\u065f\u0670\u0640]")
# Hebrew niqqud / cantillation marks
_HEBREW_MARKS_RE = re.compile(r"[\u0591-\u05c7]")
# Arabic alef / teh marbuta / alef maksura normalization for command matching
_ARABIC_NORM_TABLE = str.maketrans(
    {
        "\u0622": "\u0627",  # آ -> ا
        "\u0623": "\u0627",  # أ -> ا
        "\u0625": "\u0627",  # إ -> ا
        "\u0671": "\u0627",  # ٱ -> ا
        "\u0649": "\u064a",  # ى -> ي
        "\u0629": "\u0647",  # ة -> ه
    }
)
# Russian ё -> е for forgiving matching
_CYRILLIC_NORM_TABLE = str.maketrans({"\u0451": "\u0435", "\u0401": "\u0415"})


def fold_latin_strokes(text: str) -> str:
    """Fold non-decomposing Latin characters (ł, đ, ø, ß, æ, œ, ı, ...) into plain Latin."""
    return str(text or "").translate(_LATIN_STROKE_TABLE)


def clean_tts_text(text: str) -> str:
    """Clean text for speech synthesis while preserving native diacritics & non-Latin scripts."""
    t = str(text or "")
    # Legacy Romanian cedillas -> proper comma-below
    t = t.replace("\u015f", "\u0219").replace("\u015e", "\u0218")
    t = t.replace("\u0163", "\u021b").replace("\u0162", "\u021a")
    return _SPACE_RE.sub(" ", t).strip()


def fold_diacritics(text: str) -> str:
    """Strip Latin/Greek/Arabic/Hebrew diacritics & strokes while preserving CJK/Hangul/Cyrillic/Indic/Thai."""
    s = fold_latin_strokes(text)
    # Normalize Halfwidth Katakana (e.g. ｶﾞ -> ガ, ﾙｰﾅ -> ルーナ) without losing dakuten/handakuten
    if _HALFWIDTH_KANA_RE.search(s):
        s = _HALFWIDTH_KANA_RE.sub(lambda m: unicodedata.normalize("NFKC", m.group(0)), s)
    s = _ARABIC_MARKS_RE.sub("", s)
    s = _HEBREW_MARKS_RE.sub("", s)
    # Recompose NFC first so macOS/iOS NFD Japanese kana (か+U+3099 -> が) and NFD Hangul Jamo (ᄀ+ᅡ -> 가)
    # are preserved cleanly as precomposed syllables matching locale packs.
    s = unicodedata.normalize("NFC", s)
    # Apply NFKD only to characters where stripping combining marks (Mn) is safe:
    # Keep Hangul (U+AC00..U+D7A3), Devanagari/Indic (U+0900..U+0D7F), Thai (U+0E00..U+0E7F),
    # CJK (U+4E00..U+9FFF), and Kana + dakuten (U+3040..U+30FF) intact.
    out = []
    for ch in s:
        o = ord(ch)
        if (
            0xAC00 <= o <= 0xD7A3
            or 0x3040 <= o <= 0x30FF
            or 0x4E00 <= o <= 0x9FFF
            or 0x0900 <= o <= 0x0D7F
            or 0x0E00 <= o <= 0x0E7F
        ):
            out.append(ch)
        else:
            decomp = unicodedata.normalize("NFKD", ch)
            for d in decomp:
                if unicodedata.category(d) != "Mn":
                    out.append(d)
    res = "".join(out)
    res = res.translate(_ARABIC_NORM_TABLE).translate(_CYRILLIC_NORM_TABLE)
    return res


def normalize_text(text: str) -> str:
    """Lowercase and collapse punctuation to single spaces while preserving Unicode scripts."""
    s = _SCRIPT_PUNCT_RE.sub(" ", str(text or "").strip().lower())
    s = _PUNCT_RE.sub(" ", s)
    return _SPACE_RE.sub(" ", s).strip()


def normalize_for_match(text: str) -> str:
    """Canonical folded lowercase text for deterministic multi-language command & regex matching."""
    return normalize_text(fold_diacritics(text))


def ascii_fold_for_lcd(text: str, allowed: str = "") -> str:
    """Fold Latin text cleanly for 5x7 bitmap LCD display (never turns ł/Ł or ß into blanks)."""
    s = fold_latin_strokes(text)
    out = []
    for ch in s:
        if allowed and ch in allowed:
            out.append(ch)
            continue
        decomp = unicodedata.normalize("NFD", ch)
        base = "".join(c for c in decomp if unicodedata.category(c) != "Mn")
        out.append(base.upper())
    return "".join(out)


def script_bucket(text: str) -> str:
    """Classify dominant script bucket for fast indexing & language detection.

    Kana (Hiragana/Katakana/Halfwidth Katakana) and Hangul always take precedence over
    bare CJK ideographs so Kanji-initial Japanese sentences (e.g. ``今日天気はどう？``)
    are classified as ``kana`` rather than ``cjk``.
    """
    if not text:
        return "other"
    saw_cjk = False
    first_other = ""
    for ch in text:
        o = ord(ch)
        if 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
            return "hangul"
        if 0x3040 <= o <= 0x30FF or 0xFF65 <= o <= 0xFF9F:
            return "kana"
        if 0x4E00 <= o <= 0x9FFF:
            saw_cjk = True
            continue
        if not first_other:
            if 0x0400 <= o <= 0x04FF:
                first_other = "cyrillic"
            elif 0x0600 <= o <= 0x06FF:
                first_other = "arabic"
            elif 0x0590 <= o <= 0x05FF:
                first_other = "hebrew"
            elif 0x0370 <= o <= 0x03FF:
                first_other = "greek"
            elif 0x0900 <= o <= 0x097F:
                first_other = "devanagari"
            elif 0x0E00 <= o <= 0x0E7F:
                first_other = "thai"
    if saw_cjk:
        return "cjk"
    return first_other or "latin"
