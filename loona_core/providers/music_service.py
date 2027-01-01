"""Internet Music Search (YouTube), Download, Local Cache, Speaker Playback & Visual Gesture Stop.

Designed for Loona's on-robot Python 3.8.12 environment (zero pip dependencies)
and macOS/Linux local testing:
  1. Distinct voice triggers (Romanian + English) cleanly separated from Loona's
     built-in ``Sing`` animation ("cântă" / "cântă ceva" stays ``Sing``;
     "caută melodia X" / "pune melodia X" / "redă X" / "play song X" searches
     YouTube, downloads, caches locally, and plays on Loona's speaker).
  2. Pure-Python fast YouTube search (~0.6-1.0s via ``ytInitialData``) +
     ``yt-dlp-musl`` M4A audio download on Loona.
  3. Local disk cache in ``<state_dir>/music/`` with ``library.json`` metadata
     index and LRU quota management so cached songs replay instantly offline.
  4. Real-time JACK-mixed playback on Loona via ``ffmpeg ... -f wav file:/dev/stdout``
     -> Python ``audioop.mul`` live volume control -> ``aplay -D loop2jack -q -t raw ...``
     (mixed by JACK together with the sounds of ``loona-hald``).
  5. The hand-gesture settings (which sign stops, skips or changes the volume). The signs themselves are
     recognized by ``loona-perceptiond`` and arrive in ``loona-intentd``, which calls this service.
"""
from __future__ import annotations

import array
import difflib
import hashlib
import json
import math
import os
import pathlib
import platform
import re
import shutil
import struct
import subprocess
import threading
import time
import unicodedata
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

try:
    import audioop as _audioop  # type: ignore  # built-in on Python 3.8-3.12 (including Loona!)
except ImportError:
    _audioop = None


# Precomputed C1-continuous soft-knee limiter LUT for 16-bit PCM (0..4.0x full-scale, 16384 steps).
# Linear below 0.68 full-scale (22282), smooth tanh knee up to 0.97 ceiling (31785) -> ZERO hard-clipping!
_SOFT_LIMIT_STEPS = 4096
_SOFT_LIMIT_MAX_IDX = _SOFT_LIMIT_STEPS * 4 - 1
_SOFT_LIMIT_LUT = array.array("h", [0] * (_SOFT_LIMIT_MAX_IDX + 1))
for _i in range(_SOFT_LIMIT_MAX_IDX + 1):
    _x = _i / float(_SOFT_LIMIT_STEPS)
    if _x <= 0.68:
        _y = _x
    else:
        _y = 0.68 + 0.29 * math.tanh((_x - 0.68) / 0.29)
    _SOFT_LIMIT_LUT[_i] = min(32767, int(round(_y * 32767.0)))


def _scale_pcm16(buf: bytes, factor: float) -> bytes:
    """Scale 16-bit signed LE PCM with automatic tanh soft-knee limiting (zero harsh clipping!)."""
    if not buf or abs(factor - 1.0) <= 0.01:
        return buf
    if len(buf) & 1:
        buf = buf[:-1]
    if not buf:
        return buf
    # Fast C path when peaks stay safely inside the linear zone (<= 0.68 full scale -> ~0.02 ms)
    if _audioop is not None:
        if factor <= 1.0 or (_audioop.max(buf, 2) * factor) <= 22280.0:
            return _audioop.mul(buf, 2, factor)
    samples = array.array("h")
    samples.frombytes(buf)
    lut = _SOFT_LIMIT_LUT
    max_idx = _SOFT_LIMIT_MAX_IDX
    scale_idx = factor * (float(_SOFT_LIMIT_STEPS) / 32768.0)
    for i, s in enumerate(samples):
        if s >= 0:
            idx = int(s * scale_idx)
            samples[i] = lut[max_idx] if idx > max_idx else lut[idx]
        else:
            idx = int(-s * scale_idx)
            samples[i] = -lut[max_idx] if idx > max_idx else -lut[idx]
    return samples.tobytes()

def _pcm16_rms(buf: bytes) -> float:
    """Compute normalized 0.0..1.0 RMS energy for 16-bit signed LE PCM."""
    if not buf or len(buf) < 2:
        return 0.0
    if len(buf) & 1:
        buf = buf[:-1]
    if _audioop is not None:
        return min(1.0, _audioop.rms(buf, 2) / 32768.0)
    samples = array.array("h")
    samples.frombytes(buf)
    if not samples:
        return 0.0
    acc = sum(s * s for s in samples)
    return min(1.0, math.sqrt(acc / float(len(samples))) / 32768.0)


from ..config import ROBOT_HOME, LoonaConfig, resolve_secret
from ..http_client import http_request
from ..json_store import load_json, save_json
from ..languages import get_language, resolve_lang_code
from ..locale_loader import get_locale_pack, loaded_packs_for_languages
from ..text_norm import normalize_for_match
from .radio_service import (
    LocalHTTPRadioRelay,
    resolve_radio_station,
)

_YOUTUBE_URL_RE = re.compile(
    r"(https?://(?:www\.|m\.|music\.)?(?:youtube\.com/(?:watch\?[^\s\"'<>]*v=|shorts/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})[^\s\"'<>]*)",
    re.I,
)
_YOUTUBE_ID_RE = re.compile(r"(?:v=|youtu\.be/|shorts/|live/)([A-Za-z0-9_-]{11})")


def extract_youtube_url(text: str) -> Optional[str]:
    m = _YOUTUBE_URL_RE.search(text or "")
    return m.group(1).strip() if m else None


def extract_youtube_id(url: str) -> Optional[str]:
    m = _YOUTUBE_ID_RE.search(url or "")
    return m.group(1) if m else None

