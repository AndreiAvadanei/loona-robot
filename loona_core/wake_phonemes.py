"""Multilingual TH1520 DSP wake-word ARPABET phoneme registry, validator & composer.

Verified directly against stock ``1.1.26.MII.th1520`` acoustic model phoneme table
(39 CMU ARPABET phonemes + ``zsfiller``) and the 512-byte ``g_scMajorWkpEnv`` RAM slot
configured live over UART via ``Th1520Cmd::SetWorkParam`` (``0x0134``), with zero flash writes.
"""
from __future__ import annotations

import re
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from .text_norm import fold_diacritics

# Exact 39-phoneme acoustic model inventory verified in 1.1.26.MII.th1520
VALID_TH1520_PHONEMES: FrozenSet[str] = frozenset(
    {
        "aa", "ae", "ah", "ao", "aw", "ay",
        "b", "ch", "d", "dh", "eh", "er", "ey",
        "f", "g", "hh", "ih", "iy", "jh", "k",
        "l", "m", "n", "ng", "ow", "oy", "p",
        "r", "s", "sh", "t", "th", "uh", "uw",
        "v", "w", "y", "z", "zh",
    }
)

MAX_TH1520_PAYLOAD_BYTES = 480
LOONA_SUFFIX = "l uw n ah"

# Universal anchors always kept active regardless of active language
UNIVERSAL_WAKE_PHRASES: List[Dict[str, Any]] = [
    {"label": "Hello Loona", "phonemes": "hh ah l ow l uw n ah", "thresh_offset": 0.0, "major": 1},
    {"label": "Hello Loona (EU)", "phonemes": "hh eh l ow l uw n ah", "thresh_offset": 0.0, "major": 1},
    {"label": "Hey Loona", "phonemes": "hh ey l uw n ah", "thresh_offset": -0.05, "major": 1},
]

# Curated native wake phrases per language mapped strictly onto TH1520's 39 ARPABET phonemes.
# Note: "ro" preserves the exact verified RO4 + Salut phrases used in th1520_default_wake_phrases().
LANGUAGE_WAKE_PHRASES: Dict[str, List[Dict[str, Any]]] = {
    "ro": [
        {"label": "Bună Loona", "phonemes": "b uw n ah l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Bună Luna (RO)", "phonemes": "b uw n ah l uw n aa", "thresh_offset": -0.05, "major": 1},
        {"label": "Buna Luna (open)", "phonemes": "b uw n aa l uw n aa", "thresh_offset": -0.05, "major": 1},
        {"label": "Bună Luna (short)", "phonemes": "b uh n ah l uw n aa", "thresh_offset": -0.05, "major": 1},
        {"label": "Salut Loona", "phonemes": "s aa l uw t l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Salut Luna (RO)", "phonemes": "s aa l uw t l uw n aa", "thresh_offset": -0.05, "major": 1},
        {"label": "Salut Loona (soft)", "phonemes": "s ah l uw t l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "en": [
        {"label": "Hi Loona", "phonemes": "hh ay l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Okay Loona", "phonemes": "ow k ey l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "pl": [
        {"label": "Cześć Loona", "phonemes": "ch eh sh ch l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Cześć Loona (soft)", "phonemes": "ch eh s ch l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Cześć Luna", "phonemes": "ch eh sh l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "de": [
        {"label": "Hallo Loona", "phonemes": "hh aa l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Hi Loona", "phonemes": "hh ay l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "fr": [
        {"label": "Salut Loona", "phonemes": "s aa l uw l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Coucou Loona", "phonemes": "k uw k uw l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Bonjour Loona", "phonemes": "b ao n zh uw r l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "es": [
        {"label": "Hola Loona", "phonemes": "ow l ah l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Oye Loona", "phonemes": "ow y eh l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "it": [
        {"label": "Ciao Loona", "phonemes": "ch aw l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Ehi Loona", "phonemes": "eh iy l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "pt": [
        {"label": "Olá Loona", "phonemes": "ow l aa l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Oi Loona", "phonemes": "oy l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "nl": [
        {"label": "Hallo Loona", "phonemes": "hh aa l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Hoi Loona", "phonemes": "hh oy l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "uk": [
        {"label": "Привіт Луна", "phonemes": "p r iy v iy t l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Гей Луна", "phonemes": "hh ey l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "ru": [
        {"label": "Привет Луна", "phonemes": "p r iy v y eh t l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Привет Луна (alt)", "phonemes": "p r iy v eh t l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "ja": [
        {"label": "ねえルーナ", "phonemes": "n eh l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "ハロールーナ", "phonemes": "hh aa r ow r uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "ルーナちゃん", "phonemes": "r uw n ah ch aa n", "thresh_offset": -0.05, "major": 1},
    ],
    "ko": [
        {"label": "안녕 루나", "phonemes": "aa n y ah ng l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "루나야", "phonemes": "l uw n ah y aa", "thresh_offset": -0.05, "major": 1},
    ],
    "zh": [
        {"label": "你好露娜", "phonemes": "n iy hh aw l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "嗨露娜", "phonemes": "hh ay l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "tr": [
        {"label": "Merhaba Loona", "phonemes": "m eh r hh aa b aa l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Selam Loona", "phonemes": "s eh l aa m l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "ar": [
        {"label": "مرحبا لونا", "phonemes": "m aa r hh aa b aa l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "أهلا لونا", "phonemes": "aa hh l aa n l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "sv": [
        {"label": "Hej Loona", "phonemes": "hh ey l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Hallå Loona", "phonemes": "hh aa l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "el": [
        {"label": "Γεια σου Λούνα", "phonemes": "y aa s uw l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Γεια Λούνα", "phonemes": "y aa l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "hr": [
        {"label": "Bok Loona", "phonemes": "b ao k l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Zdravo Loona", "phonemes": "z d r aa v ow l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "sl": [
        {"label": "Živjo Loona", "phonemes": "zh iy v y ow l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Zdravo Loona", "phonemes": "z d r aa v ow l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "he": [
        {"label": "שלום לונה", "phonemes": "sh aa l ow m l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "היי לונה", "phonemes": "hh ay l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "cs": [
        {"label": "Ahoj Loona", "phonemes": "aa hh oy l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Čau Loona", "phonemes": "ch aw l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "sk": [
        {"label": "Ahoj Loona", "phonemes": "aa hh oy l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Čau Loona", "phonemes": "ch aw l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "hu": [
        {"label": "Szia Loona", "phonemes": "s iy aa l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Helló Loona", "phonemes": "hh eh l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "bg": [
        {"label": "Здравей Луна", "phonemes": "z d r aa v ey l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Привет Луна", "phonemes": "p r iy v eh t l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "da": [
        {"label": "Hej Loona", "phonemes": "hh ay l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Hallo Loona", "phonemes": "hh aa l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "fi": [
        {"label": "Moi Loona", "phonemes": "m oy l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Hei Loona", "phonemes": "hh ey l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "nb": [
        {"label": "Hei Loona", "phonemes": "hh ay l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Hallo Loona", "phonemes": "hh aa l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "hi": [
        {"label": "नमस्ते लूना", "phonemes": "n ah m ah s t ey l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "हेलो लूना", "phonemes": "hh eh l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "id": [
        {"label": "Halo Loona", "phonemes": "hh aa l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Hai Loona", "phonemes": "hh ay l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "vi": [
        {"label": "Xin chào Loona", "phonemes": "s iy n ch aw l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Chào Loona", "phonemes": "ch aw l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "th": [
        {"label": "สวัสดี ลูน่า", "phonemes": "s ah w aa d iy l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "หวัดดี ลูน่า", "phonemes": "w aa d iy l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "ms": [
        {"label": "Helo Loona", "phonemes": "hh eh l ow l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Hai Loona", "phonemes": "hh ay l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "et": [
        {"label": "Tere Loona", "phonemes": "t eh r eh l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Tsau Loona", "phonemes": "ch aw l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "lt": [
        {"label": "Labas Loona", "phonemes": "l aa b ah s l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Sveika Loona", "phonemes": "s v ey k ah l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
    "lv": [
        {"label": "Sveika Loona", "phonemes": "s v ey k ah l uw n ah", "thresh_offset": -0.05, "major": 1},
        {"label": "Čau Loona", "phonemes": "ch aw l uw n ah", "thresh_offset": -0.05, "major": 1},
    ],
}


def validate_phonemes(phonemes: str) -> Tuple[bool, str]:
    """Validate an ARPABET phoneme string against TH1520's exact 39-phoneme acoustic inventory."""
    toks = [t.strip().lower() for t in str(phonemes or "").split() if t.strip()]
    if len(toks) < 3:
        return False, "wake phrase needs at least 3 phonemes"
    if len(toks) > 24:
        return False, "wake phrase exceeds 24 phonemes"
    bad = [t for t in toks if t not in VALID_TH1520_PHONEMES]
    if bad:
        return False, f"unsupported TH1520 phoneme(s): {', '.join(bad)}"
    return True, " ".join(toks)


def estimate_payload_bytes(phrases: List[Dict[str, Any]], base_thresh: float = 0.65) -> int:
    """Calculate exact byte length of the ``words=...;thresh=...;major=...;\\n`` TH1520 UART payload."""
    words_s = ",".join(str(p["phonemes"]) for p in phrases)
    thresh_s = ",".join(f"{max(0.35, min(0.98, base_thresh + float(p.get('thresh_offset', 0.0)))):.3f}" for p in phrases)
    major_s = ",".join(str(int(p.get("major", 1))) for p in phrases)
    return len(f"words={words_s};thresh={thresh_s};major={major_s};\n".encode("ascii"))


def compose_wake_phrases(
    lang: str,
    custom_phrases: Optional[List[Dict[str, Any]]] = None,
    *,
    secondary_langs: Optional[List[str]] = None,
    max_bytes: int = MAX_TH1520_PAYLOAD_BYTES,
) -> List[Dict[str, Any]]:
    """Compose a deduplicated, byte-budgeted list of TH1520 wake phrases for ``lang``.

    Always retains universal ``Hello Loona`` and ``Hey Loona`` phrases first, then adds
    native phrases for ``lang``, then optional validated user custom phrases (and
    secondary languages if space remains within ``max_bytes``).
    """
    code = str(lang or "ro").strip().lower().split("-")[0].split("_")[0]
    candidates: List[Dict[str, Any]] = []
    candidates.extend(UNIVERSAL_WAKE_PHRASES)
    candidates.extend(LANGUAGE_WAKE_PHRASES.get(code, []))

    for cp in custom_phrases or []:
        if not isinstance(cp, dict):
            continue
        raw_ph = str(cp.get("phonemes") or "").strip()
        label = str(cp.get("label") or raw_ph).strip()[:40]
        if not raw_ph and label:
            raw_ph = text_to_th1520_phonemes(label)
        ok, norm_ph = validate_phonemes(raw_ph)
        if ok:
            candidates.append(
                {
                    "label": label or norm_ph,
                    "phonemes": norm_ph,
                    "thresh_offset": max(-0.15, min(0.15, float(cp.get("thresh_offset", -0.05) or -0.05))),
                    "major": 1,
                    "custom": True,
                }
            )

    for sec in secondary_langs or []:
        sc = str(sec or "").strip().lower().split("-")[0].split("_")[0]
        if sc and sc != code:
            candidates.extend(LANGUAGE_WAKE_PHRASES.get(sc, [])[:1])

    out: List[Dict[str, Any]] = []
    seen: set = set()
    for item in candidates:
        ok, norm_ph = validate_phonemes(str(item.get("phonemes") or ""))
        if not ok or norm_ph in seen:
            continue
        entry = {
            "label": str(item.get("label") or norm_ph),
            "phonemes": norm_ph,
            "thresh_offset": float(item.get("thresh_offset", 0.0)),
            "major": int(item.get("major", 1)),
        }
        if item.get("custom"):
            entry["custom"] = True
        trial = out + [entry]
        if estimate_payload_bytes(trial) > max_bytes:
            continue
        out.append(entry)
        seen.add(norm_ph)
    return out


# Lightweight Latin grapheme-to-TH1520-ARPABET converter for custom user wake phrases
_DIGRAPHS: List[Tuple[str, List[str]]] = [
    ("loona", ["l", "uw", "n", "ah"]),
    ("luna", ["l", "uw", "n", "ah"]),
    ("hello", ["hh", "eh", "l", "ow"]),
    ("hallo", ["hh", "aa", "l", "ow"]),
    ("ciao", ["ch", "aw"]),
    ("czesc", ["ch", "eh", "sh", "ch"]),
    ("buna", ["b", "uw", "n", "ah"]),
    ("salut", ["s", "aa", "l", "uw", "t"]),
    ("hola", ["ow", "l", "ah"]),
    ("hey", ["hh", "ey"]),
    ("hej", ["hh", "ey"]),
    ("hei", ["hh", "ey"]),
    ("sch", ["sh"]),
    ("tch", ["ch"]),
    ("cz", ["ch"]),
    ("sz", ["sh"]),
    ("rz", ["zh"]),
    ("dz", ["jh"]),
    ("ch", ["ch"]),
    ("sh", ["sh"]),
    ("zh", ["zh"]),
    ("th", ["th"]),
    ("ng", ["ng"]),
    ("oo", ["uw"]),
    ("ou", ["uw"]),
    ("ee", ["iy"]),
    ("ai", ["ay"]),
    ("ay", ["ay"]),
    ("ei", ["ey"]),
    ("ey", ["ey"]),
    ("oi", ["oy"]),
    ("oy", ["oy"]),
    ("au", ["aw"]),
    ("aw", ["aw"]),
]
_SINGLE_CHAR: Dict[str, str] = {
    "a": "aa", "b": "b", "c": "k", "d": "d", "e": "eh", "f": "f",
    "g": "g", "h": "hh", "i": "iy", "j": "y", "k": "k", "l": "l",
    "m": "m", "n": "n", "o": "ow", "p": "p", "q": "k", "r": "r",
    "s": "s", "t": "t", "u": "uw", "v": "v", "w": "w", "x": "k",
    "y": "iy", "z": "z",
}


# Pre-folding palatal/caron/Cyrillic/Greek transliteration so custom wake phrases in
# Slavic, Romanian, Turkish, Baltic, Cyrillic & Greek scripts map to natural TH1520 phonemes.
_PRE_G2P_MAP: Dict[str, str] = {
    # Slavic / Baltic / Romanian / Turkish palatals & sibilants (before fold_diacritics strips carons/accents)
    "č": "ch", "ć": "ch", "š": "sh", "ś": "sh", "ș": "sh", "ş": "sh",
    "ž": "zh", "ź": "zh", "ż": "zh", "ř": "zh", "đ": "jh", "ğ": "",
    "ñ": "ny", "ń": "ny", "ň": "ny", "ț": "ts", "ţ": "ts",
    # Cyrillic (RU/UK/BG) -> phonetic Latin
    "а": "a", "б": "b", "в": "v", "г": "g", "ґ": "g", "д": "d", "е": "e", "є": "ye",
    "ё": "yo", "ж": "zh", "з": "z", "и": "i", "і": "i", "ї": "yi", "й": "y", "к": "k",
    "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "h", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "a", "ы": "i", "ь": "", "э": "e", "ю": "yu", "я": "ya",
    # Greek -> phonetic Latin
    "α": "a", "β": "v", "γ": "g", "δ": "dh", "ε": "e", "ζ": "z", "η": "i", "θ": "th",
    "ι": "i", "κ": "k", "λ": "l", "μ": "m", "ν": "n", "ξ": "ks", "ο": "o", "π": "p",
    "ρ": "r", "σ": "s", "ς": "s", "τ": "t", "υ": "i", "φ": "f", "χ": "h", "ψ": "ps", "ω": "o",
}


def text_to_th1520_phonemes(phrase: str) -> str:
    """Convert a short wake phrase (Latin, Slavic, Cyrillic, or Greek) to valid TH1520 ARPABET phonemes."""
    raw = str(phrase or "").strip().lower()
    if not raw:
        return ""
    # Handle Greek digraphs before single-letter transliteration
    raw = (
        raw.replace("γεια", "ya")
        .replace("ου", "u")
        .replace("ού", "u")
        .replace("αι", "e")
        .replace("αί", "e")
        .replace("ει", "i")
        .replace("εί", "i")
        .replace("οι", "i")
        .replace("οί", "i")
    )
    mapped = "".join(_PRE_G2P_MAP.get(ch, ch) for ch in raw)
    s = re.sub(r"[^a-z\s]+", " ", fold_diacritics(mapped).lower())
    words = [w for w in s.split() if w]
    if not words:
        return ""
    out: List[str] = []
    for w in words:
        i = 0
        n = len(w)
        while i < n:
            matched = False
            for pat, phs in _DIGRAPHS:
                if w.startswith(pat, i):
                    out.extend(phs)
                    i += len(pat)
                    matched = True
                    break
            if not matched:
                ph = _SINGLE_CHAR.get(w[i])
                if ph:
                    out.append(ph)
                i += 1
    if not out:
        return ""
    # Trim cleanly to <= 24 phonemes
    return " ".join(out[:24])