_BROWSER_UA = (
    "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# ---------------- Hand signs that can control the music (event codes: ``loona_intentd._GESTURE_EVENT_CODES``) ----------------
VISUAL_STOP_GESTURES: Dict[str, Dict[str, Any]] = {
    "fist": {
        "label_ro": "Pumn închis 👊 (Fist)",
        "label_en": "Closed fist",
    },
    "thumbs_up": {
        "label_ro": "Degetul mare sus 👍 (Thumbs up)",
        "label_en": "Thumbs up",
    },
    "thumbs_down": {
        "label_ro": "Degetul mare jos 👎 (Thumbs down)",
        "label_en": "Thumbs down",
    },
    "wave_palm": {
        "label_ro": "Palma ridicată / Salut ✋👋 (Open palm / Wave)",
        "label_en": "Open palm / Wave",
    },
    "heart": {
        "label_ro": "Inimioară cu degetele 🫰 (Finger heart)",
        "label_en": "Finger heart",
    },
    "victory": {
        "label_ro": "Semnul păcii / V ✌️ (Victory / Peace)",
        "label_en": "Victory / Peace sign",
    },
    "shush": {
        "label_ro": "Deget la gură / Liniște 🤫 (Shush)",
        "label_en": "Shush / Be quiet",
    },
    "rock": {
        "label_ro": "Semn rock 🤘 (Rock on)",
        "label_en": "Rock sign",
    },
    "clap": {
        "label_ro": "Aplauze 👏 (Clap)",
        "label_en": "Clap",
    },
    "finger_gun": {
        "label_ro": "Pistol cu degetul 👉 (Finger gun)",
        "label_en": "Finger gun",
    },
    "point_right": {
        "label_ro": "Spre dreapta ➡️ (Point right)",
        "label_en": "Point right",
    },
    "point_left": {
        "label_ro": "Spre stânga ⬅️ (Point left)",
        "label_en": "Point left",
    },
}

DEFAULT_GESTURE_ACTIONS: Dict[str, List[str]] = {
    "stop": ["fist"],
    "next": [],
    "prev": [],
    "vol_up": [],
    "vol_down": [],
}


def _fold(text: str) -> str:
    return normalize_for_match(text)


def _slugify(text: str, max_len: int = 48) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", _fold(text)).strip("_")
    return (s[:max_len].strip("_")) or "track"


# ---------------- Voice Command Parser (strictly distinct from built-in Sing!) ----------------

_VOICE_PREFIXES = tuple(
    sorted(
        (
            "hei loona ",
            "hey loona ",
            "hello loona ",
            "salut loona ",
            "buna loona ",
            "loona ",
            "luna ",
            "luno ",
            "te rog frumos ",
            "te rog mult ",
            "te rog ",
            "please ",
            "poti sa mi ",
            "poti sa ne ",
            "poti sa ",
            "ai putea sa mi ",
            "ai putea sa ne ",
            "ai putea sa ",
            "vreau sa mi ",
            "vreau sa ",
            "as vrea sa mi ",
            "as vrea sa ",
            "hai sa ",
            "haide sa ",
            "hai ",
            "can you please ",
            "can you ",
            "could you please ",
            "could you ",
        ),
        key=len,
        reverse=True,
    )
)

_VOICE_SUFFIXES = tuple(
    sorted(
        (
            " te rog frumos",
            " te rog mult",
            " te rog",
            " please",
            " loona",
            " luna",
            " de pe internet",
            " pe internet",
            " de pe net",
            " pe net",
            " acum",
            " pentru mine",
        ),
        key=len,
        reverse=True,
    )
)

_STOP_MUSIC_RE = re.compile(
    r"\b("
    r"(?:opreste|inchide|intrerupe|stinge|anuleaza)\s+(?:te\s+din\s+)?(?:muzic\w*|melodi\w*|pies\w*|cantec\w*|radio\w*|you\s*tube|yutub|iutub)"
    r"|stop\s+(?:la\s+)?(?:muzic\w*|melodi\w*|pies\w*|cantec\w*|radio\w*|music|the\s+music|song|the\s+song|playing|playback|you\s*tube|yutub|iutub)"
    r"|(?:gata|ajunge|destul)\s+cu\s+(?:muzic\w*|melodi\w*|pies\w*|cantec\w*|radio\w*|you\s*tube|yutub|iutub)"
    r"|pauza\s+(?:la\s+)?(?:muzic\w*|melodi\w*|radio\w*|you\s*tube|yutub|iutub)"
    r"|(?:pause|turn\s+off|shut\s+off)\s+(?:the\s+)?(?:music|song|track|radio|you\s*tube)"
    r")\b"
)

# Natural YouTube voice query extractor: matches ANY phrasing that explicitly
# mentions YouTube along with a play/sing/search/want intent, e.g.:
#   - "Cântă ceva de pe YouTube cu Vaiana" -> "vaiana"
#   - "Pune o melodie de pe YouTube cu Smiley" -> "smiley"
#   - "Caută pe YouTube colinde" -> "colinde"
#   - "Cântă un colind de pe YouTube" -> "un colind"
#   - "YouTube Moana" -> "moana"
# while ignoring informational questions like "Ce este YouTube?".
_YT_MENTION_RE = re.compile(r"\b(?:you\s*tube|yutub|iutub)(?:\s+music)?\b")
_YT_QUESTION_GUARD_RE = re.compile(
    r"^(?:ce\s+(?:e|este|inseamna)|cine\s+(?:a\s+facut|detine)|cum\s+(?:functioneaza|merge)|de\s+ce|ai\s+youtube|stii\s+ce\s+e|what\s+is|who\s+owns|how\s+does)\b"
)
_YT_ACTION_VERB_RE = re.compile(
    r"\b(?:caut\w*|gasest\w*|descarc\w*|deschid\w*|pun[ei]|pui|bag\w*|pornest\w*|red[ai]\w*|cant[ai]\w*|ascult\w*|vreau|da\s+drumul|play|sing|search|find|download|listen|open)\b"
)
_YT_STRIP_LEAD_RE = re.compile(
    r"^(?:"
    r"(?:cauta|caut|cauti|gaseste|gasesti|descarca|descarci|deschide|deschizi|pune|pui|baga|bagi|porneste|pornesti|reda|redai|canta|canti|da\s+drumul\s+la|asculta|ascultam|vreau(?:\s+sa\s+ascult)?|play|sing|search(?:\s+for)?|find|download|listen(?:\s+to)?|open)"
    r"(?:\s+mi|\s+ne)?"
    r"|(?:ceva|o\s+melodie|melodia|melodie|o\s+piesa|piesa|un\s+cantec|cantecul|cantec|muzica|un\s+clip|clipul|video(?:ul)?|videoclip(?:ul)?|song|track|music|something)"
    r"|(?:cu|de\s+la|de|din|pe|lui|despre|pentru|called|by|about|with|from|on)"
    r")(?:\s+|$)"
)
_YT_STRIP_TRAIL_RE = re.compile(
    r"(?:^|\s+)(?:de\s+pe|pe|din|cu|de\s+la|from|on|ceva|muzica|melodie|melodia|piesa|cantec|cantecul)$"
)


def _extract_youtube_voice_query(stripped: str) -> Optional[str]:
    if not stripped or not _YT_MENTION_RE.search(stripped):
        return None
    if _YT_QUESTION_GUARD_RE.search(stripped) and not _YT_ACTION_VERB_RE.search(stripped):
        return None
    # Remove "(de pe|pe|din|from|on) youtube [music]" anywhere in the sentence
    cleaned = re.sub(r"\b(?:(?:de\s+pe|pe|din|from|on)\s+)?(?:you\s*tube|yutub|iutub)(?:\s+music)?\b", " ", stripped)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # Strip leading verbs/fillers iteratively (preserve "un colind" / "o colinda"!)
    for _ in range(8):
        if re.match(r"^(?:un\s+colind|o\s+colinda|colinde)\b", cleaned):
            break
        nxt = _YT_STRIP_LEAD_RE.sub("", cleaned).strip()
        if nxt == cleaned:
            break
        cleaned = nxt
    for _ in range(4):
        nxt = _YT_STRIP_TRAIL_RE.sub("", cleaned).strip()
        if nxt == cleaned:
            break
        cleaned = nxt
    cleaned = _strip_voice_wrappers(cleaned)
    if cleaned and cleaned not in _GENERIC_MUSIC_WORDS:
        return cleaned
    return None

_PLAY_RADIO_PATTERNS: Tuple[re.Pattern, ...] = (
    re.compile(
        r"^(?:pune|pui|baga|bagi|porneste|pornesti|reda|da\s+drumul\s+la|ascult|ascultam|cauta)(?:\s+mi|\s+ne)?\s+"
        r"(?:la\s+)?(?:postul\s+de\s+)?(?:radioul|radio)(?:\s+(?:de|cu|pe))?\s*(.*)$"
    ),
    re.compile(
        r"^(?:pune|pui|baga|porneste|reda|da\s+drumul\s+la|ascult|ascultam)(?:\s+mi|\s+ne)?\s+"
        r"(kiss\s*fm|magic\s*fm|europa\s*fm|rock\s*fm|digi\s*fm|pro\s*fm|dance\s*fm|virgin\s*radio|radio\s*zu|guerrilla|romania\s+actualitati)$"
    ),
    re.compile(r"^(?:play|start|turn\s+on|listen\s+to)\s+(?:the\s+)?radio(?:\s+(.+))?$"),
    re.compile(r"^radio\s+(.+)$"),
)

_PLAY_CACHED_RE = re.compile(
    r"\b("
    r"(?:pune|reda|cauta|porneste|baga)(?:\s+mi)?\s+(?:o\s+)?(?:muzic\w*|melodi\w*|pies\w*)\s+(?:salvat\w*|descarcat\w*|din\s+bibliotec\w*|din\s+memori\w*|local\w*)"
    r"|(?:pune|reda|porneste)(?:\s+mi)?\s+ultima\s+(?:melodi\w*|pies\w*)"
    r"|play\s+(?:saved|downloaded|cached|last)\s+(?:music|song|track)"
    r")\b"
)

_PLAY_NEXT_RE = re.compile(
    r"\b("
    r"(?:pune|reda|baga)?\s*(?:urmatoarea|alta|schimba)\s+(?:melodi\w*|pies\w*)"
    r"|next\s+(?:song|track|music)"
    r")\b"
)

# Specific song/artist search patterns.
# IMPORTANT: Generic Sing phrases ("canta", "canta ceva", "canta o melodie",
# "canta un cantec", "canta un colind", "canta muzica", "sing a song") MUST NOT match here!
_PLAY_SEARCH_PATTERNS: Tuple[re.Pattern, ...] = (
    # "caută [pe net] [melodia|piesa|cântecul|muzică] <query>"
    re.compile(
        r"^(?:cauta|caut|cauti|gaseste|gasesti|descarca|descarci)(?:\s+mi|\s+ne)?(?:\s+(?:pe|de\s+pe)\s+(?:net|internet|youtube))?"
        r"\s+(?:melodia|melodie|piesa|piesele|cantecul|cantec|muzica|muzică|cu|despre)?\s*(.+)$"
    ),
    # "pune[-mi] melodia/piesa/cântecul/muzică [cu|de la] <query>" or "ascult/ascultăm melodia <query>"
    re.compile(
        r"^(?:pune|pui|baga|bagi|porneste|pornesti|da\s+drumul\s+la|ascult|ascultam|asculti)(?:\s+mi|\s+ne)?\s+"
        r"(?:melodia|piesa|cantecul|muzica\s+(?:cu|de\s+la|de|lui)|muzica|o\s+melodie\s+(?:cu|de\s+la|de)|un\s+cantec\s+(?:cu|de\s+la|de))\s+(.+)$"
    ),
    # "redă [melodia|piesa|cântecul|muzică] <query>"
    re.compile(
        r"^(?:reda|redai|redati)(?:\s+mi|\s+ne)?\s+(?:melodia|piesa|cantecul|muzica(?:\s+cu)?)?\s*(.+)$"
    ),
    # "cântă melodia <X>" / "cântă piesa <X>" (definite article -> specific track, NOT generic "cântă o melodie"!)
    re.compile(
        r"^(?:canta|canti)(?:\s+mi|\s+ne)?\s+(?:melodia|piesa|cantecul)\s+(.+)$"
    ),
    # English: "play song <X>", "play track <X>", "play music <X>", "search song <X>", "download song <X>"
    re.compile(
        r"^(?:play|search(?:\s+for)?|find|download)\s+(?:the\s+)?(?:song|track|music|tune)(?:\s+by|\s+called)?\s+(.+)$"
    ),
)

# Queries that are too generic/empty to represent a real song search (preserve built-in Sing!)
_GENERIC_MUSIC_WORDS = {
    "",
    "ceva",
    "muzica",
    "o melodie",
    "melodie",
    "melodia",
    "un cantec",
    "cantec",
    "cantecul",
    "o piesa",
    "piesa",
    "ceva frumos",
    "ceva fain",
    "something",
    "music",
    "song",
    "a song",
    "track",
    "minge",
    "mingea",
    "ball",
    "the ball",
}

# Words after "caută ..." that are NOT music requests (e.g. "caută mingea" -> Gameball!)
_NON_MUSIC_SEARCH_WORDS = {
    "minge",
    "mingea",
    "mingi",
    "ball",
    "statie",
    "statia",
    "incarcator",
    "incarcare",
    "charger",
    "dock",
    "vremea",
    "weather",
}

_STOP_WHILE_PLAYING_EXACT = {
    "stop",
    "opreste",
    "opreste te",
    "gata",
    "ajunge",
    "destul",
    "taci",
    "liniste",
    "inchide",
    "pauza",
    "pause",
    "quiet",
    "shut up",
    "be quiet",
}


def _strip_voice_wrappers(
    folded: str,
    prefixes: Tuple[str, ...] = _VOICE_PREFIXES,
    suffixes: Tuple[str, ...] = _VOICE_SUFFIXES,
) -> str:
    cur = folded.strip()
    changed = True
    while changed and cur:
        changed = False
        for pref in prefixes:
            if cur.startswith(pref):
                cur = cur[len(pref) :].strip()
                changed = True
                break
        for suff in suffixes:
            if cur.endswith(suff):
                cur = cur[: -len(suff)].strip()
                changed = True
                break
    return cur


def _compile_loc_pats(raw_list: Any) -> Tuple[re.Pattern, ...]:
    out: List[re.Pattern] = []
    for p in raw_list or []:
        if not p:
            continue
        try:
            out.append(re.compile(str(p), re.UNICODE))
        except re.error:
            continue
    return tuple(out)


def parse_music_command(
    raw_text: str,
    *,
    is_playing: bool = False,
    langs: Optional[List[str]] = None,
) -> Optional[Tuple[str, str]]:
    """Parse a multilingual voice utterance into a music action.

    Returns:
      - ``("stop", "")`` to stop playback
      - ``("play_cached", "")`` to play from local saved library
      - ``("play_next", "")`` to skip to next locally saved track
      - ``("play_prev", "")`` to return to previous locally saved track
      - ``("play", "<song query>")`` to search/cache-lookup/download & play
      - ``None`` if NOT a music command (so normal ``Sing`` / intents / chat run untouched)
    """
    folded = _fold(raw_text)
    if not folded:
        return None

    extra_packs = [p for p in loaded_packs_for_languages(langs or []) if p.code not in ("ro", "en")] if langs else []
    prefixes = _VOICE_PREFIXES
    suffixes = _VOICE_SUFFIXES
    generic_words = set(_GENERIC_MUSIC_WORDS)
    stop_while = set(_STOP_WHILE_PLAYING_EXACT)
    if extra_packs:
        pref_set = set(_VOICE_PREFIXES)
        suff_set = set(_VOICE_SUFFIXES)
        for pack in extra_packs:
            for pf in pack.prefix_wrappers:
                nf = _fold(pf)
                if nf:
                    pref_set.add(nf + " ")
            for sf in pack.suffix_wrappers:
                nf = _fold(sf)
                if nf:
                    suff_set.add(" " + nf)
            mcfg = pack.music or {}
            for gw in mcfg.get("generic_words") or []:
                nf = _fold(str(gw))
                if nf:
                    generic_words.add(nf)
            for sw in mcfg.get("stop_while_playing") or []:
                nf = _fold(str(sw))
                if nf:
                    stop_while.add(nf)
        prefixes = tuple(sorted(pref_set, key=len, reverse=True))
        suffixes = tuple(sorted(suff_set, key=len, reverse=True))

    stripped = _strip_voice_wrappers(folded, prefixes, suffixes)
    if not stripped:
        return None

    # 1. Explicit music stop commands (always recognized, even if user says it preemptively)
    if _STOP_MUSIC_RE.search(folded) or _STOP_MUSIC_RE.search(stripped):
        return ("stop", "")
    for pack in extra_packs:
        for pat in _compile_loc_pats((pack.music or {}).get("stop_patterns")):
            if pat.search(folded) or pat.search(stripped):
                return ("stop", "")

    # 2. Short stop/quiet words ONLY while music is actively playing/downloading
    if is_playing and (folded in stop_while or stripped in stop_while):
        return ("stop", "")

    # 3. Cached / next / prev song shortcuts
    if _PLAY_CACHED_RE.search(folded) or _PLAY_CACHED_RE.search(stripped):
        return ("play_cached", "")
    if _PLAY_NEXT_RE.search(folded) or _PLAY_NEXT_RE.search(stripped):
        return ("play_next", "")
    for pack in extra_packs:
        mcfg = pack.music or {}
        for pat in _compile_loc_pats(mcfg.get("play_cached_patterns")):
            if pat.search(folded) or pat.search(stripped):
                return ("play_cached", "")
        for pat in _compile_loc_pats(mcfg.get("play_next_patterns")):
            if pat.search(folded) or pat.search(stripped):
                return ("play_next", "")
        for pat in _compile_loc_pats(mcfg.get("play_prev_patterns")):
            if pat.search(folded) or pat.search(stripped):
                return ("play_prev", "")

    # 3.5 Direct YouTube URL anywhere in utterance
    yt_url = extract_youtube_url(raw_text)
    if yt_url:
        return ("play_youtube", yt_url)

    # 3.6 Explicit Radio triggers ("pune Radio ZU", "pornește Kiss FM", "pune radio de colinde", "pune radioul")
    for rpat in _PLAY_RADIO_PATTERNS:
        rm = rpat.match(stripped)
        if rm:
            rq = _strip_voice_wrappers((rm.group(1) or "").strip(), prefixes, suffixes)
            return ("play_radio", rq or "radio")
    for pack in extra_packs:
        for rpat in _compile_loc_pats((pack.music or {}).get("play_radio_patterns")):
            rm = rpat.match(stripped) or rpat.search(stripped)
            if rm:
                rq_raw = (rm.group(1) or "").strip() if rm.lastindex else ""
                rq = _strip_voice_wrappers(rq_raw, prefixes, suffixes)
                return ("play_radio", rq or "radio")

    # 3.7 Explicit YouTube search triggers (any natural RO/EN phrasing mentioning YouTube!)
    yt_voice_q = _extract_youtube_voice_query(stripped)
    if yt_voice_q:
        return ("play_youtube", yt_voice_q)

    # 4. Explicit song search / playback triggers
    # For generic "caută <X>", require a music keyword (melodia/piesa/cantec/muzica/pe net)
    # unless the command starts with a music-specific verb ("pune melodia", "redă", "descarcă melodia", etc.)
    has_music_hint = bool(
        re.search(
            r"\b(melodi\w*|pies\w*|cantec\w*|muzic\w*|song|track|music|youtube|colind\w*)\b",
            stripped,
        )
    )
    for idx, pat in enumerate(_PLAY_SEARCH_PATTERNS):
        m = pat.match(stripped)
        if not m:
            continue
        # Pattern 0 ("cauta|gaseste|descarca ..."): MUST have music hint so "cauta mingea" stays Gameball!
        if idx == 0 and not has_music_hint:
            continue
        query = m.group(1).strip()
        # Strip trailing/leading filler words left over from spoken phrasing
        query = re.sub(r"^(?:cu|de\s+la|de|lui|pe|despre|called|by)\s+", "", query).strip()
        query = _strip_voice_wrappers(query, prefixes, suffixes)
        if not query or query in generic_words:
            continue
        first_tok = query.split()[0]
        if first_tok in _NON_MUSIC_SEARCH_WORDS and len(query.split()) <= 2:
            continue
        return ("play", query)

    # 5. Active non-RO/EN locale pack search triggers
    for pack in extra_packs:
        for pat in _compile_loc_pats((pack.music or {}).get("play_search_patterns")):
            m = pat.match(stripped) or pat.search(stripped)
            if not m or not m.lastindex:
                continue
            query = _strip_voice_wrappers((m.group(1) or "").strip(), prefixes, suffixes)
            if not query or query in generic_words:
                continue
            return ("play", query)

    return None


# ---------------- Audio Chime Helper (gentle start/stop feedback via loop2jack) ----------------

def _build_chime_pcm(notes: Sequence[Tuple[float, float]], amplitude: int = 3800, sr: int = 16000) -> bytes:
    """Synthesize a gentle 16kHz mono s16le multi-note chime."""
    out = bytearray()
    for freq, dur in notes:
        n = max(1, int(sr * dur))
        for i in range(n):
            t = i / float(sr)
            env = min(1.0, t * 35.0) * max(0.0, 1.0 - (t / dur) ** 1.4)
            val = int(amplitude * env * math.sin(2.0 * math.pi * freq * t))
            out.extend(struct.pack("<h", max(-32767, min(32767, val))))
    return bytes(out)


# ---------------- Local Music Library & Cache ----------------

class MusicLibrary:
    """Persistent thread-safe local music cache (``<music_dir>/library.json``)."""

    def __init__(self, music_dir: pathlib.Path, max_cache_mb: int = 300):
        self.music_dir = music_dir
        self.music_dir.mkdir(parents=True, exist_ok=True)
        self.index_path = self.music_dir / "library.json"
        self.max_cache_bytes = max(20, int(max_cache_mb)) * 1024 * 1024
        self._lock = threading.Lock()
        self._tracks: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        try:
            data = load_json(self.index_path)
            tracks = data.get("tracks") if isinstance(data, dict) else data
            if isinstance(tracks, list):
                valid: List[Dict[str, Any]] = []
                for t in tracks:
                    if isinstance(t, dict) and t.get("id") and t.get("file"):
                        fpath = self.music_dir / str(t["file"])
                        if fpath.exists() and fpath.stat().st_size > 1024:
                            valid.append(t)
                self._tracks = valid
        except Exception:
            self._tracks = []

    def _save_locked(self) -> None:
        save_json(self.index_path, {"version": 1, "updated_at": int(time.time()), "tracks": self._tracks})

    def list_tracks(self) -> List[Dict[str, Any]]:
        with self._lock:
            out = []
            for t in sorted(self._tracks, key=lambda x: x.get("last_played_at", 0), reverse=True):
                item = dict(t)
                item["path"] = str(self.music_dir / str(t["file"]))
                out.append(item)
            return out

    def total_bytes(self) -> int:
        with self._lock:
            return sum(int(t.get("bytes", 0)) for t in self._tracks)

    def get_by_id(self, track_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            for t in self._tracks:
                if t.get("id") == track_id:
                    fpath = self.music_dir / str(t["file"])
                    if fpath.exists():
                        res = dict(t)
                        res["path"] = str(fpath)
                        return res
            return None

    def find_cached(self, query: str) -> Optional[Dict[str, Any]]:
        """Fuzzy local cache lookup (<2 ms, 100% offline)."""
        q_fold = _fold(query)
        if not q_fold:
            return None
        q_tokens = set(q_fold.split())
        with self._lock:
            best: Optional[Dict[str, Any]] = None
            best_score = 0.0
            for t in self._tracks:
                fpath = self.music_dir / str(t["file"])
                if not fpath.exists() or fpath.stat().st_size < 1024:
                    continue
                aliases = [_fold(a) for a in (t.get("aliases") or [])]
                title_f = _fold(f"{t.get('title', '')} {t.get('artist', '')}")
                if q_fold in aliases or q_fold == _fold(str(t.get("title", ""))):
                    res = dict(t)
                    res["path"] = str(fpath)
                    return res
                cand_tokens = set(title_f.split())
                for a in aliases:
                    cand_tokens.update(a.split())
                if not cand_tokens or not q_tokens:
                    continue
                overlap = len(q_tokens & cand_tokens)
                coverage = overlap / float(len(q_tokens))
                jaccard = overlap / float(len(q_tokens | cand_tokens))
                # Require ALL query tokens present (for >=2-word query) or very strong Jaccard
                score = 0.0
                if len(q_tokens) >= 2 and coverage >= 0.99:
                    score = 0.90 + 0.10 * jaccard
                elif jaccard >= 0.72:
                    score = jaccard
                if score > best_score:
                    best_score = score
                    best = dict(t)
                    best["path"] = str(fpath)
            return best

    def _playlist_order(self) -> List[Dict[str, Any]]:
        """Stable order independent of ``last_played_at`` so next/prev walk the full library without ping-ponging."""
        with self._lock:
            out = []
            for t in sorted(
                self._tracks,
                key=lambda x: (-int(x.get("downloaded_at", 0) or 0), str(x.get("id", ""))),
            ):
                item = dict(t)
                item["path"] = str(self.music_dir / str(t["file"]))
                out.append(item)
            return out

    def pick_next(self, current_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        tracks = self._playlist_order()
        if not tracks:
            return None
        if not current_id or len(tracks) == 1:
            return tracks[0]
        for idx, t in enumerate(tracks):
            if t.get("id") == current_id:
                return tracks[(idx + 1) % len(tracks)]
        return tracks[0]

    def pick_prev(self, current_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        tracks = self._playlist_order()
        if not tracks:
            return None
        if not current_id or len(tracks) == 1:
            return tracks[0]
        for idx, t in enumerate(tracks):
            if t.get("id") == current_id:
                return tracks[(idx - 1) % len(tracks)]
        return tracks[0]

    def upsert(self, track: Dict[str, Any], query: str = "", protected_id: Optional[str] = None) -> Dict[str, Any]:
        q_fold = _fold(query)
        now = int(time.time())
        with self._lock:
            existing = None
            for t in self._tracks:
                if t.get("id") == track.get("id"):
                    existing = t
                    break
            if existing is not None:
                existing.update(track)
                aliases = list(existing.get("aliases") or [])
                if q_fold and q_fold not in aliases:
                    aliases.append(q_fold)
                existing["aliases"] = aliases
                existing["last_played_at"] = now
                existing["play_count"] = int(existing.get("play_count", 0)) + 1
                saved = dict(existing)
            else:
                rec = dict(track)
                aliases = list(rec.get("aliases") or [])
                if q_fold and q_fold not in aliases:
                    aliases.append(q_fold)
                rec["aliases"] = aliases
                rec.setdefault("downloaded_at", now)
                rec["last_played_at"] = now
                rec["play_count"] = int(rec.get("play_count", 0)) + 1
                self._tracks.append(rec)
                saved = dict(rec)
            self._enforce_quota_locked(protected_ids={saved["id"], protected_id or ""})
            self._save_locked()
            saved["path"] = str(self.music_dir / str(saved["file"]))
            return saved

    def mark_played(self, track_id: str, query: str = "") -> None:
        q_fold = _fold(query)
        with self._lock:
            for t in self._tracks:
                if t.get("id") == track_id:
                    t["last_played_at"] = int(time.time())
                    t["play_count"] = int(t.get("play_count", 0)) + 1
                    if q_fold:
                        aliases = list(t.get("aliases") or [])
                        if q_fold not in aliases:
                            aliases.append(q_fold)
                            t["aliases"] = aliases
                    self._save_locked()
                    return

    def delete(self, track_id: str) -> bool:
        with self._lock:
            for i, t in enumerate(self._tracks):
                if t.get("id") == track_id:
                    fpath = self.music_dir / str(t["file"])
                    try:
                        if fpath.exists():
                            fpath.unlink()
                    except OSError:
                        pass
                    self._tracks.pop(i)
                    self._save_locked()
                    return True
            return False

    def _enforce_quota_locked(self, protected_ids: set) -> None:
        total = sum(int(t.get("bytes", 0)) for t in self._tracks)
        if total <= self.max_cache_bytes:
            return
        # Evict least-recently-played non-protected tracks
        by_lru = sorted(self._tracks, key=lambda x: x.get("last_played_at", 0))
        evict_ids = set()
        for t in by_lru:
            if total <= self.max_cache_bytes:
                break
            tid = str(t.get("id", ""))
            if tid in protected_ids:
                continue
            fpath = self.music_dir / str(t.get("file", ""))
            try:
                if fpath.exists():
                    fpath.unlink()
            except OSError:
                pass
            total -= int(t.get("bytes", 0))
            evict_ids.add(tid)
        if evict_ids:
            self._tracks = [t for t in self._tracks if str(t.get("id", "")) not in evict_ids]


# ---------------- Multi-Source Internet Music Searcher & Downloader ----------------

_PENALTY_KEYWORDS = (
    "slowed",
    "reverb",
    "nightcore",
    "8d",
    "karaoke",
    "sped up",
    "speed up",
    "chipmunk",
    "remix",
    "instrumental",
    "live cover",
    "cover",
)


def _title_relevance_score(query: str, title: str, artist: str) -> float:
    """Compute a simple relevance score favouring exact song matches over slowed/remix covers."""
    qf = _fold(query)
    tf = _fold(f"{title} {artist}")
    q_toks = [w for w in qf.split() if len(w) >= 2]
    t_toks = set(tf.split())
    if not q_toks:
        return 0.0
    hits = sum(1 for w in q_toks if w in t_toks)
    score = hits / float(len(q_toks))
    # Penalize slowed/nightcore/karaoke/remix unless user explicitly asked for it!
    for kw in _PENALTY_KEYWORDS:
        if kw in tf and kw not in qf:
            score -= 0.28
    return score


class MusicDownloader:
    """Zero-dependency YouTube music searcher & downloader."""

    def __init__(self, music_dir: pathlib.Path, cfg: Dict[str, Any], providers_cfg: Optional[Dict[str, Any]] = None):
        self.music_dir = music_dir
        self.cfg = cfg
        self.providers_cfg = providers_cfg or {}
        self.sources: List[str] = ["youtube"]
        self.max_duration = int(cfg.get("max_duration_seconds", 600))
        self.timeout = float(cfg.get("download_timeout_seconds", 35.0))
        self.query_correction_enabled = bool(cfg.get("query_correction_enabled", True))
        self._query_fix_cache: Dict[str, str] = {}

    def resolve_yt_dlp_bin(self) -> Optional[str]:
        configured = str(self.cfg.get("yt_dlp_bin") or "").strip()
        for cand in (
            configured,
            str(ROBOT_HOME / "yt_runtime" / "bin" / "yt-dlp-musl"),
            shutil.which("yt-dlp") or "",
        ):
            if cand and pathlib.Path(cand).is_file():
                return cand
        return None

    @staticmethod
    def _is_safe_query_rewrite(raw_query: str, candidate: str) -> bool:
        """Guard against LLM hallucinations replacing a short song/artist name with an unrelated title."""
        rf = _fold(raw_query)
        cf = _fold(candidate)
        if not cf or cf == rf:
            return True
        raw_words = [w for w in rf.split() if len(w) >= 2]
        # For short 1-2 word titles/artists (e.g. "Satalana"), only allow close phonetic/spelling fixes
        # or direct expansions that preserve the original word (reject "Satalana" -> "Moana - Baiană"!).
        if len(raw_words) <= 2:
            if rf in cf:
                return True
            sim = difflib.SequenceMatcher(None, rf, cf).ratio()
            if sim >= 0.62:
                return True
            # Also check best word-level match in case LLM added an artist prefix ("Charmonix Satalana")
            cand_words = [w for w in cf.split() if len(w) >= 2]
            if cand_words and all(
                max(difflib.SequenceMatcher(None, rw, cw).ratio() for cw in cand_words) >= 0.72
                for rw in raw_words
            ):
                return True
            return False
        return True

    def correct_query_with_gemini(self, raw_query: str) -> str:
        """Fast (~200 ms) Gemini Flash-Lite cleanup ONLY for voice STT errors or quoted lyrics."""
        q = (raw_query or "").strip()
        if not q or not self.query_correction_enabled or extract_youtube_url(q) or q.startswith(("http://", "https://")):
            return q
        qf = _fold(q)
        if qf in self._query_fix_cache:
            return self._query_fix_cache[qf]

        chat_cfg = self.providers_cfg.get("chat") or {}
        ai_cfg = self.providers_cfg.get("agent_intent") or {}
        if str(chat_cfg.get("backend", "gemini")).lower() == "mock" and str(ai_cfg.get("backend", "gemini")).lower() in ("mock", "heuristic"):
            return q
        env_name = str(ai_cfg.get("gemini_api_key_env") or chat_cfg.get("gemini_api_key_env") or "GEMINI_API_KEY")
        api_key = resolve_secret(env_name)
        if not api_key:
            return q

        model = str(self.cfg.get("query_correction_model") or ai_cfg.get("gemini_model") or "gemini-3.5-flash-lite")
        body: Dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": (
                                "Ești un corector strict minimal de transcriere vocală (STT) pentru căutare pe YouTube.\n"
                                "Reguli stricte:\n"
                                "1) Dacă cererea pare deja un titlu real, nume de artist sau cuvânt plauzibil (inclusiv nume străine, manele, pop, folk), returneaz-o EXACT neschimbată.\n"
                                "2) Corectează DOAR greșeli evidente de auzire STT păstrând fonetica apropiată, sau identifică melodia DOAR dacă cererea are versuri clare (minim 4 cuvinte).\n"
                                "3) NU inventa și NU înlocui niciodată cu un alt titlu, alt artist sau alt film fără legătură.\n"
                                "4) Păstrează limba cererii; nu traduce în engleză.\n"
                                "5) Răspunde STRICT cu interogarea curată (maxim 80 caractere), fără ghilimele sau explicații.\n"
                                f"Cerere: {q}"
                            )
                        }
                    ],
                }
            ],
            "generationConfig": {"temperature": 0.0, "maxOutputTokens": 48},
        }
        if "gemini-3" in model.lower():
            body["generationConfig"]["thinkingConfig"] = {"thinkingLevel": "minimal"}
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            r = http_request(
                "POST",
                url,
                json_body=body,
                headers={"x-goog-api-key": api_key},
                timeout=2.5,
            )
            if r.status == 200:
                data = r.json()
                parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                txt = "".join(str(p.get("text", "")) for p in parts if isinstance(p, dict) and not p.get("thought")).strip()
                txt = txt.splitlines()[0].strip(" \"'`*•-")
                if 2 <= len(txt) <= 90 and self._is_safe_query_rewrite(q, txt):
                    self._query_fix_cache[qf] = txt
                    return txt
        except Exception:
            pass
        return q

    # ---------------- YouTube Search & Download (1s pure-Python search + M4A yt-dlp-musl) ----------------

    @staticmethod
    def _parse_yt_duration_text(text: str) -> int:
        s = (text or "").strip()
        if not s or ":" not in s:
            return 0
        try:
            parts = [int(p) for p in s.split(":")]
            if len(parts) == 2:
                return parts[0] * 60 + parts[1]
            if len(parts) == 3:
                return parts[0] * 3600 + parts[1] * 60 + parts[2]
        except ValueError:
            pass
        return 0

    def _search_youtube_fast_http(self, query: str, limit: int = 6) -> List[Dict[str, Any]]:
        """~0.6-1.0s pure-Python YouTube search via ytInitialData (avoids 8-10s yt-dlp startup on ARM)."""
        url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(query)
        r = http_request(
            "GET",
            url,
            headers={
                "User-Agent": _BROWSER_UA,
                "Accept-Language": "ro-RO,ro;q=0.9,en-US;q=0.8,en;q=0.7",
            },
            timeout=8.0,
            follow_redirects=True,
        )
        if r.status != 200:
            return []
        html = r.content.decode("utf-8", "ignore")
        m = re.search(r"var\s+ytInitialData\s*=\s*(\{.*?\});\s*</script>", html)
        if not m:
            return []
        data = json.loads(m.group(1))
        raw_hits: List[Tuple[str, str, str, int]] = []
        seen_ids: set = set()

        def _walk(obj: Any) -> None:
            if len(raw_hits) >= max(limit * 3, 18):
                return
            if isinstance(obj, dict):
                vr = obj.get("videoRenderer")
                if isinstance(vr, dict):
                    vid = str(vr.get("videoId") or "").strip()
                    if vid and len(vid) == 11 and vid not in seen_ids:
                        title = "".join(str(x.get("text", "")) for x in (vr.get("title") or {}).get("runs") or []).strip()
                        ch = "".join(str(x.get("text", "")) for x in (vr.get("ownerText") or {}).get("runs") or []).strip()
                        dur_txt = str((vr.get("lengthText") or {}).get("simpleText") or "")
                        dur = self._parse_yt_duration_text(dur_txt)
                        # Skip live streams (no duration) & shorts (<20s) & super-long (>15m)
                        if title and dur >= 20 and dur <= max(self.max_duration, 900):
                            seen_ids.add(vid)
                            raw_hits.append((vid, title, ch, dur))
                for v in obj.values():
                    _walk(v)
            elif isinstance(obj, list):
                for item in obj:
                    _walk(item)

        _walk(data)
        out: List[Dict[str, Any]] = []
        for idx, (vid, title, artist, dur) in enumerate(raw_hits[: max(limit, 8)]):
            rel = _title_relevance_score(query, title, artist)
            out.append(
                {
                    "source": "youtube",
                    "source_id": vid,
                    "id": f"yt_{vid}",
                    "title": title,
                    "artist": artist,
                    "duration_sec": dur,
                    "is_preview": False,
                    "ext": ".m4a",
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                    "_score": 5.8 + rel * 3.0 - idx * 0.08,
                }
            )
        out.sort(key=lambda r_it: r_it["_score"], reverse=True)
        return out[:limit]

    def search_youtube(self, query: str, limit: int = 6) -> List[Dict[str, Any]]:
        yt_bin = self.resolve_yt_dlp_bin()
        if not yt_bin:
            return []
        q_clean = (query or "").strip()
        if not q_clean:
            return []
        lim = max(1, min(10, int(limit)))
        # Fast ~1s pure-Python search first (saves ~8-10s subprocess startup on Loona ARM!)
        try:
            fast_hits = self._search_youtube_fast_http(q_clean, limit=lim)
            if fast_hits:
                return fast_hits
        except Exception:
            pass
        proc = subprocess.run(
            [
                yt_bin,
                "--flat-playlist",
                "--dump-json",
                "--no-warnings",
                "--ignore-errors",
                f"ytsearch{lim}:{q_clean}",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=18.0,
        )
        out: List[Dict[str, Any]] = []
        for idx, raw_line in enumerate(proc.stdout.decode("utf-8", "replace").splitlines()):
            raw_line = raw_line.strip()
            if not raw_line.startswith("{"):
                continue
            try:
                it = json.loads(raw_line)
            except Exception:
                continue
            vid = str(it.get("id") or "").strip()
            if not vid or len(vid) != 11:
                continue
            dur = int(it.get("duration") or 0)
            if dur > 0 and (dur < 20 or dur > max(self.max_duration, 900)):
                continue
            title = str(it.get("title") or "").strip()
            artist = str(it.get("channel") or it.get("uploader") or "").strip()
            rel = _title_relevance_score(q_clean, title, artist)
            out.append(
                {
                    "source": "youtube",
                    "source_id": vid,
                    "id": f"yt_{vid}",
                    "title": title,
                    "artist": artist,
                    "duration_sec": dur,
                    "is_preview": False,
                    "ext": ".m4a",
                    "url": f"https://www.youtube.com/watch?v={vid}",
                    "thumbnail": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                    "_score": 5.5 + rel * 3.0 - idx * 0.08,
                }
            )
        out.sort(key=lambda r: r["_score"], reverse=True)
        return out

    def download_youtube_url(self, url: str, *, title_hint: str = "") -> Dict[str, Any]:
        """Download full audio (M4A/WebM) from a YouTube URL or video ID via yt-dlp."""
        yt_bin = self.resolve_yt_dlp_bin()
        if not yt_bin:
            raise RuntimeError("yt-dlp nu este disponibil pe acest dispozitiv")
        yt_url = extract_youtube_url(url) or url.strip()
        vid = extract_youtube_id(yt_url) or _slugify(yt_url, max_len=16)

        # Check if we already downloaded this exact video ID (ONLY Loona-playable m4a/mp4/mp3!)
        for existing in self.music_dir.glob(f"yt_{vid}_*"):
            if existing.is_file() and existing.suffix.lower() in (".m4a", ".mp4", ".mp3") and existing.stat().st_size > 8000:
                return {
                    "id": f"yt_{vid}",
                    "title": title_hint or existing.stem.split("_", 2)[-1].replace("_", " ").strip() or f"YouTube {vid}",
                    "artist": "YouTube",
                    "source": "youtube",
                    "source_id": vid,
                    "duration_sec": 0,
                    "is_preview": False,
                    "file": existing.name,
                    "bytes": existing.stat().st_size,
                    "url": yt_url,
                }

        import tempfile

        with tempfile.TemporaryDirectory(prefix="loona_yt_", dir=str(self.music_dir)) as td:
            out_tmpl = str(pathlib.Path(td) / f"yt_{vid}.%(ext)s")
            # Try fast visionos client first (~6-8s on Loona), then fallback to multi-client.
            # CRITICAL: Loona's embedded ffmpeg lacks webm/matroska/ogg demuxers, so ONLY request
            # M4A/MP4/AAC streams (never .webm/.opus which would play silently!).
            client_attempts = ("youtube:player_client=visionos", "youtube:player_client=visionos,tv_simply,web_safari")
            last_err = ""
            meta: Dict[str, Any] = {}
            dl_file: Optional[pathlib.Path] = None
            for c_arg in client_attempts:
                proc = subprocess.run(
                    [
                        yt_bin,
                        "--no-playlist",
                        "--no-warnings",
                        "--no-simulate",
                        "--print",
                        "%(id)s\t%(title)s\t%(channel)s\t%(duration)s",
                        "--extractor-args",
                        c_arg,
                        "--max-filesize",
                        "35M",
                        "-f",
                        "bestaudio[ext=m4a]/bestaudio[acodec^=mp4a]/140/best[ext=mp4]",
                        "-o",
                        out_tmpl,
                        "--",
                        yt_url,
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=max(self.timeout, 45.0),
                )
                cands = [
                    p
                    for p in pathlib.Path(td).glob(f"yt_{vid}.*")
                    if p.is_file()
                    and not p.name.endswith(".part")
                    and p.suffix.lower() in (".m4a", ".mp4", ".mp3", ".aac", ".wav")
                    and p.stat().st_size > 8000
                ]
                if proc.returncode == 0 and cands:
                    dl_file = cands[0]
                    for ln in proc.stdout.decode("utf-8", "replace").splitlines():
                        if "\t" in ln:
                            parts = ln.split("\t")
                            meta["id"] = parts[0].strip() or vid
                            meta["title"] = parts[1].strip() if len(parts) > 1 else ""
                            meta["artist"] = parts[2].strip() if len(parts) > 2 else ""
                            try:
                                meta["duration_sec"] = int(float(parts[3])) if len(parts) > 3 and parts[3].strip() not in ("", "NA", "None") else 0
                            except ValueError:
                                meta["duration_sec"] = 0
                            break
                    break
                last_err = proc.stderr.decode("utf-8", "replace").strip()[:240]

            if dl_file is None:
                raise RuntimeError(f"YouTube download failed ({vid}): {last_err or 'no audio file'}")

            final_title = meta.get("title") or title_hint or f"YouTube {vid}"
            final_artist = meta.get("artist") or "YouTube"
            slug = _slugify(final_title)
            ext = dl_file.suffix.lower() or ".m4a"
            fname = f"yt_{vid}_{slug}{ext}"
            final_path = self.music_dir / fname
            os.replace(str(dl_file), str(final_path))
            return {
                "id": f"yt_{vid}",
                "title": final_title,
                "artist": final_artist,
                "source": "youtube",
                "source_id": vid,
                "duration_sec": int(meta.get("duration_sec") or 0),
                "is_preview": False,
                "file": fname,
                "bytes": final_path.stat().st_size,
                "url": yt_url,
            }

    def search(self, query: str, limit: int = 6, *, source: Optional[str] = None) -> List[Dict[str, Any]]:
        """Search YouTube and return sanitized metadata candidates."""
        if extract_youtube_url(query):
            yt_url = extract_youtube_url(query) or query
            vid = extract_youtube_id(yt_url) or ""
            return [{"source": "youtube", "source_id": vid, "id": f"yt_{vid}", "title": yt_url, "artist": "YouTube", "duration_sec": 0, "is_preview": False, "url": yt_url}]

        hits = self.search_youtube(query, limit=limit)
        return [
            {k: v for k, v in c.items() if not k.startswith("_")}
            for c in hits[:limit]
        ]

    def search_with_confidence(self, query: str, limit: int = 3) -> Dict[str, Any]:
        """Search YouTube for up to ``limit`` candidates and score whether #1 is a 100%-confident direct match."""
        if extract_youtube_url(query):
            yt_url = extract_youtube_url(query) or query
            vid = extract_youtube_id(yt_url) or ""
            cand = {
                "choice": 1,
                "source": "youtube",
                "source_id": vid,
                "id": f"yt_{vid}",
                "title": yt_url,
                "artist": "YouTube",
                "duration_sec": 0,
                "url": yt_url,
                "relevance": 1.0,
            }
            return {"query": query, "high_confidence_match": True, "candidates": [cand]}

        raw_hits = self.search_youtube(query, limit=max(limit, 5))
        q_tokens = [t for t in _fold(query).split() if len(t) >= 2]
        candidates: List[Dict[str, Any]] = []
        rels: List[float] = []
        for idx, h in enumerate(raw_hits[:limit]):
            title = str(h.get("title") or "")
            artist = str(h.get("artist") or "")
            rel = round(_title_relevance_score(query, title, artist), 3)
            rels.append(rel)
            candidates.append(
                {
                    "choice": idx + 1,
                    "source": "youtube",
                    "source_id": str(h.get("source_id") or ""),
                    "id": str(h.get("id") or ""),
                    "title": title,
                    "artist": artist,
                    "duration_sec": int(h.get("duration_sec") or 0),
                    "url": str(h.get("url") or ""),
                    "relevance": rel,
                }
            )

        # 100%-confident direct match requires: specific multi-word query (>=2 tokens),
        # strong top relevance (>=0.85), and either a clear lead over #2 or full exact token match.
        high_conf = False
        if candidates and len(q_tokens) >= 2:
            top_rel = rels[0]
            second_rel = rels[1] if len(rels) > 1 else 0.0
            top_hay = _fold(f"{candidates[0]['title']} {candidates[0]['artist']}")
            all_tokens_present = all(tok in top_hay for tok in q_tokens)
            if top_rel >= 0.88 and all_tokens_present and (len(candidates) == 1 or (top_rel - second_rel) >= 0.12 or len(q_tokens) >= 3):
                high_conf = True

        return {
            "query": query,
            "high_confidence_match": high_conf,
            "candidates": candidates,
        }

    def search_and_download(self, query: str, *, prefer_source: Optional[str] = None) -> Dict[str, Any]:
        """Search YouTube and download the best playable audio track."""
        # Direct YouTube URL -> download immediately!
        yt_direct = extract_youtube_url(query)
        if yt_direct:
            return self.download_youtube_url(yt_direct)

        cands = self.search_youtube(query, limit=5)
        errors: List[str] = []
        for cand in cands[:4]:
            try:
                return self.download_youtube_url(cand["url"], title_hint=cand.get("title", ""))
            except Exception as exc:
                errors.append(f"youtube/{cand.get('id', '?')}: {exc}")
                continue
        raise RuntimeError(f"No playable YouTube track found for {query!r}: {'; '.join(errors[:4])}")


# ---------------- Music Service (Orchestrator + Playback + Visual Gesture Stop Watcher) ----------------

class NoDance:
    """Stands in when nothing can dance (tests, a desktop host): keeps the settings, moves nothing."""

    def __init__(self, enabled: bool, style: str):
        self._enabled = enabled
        self._style = style

    def configure(self, *, enabled: Optional[bool] = None, style: Optional[str] = None) -> Dict[str, Any]:
        if enabled is not None:
            self._enabled = bool(enabled)
        if style is not None:
            self._style = str(style)
        return self.status()

    def status(self) -> Dict[str, Any]:
        return {"enabled": self._enabled, "style": self._style, "active": False, "voice_paused": False}

    def start_loading_reaction(self) -> None:
        pass

    def start_session(self) -> None:
        pass

    def stop_session(self) -> None:
        pass

    def pause_for_voice(self) -> None:
        pass

    def resume_after_voice(self) -> None:
        pass

    def feed_pcm_energy(self, norm_rms: float) -> bool:
        return False


class MusicService:
    """End-to-end music search, cache, speaker playback, and visual-gesture stop manager."""

    def __init__(
        self,
        cfg: LoonaConfig,
        tts_provider=None,
        audit_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
        dance_factory: Callable[[bool, str], Any] = NoDance,
    ):
        """``dance_factory(enabled, style)`` builds what moves to the music (see ``NoDance`` for its methods)."""
        self.cfg = cfg
        self.mcfg = dict(cfg.music)
        self.tts_provider = tts_provider
        self.audit_cb = audit_cb

        self.enabled = bool(self.mcfg.get("enabled", True))
        self.library = MusicLibrary(cfg.music_dir, max_cache_mb=int(self.mcfg.get("max_cache_mb", 300)))
        self.downloader = MusicDownloader(cfg.music_dir, self.mcfg, providers_cfg=cfg.providers)

        self._prefs_path = cfg.music_dir / "music_prefs.json"
        saved_prefs = self._load_prefs()
        self._volume = max(0.05, min(1.5, float(saved_prefs.get("volume", self.mcfg.get("volume", 1.0)))))
        self._stop_gestures: List[str] = self._validate_gestures(
            saved_prefs.get("stop_gestures") or self.mcfg.get("stop_gestures") or ["fist"]
        )
        self._gesture_actions: Dict[str, List[str]] = self._normalize_gesture_actions(
            saved_prefs.get("gesture_actions") or self.mcfg.get("gesture_actions"), stop_override=self._stop_gestures
        )
        self._visual_stop_enabled = bool(
            saved_prefs.get("visual_stop_enabled", self.mcfg.get("visual_stop_enabled", True))
        )
        self.dance = dance_factory(
            bool(saved_prefs.get("dance_enabled", self.mcfg.get("dance_enabled", True))),
            str(saved_prefs.get("dance_style", self.mcfg.get("dance_style", "gentle"))),
        )
        self._on_track_change: Optional[Callable[[Dict[str, Any]], None]] = None

        self._lock = threading.Lock()
        self._state: str = "idle"  # idle | searching | downloading | playing
        self._current_track: Optional[Dict[str, Any]] = None
        self._current_query: str = ""
        self._last_corrected_query: str = ""
        self._is_radio: bool = False
        self._radio_station: Optional[Dict[str, Any]] = None
        self._active_relay: Optional[LocalHTTPRadioRelay] = None
        self._started_at: float = 0.0
        self._last_error: str = ""
        self._last_stop_reason: str = ""
        self._last_stop_gesture: str = ""
        self._generation: int = 0
        self._stop_event = threading.Event()
        self._active_procs: List[subprocess.Popen] = []
        self._worker_thread: Optional[threading.Thread] = None
        self._oneshot_lock = threading.Lock()
        self._oneshot_proc: Optional[subprocess.Popen] = None

        # Automatic voice ducking (lowers music to 8% & yields control mode when user/Loona speaks!)
        self._duck_until: float = 0.0
        self._duck_gain: float = 1.0
        self._voice_duck_active: bool = False

        # The same sentence may arrive twice in a row: act on it once
        self._last_voice_key: str = ""
        self._last_voice_ts: float = 0.0

    def _load_prefs(self) -> Dict[str, Any]:
        try:
            if self._prefs_path.exists():
                obj = json.loads(self._prefs_path.read_text(encoding="utf-8"))
                if isinstance(obj, dict):
                    return obj
        except Exception:
            pass
        return {}

    def _save_prefs(self) -> None:
        try:
            d_st = self.dance.status()
            with self._lock:
                payload = {
                    "volume": round(self._volume, 2),
                    "visual_stop_enabled": self._visual_stop_enabled,
                    "stop_gestures": list(self._stop_gestures),
                    "gesture_actions": {k: list(v) for k, v in self._gesture_actions.items()},
                    "dance_enabled": bool(d_st.get("enabled", True)),
                    "dance_style": str(d_st.get("style", "gentle")),
                }
            save_json(self._prefs_path, payload)
        except Exception:
            pass

    def duck_for_voice(self, duration_sec: float = 10.0, reason: str = "voice") -> None:
        """Immediately duck playing music to 8% and yield dance control mode so voice/TTS is crystal clear."""
        now_m = time.monotonic()
        target = now_m + max(1.0, float(duration_sec))
        entered_duck = False
        with self._lock:
            active = self._state in ("playing", "searching", "downloading")
            if target > self._duck_until:
                self._duck_until = target
            if active and not self._voice_duck_active:
                self._voice_duck_active = True
                entered_duck = True
        if entered_duck:
            try:
                self.dance.pause_for_voice()
            except Exception:
                pass
            self._emit_audit("voice_duck_start", reason=reason, duration_sec=round(float(duration_sec), 1))

    def clear_voice_duck(self, grace_sec: float = 0.8) -> None:
        """Schedule smooth music fade-back after a voice turn finishes."""
        target = time.monotonic() + max(0.0, float(grace_sec))
        with self._lock:
            if self._duck_until > target:
                self._duck_until = target

    def _emit_audit(self, event: str, **kwargs: Any) -> None:
        if self.audit_cb:
            try:
                self.audit_cb({"service": "music", "event": event, **kwargs})
            except Exception:
                pass

    def _validate_gestures(self, raw: Sequence[str], allow_empty: bool = False) -> List[str]:
        out: List[str] = []
        for g in raw or []:
            k = str(g).strip().lower()
            if k in VISUAL_STOP_GESTURES and k not in out:
                out.append(k)
        if not out and not allow_empty:
            return ["fist"]
        return out

    def _normalize_gesture_actions(
        self,
        raw: Optional[Dict[str, Any]],
        stop_override: Optional[List[str]] = None,
    ) -> Dict[str, List[str]]:
        base = {k: list(v) for k, v in DEFAULT_GESTURE_ACTIONS.items()}
        if isinstance(raw, dict):
            for act in ("stop", "next", "prev", "vol_up", "vol_down"):
                if act in raw and isinstance(raw[act], (list, tuple)):
                    base[act] = self._validate_gestures(raw[act], allow_empty=(act != "stop"))
        if stop_override is not None:
            base["stop"] = self._validate_gestures(stop_override, allow_empty=False)
        return base

    def set_track_change_callback(self, cb: Optional[Callable[[Dict[str, Any]], None]]) -> None:
        self._on_track_change = cb

    def _resolve_backend(self) -> str:
        b = str(self.mcfg.get("playback_backend", "auto")).lower()
        if b != "auto":
            return b
        if platform.system() == "Linux" and shutil.which("aplay") and shutil.which("ffmpeg"):
            return "alsa_loop2jack"
        if platform.system() == "Darwin" and shutil.which("afplay"):
            return "afplay"
        return "mock"

    def is_active(self) -> bool:
        with self._lock:
            return self._state in ("searching", "downloading", "playing")

    def status(self) -> Dict[str, Any]:
        with self._lock:
            elapsed = round(time.time() - self._started_at, 1) if self._state == "playing" and self._started_at else 0.0
            return {
                "enabled": self.enabled,
                "state": self._state,
                "backend": self._resolve_backend(),
                "query": self._current_query,
                "corrected_query": self._last_corrected_query,
                "track": dict(self._current_track) if self._current_track else None,
                "is_radio": self._is_radio,
                "radio_station": dict(self._radio_station) if self._radio_station else None,
                "youtube_available": self.downloader.resolve_yt_dlp_bin() is not None,
                "query_correction_enabled": self.downloader.query_correction_enabled,
                "elapsed_sec": elapsed,
                "volume": round(self._volume, 2),
                "voice_ducked": bool(self._voice_duck_active and time.monotonic() < self._duck_until),
                "visual_stop_enabled": self._visual_stop_enabled,
                "stop_gestures": list(self._stop_gestures),
                "gesture_actions": {k: list(v) for k, v in self._gesture_actions.items()},
                "dance": self.dance.status(),
                "available_gestures": {
                    k: {"label_ro": v["label_ro"], "label_en": v["label_en"]}
                    for k, v in VISUAL_STOP_GESTURES.items()
                },
                "last_stop_reason": self._last_stop_reason,
                "last_stop_gesture": self._last_stop_gesture,
                "last_error": self._last_error,
                "library_count": len(self.library.list_tracks()),
                "library_mb": round(self.library.total_bytes() / (1024.0 * 1024.0), 2),
                "music_dir": str(self.cfg.music_dir),
            }

    def set_volume(self, volume: float) -> float:
        with self._lock:
            self._volume = max(0.05, min(1.5, float(volume)))
            out_v = round(self._volume, 2)
        self._save_prefs()
        return out_v

    def update_config(
        self,
        *,
        stop_gestures: Optional[Sequence[str]] = None,
        gesture_actions: Optional[Dict[str, Any]] = None,
        visual_stop_enabled: Optional[bool] = None,
        volume: Optional[float] = None,
        dance_enabled: Optional[bool] = None,
        dance_style: Optional[str] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if gesture_actions is not None:
                self._gesture_actions = self._normalize_gesture_actions(gesture_actions)
                self._stop_gestures = list(self._gesture_actions["stop"])
            if stop_gestures is not None:
                self._stop_gestures = self._validate_gestures(stop_gestures)
                self._gesture_actions["stop"] = list(self._stop_gestures)
            if visual_stop_enabled is not None:
                self._visual_stop_enabled = bool(visual_stop_enabled)
            if volume is not None:
                self._volume = max(0.05, min(1.5, float(volume)))
        if dance_enabled is not None or dance_style is not None:
            st = self.dance.configure(enabled=dance_enabled, style=dance_style)
            with self._lock:
                is_playing = self._state == "playing"
            if is_playing:
                if st.get("enabled") and st.get("style") != "off":
                    if not st.get("active"):
                        self.dance.start_session()
                else:
                    self.dance.stop_session()
        self._save_prefs()
        return self.status()

    def play_next(self, trigger: str = "api") -> Optional[Dict[str, Any]]:
        cur_id = (self._current_track or {}).get("id")
        nxt = self.library.pick_next(cur_id)
        if not nxt:
            return None
        return self.play_track_id(nxt["id"], trigger=trigger)

    def play_prev(self, trigger: str = "api") -> Optional[Dict[str, Any]]:
        cur_id = (self._current_track or {}).get("id")
        prv = self.library.pick_prev(cur_id)
        if not prv:
            return None
        return self.play_track_id(prv["id"], trigger=trigger)

    def set_languages(self, langs: List[str]) -> None:
        self._languages = [resolve_lang_code(x, default="ro") for x in (langs or ["ro"]) if x]

    def _active_langs(self) -> List[str]:
        langs = getattr(self, "_languages", None)
        if langs:
            return list(langs)
        return [resolve_lang_code((self.cfg.language or {}).get("default") or "ro", default="ro")]

    # ---------------- Voice Interception ----------------

    def intercept_voice_text(self, raw_text: str) -> Optional[Dict[str, Any]]:
        """Check if spoken text is a music command; trigger asynchronously (deduped) and return metadata.

        Returns ``None`` if the utterance is NOT a music command (preserving ``Sing`` and normal chat).
        """
        if not self.enabled:
            return None
        parsed = parse_music_command(raw_text, is_playing=self.is_active(), langs=self._active_langs())
        if parsed is None:
            return None
        action, query = parsed
        dedup_key = f"{action}:{_fold(query)}"
        now = time.monotonic()
        with self._lock:
            is_dup = (dedup_key == self._last_voice_key) and ((now - self._last_voice_ts) < 4.0)
            if not is_dup:
                self._last_voice_key = dedup_key
                self._last_voice_ts = now

        if not is_dup:
            if action == "stop":
                self.stop(reason="voice")
            elif action == "play_cached":
                tracks = self.library.list_tracks()
                if tracks:
                    self.play_track_id(tracks[0]["id"], trigger="voice")
                else:
                    self._announce_notice_async(
                        self._notice_text(
                            "music_no_saved_ask",
                            ro="Nu am încă nicio melodie salvată. Spune-mi ce melodie vrei să caut.",
                            en="I don't have any saved songs yet. Tell me which song to search for.",
                        )
                    )
            elif action == "play_next":
                cur_id = (self._current_track or {}).get("id")
                nxt = self.library.pick_next(cur_id)
                if nxt:
                    self.play_track_id(nxt["id"], trigger="voice")
                else:
                    self._announce_notice_async(
                        self._notice_text(
                            "music_no_library",
                            ro="Nu am melodii salvate în bibliotecă.",
                            en="There are no saved songs in the library.",
                        )
                    )
            elif action == "play_prev":
                cur_id = (self._current_track or {}).get("id")
                prv = self.library.pick_prev(cur_id)
                if prv:
                    self.play_track_id(prv["id"], trigger="voice")
                else:
                    self._announce_notice_async(
                        self._notice_text(
                            "music_no_library",
                            ro="Nu am melodii salvate în bibliotecă.",
                            en="There are no saved songs in the library.",
                        )
                    )
            elif action == "play_youtube":
                self.play_query(query, prefer_source="youtube", trigger="voice")
            elif action == "play_radio":
                self.play_radio(query, trigger="voice")
            elif action == "play":
                self.play_query(query, trigger="voice")

        return {"action": action, "query": query, "deduped": is_dup}

    # ---------------- Playback Control ----------------

    def _terminate_procs(self, procs: Sequence[subprocess.Popen]) -> None:
        for p in procs:
            try:
                if p.poll() is None:
                    p.terminate()
            except OSError:
                pass
        deadline = time.monotonic() + 0.5
        for p in procs:
            try:
                rem = max(0.02, deadline - time.monotonic())
                p.wait(timeout=rem)
            except Exception:
                try:
                    p.kill()
                except OSError:
                    pass

    def stop(self, reason: str = "manual", gesture: str = "") -> Dict[str, Any]:
        with self._lock:
            was_active = self._state != "idle"
            self._generation += 1
            self._stop_event.set()
            procs = list(self._active_procs)
            self._active_procs = []
            relay = self._active_relay
            self._active_relay = None
            self._state = "idle"
            self._current_track = None
            self._is_radio = False
            self._radio_station = None
            self._started_at = 0.0
            self._duck_until = 0.0
            self._duck_gain = 1.0
            self._voice_duck_active = False
            self._last_stop_reason = reason
            self._last_stop_gesture = gesture
        if relay is not None:
            try:
                relay.close()
            except Exception:
                pass
        self._terminate_procs(procs)
        self.stop_oneshot_audio()
        try:
            self.dance.stop_session()
        except Exception:
            pass
        if was_active:
            self._emit_audit("stopped", reason=reason, gesture=gesture)
            if reason.startswith("visual_gesture") and self.mcfg.get("play_chimes", True):
                # Subtle descending confirmation chime so user knows Loona saw their sign!
                threading.Thread(
                    target=self._play_pcm_oneshot,
                    args=(_build_chime_pcm([(659.25, 0.11), (440.0, 0.16)], amplitude=3600),),
                    daemon=True,
                ).start()
        return {"ok": True, "was_active": was_active, "reason": reason, "gesture": gesture}

    def play_query(
        self,
        query: str,
        *,
        force_download: bool = False,
        prefer_source: Optional[str] = None,
        trigger: str = "api",
        blocking: bool = False,
    ) -> Dict[str, Any]:
        query = (query or "").strip()
        if not query:
            raise ValueError("empty music query")
        # Stop any active playback cleanly first
        self.stop(reason="superseded")
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._stop_event = threading.Event()
            self._state = "searching"
            self._current_query = query
            self._last_corrected_query = ""
            self._is_radio = False
            self._radio_station = None
            self._last_error = ""
            stop_ev = self._stop_event

        self._emit_audit("play_requested", query=query, prefer_source=prefer_source, trigger=trigger, force_download=force_download)
        t = threading.Thread(
            target=self._run_play_query,
            args=(gen, query, force_download, prefer_source, trigger, stop_ev),
            name=f"loona-music-{gen}",
            daemon=True,
        )
        with self._lock:
            self._worker_thread = t
        t.start()
        if blocking:
            t.join(timeout=60.0)
        return self.status()

    def play_radio(
        self,
        query_or_url: str,
        *,
        name: str = "",
        trigger: str = "api",
        blocking: bool = False,
    ) -> Dict[str, Any]:
        raw = (query_or_url or "").strip() or "radio"
        active_lang = self._active_langs()[0]
        station = resolve_radio_station(raw, name=name, lang=active_lang)
        self.stop(reason="superseded")
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._stop_event = threading.Event()
            self._state = "playing"
            self._is_radio = True
            self._radio_station = dict(station)
            self._current_query = station["name"]
            self._current_track = {
                "id": station["id"],
                "title": f"📻 {station['name']}",
                "artist": station.get("tags") or "Radio Live",
                "source": "radio",
                "duration_sec": 0,
                "url": station["url"],
            }
            self._last_error = ""
            stop_ev = self._stop_event

        self._emit_audit("radio_requested", station=station["name"], url=station["url"], trigger=trigger)
        t = threading.Thread(
            target=self._play_radio_stream,
            args=(gen, station, stop_ev),
            name=f"loona-radio-{gen}",
            daemon=True,
        )
        with self._lock:
            self._worker_thread = t
        t.start()
        if blocking:
            t.join(timeout=60.0)
        return self.status()

    def upload_track(
        self,
        raw_bytes: bytes,
        filename: str,
        *,
        title: str = "",
        artist: str = "",
        play_now: bool = False,
    ) -> Dict[str, Any]:
        """Save a user-uploaded audio file (MP3/M4A/WAV/OGG/FLAC/WebM) directly into the local offline library."""
        if not raw_bytes or len(raw_bytes) < 1024:
            raise ValueError("Fișier audio gol sau prea mic")
        orig_name = pathlib.Path(filename or "song.mp3").name
        ext = pathlib.Path(orig_name).suffix.lower()
        if ext not in (".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac", ".webm", ".aac"):
            ext = ".mp3"
        clean_title = (title or pathlib.Path(orig_name).stem.replace("_", " ").replace("-", " ")).strip() or "Melodie încărcată"
        clean_artist = (artist or "Upload local").strip()
        h8 = hashlib.sha1(raw_bytes[:65536] + str(len(raw_bytes)).encode()).hexdigest()[:10]
        tid = f"up_{h8}"
        slug = _slugify(clean_title)
        fname = f"{tid}_{slug}{ext}"
        out_path = self.cfg.music_dir / fname
        tmp_path = out_path.with_suffix(ext + ".part")
        tmp_path.write_bytes(raw_bytes)
        os.replace(str(tmp_path), str(out_path))

        track = self.library.upsert(
            {
                "id": tid,
                "title": clean_title,
                "artist": clean_artist,
                "source": "upload",
                "source_id": h8,
                "duration_sec": 0,
                "is_preview": False,
                "file": fname,
                "bytes": len(raw_bytes),
            },
            query=f"{clean_artist} {clean_title}".strip(),
        )
        self._emit_audit("uploaded", track_id=tid, title=clean_title, bytes=len(raw_bytes))
        if play_now:
            self.play_track_id(tid, trigger="upload")
        return {"ok": True, "track": track, "playing": bool(play_now)}

    def play_track_id(self, track_id: str, *, trigger: str = "api", blocking: bool = False) -> Dict[str, Any]:
        track = self.library.get_by_id(track_id)
        if not track:
            raise ValueError(f"track not found in library: {track_id}")
        self.stop(reason="superseded")
        with self._lock:
            self._generation += 1
            gen = self._generation
            self._stop_event = threading.Event()
            self._state = "playing"
            self._current_query = str(track.get("title") or track_id)
            self._current_track = track
            self._last_error = ""
            stop_ev = self._stop_event
        self.library.mark_played(track_id)
        self._emit_audit("play_cached", track_id=track_id, title=track.get("title"), trigger=trigger)
        t = threading.Thread(
            target=self._play_saved_track,
            args=(gen, track, stop_ev),
            name=f"loona-music-{gen}",
            daemon=True,
        )
        with self._lock:
            self._worker_thread = t
        t.start()
        if blocking:
            t.join(timeout=60.0)
        return self.status()

    def _run_play_query(
        self,
        gen: int,
        query: str,
        force_download: bool,
        prefer_source: Optional[str],
        trigger: str,
        stop_ev: threading.Event,
    ) -> None:
        try:
            yt_direct = extract_youtube_url(query)
            search_q = query
            track = None

            # 1. Instant local cache check first (by YouTube ID or fuzzy query)
            if not force_download:
                if yt_direct:
                    vid = extract_youtube_id(yt_direct)
                    if vid:
                        track = self.library.get_by_id(f"yt_{vid}")
                else:
                    cand_cached = self.library.find_cached(query)
                    if cand_cached is not None:
                        if prefer_source != "youtube" or cand_cached.get("source") == "youtube":
                            track = cand_cached

            # 2. Fast Gemini query correction (~200ms) ONLY for spoken STT queries (never rewrite typed app queries!)
            if track is None and not yt_direct and trigger == "voice":
                corrected = self.downloader.correct_query_with_gemini(query)
                if corrected and _fold(corrected) != _fold(query):
                    search_q = corrected
                    with self._lock:
                        if self._generation == gen:
                            self._last_corrected_query = corrected
                    self._emit_audit("query_corrected", raw_query=query, corrected_query=corrected)
                    if not force_download:
                        cand_cached = self.library.find_cached(corrected)
                        if cand_cached is not None and (prefer_source != "youtube" or cand_cached.get("source") == "youtube"):
                            track = cand_cached

            if track is not None:
                self.library.mark_played(track["id"], query=query)
                self._emit_audit("cache_hit", query=query, track_id=track["id"], title=track.get("title"))
            else:
                if trigger == "voice":
                    # Immediate friendly spoken confirmation so user knows Loona got it during 6-8s download!
                    yt_fallback = self._notice_text(
                        "music_youtube_song",
                        ro="melodia de pe YouTube",
                        en="the YouTube song",
                    )
                    short_q = (search_q if not yt_direct else yt_fallback)[:48]
                    if prefer_source == "youtube" and not yt_direct:
                        self._announce_notice_async(
                            self._notice_text(
                                "music_searching_yt",
                                ro="Caut acum pe YouTube {query}.",
                                en="Searching YouTube for {query} now.",
                                query=short_q,
                            ),
                            expected_gen=gen,
                        )
                    else:
                        self._announce_notice_async(
                            self._notice_text(
                                "music_searching",
                                ro="Caut acum {query}.",
                                en="Searching for {query} now.",
                                query=short_q,
                            ),
                            expected_gen=gen,
                        )
                elif self.mcfg.get("play_chimes", True):
                    # Soft rising chime while searching/downloading from web app
                    self._play_pcm_oneshot(_build_chime_pcm([(440.0, 0.10), (587.33, 0.14)], amplitude=3200))
                if stop_ev.is_set() or self._generation != gen:
                    return
                with self._lock:
                    if self._generation != gen:
                        return
                    self._state = "downloading"
                # Cheerful attentive face while downloading so Loona never wanders off looking sad!
                self.dance.start_loading_reaction()
                t0 = time.time()
                dl_meta = self.downloader.search_and_download(search_q, prefer_source=prefer_source)
                if stop_ev.is_set() or self._generation != gen:
                    return
                track = self.library.upsert(dl_meta, query=query)
                if search_q != query:
                    self.library.mark_played(track["id"], query=search_q)
                self._emit_audit(
                    "downloaded",
                    query=query,
                    corrected_query=search_q if search_q != query else "",
                    track_id=track["id"],
                    title=track.get("title"),
                    source=track.get("source"),
                    bytes=track.get("bytes"),
                    duration_ms=int((time.time() - t0) * 1000),
                )

            if stop_ev.is_set() or self._generation != gen:
                return
            self._play_track_file(gen, track, stop_ev)
        except Exception as exc:
            with self._lock:
                if self._generation == gen:
                    self._state = "idle"
                    self._current_track = None
                    self._last_error = str(exc)
            try:
                self.dance.stop_session()
            except Exception:
                pass
            self._emit_audit("play_error", query=query, error=str(exc))
            if self.mcfg.get("announce_errors", True) and trigger == "voice":
                self._announce_notice_async(
                    self._notice_text(
                        "music_not_found",
                        ro="Îmi pare rău, nu am reușit să găsesc melodia {query}.",
                        en="Sorry, I couldn't find the song {query}.",
                        query=query,
                    )
                )

    def _play_radio_stream(self, gen: int, station: Dict[str, Any], stop_ev: threading.Event) -> None:
        """Stream live HTTP/HTTPS radio through local loopback relay -> ffmpeg -> loop2jack."""
        with self._lock:
            if self._generation != gen or stop_ev.is_set():
                return
            self._state = "playing"
            self._started_at = time.time()

        backend = self._resolve_backend()
        urls = [station["url"]] + list(station.get("fallback_urls") or [])
        relay: Optional[LocalHTTPRadioRelay] = None
        self.dance.start_session()
        if self._on_track_change:
            try:
                self._on_track_change({"event": "playing", "track": dict(self._current_track or {})})
            except Exception:
                pass
        try:
            if backend == "alsa_loop2jack":
                relay = LocalHTTPRadioRelay(urls, stop_ev)
                local_url = relay.start()
                with self._lock:
                    if self._generation != gen or stop_ev.is_set():
                        return
                    self._active_relay = relay
                self._stream_via_ffmpeg_aplay(gen, local_url, stop_ev)
            else:
                stop_ev.wait(timeout=float(self.mcfg.get("mock_play_seconds", 0.5)))
        except Exception as exc:
            with self._lock:
                if self._generation == gen:
                    self._last_error = (relay.last_error if relay is not None else "") or str(exc)
        finally:
            stop_ev.set()
            if relay is not None:
                relay.close()
            self.dance.stop_session()
            with self._lock:
                if self._generation == gen:
                    self._active_relay = None
                    if self._state == "playing":
                        self._last_stop_reason = "eof"
                    self._state = "idle"
                    self._is_radio = False
                    self._radio_station = None
                    self._current_track = None
                    self._started_at = 0.0
                    self._active_procs = []
            if self._on_track_change:
                try:
                    self._on_track_change({"event": "stopped", "track": None})
                except Exception:
                    pass

    def _play_saved_track(self, gen: int, track: Dict[str, Any], stop_ev: threading.Event) -> None:
        try:
            self._play_track_file(gen, track, stop_ev)
        except Exception as exc:
            with self._lock:
                if self._generation == gen:
                    self._last_error = str(exc)
            self._emit_audit("play_error", track_id=track["id"], error=str(exc))

    def _play_track_file(self, gen: int, track: Dict[str, Any], stop_ev: threading.Event) -> None:
        audio_path = pathlib.Path(track["path"])
        if not audio_path.exists():
            with self._lock:
                if self._generation == gen:
                    self._state = "idle"
                    self._last_error = f"Audio file missing: {audio_path}"
            return

        with self._lock:
            if self._generation != gen or stop_ev.is_set():
                return
            self._state = "playing"
            self._current_track = dict(track)
            self._started_at = time.time()

        backend = self._resolve_backend()
        self.stop_oneshot_audio()
        self._emit_audit("playing", track_id=track["id"], title=track.get("title"), backend=backend)
        self.dance.start_session()
        if self._on_track_change:
            try:
                self._on_track_change({"event": "playing", "track": dict(track)})
            except Exception:
                pass
        try:
            if backend == "alsa_loop2jack":
                self._stream_via_ffmpeg_aplay(gen, audio_path, stop_ev)
            elif backend == "afplay":
                self._play_via_afplay(gen, audio_path, stop_ev)
            else:
                # Mock backend (used in automated unit tests): simulate playback until stopped or 0.5s
                stop_ev.wait(timeout=float(self.mcfg.get("mock_play_seconds", 0.5)))
        finally:
            stop_ev.set()
            self.dance.stop_session()
            with self._lock:
                if self._generation == gen:
                    if self._state == "playing":
                        self._last_stop_reason = "eof"
                    self._state = "idle"
                    self._current_track = None
                    self._started_at = 0.0
                    self._active_procs = []
            if self._on_track_change:
                try:
                    self._on_track_change({"event": "stopped", "track": None})
                except Exception:
                    pass

    def _stream_via_ffmpeg_aplay(self, gen: int, audio_path: pathlib.Path, stop_ev: threading.Event) -> None:
        alsa_dev = str(self.mcfg.get("alsa_device", "loop2jack"))
        # NOTE: Loona's embedded ffmpeg lacks `pipe:` and `s16le` muxers;
        # `-acodec pcm_s16le -f wav file:/dev/stdout` is verified live on Loona!
        ff_cmd = [
            "ffmpeg",
            "-nostdin",
            "-y",
            "-v",
            "error",
            "-i",
            str(audio_path),
            "-vn",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-acodec",
            "pcm_s16le",
            "-f",
            "wav",
            "file:/dev/stdout",
        ]
        ap_cmd = [
            "aplay",
            "-D",
            alsa_dev,
            "-q",
            "-t",
            "raw",
            "-f",
            "S16_LE",
            "-r",
            "16000",
            "-c",
            "1",
        ]
        # Redirect stderr -> DEVNULL so noisy live radio streams or ALSA warnings
        # can NEVER fill the 64 KB kernel pipe buffer and deadlock ffmpeg/aplay!
        ff = subprocess.Popen(ff_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        ap = subprocess.Popen(ap_cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        with self._lock:
            if self._generation != gen or stop_ev.is_set():
                self._terminate_procs([ap, ff])
                return
            self._active_procs = [ap, ff]

        try:
            assert ff.stdout is not None and ap.stdin is not None
            # Skip WAV header dynamically up to the 'data' chunk (+4 bytes chunk size)
            hdr = bytearray()
            leftover: Optional[bytes] = None
            while len(hdr) < 4096 and not stop_ev.is_set():
                b = ff.stdout.read(64)
                if not b:
                    break
                hdr.extend(b)
                idx = hdr.find(b"data")
                if idx >= 0 and len(hdr) >= idx + 8:
                    leftover = bytes(hdr[idx + 8 :])
                    break
            if leftover is None:
                if stop_ev.is_set():
                    return
                raise RuntimeError("Nu am putut reda sunetul: fișierul sau postul nu trimite nimic ce se poate asculta")

            chunk_bytes = 3200  # 100 ms of 16kHz 16-bit mono PCM
            fade_chunks = 3
            chunk_idx = 0
            # Real-time RMS Auto-Leveler (AGC): lifts quiet YouTube tracks (-32 dBFS like Frozen/Moana)
            # cleanly up to full speaker loudness (-12.9 dBFS) while soft-limiting loud tracks without distortion!
            target_rms = 7400.0
            agc_gain = 1.0
            agc_seeded = False

            def write_pcm(buf: bytes) -> bool:
                nonlocal chunk_idx, agc_gain, agc_seeded
                if not buf:
                    return True
                # Ensure even byte count for 16-bit samples
                if len(buf) & 1:
                    buf = buf[:-1]
                if not buf:
                    return True

                raw_rms_norm = _pcm16_rms(buf)
                raw_rms = raw_rms_norm * 32768.0
                if raw_rms >= 220.0:
                    desired_agc = max(0.75, min(5.5, target_rms / raw_rms))
                    if not agc_seeded:
                        agc_gain = min(desired_agc, 3.8)
                        agc_seeded = True
                    elif desired_agc < agc_gain:
                        agc_gain += 0.35 * (desired_agc - agc_gain)  # fast anti-blast release
                    else:
                        agc_gain += 0.14 * (desired_agc - agc_gain)  # smooth lift on quiet passages

                vol = min(6.5, self._volume * agc_gain)
                if chunk_idx < fade_chunks:
                    vol *= float(chunk_idx + 1) / float(fade_chunks + 1)
                chunk_idx += 1

                # Smooth voice ducking: drop to 8% within ~200ms while user/Loona speaks, fade back gently!
                now_m = time.monotonic()
                is_ducked = now_m < self._duck_until
                if not is_ducked and self._voice_duck_active:
                    with self._lock:
                        if time.monotonic() >= self._duck_until and self._voice_duck_active:
                            self._voice_duck_active = False
                            resume_dance = True
                        else:
                            resume_dance = False
                    if resume_dance:
                        self.dance.resume_after_voice()
                target_duck = 0.08 if is_ducked else 1.0
                if self._duck_gain > target_duck:
                    self._duck_gain = max(target_duck, self._duck_gain - 0.45)
                elif self._duck_gain < target_duck:
                    self._duck_gain = min(target_duck, self._duck_gain + 0.18)
                vol *= self._duck_gain

                if not is_ducked:
                    self.dance.feed_pcm_energy(min(1.0, raw_rms_norm * agc_gain))
                if abs(vol - 1.0) > 0.01:
                    buf = _scale_pcm16(buf, vol)
                try:
                    ap.stdin.write(buf)
                    ap.stdin.flush()
                    return True
                except (BrokenPipeError, OSError):
                    return False

            if leftover and not stop_ev.is_set():
                if not write_pcm(leftover):
                    return

            while not stop_ev.is_set():
                data = ff.stdout.read(chunk_bytes)
                if not data:
                    break
                if not write_pcm(data):
                    break
        finally:
            try:
                if ap.stdin:
                    ap.stdin.close()
            except OSError:
                pass
            if stop_ev.is_set():
                self._terminate_procs([ap, ff])
            else:
                try:
                    ap.wait(timeout=3.0)
                except Exception:
                    pass
                self._terminate_procs([ap, ff])

    def _play_via_afplay(self, gen: int, audio_path: pathlib.Path, stop_ev: threading.Event) -> None:
        vol = str(round(min(1.0, self._volume), 2))
        proc = subprocess.Popen(
            ["afplay", "-v", vol, str(audio_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        with self._lock:
            if self._generation != gen or stop_ev.is_set():
                self._terminate_procs([proc])
                return
            self._active_procs = [proc]
        while not stop_ev.is_set():
            if proc.poll() is not None:
                break
            stop_ev.wait(timeout=0.1)
        self._terminate_procs([proc])

    def stop_oneshot_audio(self) -> bool:
        """Stop any currently playing TTS / story / walkie-talkie oneshot audio cleanly."""
        with self._oneshot_lock:
            p = self._oneshot_proc
            self._oneshot_proc = None
        if p is None:
            return False
        self._terminate_procs([p])
        return True

    def _play_pcm_oneshot(self, pcm_16k: bytes) -> None:
        if not pcm_16k:
            return
        backend = self._resolve_backend()
        if backend != "alsa_loop2jack":
            return
        alsa_dev = str(self.mcfg.get("alsa_device", "loop2jack"))
        # Dynamic timeout based on actual PCM length so long stories, news, & walkie clips never cut off at 8s!
        dur_sec = len(pcm_16k) / 32000.0
        timeout_s = max(12.0, dur_sec + 8.0)
        # Cancel any overlapping previous oneshot clip before starting the new one
        self.stop_oneshot_audio()
        p: Optional[subprocess.Popen] = None
        try:
            p = subprocess.Popen(
                ["aplay", "-D", alsa_dev, "-q", "-t", "raw", "-f", "S16_LE", "-r", "16000", "-c", "1"],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with self._oneshot_lock:
                self._oneshot_proc = p
            p.communicate(input=pcm_16k, timeout=timeout_s)
        except Exception:
            if p is not None:
                self._terminate_procs([p])
        finally:
            with self._oneshot_lock:
                if self._oneshot_proc is p:
                    self._oneshot_proc = None

    def speak_text(self, text: str, *, volume: Optional[float] = None, lang: Optional[str] = None) -> Dict[str, Any]:
        """Synthesize text via configured TTS provider and play aloud on Loona's speaker via loop2jack."""
        clean = (text or "").strip()
        if not clean:
            raise ValueError("empty speak text")
        if not self.tts_provider:
            raise RuntimeError("TTS provider not configured")
        escaped = clean.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        eff_lang = resolve_lang_code(lang or self._active_langs()[0], default="ro")
        bcp47 = get_language(eff_lang).bcp47
        ssml = (
            f"<speak version='1.0' xml:lang='{bcp47}'>"
            f"<voice name='ro-RO-AlinaNeural'>{escaped}</voice></speak>"
        ).encode("utf-8")
        # The provider speaks the configured language unless a sentence asks for something else
        asked = {"asked_lang": eff_lang} if eff_lang != "ro" else {}
        pcm, meta = self.tts_provider.synthesize_ssml(ssml, **asked)
        if not pcm:
            raise RuntimeError("TTS returned empty audio")
        vol = self._volume if volume is None else max(0.05, min(1.5, float(volume)))
        play_pcm = _scale_pcm16(pcm, vol) if len(pcm) >= 2 else pcm
        backend = self._resolve_backend()
        if backend == "alsa_loop2jack":
            if self.is_active():
                self.duck_for_voice(max(3.0, (len(pcm) / 32000.0) + 1.2), reason="speak")
            threading.Thread(target=self._play_pcm_oneshot, args=(play_pcm,), daemon=True).start()
        self._emit_audit("speak", text=clean[:180], pcm_bytes=len(pcm), backend=backend)
        return {"ok": True, "text": clean, "pcm_bytes": len(pcm), "backend": backend, "tts": meta}

    def _notice_text(self, key: str, *, ro: str, en: str, **kwargs: Any) -> str:
        eff_lang = resolve_lang_code(self._active_langs()[0], default="ro")
        if eff_lang == "ro":
            return ro.format(**kwargs) if kwargs else ro
        if eff_lang == "en":
            return en.format(**kwargs) if kwargs else en
        fb = en.format(**kwargs) if kwargs else en
        try:
            return get_locale_pack(eff_lang).msg(key, default=fb, **kwargs)
        except Exception:
            return fb

    def _announce_notice_async(
        self,
        text_ro: str,
        *,
        expected_gen: Optional[int] = None,
        lang: Optional[str] = None,
    ) -> None:
        if not self.tts_provider or self._resolve_backend() != "alsa_loop2jack":
            return
        eff_lang = resolve_lang_code(lang or self._active_langs()[0], default="ro")
        bcp47 = get_language(eff_lang).bcp47

        def _run():
            try:
                escaped = (text_ro or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                ssml = (
                    f"<speak version='1.0' xml:lang='{bcp47}'>"
                    f"<voice name='ro-RO-AlinaNeural'>{escaped}</voice></speak>"
                ).encode("utf-8")
                asked = {"asked_lang": eff_lang} if eff_lang != "ro" else {}
                pcm, _ = self.tts_provider.synthesize_ssml(ssml, **asked)
                if expected_gen is not None:
                    with self._lock:
                        if self._generation != expected_gen or self._state == "playing":
                            return
                if pcm:
                    vol = self._volume
                    if abs(vol - 1.0) > 0.02 and len(pcm) >= 2:
                        pcm = _scale_pcm16(pcm, vol)
                    self._play_pcm_oneshot(pcm)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()
