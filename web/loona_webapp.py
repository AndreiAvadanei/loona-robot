#!/usr/bin/env python3
"""``loona-webapp`` — Native Mobile-First Web Control & Diagnostics Studio for ``loona-hald``.

How it works:
  - Direct Unix-socket IPC to ``loona-hald`` (<1 ms motors/LEDs/display/audio/sensors),
    ``loona-perceptiond`` (vision/nav/ToF/netns telemetry), and ``loona-intentd``
    (Romanian AI chat, TTS, proactive autonomy, ConversationMemory).
  - Live Server-Sent Events (``/api/events``) pushing real-time robot state & sensor
    events to all connected browsers.
  - Native 320x240 NV12 Screen Studio (``screen_renderer.py`` -> ``show_screen_nv12``).
  - HTTPS with the robot's own certificate (``local_tls.py``), which phones need for the microphone.
  - Unified 2-day rotating Log Explorer & 1-click ZIP Diagnostics Exporter across all
    4 daemons (``hald``, ``perceptiond``, ``intentd``, ``webapp``).
"""
from __future__ import annotations

import argparse
import array
import base64
import collections
import datetime
import gzip
import hashlib
import hmac
import http.server
import io
import ipaddress
import json
import math
import os
import pathlib
import queue
import re
import secrets
import shutil
import signal
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import wave
from socketserver import ThreadingMixIn
from typing import Any, Deque, Dict, List, Optional, Tuple

_WEB_DIR = pathlib.Path(__file__).resolve().parent
_HAL_DIR = _WEB_DIR.parent
if str(_HAL_DIR) not in sys.path:
    sys.path.insert(0, str(_HAL_DIR))

from intent.hald_client import HaldClient, PerceptionClient  # noqa: E402
from intent.intent_mapper import (  # noqa: E402
    MODE_ACCOMPANY,
    MODE_BULLFIGHT,
    MODE_CHARGE_FG,
    MODE_DANCE,
    MODE_FACE,
    MODE_FISH_GAME,
    MODE_GAMEBALL,
    MODE_GROUND,
    MODE_GUARD,
    MODE_LASER,
    MODE_QUIET,
    MODE_SHELL_GAME,
    MODE_SLAP_HAND,
    MODE_SLEEP,
    MODE_SLOT_GAME,
    MODE_STICKY,
    MODE_WHACK_MOLE,
    STATE_DANCE_SHOW,
    STATE_VOICE_STANDBY,
    VERIFIED_MATERIAL_DB_EVENTS,
)
from intent.loona_intentd import load_secrets_env_quiet  # noqa: E402
from logging_util import (  # noqa: E402
    DEFAULT_MAX_AGE_SECONDS,
    RotatingFileLog,
    build_diagnostics_zip,
    default_log_dir,
    list_log_files,
    prune_all_logs,
    query_logs,
)
from loona_core import choreography, extra_acts  # noqa: E402
from loona_core.config import CONFIG_FILE, DEFAULT_INTENT_DB, SECRETS_FILE, load_config  # noqa: E402
from loona_core.family_store import FACE_ROLES, parse_face_call_cfg_data  # noqa: E402
from loona_core.fmp4_muxer import Fmp4Muxer, iter_h264_socket_packets  # noqa: E402
from loona_core.json_store import save_json  # noqa: E402
from loona_core.languages import (  # noqa: E402
    FULL_PACK_LANGUAGES,
    LANG_ALIASES,
    LANGUAGE_REGISTRY,
    LanguageSettingsStore,
    get_language,
    list_languages,
    resolve_lang_code,
)
from loona_core.providers.chat_gemini import GeminiChatProvider  # noqa: E402
from loona_core.providers.weather import LocationNotSet, WeatherProvider  # noqa: E402
from loona_core.spatial.recorder import SpatialRecorder  # noqa: E402
from loona_core.text_lang import text_lang  # noqa: E402
from loona_core.wake_phonemes import (  # noqa: E402
    MAX_TH1520_PAYLOAD_BYTES,
    VALID_TH1520_PHONEMES,
    compose_wake_phrases,
    estimate_payload_bytes,
    text_to_th1520_phonemes,
    validate_phonemes,
)
from loona_core.wifi_manager import WifiManager  # noqa: E402
from web import local_tls  # noqa: E402
from web.screen_renderer import (  # noqa: E402
    convert_image_to_nv12,
    render_clock_card,
    render_message_card,
    render_system_card,
    render_weather_card,
    render_wifi_ap_card,
    write_nv12_atomic,
)


_MODE_META: List[Dict[str, Any]] = [
    {"id": MODE_GROUND, "name": "Autonom (GROUND)", "name_en": "Autonomous", "icon": "🤖", "group": "core"},
    {"id": MODE_FACE, "name": "Interacțiune (FACE)", "name_en": "Face to face", "icon": "👀", "group": "core"},
    {"id": MODE_DANCE, "name": "Dans", "name_en": "Dance", "icon": "💃", "group": "fun"},
    {"id": MODE_ACCOMPANY, "name": "Însoțire", "name_en": "Keep me company", "icon": "🐾", "group": "fun"},
    {"id": MODE_GUARD, "name": "Pază (Guard)", "name_en": "Guard", "icon": "🛡️", "group": "fun"},
    {"id": MODE_QUIET, "name": "Caută stația în liniște", "name_en": "Look for the dock quietly", "icon": "🤫", "group": "core"},
    {"id": MODE_SLEEP, "name": "Somn (Sleep)", "name_en": "Sleep", "icon": "🌙", "group": "power"},
    {"id": MODE_CHARGE_FG, "name": "Încărcare", "name_en": "Charging", "icon": "🔋", "group": "power"},
    {"id": MODE_GAMEBALL, "name": "Joc Minge", "name_en": "Ball game", "icon": "⚽", "group": "game"},
    {"id": MODE_BULLFIGHT, "name": "Coridă (Taur)", "name_en": "Bullfight", "icon": "🐂", "group": "game"},
    {"id": MODE_SLAP_HAND, "name": "Bate Palma", "name_en": "High five", "icon": "🖐️", "group": "game"},
    {"id": MODE_LASER, "name": "Vânătoare Laser", "name_en": "Laser chase", "icon": "🔴", "group": "game"},
    {"id": MODE_SHELL_GAME, "name": "Alba-Neagra", "name_en": "Shell game", "icon": "🥤", "group": "game"},
    {"id": MODE_WHACK_MOLE, "name": "Prinde Cârtița", "name_en": "Whack-a-mole", "icon": "🐹", "group": "game"},
    {"id": MODE_FISH_GAME, "name": "Pescuit", "name_en": "Fishing", "icon": "🎣", "group": "game"},
    {"id": MODE_SLOT_GAME, "name": "Jackpot", "name_en": "Jackpot", "icon": "🎰", "group": "game"},
    {"id": MODE_STICKY, "name": "Lipicioasă", "name_en": "Sticky", "icon": "🧲", "group": "fun"},
]

_FALLBACK_INTENTS: List[Dict[str, Any]] = [
    {"intent": "Cat", "label": "Pisică", "label_en": "Cat", "category": "Animale", "category_en": "Animals", "icon": "🐱", "event_code": 43001},
    {"intent": "Dog", "label": "Câine", "label_en": "Dog", "category": "Animale", "category_en": "Animals", "icon": "🐶", "event_code": 43002},
    {"intent": "ActCute", "label": "Fă-te drăguță", "label_en": "Act cute", "category": "Trucuri", "category_en": "Tricks", "icon": "🥺", "event_code": 47019},
    {"intent": "Welcome", "label": "Salută", "label_en": "Welcome", "category": "Trucuri", "category_en": "Tricks", "icon": "👋", "event_code": 47014},
    {"intent": "Introduce", "label": "Prezintă-te", "label_en": "Introduce yourself", "category": "Trucuri", "category_en": "Tricks", "icon": "✨", "event_code": 47024},
    {"intent": "RightHand", "label": "Ridică lăbuța", "label_en": "Hand up", "category": "Trucuri", "category_en": "Tricks", "icon": "🐾", "event_code": 40029},
    {"intent": "ComeForward", "label": "Vino aici", "label_en": "Come here", "category": "Mișcări", "category_en": "Moves", "icon": "⬆️", "event_code": 40014},
    {"intent": "BackUp", "label": "Dă înapoi", "label_en": "Back up", "category": "Mișcări", "category_en": "Moves", "icon": "⬇️", "event_code": 40015},
    {"intent": "TurnLeft", "label": "La stânga", "label_en": "Turn left", "category": "Mișcări", "category_en": "Moves", "icon": "⬅️", "event_code": 40016},
    {"intent": "TurnRight", "label": "La dreapta", "label_en": "Turn right", "category": "Mișcări", "category_en": "Moves", "icon": "➡️", "event_code": 40017},
    {"intent": "TurnAround", "label": "Învârte-te", "label_en": "Spin around", "category": "Mișcări", "category_en": "Moves", "icon": "🔄", "event_code": 40023},
    {"intent": "Follow", "label": "Urmează-mă", "label_en": "Follow me", "category": "Mișcări", "category_en": "Moves", "icon": "🏃", "event_code": 41002},
    {"intent": "Show", "label": "Spectacol", "label_en": "Show", "category": "Show", "category_en": "Show", "icon": "🎭", "event_code": 45001},
    {"intent": "Sing", "label": "Cântă", "label_en": "Sing", "category": "Show", "category_en": "Show", "icon": "🎤", "event_code": 45002},
    {"intent": "BBOX", "label": "Beatbox", "label_en": "Beatbox", "category": "Show", "category_en": "Show", "icon": "🥁", "event_code": 45003},
    {"intent": "Pirate", "label": "Pirat", "label_en": "Pirate", "category": "Show", "category_en": "Show", "icon": "🏴‍☠️", "event_code": 45004},
    {"intent": "Cowboy", "label": "Cowboy", "label_en": "Cowboy", "category": "Show", "category_en": "Show", "icon": "🤠", "event_code": 45005},
    {"intent": "Snow", "label": "Zăpadă", "label_en": "Snow", "category": "Magie", "category_en": "Magic", "icon": "❄️", "event_code": 42002},
    {"intent": "Earthquake", "label": "Cutremur", "label_en": "Earthquake", "category": "Magie", "category_en": "Magic", "icon": "🌋", "event_code": 42010},
    {"intent": "Immobility", "label": "Îngheață", "label_en": "Freeze", "category": "Magie", "category_en": "Magic", "icon": "🪄", "event_code": 42021},
    {"intent": "GoToCharge", "label": "La încărcat", "label_en": "Go charge", "category": "Sistem", "category_en": "System", "icon": "🔌", "event_code": 40004},
    {"intent": "Sleep", "label": "Culcare", "label_en": "Sleep", "category": "Sistem", "category_en": "System", "icon": "💤", "event_code": 40012},
]

_MANIFEST_JSON = json.dumps(
    {
        "name": "Loona",
        "short_name": "Loona",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#bdf2d5",
        "theme_color": "#bdf2d5",
        "icons": [{"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"}],
    },
    ensure_ascii=False,
).encode("utf-8")

_CAM_LIVE = "/tmp/loona_cam_live.jpg"
_CAM_H264_SOCK = "/tmp/loona_cam_h264.sock"
_SUPERVISOR_STATUS_FILE = "/tmp/loona_supervisor.json"
_I18N_CODE_RE = re.compile(r"^[a-z]{2,3}(?:-[a-z]{2})?$")
_MODEL_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
_TINYASR_CATALOG_PATH = _HAL_DIR / "loona_core" / "data" / "tinyasr_catalog.json"
_CAPTIVE_PROBE_PATHS = {
    "/generate_204",
    "/gen_204",
    "/hotspot-detect.html",
    "/library/test/success.html",
    "/connecttest.txt",
    "/ncsi.txt",
    "/redirect",
}

_ICON_SVG = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
    b'<rect width="128" height="128" fill="#bdf2d5"/>'
    b'<rect x="18" y="33" width="92" height="62" rx="24" fill="#0b1210"/>'
    b'<rect x="40" y="48" width="16" height="32" rx="8" fill="#00e5ff"/>'
    b'<rect x="72" y="48" width="16" height="32" rx="8" fill="#00e5ff"/>'
    b"</svg>"
)


_FACE_PACKS_META: List[Dict[str, Any]] = [
    {"id": "cyber_visor", "name": "Cyber Visor", "desc": "Ochi teșiți futuriști, contur neon, scanlines și colțuri HUD", "desc_en": "Slanted futuristic eyes, neon outline, scanlines and HUD corners", "badge": "Sci-Fi"},
    {"id": "kawaii_star", "name": "Kawaii Starlight", "desc": "Ochi lucioși anime, steluțe ✦ sclipitoare și obrăjori roz", "desc_en": "Glossy anime eyes, twinkling stars ✦ and pink cheeks", "badge": "Cute"},
    {"id": "neon_fox", "name": "Neon Fox", "desc": "Ochi oblici de vulpe, pupilă verticală vie și mustăți neon", "desc_en": "Slanted fox eyes, a lively vertical pupil and neon whiskers", "badge": "Foxy"},
    {"id": "pixel_arcade", "name": "Pixel Arcade", "desc": "Matrice LED retro cu puncte luminoase și particule pixel", "desc_en": "Retro LED matrix with glowing dots and pixel particles", "badge": "Retro"},
    {"id": "super_kitty", "name": "Super Pisicuțe", "name_en": "Super Kitties", "desc": "Ochi de pisicuță eroină, urechiușe luminoase, botic :3 și lăbuțe", "desc_en": "Hero kitty eyes, glowing ears, a :3 snout and little paws", "badge": "Copii", "badge_en": "Kids"},
    {"id": "spider_hero", "name": "Păienjenel & Spin", "name_en": "Spidey & Spin", "desc": "Lentile albe de super-erou, ramă comic-book și pânze electrice", "desc_en": "White superhero lenses, comic-book frame and electric webs", "badge": "Copii", "badge_en": "Kids"},
    {"id": "classic", "name": "Clasic+", "name_en": "Classic+", "desc": "Forma originală Loona cu culoarea și efectele alese", "desc_en": "Loona's original look with the color and effects you pick", "badge": "Stock"},
]

_FACE_PALETTES_META: List[Dict[str, Any]] = [
    {"id": "turquoise", "name": "Albastru Turcoaz", "name_en": "Turquoise", "hex": "#00E5FF", "hex2": "#14F1D9"},
    {"id": "crimson", "name": "Roșu Eroic", "name_en": "Heroic red", "hex": "#FF2442", "hex2": "#FF707E"},
    {"id": "violet", "name": "Nebulă Violet", "name_en": "Violet nebula", "hex": "#8B5CF6", "hex2": "#C4A1FF"},
    {"id": "sakura", "name": "Roz Sakura", "name_en": "Sakura pink", "hex": "#FF5C9D", "hex2": "#FF9EC4"},
    {"id": "emerald", "name": "Aurora Smarald", "name_en": "Emerald aurora", "hex": "#10E88A", "hex2": "#6BFFB8"},
    {"id": "solar", "name": "Auriu Solar", "name_en": "Solar gold", "hex": "#FFB81F", "hex2": "#FFE066"},
    {"id": "rainbow", "name": "Aurora Dinamică", "name_en": "Moving aurora", "hex": "#00E5FF", "hex2": "#F43F5E", "rainbow": True},
    {"id": "original", "name": "Original", "hex": "#F5A623", "hex2": "#FFD166"},
]

_FACE_MODES_META: List[Dict[str, Any]] = [
    {"id": "auto", "name": "Reacții", "name_en": "Reactions", "desc": "Reacționează la mângâieri, voce, muzică, jocuri și încărcare", "desc_en": "Reacts to petting, voice, music, games and charging"},
    {"id": "auto_shuffle", "name": "Reacții + variații", "name_en": "Reactions + surprises", "desc": "Triggere live + variație automată din când în când", "desc_en": "Live reactions plus a change of look now and then"},
    {"id": "shuffle", "name": "Variații periodice", "name_en": "Regular surprises", "desc": "Schimbă automat stilul și culoarea la câteva minute", "desc_en": "Changes style and color by itself every few minutes"},
    {"id": "fixed", "name": "Fix", "name_en": "Fixed", "desc": "Păstrează mereu pack-ul și culoarea alese de tine", "desc_en": "Always keeps the style and color you picked"},
]


_FACE_ROLES: List[Dict[str, Any]] = FACE_ROLES


def _detect_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.3)
        try:
            s.connect(("8.8.8.8", 80))
            return str(s.getsockname()[0])
        finally:
            s.close()
    except OSError:
        return "127.0.0.1"


_OFFLINE = {"reason": "offline", "error": "Loona nu răspunde acum. Poate tocmai repornește.",
            "error_en": "Loona isn't answering right now. She may be restarting."}
_SLOW = {"reason": "timeout", "error": "Loona răspunde greu acum. Mai încearcă o dată.",
         "error_en": "Loona is slow to answer right now. Please try again."}


_COMPOSE_ERRORS = {
    "empty_prompt": ("Scrie întâi ce ai vrea să facă Loona", "First write what Loona should do"),
    "offline_mode_active": ("Loona e în modul Offline, iar ideile vin de pe internet. Pornește de la un exemplu sau adaugă pași cu mâna.",
                            "Loona is in Offline mode and ideas come from the internet. Start from an example or add steps by hand."),
    "ai_unavailable": ("Nu am putut întreba AI-ul acum. Încearcă din nou peste puțin.", "The AI could not be reached. Try again in a moment."),
    "ai_bad_answer": ("AI-ul a răspuns ceva ce Loona nu poate face. Încearcă din nou sau descrie altfel.",
                      "The AI answered with something Loona cannot do. Try again or describe it differently."),
}


def _studio_facts() -> Dict[str, Any]:
    """What the choreography editor needs to know: limits, speeds, tricks and examples, all from one place."""
    ch = choreography
    return {
        "limits": ch.LIMITS, "max_steps": ch.MAX_STEPS, "examples": ch.default_macros(),
        "busy": {**{k: sorted(v) for k, v in ch._BUSY.items()}, **{f"gesture:{k}": sorted(v) for k, v in ch._GESTURE_BUSY.items()}},
        "speeds": {"drive": ch.DRIVE_MPS, "turn": ch.TURN_RADPS, "gesture": ch.GESTURE_MS, "drive_acc": ch.DRIVE_ACC, "turn_acc": ch.TURN_ACC},
        "tricks": [{"name": n, **{k: v for k, v in t.items() if k != "event"}} for n, t in ch.TRICKS.items()],
    }


class ApiError(Exception):
    """A refusal the person in front of the page should be able to read, in either language."""

    def __init__(self, status: int, reason: str, ro: str, en: str):
        super().__init__(ro)
        self.status = int(status)
        self.reason = reason
        self.ro = ro
        self.en = en

    def as_dict(self) -> Dict[str, Any]:
        return {"ok": False, "reason": self.reason, "error": self.ro, "error_en": self.en}


def _unix_rpc(sock_path: str, payload: Dict[str, Any], timeout: float = 3.0) -> Dict[str, Any]:
    """One request, one reply line. ``timeout`` bounds the whole exchange, not each read."""
    deadline = time.monotonic() + timeout
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall((json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8"))
        chunks: List[bytes] = []
        size = 0
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"IPC '{payload.get('cmd')}' timed out after {timeout:.1f}s")
            s.settimeout(left)
            chunk = s.recv(262144)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
            if b"\n" in chunk:
                break
            if size > 12 * 1024 * 1024:
                raise RuntimeError("IPC reply exceeded 12 MiB")
        if not size:
            raise ConnectionError("empty IPC reply")
        rep = json.loads(b"".join(chunks).split(b"\n", 1)[0].decode("utf-8", "replace"))
        if not isinstance(rep, dict):
            raise ConnectionError("unexpected IPC reply")
        return rep
    finally:
        try:
            s.close()
        except OSError:
            pass


def _finite(obj: Any) -> Any:
    """NaN and infinity are not JSON: a browser refuses the whole reply because of one of them."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _finite(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_finite(v) for v in obj]
    return obj


def _is_home_name(host: str) -> bool:
    """An address, or a name only the home network gives. A public name in Host means that some web site has pointed its
    own name at the robot, to be let in as if it were our page (DNS rebinding)."""
    name = host.rstrip(".").lower()
    if not name:
        return False
    if "." not in name:
        return True
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        return name.endswith((".local", ".localhost", ".lan", ".home", ".home.arpa", ".internal"))


def _to_json(obj: Any) -> bytes:
    try:
        return json.dumps(obj, ensure_ascii=False, allow_nan=False).encode("utf-8", "replace")
    except ValueError:
        return json.dumps(_finite(obj), ensure_ascii=False).encode("utf-8", "replace")


def _decode_walkie_to_pcm16_16k(raw_audio: bytes, ext: str = "wav", chirp: bool = True) -> bytes:
    """Decode WAV/WebM/MP3/OGG browser audio to 16 kHz mono signed 16-bit LE PCM."""
    if not raw_audio:
        raise ValueError("empty audio payload")
    clean_ext = "".join(ch for ch in str(ext or "").lower().strip() if ch.isascii() and ch.isalnum())[:8]
    pcm = b""

    # Fast pure-Python path for RIFF WAV
    if clean_ext == "wav" or raw_audio[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(raw_audio), "rb") as wf:
                ch = wf.getnchannels()
                sw = wf.getsampwidth()
                sr = wf.getframerate()
                if not 8000 <= sr <= 192000:  # a made-up rate would ask for gigabytes
                    raise ValueError(f"unsupported sample rate {sr}")
                frames = wf.readframes(wf.getnframes())
            if sw == 2 and frames:
                samples = array.array("h")
                samples.frombytes(frames)
                if ch == 2:
                    mono = array.array("h", ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2)))
                elif ch == 1:
                    mono = samples
                else:
                    mono = array.array("h", (samples[i] for i in range(0, len(samples), ch)))
                if sr == 16000:
                    pcm = mono.tobytes()
                elif sr > 0 and len(mono) > 0:
                    # Simple linear interpolation resample to 16 kHz
                    out_len = max(1, int(round(len(mono) * 16000.0 / float(sr))))
                    ratio = float(len(mono) - 1) / float(max(1, out_len - 1))
                    out = array.array("h", [0] * out_len)
                    n_in = len(mono)
                    for i in range(out_len):
                        pos = i * ratio
                        idx = int(pos)
                        frac = pos - idx
                        s0 = mono[idx]
                        s1 = mono[idx + 1] if (idx + 1) < n_in else s0
                        out[i] = int(s0 + (s1 - s0) * frac)
                    pcm = out.tobytes()
        except Exception:
            pcm = b""

    # Fallback via embedded ffmpeg for compressed formats (webm/ogg/mp3/m4a)
    if not pcm:
        ff = shutil.which("ffmpeg")
        if not ff:
            raise RuntimeError(f"Cannot decode .{clean_ext} without ffmpeg (send 16-bit WAV)")
        with tempfile.TemporaryDirectory(prefix="loona_wt_") as td:
            src = pathlib.Path(td) / f"in.{clean_ext or 'bin'}"
            dst = pathlib.Path(td) / "out.wav"
            src.write_bytes(raw_audio)
            p = subprocess.run(
                [ff, "-nostdin", "-y", "-v", "error", "-i", str(src), "-vn", "-ar", "16000", "-ac", "1", "-acodec", "pcm_s16le", "-f", "wav", str(dst)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=15.0,
            )
            if p.returncode != 0 or not dst.exists():
                err = p.stderr.decode("utf-8", "replace")[:160].strip()
                raise RuntimeError(f"ffmpeg decode failed: {err}")
            with wave.open(str(dst), "rb") as wf:
                pcm = wf.readframes(wf.getnframes())

    if len(pcm) < 64:
        raise RuntimeError("decoded audio too short")

    if chirp:
        # Short crisp walkie-talkie squelch chirp (880 Hz -> 1175 Hz, 90 ms total)
        chirp_arr = array.array("h")
        for freq, dur in ((880.0, 0.045), (1174.66, 0.045)):
            n = int(16000 * dur)
            for i in range(n):
                env = min(1.0, i / 48.0, (n - i) / 48.0)
                chirp_arr.append(int(math.sin(2.0 * math.pi * freq * i / 16000.0) * 2800.0 * env))
        pcm = chirp_arr.tobytes() + pcm
    return pcm


class _ThreadedHTTPServer(ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64


class _ThreadedHTTPSServer(_ThreadedHTTPServer):
    def __init__(self, server_address, handler_cls, ssl_ctx: ssl.SSLContext):
        super().__init__(server_address, handler_cls)
        # The handshake happens in the thread of each connection, not in accept(): one phone that
        # connects and says nothing must not lock everybody else out
        self.socket = ssl_ctx.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)


class LoonaWebApp:
    """Native HTTP/SSE Control & Diagnostics Server backed directly by ``loona-hald``."""

    def __init__(
        self,
        *,
        host: str = "0.0.0.0",
        port: int = 8095,
        https_port: int = 0,
        hald_socket: str = "/tmp/loona_hald.sock",
        perc_socket: str = "/tmp/loona_perceptiond.sock",
        intent_socket: str = "/tmp/loona_intentd.sock",
        log_dir: Optional[pathlib.Path] = None,
        config_path: Optional[str] = None,
        secrets_path: Optional[str] = None,
        face_cfg_path: str = "/userdata/MII/config/face_call_cfg",
        face_db_path: str = "/userdata/MII/config/LoonaFaceID_v0.0.1.db",
        gallery_dir: Optional[str] = None,
        wifi_distribute_path: Optional[str] = None,
        wifi_ap_cfg_path: Optional[str] = None,
        supervisor_status_path: str = _SUPERVISOR_STATUS_FILE,
        mock_providers: bool = False,
    ):
        self.host = host
        self.port = int(port)
        self.https_port = int(https_port)
        self.hald_socket = hald_socket
        self.perc_socket = perc_socket
        self.intent_socket = intent_socket
        self.face_cfg_path = pathlib.Path(face_cfg_path)
        self.face_db_path = pathlib.Path(face_db_path)
        self._explicit_gallery_dir = pathlib.Path(gallery_dir) if gallery_dir else None
        self.mock_providers = bool(mock_providers)
        self.started_at = time.time()
        self._lan_ip = _detect_lan_ip()
        self._lan_ip_at = time.monotonic()

        self.log_dir = pathlib.Path(log_dir) if log_dir else default_log_dir()
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.logger = RotatingFileLog(
            self.log_dir,
            "webapp.log",
            max_bytes=2 * 1024 * 1024,
            max_backups=5,
            max_age_seconds=DEFAULT_MAX_AGE_SECONDS,
            mirror_stderr=True,
        )

        # Quietly load API keys if present (for web search / weather / optional auth token)
        if not mock_providers:
            load_secrets_env_quiet(pathlib.Path(secrets_path) if secrets_path else SECRETS_FILE)
        self.auth_token = os.environ.get("LOONA_CONTROL_TOKEN", "").strip()

        # Weather and web search are answered here; music, stories and live voice belong to intentd
        cfg_file = pathlib.Path(config_path) if config_path else CONFIG_FILE
        self._cfg = load_config(str(cfg_file) if cfg_file.exists() else None, create_dirs=False)
        self._weather: Any = None if mock_providers else WeatherProvider(self._cfg)
        self._search_chat: Any = None if mock_providers else GeminiChatProvider(self._cfg)

        # Full categorized catalog with verified material.db codes
        self._catalog_intents = self._load_intent_catalog()

        # Direct HAL + Perception clients & live SSE event bus
        self._sse_lock = threading.Lock()
        self._sse_clients: List[queue.Queue] = []
        self._recent_events: Deque[Tuple[int, Dict[str, Any]]] = collections.deque(maxlen=80)
        self._event_no = 0
        self._boot_id = secrets.token_hex(4)
        self.hald = HaldClient(hald_socket, log_cb=self.logger.log)
        self.hald.add_event_listener(self._on_hald_event)
        self.perc = PerceptionClient(perc_socket)
        self._face_lock = threading.Lock()
        self._cam_stream_lock = threading.Lock()
        self._cam_viewers: Dict[int, Tuple[int, int]] = {}
        self._cam_viewer_no = 0
        self._cam_since = 0.0
        self._h264_lock = threading.Lock()
        self._h264_viewers: Dict[int, Tuple[str, int]] = {}
        self._h264_viewer_no = 0
        self._h264_sock_path = _CAM_H264_SOCK
        self._supervisor_status_path = pathlib.Path(supervisor_status_path)
        wifi_kw: Dict[str, Any] = {"web_port": self.port, "mock_mode": self.mock_providers}
        if self.mock_providers:
            wdir = self.log_dir / "wifi_mock"
            wdir.mkdir(parents=True, exist_ok=True)
            wifi_kw["distribute_path"] = pathlib.Path(wifi_distribute_path) if wifi_distribute_path else (wdir / "distribute.json")
            wifi_kw["ap_config_path"] = pathlib.Path(wifi_ap_cfg_path) if wifi_ap_cfg_path else (wdir / "wifi_ap.json")
            wifi_kw["wpa_conf_path"] = wdir / "wpa_supplicant.conf"
            wifi_kw["hostapd_conf_path"] = wdir / "hostapd.conf"
            wifi_kw["udhcpd_conf_path"] = wdir / "udhcpd.conf"
            wifi_kw["ap_state_path"] = wdir / "wifi_ap_state.json"
        else:
            if wifi_distribute_path:
                wifi_kw["distribute_path"] = pathlib.Path(wifi_distribute_path)
            if wifi_ap_cfg_path:
                wifi_kw["ap_config_path"] = pathlib.Path(wifi_ap_cfg_path)
        self.wifi = WifiManager(**wifi_kw)
        self._enroll_lock = threading.Lock()
        self._page_lock = threading.Lock()
        self._page: Tuple[Any, bytes, bytes, str] = (None, b"", b"", "")
        self._i18n_cache: Dict[str, Tuple[Any, bytes, bytes]] = {}
        self._last_intent: Tuple[float, Dict[str, Any]] = (0.0, {})
        lang_state_dir = (self.log_dir / "lang_mock") if self.mock_providers else self._cfg.state_dir
        self._lang_store = LanguageSettingsStore(
            lang_state_dir,
            config_default=str((self._cfg.language or {}).get("default") or "ro"),
        )

        # Deadman motor safety watchdog (auto-stop wheels if joystick goes silent > 1.5 s)
        self._drive_lock = threading.Lock()
        self._drive_active = False
        self._drive_deadline = 0.0
        self._drive_seq: Dict[str, float] = {}
        self._stop_ev = threading.Event()
        self._watchdog_thr: Optional[threading.Thread] = None

        # Screen studio state + latest 320x240 BMP preview bytes
        self._screen_lock = threading.Lock()
        self._screen_push_lock = threading.Lock()
        self._screen_mode = "native"
        self._screen_meta: Dict[str, Any] = {"mode": "native", "updated_at": 0.0}
        _, init_bmp = render_message_card("LOONA", "Ecran pregatit", theme="cyan")
        self._screen_bmp: bytes = init_bmp

        self._httpd: Optional[_ThreadedHTTPServer] = None
        self._httpsd: Optional[_ThreadedHTTPSServer] = None
        self._http_thr: Optional[threading.Thread] = None
        self._https_thr: Optional[threading.Thread] = None

    def auth_cookie(self) -> str:
        """What the browser keeps after a correct access code: proves it was known, without holding it."""
        return hmac.new(self.auth_token.encode("utf-8"), b"loona-web", hashlib.sha256).hexdigest()

    @property
    def lan_ip(self) -> str:
        """Looked up again now and then: at boot the Wi-Fi is often not up yet."""
        now = time.monotonic()
        if now - self._lan_ip_at > (5.0 if self._lan_ip == "127.0.0.1" else 60.0):
            self._lan_ip_at = now
            self._lan_ip = _detect_lan_ip()
        return self._lan_ip

    @staticmethod
    def text_lang(text: str, page_lang: Any) -> str:
        """Language to answer in: the one the text is written in, else the page's; Romanian for older clients."""
        if not page_lang:
            return "ro"
        norm_page = resolve_lang_code(page_lang, default="ro")
        detected = text_lang(text, default=norm_page)
        if detected == "ro" and norm_page not in ("ro", "en") and not re.search(r"[ăâîșşțţ]", str(text or "").lower()):
            return norm_page
        return resolve_lang_code(detected, default=norm_page)

    @staticmethod
    def _validate_supported_lang(raw: Any) -> str:
        s = str(raw or "").strip().lower()
        if not s:
            return ""
        if s in LANGUAGE_REGISTRY:
            return s
        if s in LANG_ALIASES:
            return LANG_ALIASES[s]
        base = s.replace("_", "-").split("-", 1)[0]
        if base in LANGUAGE_REGISTRY:
            return base
        if base in LANG_ALIASES:
            return LANG_ALIASES[base]
        return ""

    @classmethod
    def _clean_opt_lang(cls, raw: Any) -> Optional[str]:
        if raw is None:
            return None
        return cls._validate_supported_lang(raw) or None

    def _available_ui_languages(self) -> List[str]:
        i18n_dir = _WEB_DIR / "static" / "i18n"
        if not i18n_dir.is_dir():
            return ["en", "ro"]
        found = sorted(p.stem for p in i18n_dir.glob("*.json") if p.is_file() and _I18N_CODE_RE.fullmatch(p.stem))
        return found or ["en", "ro"]

    def _read_i18n_pack(self, code: str) -> Optional[Tuple[bytes, bytes]]:
        i18n_root = (_WEB_DIR / "static" / "i18n").resolve()
        fpath = (i18n_root / f"{code}.json").resolve()
        if fpath.parent != i18n_root or not fpath.is_file():
            return None
        st = fpath.stat()
        key = (st.st_mtime_ns, st.st_size)
        with self._page_lock:
            cached = self._i18n_cache.get(code)
            if cached and cached[0] == key:
                return cached[1], cached[2]
            raw = fpath.read_bytes()
            packed = gzip.compress(raw, 5, mtime=0)
            self._i18n_cache[code] = (key, raw, packed)
            return raw, packed

    def _normalize_language_payload(self, src: Dict[str, Any], *, fallback: bool = False) -> Dict[str, Any]:
        inner = src.get("language") if isinstance(src.get("language"), dict) else src
        dl = resolve_lang_code(inner.get("default_language") or self._lang_store.default_language, default="ro")
        prof = get_language(dl)
        secs = list(inner.get("secondary_languages") or [])
        ui_raw = str(inner.get("ui_language") or "auto").strip().lower()
        eff_ui = str(inner.get("effective_ui_language") or (dl if ui_raw == "auto" else resolve_lang_code(ui_raw, default=dl)))
        if not get_language(eff_ui).has_full_pack:
            eff_ui = "en"
        custom_wp = [dict(x) for x in (inner.get("custom_wake_phrases") or []) if isinstance(x, dict)]
        wake_phrases = inner.get("wake_phrases")
        if not isinstance(wake_phrases, list):
            wake_phrases = compose_wake_phrases(dl, custom_wp, secondary_langs=secs)
        lang_obj: Dict[str, Any] = {
            "version": int(inner.get("version", 1)),
            "default_language": dl,
            "secondary_languages": secs,
            "ui_language": ui_raw,
            "effective_ui_language": eff_ui,
            "auto_detect_speech": bool(inner.get("auto_detect_speech", False)),
            "custom_wake_phrases": custom_wp,
            "profile": inner.get("profile") if isinstance(inner.get("profile"), dict) else prof.to_dict(),
            "wake_phrases": wake_phrases,
        }
        out: Dict[str, Any] = {
            **{k: v for k, v in src.items() if k not in ("id",)},
            **lang_obj,
            "ok": True,
            "language": lang_obj,
            "languages": src.get("languages") if isinstance(src.get("languages"), list) else list_languages(),
            "full_pack_languages": list(FULL_PACK_LANGUAGES),
            "available_ui_languages": self._available_ui_languages(),
        }
        if fallback:
            out["fallback"] = True
        return out

    def get_language_settings(self) -> Dict[str, Any]:
        rep = self._query_daemon_safe(self.intent_socket, {"id": 1, "cmd": "get_language"}, timeout=3.0)
        if rep.get("ok") and ("default_language" in rep or isinstance(rep.get("language"), dict)):
            return self._normalize_language_payload(rep)
        self._lang_store._load()
        return self._normalize_language_payload(self._lang_store.get(), fallback=True)

    def default_language(self) -> str:
        """Return the robot's live persisted default language (defaults to 'ro' on legacy/fresh setups)."""
        try:
            dl = self.get_language_settings().get("default_language")
            return resolve_lang_code(dl, default="ro")
        except Exception:
            return resolve_lang_code(self._lang_store.default_language, default="ro")

    def set_language_settings(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        req: Dict[str, Any] = {"id": 1, "cmd": "set_language"}
        upd: Dict[str, Any] = {}
        if "default_language" in body and body.get("default_language") is not None:
            raw_dl = str(body["default_language"]).strip().lower()
            dl = self._validate_supported_lang(raw_dl)
            if not dl:
                raise ApiError(400, "unsupported_language", f"Limbă nesuportată: {raw_dl}", f"Unsupported language: {raw_dl}")
            req["default_language"] = dl
            upd["default_language"] = dl
        if "secondary_languages" in body and isinstance(body.get("secondary_languages"), list):
            secs = [str(x).strip() for x in body["secondary_languages"] if str(x).strip()]
            req["secondary_languages"] = secs
            upd["secondary_languages"] = secs
        if "ui_language" in body and body.get("ui_language") is not None:
            ui = str(body["ui_language"]).strip().lower()
            req["ui_language"] = ui
            upd["ui_language"] = ui
        if "auto_detect_speech" in body and body.get("auto_detect_speech") is not None:
            req["auto_detect_speech"] = bool(body["auto_detect_speech"])
            upd["auto_detect_speech"] = bool(body["auto_detect_speech"])
        if "custom_wake_phrases" in body and isinstance(body.get("custom_wake_phrases"), list):
            req["custom_wake_phrases"] = body["custom_wake_phrases"]
            upd["custom_wake_phrases"] = body["custom_wake_phrases"]

        rep = self._query_daemon_safe(self.intent_socket, req, timeout=10.0)
        if rep.get("ok") and ("default_language" in rep or isinstance(rep.get("language"), dict)):
            return 200, self._normalize_language_payload(rep)
        err_s = str(rep.get("err") or "")
        if not rep.get("ok") and rep.get("online") and err_s and not err_s.startswith(("unknown", "unsupported")):
            return 400, rep
        # Graceful fallback when intentd is offline, mocked without set_language, or older
        updated = self._lang_store.update(**upd)
        if hasattr(self.hald, "set_wake_phrases"):
            try:
                self.hald.set_wake_phrases(updated.get("wake_phrases") or [])
            except Exception:
                pass
        return 200, self._normalize_language_payload(updated, fallback=True)

    def _fallback_stt_models_status(self) -> Dict[str, Any]:
        lang_cur = self._lang_store.get()
        cur_lang = lang_cur["default_language"]
        pref_models = set(get_language(cur_lang).tinyasr_models)
        search_dirs = [
            pathlib.Path("/userdata/loona_hal/models"),
            _HAL_DIR / "models",
            _HAL_DIR / "models" / "tinyasr",
        ]
        models_out: List[Dict[str, Any]] = []
        tinylid_info: Dict[str, Any] = {"id": "tinylid", "installed": False, "size": 0, "size_mb": 0.0}
        active_model = ""
        try:
            cat = json.loads(_TINYASR_CATALOG_PATH.read_text(encoding="utf-8"))
        except Exception:
            cat = {}
        tl = cat.get("tinylid") if isinstance(cat.get("tinylid"), dict) else {}
        if tl:
            tl_name = str(tl.get("filename") or "tinylid.bin")
            tl_inst = any((d / tl_name).is_file() for d in search_dirs)
            tl_sz = int(tl.get("size") or 0)
            tinylid_info = {
                "id": "tinylid",
                "filename": tl_name,
                "size": tl_sz,
                "size_mb": round(tl_sz / (1024.0 * 1024.0), 1),
                "installed": tl_inst,
                "downloading": False,
                "progress": 0.0,
                "error": "",
            }
        raw_models = cat.get("models") if isinstance(cat.get("models"), dict) else {}
        for mid, meta in raw_models.items():
            if not isinstance(meta, dict):
                continue
            fname = str(meta.get("filename") or f"{mid}.tzf")
            installed = any((d / fname).is_file() for d in search_dirs)
            sz = int(meta.get("size") or 0)
            is_active = bool(installed and mid in pref_models and not active_model)
            if is_active:
                active_model = mid
            models_out.append(
                {
                    "id": mid,
                    "filename": fname,
                    "languages": list(meta.get("languages") or []),
                    "size": sz,
                    "size_mb": round(sz / (1024.0 * 1024.0), 1),
                    "bundled": bool(meta.get("bundled", False)),
                    "installed": installed,
                    "active": is_active,
                    "downloading": False,
                    "progress": 0.0,
                    "error": "",
                }
            )
        return {
            "ok": True,
            "fallback": True,
            "models": models_out,
            "tinylid": tinylid_info,
            "active_model": active_model,
            "default_language": cur_lang,
            "auto_detect_speech": bool(lang_cur.get("auto_detect_speech", False)),
        }

    def get_stt_models_status(self) -> Dict[str, Any]:
        rep = self._query_daemon_safe(self.intent_socket, {"id": 1, "cmd": "stt_models_status"}, timeout=3.0)
        if rep.get("ok") and isinstance(rep.get("models"), (list, dict)):
            models = list(rep["models"].values()) if isinstance(rep["models"], dict) else list(rep["models"])
            for m in models:
                if isinstance(m, dict) and "size_mb" not in m and m.get("size"):
                    m["size_mb"] = round(float(m["size"]) / (1024.0 * 1024.0), 1)
            return {**rep, "ok": True, "models": models}
        return self._fallback_stt_models_status()

    def get_wake_phrases(self, preview_text: str = "") -> Dict[str, Any]:
        lang_data = self.get_language_settings()
        phrases = list(lang_data.get("wake_phrases") or [])
        out: Dict[str, Any] = {
            "ok": True,
            "language": lang_data["default_language"],
            "phrases": phrases,
            "wake_phrases": phrases,
            "custom_wake_phrases": list(lang_data.get("custom_wake_phrases") or []),
            "payload_bytes": estimate_payload_bytes(phrases),
            "max_payload_bytes": MAX_TH1520_PAYLOAD_BYTES,
            "valid_phonemes": sorted(VALID_TH1520_PHONEMES),
        }
        if preview_text:
            ph = text_to_th1520_phonemes(preview_text)
            ok_p, detail_p = validate_phonemes(ph) if ph else (False, "Enter a short phrase to preview phonemes")
            out["preview"] = {
                "text": preview_text,
                "phonemes": detail_p if ok_p else ph,
                "valid": ok_p,
                "error": "" if ok_p else detail_p,
            }
        return out

    def update_wake_phrases(self, body: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
        preview_out: Optional[Dict[str, Any]] = None
        if "preview_text" in body or "preview_phonemes" in body:
            ptext = str(body.get("preview_text") or "").strip()
            pph_raw = str(body.get("preview_phonemes") or "").strip()
            ph = pph_raw if pph_raw else (text_to_th1520_phonemes(ptext) if ptext else "")
            if ph:
                ok_p, detail_p = validate_phonemes(ph)
            else:
                ok_p, detail_p = False, "Enter a short wake phrase (Latin letters) or ARPABET phonemes"
            preview_out = {
                "ok": True,
                "preview_text": ptext,
                "phonemes": detail_p if ok_p else ph,
                "valid": ok_p,
                "validation_error": "" if ok_p else detail_p,
            }
            if "custom_wake_phrases" not in body and "phrases" not in body:
                return 200, preview_out

        raw_custom = body.get("custom_wake_phrases") if "custom_wake_phrases" in body else body.get("phrases")
        if not isinstance(raw_custom, list):
            raise ValueError("custom_wake_phrases must be a list")
        cleaned: List[Dict[str, Any]] = []
        for idx, item in enumerate(raw_custom[:6]):
            if not isinstance(item, dict):
                raise ValueError(f"custom_wake_phrases[{idx}] must be an object")
            label = str(item.get("label") or "").strip()[:40]
            raw_ph = str(item.get("phonemes") or "").strip()
            if not raw_ph and label:
                raw_ph = text_to_th1520_phonemes(label)
            ok_v, norm_or_err = validate_phonemes(raw_ph)
            if not ok_v:
                raise ApiError(
                    400,
                    "invalid_phonemes",
                    f"Frază de trezire invalidă ({label or idx}): {norm_or_err}",
                    f"Invalid wake phrase ({label or idx}): {norm_or_err}",
                )
            thresh_off = max(-0.15, min(0.15, float(item.get("thresh_offset", -0.05) or -0.05)))
            cleaned.append(
                {
                    "label": label or norm_or_err,
                    "phonemes": norm_or_err,
                    "thresh_offset": thresh_off,
                    "major": 1,
                    "custom": True,
                }
            )

        rep = self._query_daemon_safe(
            self.intent_socket,
            {"id": 1, "cmd": "set_wake_phrases", "custom_wake_phrases": cleaned},
            timeout=8.0,
        )
        if rep.get("ok") and (isinstance(rep.get("phrases"), list) or isinstance(rep.get("wake_phrases"), list)):
            phrases = list(rep.get("phrases") or rep.get("wake_phrases") or [])
            res = {
                **rep,
                "ok": True,
                "phrases": phrases,
                "wake_phrases": phrases,
                "custom_wake_phrases": list(rep.get("custom_wake_phrases") if isinstance(rep.get("custom_wake_phrases"), list) else cleaned),
                "payload_bytes": estimate_payload_bytes(phrases),
                "max_payload_bytes": MAX_TH1520_PAYLOAD_BYTES,
            }
            if preview_out:
                res["preview"] = preview_out
            return 200, res
        err_s = str(rep.get("err") or "")
        if not rep.get("ok") and rep.get("online") and err_s and not err_s.startswith(("unknown", "unsupported")):
            return 400, rep

        updated = self._lang_store.update(custom_wake_phrases=cleaned)
        phrases = list(updated.get("wake_phrases") or [])
        if hasattr(self.hald, "set_wake_phrases"):
            try:
                self.hald.set_wake_phrases(phrases)
            except Exception:
                pass
        res_fb: Dict[str, Any] = {
            "ok": True,
            "fallback": True,
            "language": updated["default_language"],
            "phrases": phrases,
            "wake_phrases": phrases,
            "custom_wake_phrases": updated["custom_wake_phrases"],
            "payload_bytes": estimate_payload_bytes(phrases),
            "max_payload_bytes": MAX_TH1520_PAYLOAD_BYTES,
        }
        if preview_out:
            res_fb["preview"] = preview_out
        return 200, res_fb

    def _resolve_gallery_dir(self) -> pathlib.Path:
        if self._explicit_gallery_dir is not None:
            return self._explicit_gallery_dir
        rep = self._query_daemon_safe(self.intent_socket, {"id": 1, "cmd": "gallery_list", "limit": 1}, timeout=1.2)
        if rep.get("ok") and rep.get("gallery_dir"):
            return pathlib.Path(str(rep["gallery_dir"]))
        return self._cfg.gallery_dir

    # ── Native Face Enrollment Store (face_call_cfg + perceptiond VisionControl) ──

    def _read_face_call_cfg(self, for_writing: bool = False) -> List[Dict[str, Any]]:
        if not self.face_cfg_path.exists():
            return []
        try:
            raw = json.loads(self.face_cfg_path.read_text(encoding="utf-8"))
            entries, valid = parse_face_call_cfg_data(raw)
            if valid:
                return entries
        except Exception as exc:
            self.logger.warn("webapp.faces", f"Failed reading {self.face_cfg_path}: {exc}")
        if for_writing:
            # Writing back an empty list would erase everybody Loona knows
            raise ApiError(500, "faces_unreadable", "Lista de persoane nu poate fi citită, așa că n-am modificat nimic.",
                           "The list of people can't be read, so nothing was changed.")
        return []

    def _write_face_call_cfg_atomic(self, entries: List[Dict[str, Any]]) -> None:
        save_json(self.face_cfg_path, entries)

    def _notify_intentd_reload_faces(self) -> None:
        try:
            self._query_daemon_safe(self.intent_socket, {"id": 1, "cmd": "reload_faces"}, timeout=1.5)
        except Exception:
            pass

    def _read_facedb_ro_uids(self) -> Optional[List[str]]:
        if not self.face_db_path.exists():
            return None
        try:
            conn = sqlite3.connect(f"file:{self.face_db_path}?mode=ro", uri=True, timeout=0.5)
            try:
                tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
                for t in tables:
                    if "face" in t.lower() or "feat" in t.lower() or "user" in t.lower():
                        cols = [str(r[1]) for r in conn.execute(f'PRAGMA table_info("{t}")').fetchall()]
                        id_col = next((c for c in cols if c.lower() in ("id", "uid", "user_id")), None)
                        if id_col:
                            rows = conn.execute(f'SELECT DISTINCT "{id_col}" FROM "{t}"').fetchall()
                            return [str(r[0]).strip() for r in rows if r and r[0] is not None and str(r[0]).strip()]
                        row = conn.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()
                        if row is not None:
                            return [str(i) for i in range(int(row[0]))]
            finally:
                conn.close()
        except Exception:
            return None
        return None

    def _read_facedb_ro_count(self) -> Optional[int]:
        uids = self._read_facedb_ro_uids()
        return len(uids) if uids is not None else None

    def list_faces(self) -> Dict[str, Any]:
        with self._face_lock:
            entries = self._read_face_call_cfg()
        pstat = self._query_daemon_safe(self.perc_socket, {"id": 1, "cmd": "face_status"}, timeout=2.0)
        perc_ok = bool(pstat.get("ok"))
        dbsz = int(pstat.get("facedb_size", -1)) if perc_ok else -1
        db_uids = self._read_facedb_ro_uids()
        ro_cnt = len(db_uids) if db_uids is not None else None
        known_idxs = {str(e.get("index", "")) for e in entries}
        db_only_uids = [u for u in (db_uids or []) if u.isdigit() and u not in known_idxs]
        istat = self._query_daemon_safe(self.intent_socket, {"id": 1, "cmd": "status"}, timeout=1.5)
        fam_snap = (istat.get("family") or {}) if istat.get("ok") else {}
        pro_snap = (istat.get("proactive") or {}) if istat.get("ok") else {}
        return {
            "ok": True,
            "faces": entries,
            "facedb_size": dbsz if dbsz >= 0 else (ro_cnt if ro_cnt is not None else len(entries)),
            "db_ro_rows": ro_cnt,
            "db_uids": db_uids,
            "db_only_uids": db_only_uids,
            "perception_online": perc_ok,
            "last_seen": fam_snap.get("last_seen"),
            "currently_seen": fam_snap.get("currently_seen") or [],
            "greet_family_by_name": bool(pro_snap.get("greet_family_by_name", True)),
            "roles": _FACE_ROLES,
            "cfg_path": str(self.face_cfg_path),
        }

    def enroll_face(self, name: str, role_index: int = 4, timeout_ms: int = 15000) -> Dict[str, Any]:
        clean_name = " ".join(str(name or "").split()).strip()[:40]
        if not clean_name:
            raise ApiError(400, "missing_name", "Numele persoanei este obligatoriu", "Please enter the person's name")
        if not self._enroll_lock.acquire(blocking=False):
            raise ApiError(409, "busy", "Loona învață deja o față. Așteaptă să termine.", "Loona is already learning a face. Wait until it's done.")
        try:
            return self._enroll_face_locked(clean_name, role_index, timeout_ms)
        finally:
            self._enroll_lock.release()

    def _enroll_face_locked(self, clean_name: str, role_index: int, timeout_ms: int) -> Dict[str, Any]:
        ridx = max(0, min(4, int(role_index)))
        role_name = _FACE_ROLES[ridx]["name"]
        tmo = max(2000, min(30000, int(timeout_ms)))

        with self._face_lock:
            entries = self._read_face_call_cfg(for_writing=True)
            used = {int(e.get("index", -1)) for e in entries if str(e.get("index", "")).isdigit()}
            for u in (self._read_facedb_ro_uids() or []):
                if u.isdigit():
                    used.add(int(u))
            new_idx = 0
            while new_idx in used:
                new_idx += 1
            uid = str(new_idx)

        # Run in 2.5s slices over dedicated sockets so perceptiond's single-threaded IPC loop
        # & PerceptionClient._lock never starve live camera preview, ToF, or supervisor health pings!
        deadline = time.monotonic() + tmo / 1000.0
        reg: Dict[str, Any] = {"ok": False, "rc": -1, "status": "timeout", "err": "no_face_detected_timeout"}
        while True:
            rem_ms = int(round((deadline - time.monotonic()) * 1000.0))
            if rem_ms <= 0:
                break
            slice_ms = max(1000, min(2500, rem_ms))
            try:
                reg = _unix_rpc(
                    self.perc_socket,
                    {"id": 1, "cmd": "face_register", "uid": uid, "timeout_ms": slice_ms, "role": ridx},
                    timeout=slice_ms / 1000.0 + 4.0,
                )
            except Exception as exc:
                reg = {"ok": False, "rc": -1, "status": "unavailable", "err": str(exc)}
                break
            if reg.get("ok"):
                break
            st = str(reg.get("status") or "").lower()
            if st != "timeout":
                break
            if time.monotonic() + 0.25 >= deadline:
                break
            time.sleep(0.05)

        if not reg.get("ok"):
            st = str(reg.get("status") or "failed").lower()
            err = str(reg.get("err") or "")
            rc = reg.get("rc", -1)
            if st == "duplicate" or rc == -2:
                return {
                    "ok": False,
                    "rc": rc,
                    "status": "duplicate",
                    "reason": "duplicate",
                    "error": "Această față este deja înregistrată în Familie. O poți redenumi sau șterge din listă.",
                    "error_en": "This face is already registered in Family. You can rename or delete it from the list.",
                    "detail": err,
                }
            if st == "suspended" or err == "camera_suspended":
                return {
                    "ok": False,
                    "rc": rc,
                    "status": "suspended",
                    "reason": "suspended",
                    "error": "Camera este oprită (Loona doarme). Trezește-o și încearcă din nou.",
                    "error_en": "The camera is asleep. Wake Loona up and try again.",
                    "detail": err,
                }
            if st == "unavailable" or err == "facerec_unavailable":
                return {
                    "ok": False,
                    "rc": rc,
                    "status": "unavailable",
                    "reason": "unavailable",
                    "error": "Serviciul de recunoaștere facială nu răspunde acum.",
                    "error_en": "Face recognition isn't available right now.",
                    "detail": err,
                }
            return {
                "ok": False,
                "rc": rc,
                "status": st or "failed",
                "reason": "no_face",
                "error": "Nu am văzut clar o față. Stai la vreo jumătate de metru, cu lumina în față, și mai încearcă.",
                "error_en": "I couldn't see a face clearly. Stand about half a meter away, facing the light, and try again.",
                "detail": err,
            }

        entry = {
            "index": new_idx,
            "myName": clean_name,
            "callingName": role_name,
            "callingNameIndex": ridx,
            "birthday": "",
            "gender": "",
            "likeColor": {},
            "luckyNum": "",
            "otherInfo": "",
        }
        try:
            with self._face_lock:
                entries = [e for e in self._read_face_call_cfg(for_writing=True) if int(e.get("index", -1)) != new_idx]
                entries.append(entry)
                entries.sort(key=lambda e: int(e.get("index", 0)))
                self._write_face_call_cfg_atomic(entries)
            self.perc.reload_face_roles(str(self.face_cfg_path))
            self._notify_intentd_reload_faces()
        except Exception as exc:
            # Rollback enrolled vector on config write error so DB & face_call_cfg stay 100% consistent!
            try:
                self.perc.face_delete(uid)
            except Exception:
                pass
            self.logger.warn("webapp.faces", f"Failed saving {self.face_cfg_path}: {exc}")
            raise ApiError(500, "not_saved", "Fața n-a putut fi salvată. Mai încearcă.", "The face couldn't be saved. Please try again.") from exc

        self.logger.info("webapp.faces", f"Enrolled face uid={uid} name={clean_name!r} role={role_name}")
        return {"ok": True, "face": entry, "facedb_size": reg.get("facedb_size", -1), "faces": self.list_faces()["faces"]}

    def claim_orphan_face(self, uid: str, name: str, role_index: int = 4) -> Dict[str, Any]:
        """Adopt an existing numeric UID from LoonaFaceID_v0.0.1.db into face_call_cfg without re-scanning."""
        clean_uid = str(uid or "").strip()
        if not clean_uid.isdigit():
            raise ApiError(400, "bad_uid", "ID-ul feței este invalid", "Invalid face ID")
        clean_name = " ".join(str(name or "").split()).strip()[:40]
        if not clean_name:
            raise ApiError(400, "missing_name", "Numele persoanei este obligatoriu", "Please enter the person's name")
        db_uids = self._read_facedb_ro_uids() or []
        if clean_uid not in db_uids:
            raise ApiError(404, "not_found", "Fața nu există în baza de date locală", "That face is not in the local database")
        idx_int = int(clean_uid)
        ridx = max(0, min(4, int(role_index)))
        role_name = _FACE_ROLES[ridx]["name"]
        entry = {
            "index": idx_int,
            "myName": clean_name,
            "callingName": role_name,
            "callingNameIndex": ridx,
            "birthday": "",
            "gender": "",
            "likeColor": {},
            "luckyNum": "",
            "otherInfo": "",
        }
        with self._face_lock:
            entries = [e for e in self._read_face_call_cfg(for_writing=True) if int(e.get("index", -1)) != idx_int]
            entries.append(entry)
            entries.sort(key=lambda e: int(e.get("index", 0)))
            self._write_face_call_cfg_atomic(entries)
        try:
            self.perc.reload_face_roles(str(self.face_cfg_path))
        except Exception:
            pass
        self._notify_intentd_reload_faces()
        self.logger.info("webapp.faces", f"Claimed orphan face uid={clean_uid} name={clean_name!r} role={role_name}")
        return {"ok": True, "face": entry, "faces": entries}

    def update_face(self, uid: str, *, name: Optional[str] = None, role_index: Optional[int] = None) -> Dict[str, Any]:
        clean_uid = str(uid or "").strip()
        if not clean_uid.isdigit():
            raise ValueError("missing numeric uid")
        clean_name: Optional[str] = None
        if name is not None:
            clean_name = " ".join(str(name).split()).strip()[:40]
            if not clean_name:
                raise ApiError(400, "missing_name", "Numele persoanei este obligatoriu", "Please enter the person's name")
        idx_int = int(clean_uid)
        updated: Optional[Dict[str, Any]] = None
        with self._face_lock:
            entries = self._read_face_call_cfg(for_writing=True)
            for e in entries:
                if int(e.get("index", -1)) == idx_int:
                    if clean_name is not None:
                        e["myName"] = clean_name
                    if role_index is not None:
                        ridx = max(0, min(4, int(role_index)))
                        e["callingNameIndex"] = ridx
                        e["callingName"] = _FACE_ROLES[ridx]["name"]
                    updated = dict(e)
                    break
            if updated is None:
                return {"ok": False, "reason": "not_found", "error": "Profilul nu a fost găsit", "error_en": "That profile no longer exists"}
            self._write_face_call_cfg_atomic(entries)
        try:
            self.perc.reload_face_roles(str(self.face_cfg_path))
        except Exception:
            pass
        self._notify_intentd_reload_faces()
        self.logger.info("webapp.faces", f"Updated face uid={clean_uid} name={updated.get('myName')!r} role={updated.get('callingName')}")
        return {"ok": True, "face": updated, "faces": entries}

    def delete_face(self, uid: str) -> Dict[str, Any]:
        clean_uid = str(uid or "").strip()
        if not clean_uid:
            raise ValueError("missing uid")
        # Validate config readability BEFORE mutating LoonaFaceID_v0.0.1.db so both stores stay consistent
        with self._face_lock:
            self._read_face_call_cfg(for_writing=True)
        del_rep = self.perc.face_delete(clean_uid)
        with self._face_lock:
            entries = self._read_face_call_cfg(for_writing=True)
            if clean_uid == "all":
                entries = []
            elif clean_uid.isdigit():
                entries = [e for e in entries if str(e.get("index", "")) != clean_uid]
            self._write_face_call_cfg_atomic(entries)
        try:
            self.perc.reload_face_roles(str(self.face_cfg_path))
        except Exception:
            pass
        self._notify_intentd_reload_faces()
        self.logger.info("webapp.faces", f"Deleted face uid={clean_uid} ok={del_rep.get('ok')}")
        return {"ok": bool(del_rep.get("ok", True)), "facedb_size": del_rep.get("facedb_size", 0), "faces": entries}

    def _load_intent_catalog(self) -> List[Dict[str, Any]]:
        cat_ro = {
            "Voice today": ("Recomandate", "Recommended", "✨"),
            "Games": ("Jocuri", "Games", "🎮"),
            "Animal world": ("Animale", "Animals", "🐾"),
            "Magic spell": ("Magie", "Magic", "🪄"),
            "Talent show": ("Talente", "Talents", "🌟"),
            "Pet training": ("Dresaj", "Pet training", "🦴"),
            "Little interaction": ("Interacțiuni", "Interactions", "💛"),
            "Main interaction": ("De bază", "Basics", "🤖"),
            "Express": ("Expresii", "Expressions", "🎭"),
            "National landmark": ("Călătorii", "Travel", "🗺️"),
            "Function set": ("Funcții", "Functions", "⚙️"),
            "GPT": ("Conversație", "Conversation", "💬"),
            "Language learning": ("Limbi", "Languages", "📚"),
        }
        extra_cats = {
            "song": ("Cântece", "Songs"),
            "scene": ("Năzbâtii", "Silly stuff"),
            "surprise": ("Năzbâtii", "Silly stuff"),
            "game": ("Jocuri", "Games"),
        }
        intent_ro = {
            "Cat": ("Pisică", "🐱"),
            "Dog": ("Cățel", "🐶"),
            "Bird": ("Pasăre", "🐦"),
            "Chick": ("Puișor", "🐤"),
            "Duck": ("Rățușcă", "🦆"),
            "Frog": ("Broscuță", "🐸"),
            "Sheep": ("Oiță", "🐑"),
            "Cow": ("Văcuță", "🐄"),
            "Pig": ("Purceluș", "🐷"),
            "Horse": ("Căluț", "🐴"),
            "Tiger": ("Tigru", "🐯"),
            "Lion": ("Leu", "🦁"),
            "Elephant": ("Elefant", "🐘"),
            "Monkey": ("Maimuțică", "🐵"),
            "Dinosaur": ("Dinozaur", "🦖"),
            "Wolf": ("Lup", "🐺"),
            "Bear": ("Urs", "🐻"),
            "ActCute": ("Drăguță", "🥺"),
            "Welcome": ("Salută", "👋"),
            "Introduce": ("Prezintă-te", "✨"),
            "RightHand": ("Dă lăbuța", "🐾"),
            "LeftHand": ("Lăbuța stângă", "🐾"),
            "ComeForward": ("Vino aici", "⬆️"),
            "BackUp": ("Dă înapoi", "⬇️"),
            "TurnLeft": ("La stânga", "↩️"),
            "TurnRight": ("La dreapta", "↪️"),
            "TurnAround": ("Învârte-te", "🔄"),
            "Follow": ("Urmează-mă", "🏃"),
            "LookAtMe": ("Uită-te la mine", "👀"),
            "ShakeHead": ("Dă din cap", "🙂"),
            "Nod": ("Aprobă", "👍"),
            "SitDown": ("Șezi", "🪑"),
            "StandUp": ("Ridică-te", "⬆️"),
            "PlayDead": ("Fă pe mortul", "🎭"),
            "BlowAKiss": ("Trimite pupic", "😘"),
            "Kiss": ("Pupic", "😘"),
            "Fart": ("Pârț amuzant", "💨"),
            "FistBump": ("Bate pumnul", "👊"),
            "HighFive": ("Bate palma", "🖐️"),
            "Hug": ("Îmbrățișare", "🤗"),
            "Dance": ("Dansează", "💃"),
            "Sing": ("Cântă", "🎤"),
            "BBOX": ("Beatbox", "🥁"),
            "Show": ("Spectacol", "🎪"),
            "Pirate": ("Pirat", "🏴‍☠️"),
            "Cowboy": ("Cowboy", "🤠"),
            "KungFu": ("Kung Fu", "🥋"),
            "Magic": ("Magie", "🪄"),
            "Protego": ("Scut magic", "🛡️"),
            "Reducio": ("Micșorare", "🔍"),
            "Wood": ("Nunchaku", "🪵"),
            "Lightning": ("Fulger", "⚡"),
            "Fire": ("Foc", "🔥"),
            "Wind": ("Vânt", "🌬️"),
            "Snow": ("Zăpadă", "❄️"),
            "Rain": ("Ploaie", "🌧️"),
            "Earthquake": ("Cutremur", "🌋"),
            "Immobility": ("Îngheață", "🧊"),
            "GoToCharge": ("La încărcat", "🔋"),
            "Sleep": ("Somn", "🌙"),
            "WakeUp": ("Trezește-te", "☀️"),
            "Happy": ("Veselă", "😄"),
            "Sad": ("Tristă", "😢"),
            "Angry": ("Supărată", "😠"),
            "Scared": ("Speriată", "😱"),
            "Love": ("Te iubesc", "❤️"),
            "TakePhoto": ("Fă o poză", "📸"),
            "Explore": ("Explorează", "🧭"),
            "Panda": ("Panda", "🐼"),
            "Sloth": ("Leneș", "🦥"),
            "Makeface": ("Strâmbă-te", "🤪"),
            "AutoChargeSetting": ("Setări încărcare", "🔌"),
            "TurnDownBrightness": ("Luminozitate", "🔆"),
            "TurnDowmVolume": ("Volum", "🔊"),
            "PowerDisplay": ("Arată bateria", "🔋"),
            "PowerOff": ("Oprește-te de tot", "⏻"),
            "Games": ("Pornește un joc", "🎮"),
            "Jackpot": ("Jackpot", "🎰"),
            "TossACoin": ("Dă cu banul", "🪙"),
            "PlayAndGuess": ("Joc de ghicit", "❓"),
            "Gameball": ("Joc cu mingea", "⚽"),
            "ShellGame": ("Alba-neagra", "🥤"),
            "LaserChase": ("Vânătoare laser", "🔴"),
            "HandSlap": ("Bate palma", "🖐️"),
            "Bullfight": ("Coridă", "🐂"),
            "Fishing": ("Pescuit", "🎣"),
            "WhackAMole": ("Prinde cârtița", "🐹"),
            "FaceToFace": ("Față în față", "👀"),
            "Recognition": ("Recunoaște-mă", "🙂"),
            "GuardianMode": ("Mod pază", "🛡️"),
            "Accompany": ("Ține-mi companie", "🐾"),
            "EndAccompany": ("Gata cu compania", "✋"),
            "BeQuiet": ("Fii cuminte", "🤫"),
            "GPT": ("Conversație", "💬"),
            "EndGPT": ("Încheie conversația", "✋"),
            "TellStory": ("Spune o poveste", "📖"),
            "Weather": ("Vremea", "⛅"),
            "Count": ("Numără", "🔢"),
            "Date": ("Ce zi e", "📅"),
            "Imaging": ("Desenează", "🎨"),
            "Advise": ("Dă-mi un sfat", "💡"),
            "TurnBack": ("Întoarce-te", "🔙"),
            "TakeThis": ("Ia asta", "🎁"),
            "StandStill": ("Stai pe loc", "🧍"),
            "LookDown": ("Capul jos", "⬇️"),
            "LookUp": ("Capul sus", "⬆️"),
            "RightEar": ("Mișcă urechea", "👂"),
            "Jump": ("Sari", "🦘"),
            "Run": ("Aleargă", "🏃"),
            "Attack": ("Atacă", "⚔️"),
            "LuckyNumber": ("Număr norocos", "🍀"),
            "Farewell": ("La revedere", "👋"),
            "PassGas": ("Pârț amuzant", "💨"),
            "SayHello": ("Spune bună", "👋"),
            "Birthday": ("La mulți ani", "🎂"),
            "Bee": ("Albină", "🐝"),
            "BadQuestion": ("Pune o întrebare", "❓"),
            "Christmas": ("Crăciun", "🎄"),
            "ChineseNewYear": ("Anul Nou", "🎆"),
            "Chicken": ("Găină", "🐔"),
            "Rabbit": ("Iepuraș", "🐰"),
            "Like": ("Îmi place", "👍"),
            "Encourage": ("Încurajează-mă", "💪"),
            "Praise": ("Laudă-mă", "🌟"),
            "Dislike": ("Nu-mi place", "👎"),
            "Roast": ("Tachinează-mă", "😏"),
            "Primitive": ("Om primitiv", "🦴"),
            "SpecialAgent": ("Agent secret", "🕵️"),
            "BruceLee": ("Bruce Lee", "🥋"),
            "TheMonkeyKing": ("Regele Maimuță", "🐒"),
            "Lumos": ("Lumină", "💡"),
            "Fog": ("Ceață", "🌫️"),
            "Water": ("Apă", "💧"),
            "Kamehameha": ("Kamehameha", "💥"),
            "Hot": ("Fierbinte", "🥵"),
            "Stupefy": ("Leșin", "😵"),
            "Enforgio": ("Mărire", "🔎"),
            "Densaugeo": ("Fără dinți", "🦷"),
            "Impedimento": ("Obstacol", "🚧"),
            "Sectumsempra": ("Despicare", "✂️"),
            "Obliviate": ("Uitare", "🌀"),
            "Incarcerous": ("Legat fedeleș", "🪢"),
            "France": ("Franța", "🗼"),
            "Australia": ("Australia", "🦘"),
            "China": ("China", "🐉"),
            "Egypt": ("Egipt", "🐫"),
            "America": ("America", "🗽"),
            "England": ("Anglia", "💂"),
            "Russia": ("Rusia", "🪆"),
            "Japan": ("Japonia", "🗾"),
            "Korea": ("Coreea", "🏯"),
            "Italy": ("Italia", "🍕"),
            "LearningLanguage": ("Învață o limbă", "🗣️"),
            "LearningWords": ("Cuvinte din imagini", "🖼️"),
            "SituationalDialogues": ("Dialoguri", "💬"),
        }

        out: List[Dict[str, Any]] = []
        seen = set()
        vi_path = DEFAULT_INTENT_DB.parent / "voice_intents.json"
        if vi_path.is_file():
            try:
                raw = json.loads(vi_path.read_text(encoding="utf-8"))
                for item in raw.get("intents") or []:
                    name = str(item.get("intent") or "").strip()
                    if not name or name in seen:
                        continue
                    ev = int(VERIFIED_MATERIAL_DB_EVENTS.get(name, int(item.get("intent_id") or 0)))
                    if ev <= 0:
                        continue
                    seen.add(name)
                    raw_cat = str(item.get("category_title") or item.get("category") or "Altele").strip()
                    other = ("Altele", "Other") if raw_cat.isdigit() or raw_cat == "Altele" else (raw_cat, raw_cat)
                    cat_label, cat_en, default_icon = cat_ro.get(raw_cat, (*other, "✨"))
                    ro_hit = intent_ro.get(name)
                    label = str(item.get("label_ro") or (ro_hit[0] if ro_hit else "") or item.get("label") or item.get("sub_title") or name).strip() or name
                    label_en = " ".join(str(item.get("sub_title") or name).split()) or name
                    icon = str(item.get("icon") or (ro_hit[1] if ro_hit else default_icon))
                    aliases = [str(a).strip() for a in (item.get("aliases") or []) if str(a).strip()]
                    out.append(
                        {
                            "intent": name,
                            "label": label,
                            "label_en": label_en,
                            "category": cat_label,
                            "category_en": cat_en,
                            "icon": icon,
                            "event_code": ev,
                            "aliases": aliases[:6],
                        }
                    )
            except Exception as exc:
                self.logger.warn("webapp.catalog", f"Failed loading voice_intents.json: {exc}")

        if not out:
            # Fallback when optional APK voice_intents.json has not been extracted locally:
            # build the full catalog from tricks.json + _FALLBACK_INTENTS (always preserving extra_acts below).
            tricks_path = DEFAULT_INTENT_DB.parent / "tricks.json"
            if tricks_path.is_file():
                try:
                    tricks_raw = json.loads(tricks_path.read_text(encoding="utf-8"))
                    if isinstance(tricks_raw, dict):
                        for name, meta in tricks_raw.items():
                            if not isinstance(meta, dict) or name in seen or name in extra_acts.EVENTS:
                                continue
                            ev = int(VERIFIED_MATERIAL_DB_EVENTS.get(name, int(meta.get("event") or 0)))
                            if ev <= 0:
                                continue
                            seen.add(name)
                            out.append(
                                {
                                    "intent": name,
                                    "label": str(meta.get("label") or name),
                                    "label_en": str(meta.get("label_en") or name),
                                    "category": str(meta.get("category") or "Altele"),
                                    "category_en": str(meta.get("category_en") or "Other"),
                                    "icon": str(meta.get("icon") or "✨"),
                                    "event_code": ev,
                                    "aliases": [],
                                }
                            )
                except Exception as exc:
                    self.logger.warn("webapp.catalog", f"Failed loading tricks.json fallback: {exc}")
            for fb in _FALLBACK_INTENTS:
                name = str(fb.get("intent") or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    out.append(dict(fb))

        for a in extra_acts.ACTS:
            if a["intent"] in seen:
                continue
            seen.add(a["intent"])
            cat, cat_en = extra_cats[a["group"]]
            out.append(
                {
                    "intent": a["intent"],
                    "label": a["label_ro"],
                    "label_en": a["label_en"],
                    "category": cat,
                    "category_en": cat_en,
                    "icon": a["icon"],
                    "event_code": int(a["event_code"]),
                    "aliases": [*a["phrases_ro"][:4], *a["phrases_en"][:2]],
                }
            )
        return out if out else list(_FALLBACK_INTENTS)

    def _on_hald_event(self, ev: Dict[str, Any]) -> None:
        ev_copy = dict(ev)
        ev_copy.setdefault("ts", round(time.time(), 3))

        with self._sse_lock:
            self._event_no += 1
            item = (self._event_no, ev_copy)
            self._recent_events.append(item)
            dead: List[queue.Queue] = []
            for q in self._sse_clients:
                try:
                    q.put_nowait(item)
                except queue.Full:
                    try:
                        q.get_nowait()
                        q.put_nowait(item)
                    except Exception:
                        dead.append(q)
            for q in dead:
                if q in self._sse_clients:
                    self._sse_clients.remove(q)

    def _missed_events(self, last_event_id: str) -> List[Tuple[int, Dict[str, Any]]]:
        """What a page has not seen: after a dropped connection only the news, not everything again."""
        boot, _, no = str(last_event_id or "").partition("-")
        if boot == self._boot_id and no.isdigit():
            return [it for it in self._recent_events if it[0] > int(no)]
        return list(self._recent_events)[-15:]

    def drive(self, wl: int, wr: int, client: str = "", seq: Optional[float] = None,
              speed: Optional[Tuple[float, float]] = None) -> Dict[str, Any]:
        """Joystick and keys: ``speed`` is (m/s, rad/s to the left); without it raw wheel speeds, as older pages send.
        Commands of one page run in the order it sent them: a late "go" can't undo a "stop"."""
        with self._drive_lock:
            if client and seq is not None:
                if seq <= self._drive_seq.get(client, float("-inf")):
                    return {"ok": True, "late": True, "wheel_l": wl, "wheel_r": wr}
                if len(self._drive_seq) > 64:
                    self._drive_seq.clear()
                self._drive_seq[client] = seq
            moving = any(speed) if speed else (wl != 0 or wr != 0)
            if moving and not self._drive_active:  # two drivers at once would only confuse her
                threading.Thread(target=self._query_daemon_safe, args=(self.intent_socket, {"id": 1, "cmd": "macros_stop", "reason": "driven"}),
                                 kwargs={"timeout": 4.0}, name="webapp-macro-stop", daemon=True).start()
            if moving:
                # Armed before the wheels start, so there is no moment when they turn unwatched
                self._drive_active = True
                self._drive_deadline = time.monotonic() + 1.5
            # manual: animations stop while somebody drives, they would steer against the joystick
            if speed and moving:
                rep = self.hald.manual_drive(*speed)
            else:
                rep = self.hald.set_motors(wheel_l=wl, wheel_r=wr, manual=True)
            if moving:
                self._drive_deadline = time.monotonic() + 1.5
            elif rep.get("ok"):
                self._drive_active = False
            out = {"ok": bool(rep.get("ok")), "wheel_l": wl, "wheel_r": wr, "err": rep.get("err", "")}
            if out["err"] in ("edge", "lifted"):
                out["reason"] = out["err"]
            return out

    def _drive_watchdog_loop(self) -> None:
        while not self._stop_ev.wait(timeout=0.25):
            with self._drive_lock:
                if not self._drive_active or time.monotonic() < self._drive_deadline:
                    continue
                try:
                    # Stays armed until the wheels are known to have stopped
                    self._drive_active = not self.hald.set_motors(wheel_l=0, wheel_r=0, manual=True).get("ok")
                except Exception as exc:
                    self.logger.warn("webapp.drive", f"Deadman stop failed, trying again: {exc}")
                    continue
            if not self._drive_active:
                self.logger.debug("webapp.drive", "Deadman auto-stopped wheels after 1.5s silence")

    def stay(self) -> Dict[str, Any]:
        """Stand still until "Roam". Unlike the stop button it leaves music and conversations alone."""
        rep = self.hald.stay(True)
        for cmd, kw in (("spatial_learning_stop", {"release_control": False}), ("macros_stop", {"reason": "webapp_stay", "stay": True})):
            self._query_daemon_safe(self.intent_socket, {**kw, "id": 1, "cmd": cmd}, timeout=1.5)
        out: Dict[str, Any] = {"ok": bool(rep.get("ok")), "stay": bool(rep.get("stay")), "hal": rep}
        if not out["ok"]:
            out.update(reason="asleep", error="Doarme, deci oricum stă pe loc.", error_en="She is asleep, so she is not moving anyway.")
        self.logger.info("webapp.control", f"Told to stay ok={out['ok']}")
        return out

    def trick_clip(self, name: str) -> Optional[pathlib.Path]:
        """The film of a trick (her face and her sounds), for the preview of a choreography."""
        if not any(name in t["clips"] for t in choreography.TRICKS.values()):
            return None
        ours = extra_acts.DATA_DIR / "acts" / name / f"{name}.mp4"
        if ours.is_file():
            return ours
        env_mat = os.environ.get("LOONA_MATERIALS", "").strip()
        mat_parent = pathlib.Path(env_mat).parent if env_mat else pathlib.Path("/app/MII/resource/material")
        others = sorted(
            (d for d in mat_parent.glob("*.material") if not env_mat or d != pathlib.Path(env_mat)),
            key=lambda p: tuple(int(x) for x in re.findall(r"\d+", p.name)),
            reverse=True,
        )
        for folder in ([pathlib.Path(env_mat)] if env_mat else []) + others:
            film = next(iter(sorted((folder / name).glob("*.mp4"))), None)
            if film is not None:
                return film
        return None

    def emergency_stop(self) -> Dict[str, Any]:
        """Wheels first, on a connection of its own, then everything that could start them again."""
        try:
            rep = _unix_rpc(self.hald_socket, {"id": 1, "cmd": "stop", "stay": True}, timeout=2.5)
        except Exception as exc:
            self.logger.warn("webapp.control", f"Direct stop failed ({exc}), using the shared connection")
            try:
                rep = self.hald.stop_all(stay=True)
            except Exception as exc2:
                rep = {"ok": False, "err": str(exc2)}
        # The drive watchdog stays armed: another phone may have sent a "go" right after this stop

        def _ask(cmd: str, **kw: Any) -> None:
            self._query_daemon_safe(self.intent_socket, {**kw, "id": 1, "cmd": cmd}, timeout=1.5)

        jobs = [
            threading.Thread(target=_ask, args=("spatial_learning_stop",), kwargs={"release_control": False}, daemon=True),
            threading.Thread(target=_ask, args=("music_stop",), kwargs={"reason": "webapp_stop"}, daemon=True),
            threading.Thread(target=_ask, args=("live_stop",), kwargs={"reason": "webapp_stop"}, daemon=True),
            threading.Thread(target=_ask, args=("parrot_stop",), kwargs={"reason": "webapp_stop", "play_chime": False}, daemon=True),
            threading.Thread(target=_ask, args=("macros_stop",), kwargs={"reason": "webapp_stop", "stay": True}, daemon=True),
        ]
        for t in jobs:
            t.start()
        for t in jobs:
            t.join(timeout=2.0)
        self.logger.info("webapp.control", f"Emergency stop executed ok={rep.get('ok')}")
        out: Dict[str, Any] = {"ok": bool(rep.get("ok")), "stay": bool(rep.get("stay")), "hal": rep}
        if not out["ok"]:
            out.update(reason="stop_failed", error="Loona nu a confirmat oprirea! Ridic-o de jos sau ține apăsat butonul de pornire.",
                       error_en="Loona did not confirm the stop! Pick her up or hold the power button.")
        return out

    def page(self, path: pathlib.Path) -> Tuple[bytes, bytes, str]:
        """The page, its compressed form and its tag, read again only when the file changes."""
        st = path.stat()
        key = (st.st_mtime_ns, st.st_size)
        with self._page_lock:
            if self._page[0] != key:
                raw = path.read_bytes()
                self._page = (key, raw, gzip.compress(raw, 6, mtime=0), '"' + hashlib.sha256(raw).hexdigest()[:20] + '"')
            return self._page[1:]

    # ── Live camera: one JPEG file written by perceptiond, shared by everybody who watches ──

    def _camera_on(self, viewers: Dict[int, Tuple[int, int]]) -> bool:
        rep = self.perc.camera_stream(True, path=_CAM_LIVE, fps=max(v[0] for v in viewers.values()), quality=max(v[1] for v in viewers.values()))
        return bool(rep.get("ok", True))

    def camera_join(self, fps: int, quality: int) -> int:
        with self._cam_stream_lock:
            self._cam_viewer_no += 1
            vid = self._cam_viewer_no
            viewers = {**self._cam_viewers, vid: (fps, quality)}
            if not self._cam_viewers:
                self._cam_since = time.time()
            if not self._camera_on(viewers):
                raise ApiError(503, "camera_unavailable", "Camera nu răspunde acum", "The camera isn't responding right now")
            self._cam_viewers = viewers
            return vid

    def camera_leave(self, vid: int) -> None:
        with self._cam_stream_lock:
            self._cam_viewers.pop(vid, None)
            if not self._cam_viewers:
                try:
                    self.perc.camera_stream(False)
                except Exception:
                    pass

    def camera_wake(self) -> None:
        """No new pictures: perceptiond was probably restarted and has forgotten that somebody watches."""
        with self._cam_stream_lock:
            if self._cam_viewers:
                try:
                    self._camera_on(self._cam_viewers)
                except Exception:
                    pass

    # ── Hardware H.264 VENC stream via perceptiond "streamer" (/tmp/loona_cam_h264.sock) ──

    def _h264_pick_spec(self, viewers: Dict[int, Tuple[str, int]]) -> Tuple[str, int]:
        res = "1600x1200" if any(v[0] == "1600x1200" for v in viewers.values()) else "800x600"
        fps = max((v[1] for v in viewers.values()), default=20)
        return res, fps

    def h264_join(self, resolution: str = "800x600", fps: int = 20) -> Tuple[int, str]:
        eff_res = "1600x1200" if str(resolution) == "1600x1200" else "800x600"
        eff_fps = max(5, min(30, int(fps)))
        with self._h264_lock:
            self._h264_viewer_no += 1
            vid = self._h264_viewer_no
            viewers = {**self._h264_viewers, vid: (eff_res, eff_fps)}
            req_res, req_fps = self._h264_pick_spec(viewers)
            rep = self.perc.h264_stream(True, socket=self._h264_sock_path, resolution=req_res, fps=req_fps)
            if not rep.get("ok"):
                raise ApiError(
                    503,
                    "h264_unavailable",
                    "Stream-ul H.264 nu răspunde acum",
                    "The H.264 hardware stream isn't available right now",
                )
            self._h264_viewers = viewers
            return vid, str(rep.get("socket") or self._h264_sock_path)

    def h264_leave(self, vid: int) -> None:
        with self._h264_lock:
            self._h264_viewers.pop(vid, None)
            if not self._h264_viewers:
                try:
                    self.perc.h264_stream(False, socket=self._h264_sock_path)
                except Exception:
                    pass

    def _read_supervisor_status(self) -> Dict[str, Any]:
        sup: Dict[str, Any] = {"active": False, "mem_available_mb": None, "services": {}}
        try:
            if self._supervisor_status_path.is_file():
                raw = json.loads(self._supervisor_status_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    age = max(0.0, time.time() - float(raw.get("ts") or 0.0))
                    raw["active"] = age < 30.0
                    raw["age_sec"] = round(age, 1)
                    return raw
        except Exception:
            pass
        try:
            meminfo = pathlib.Path("/proc/meminfo")
            if meminfo.is_file():
                for line in meminfo.read_text(encoding="utf-8", errors="ignore").splitlines():
                    if line.startswith("MemAvailable:"):
                        sup["mem_available_mb"] = round(int(line.split()[1]) / 1024.0, 1)
                        break
        except Exception:
            pass
        return sup

    def _query_daemon_safe(self, sock_path: str, payload: Dict[str, Any], timeout: float = 1.5) -> Dict[str, Any]:
        if not os.path.exists(sock_path):
            return {"ok": False, "online": False, "err": "socket_missing", **_OFFLINE}
        try:
            rep = _unix_rpc(sock_path, payload, timeout=timeout)
            if isinstance(rep, dict):
                rep.setdefault("online", True)
                return rep
            return {"ok": False, "online": True, "err": "bad_reply", **_OFFLINE}
        except (TimeoutError, socket.timeout) as exc:
            return {"ok": False, "online": False, "err": str(exc) or "timeout", **_SLOW}
        except Exception as exc:
            return {"ok": False, "online": False, "err": str(exc), **_OFFLINE}

    def collect_full_state(self) -> Dict[str, Any]:
        hal_st: Dict[str, Any] = {"ok": False, "online": False}
        try:
            hal_st = self.hald.get_state()
            hal_st["online"] = True
            hal_st["hald_reconnects"] = self.hald.state_snapshot().reconnects
            try:
                hal_st["volume"] = self.hald.get_volume()
            except Exception:
                pass
            try:
                hal_st["brightness"] = self.hald.get_brightness()
            except Exception:
                pass
            try:
                hal_st["audio"] = self.hald.audio_status()
                if isinstance(hal_st["audio"], dict) and "audio_boost" in hal_st["audio"]:
                    hal_st["audio_boost"] = hal_st["audio"]["audio_boost"]
            except Exception:
                pass
            try:
                hal_st["low_battery_config"] = self.hald.get_low_battery_config()
            except Exception:
                pass
            try:
                hal_st["deep_sleep_enabled"] = self.hald.get_deep_sleep()
            except Exception:
                pass
            try:
                hal_st["kws_threshold"] = self.hald.get_kws_threshold()
            except Exception:
                pass
        except Exception as exc:
            hal_st = {"ok": False, "online": False, "err": str(exc)}

        perc_st = self._query_daemon_safe(self.perc_socket, {"id": 1, "cmd": "status"}, timeout=1.0)
        intent_st = self._query_daemon_safe(self.intent_socket, {"id": 1, "cmd": "status"}, timeout=1.2)
        if intent_st.get("ok"):
            self._last_intent = (time.monotonic(), intent_st)
        elif time.monotonic() - self._last_intent[0] < 12.0 and os.path.exists(self.intent_socket):
            # Busy for a moment (loading a voice, tidying up the map). Not a reason to show that
            # the music stopped and the map is gone.
            intent_st = {**self._last_intent[1], "stale": True}
        music_st = (intent_st.get("music") if isinstance(intent_st.get("music"), dict) else None) or {
            "enabled": False,
            "state": "idle",
            "library_count": 0,
        }
        live_st = (intent_st.get("live") if isinstance(intent_st.get("live"), dict) else None) or {"active": False, "state": "idle"}
        parrot_st = (intent_st.get("parrot") if isinstance(intent_st.get("parrot"), dict) else None) or {
            "active": False,
            "state": "idle",
            "style": "squeaky",
        }
        ai_st = (intent_st.get("ai") if isinstance(intent_st.get("ai"), dict) else None) or {"chat_backend": "gemini"}
        tts_st = (intent_st.get("tts") if isinstance(intent_st.get("tts"), dict) else None) or {"backend": "elevenlabs"}
        spatial_st = (intent_st.get("spatial") if isinstance(intent_st.get("spatial"), dict) else None) or {"mode": "idle"}
        macros_st = (intent_st.get("macros") if isinstance(intent_st.get("macros"), dict) else None) or {"running": False}
        lang_st = (intent_st.get("language") if isinstance(intent_st.get("language"), dict) else None) or self._lang_store.get()
        offline_mode = bool(intent_st.get("offline_mode", ai_st.get("offline_mode", False)))
        sup_st = self._read_supervisor_status()
        try:
            wifi_st = self.wifi.get_status()
        except Exception:
            wifi_st = {"ok": False, "mode": "unknown", "profiles": []}
        log_files = list_log_files(self.log_dir)
        total_log_kb = round(sum(f["bytes"] for f in log_files) / 1024.0, 1)

        with self._screen_lock:
            scr = dict(self._screen_meta)

        return {
            "ok": True,
            "ts": round(time.time(), 3),
            "uptime_sec": round(time.time() - self.started_at, 1),
            "lan_ip": self.lan_ip,
            "port": self.port,
            "https_port": self.https_port if self._httpsd is not None else 0,
            "hald": hal_st,
            "perceptiond": perc_st,
            "intentd": intent_st,
            "music": music_st,
            "live": live_st,
            "parrot": parrot_st,
            "ai": ai_st,
            "offline_mode": offline_mode,
            "tts": tts_st,
            "language": lang_st,
            "macros": macros_st,
            "spatial": spatial_st,
            "supervisor": sup_st,
            "wifi": wifi_st,
            "screen": scr,
            "logs": {
                "dir": str(self.log_dir),
                "file_count": len(log_files),
                "total_kb": total_log_kb,
                "retention_hours": 48,
                "files": log_files,
            },
        }

    def _push_screen_nv12(self, nv12: bytes, bmp: bytes, mode: str, meta: Dict[str, Any]) -> Dict[str, Any]:
        with self._screen_push_lock:
            path = write_nv12_atomic(nv12, "/tmp/loona_web_screen.nv12")
            rep = self.hald.show_screen_nv12(path)
        if not rep.get("ok"):
            return {"ok": False, "reason": "screen_refused", "err": rep.get("err", ""), "hal": rep, "screen": dict(self._screen_meta),
                    "error": "Ecranul nu a primit imaginea", "error_en": "The screen didn't take the picture"}
        with self._screen_lock:
            self._screen_mode = mode
            self._screen_meta = {"mode": mode, "updated_at": round(time.time(), 3), **meta}
            if bmp:
                self._screen_bmp = bmp
        self.logger.info("webapp.screen", f"Pushed native 320x240 NV12 card mode={mode} ok={rep.get('ok')}")
        return {"ok": bool(rep.get("ok")), "hal": rep, "screen": dict(self._screen_meta)}

    def start(self) -> None:
        self.hald.start()
        self._watchdog_thr = threading.Thread(target=self._drive_watchdog_loop, name="webapp-drive-wd", daemon=True)
        self._watchdog_thr.start()

        app = self
        static_html_path = _WEB_DIR / "static" / "index.html"

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 75  # a phone that walked out of Wi-Fi range must not hold a thread forever

            def setup(self) -> None:
                super().setup()
                self._new_request()

            def _new_request(self) -> None:
                self._answered = False
                self._body_left = 0

            def parse_request(self) -> bool:
                self._new_request()
                ok = super().parse_request()
                if ok:
                    try:
                        self._body_left = max(0, int(self.headers.get("Content-Length") or "0"))
                    except ValueError:
                        self._body_left = 0
                        self.close_connection = True
                    if self.headers.get("Transfer-Encoding"):
                        self.close_connection = True
                return ok

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _skip_body(self) -> None:
                """An answer given before the body was read: throw the body away, or the rest of it
                would be taken for the next request on this connection."""
                if self._body_left > 64 * 1024 * 1024:
                    self.close_connection = True
                    return
                while self._body_left > 0:
                    got = self.rfile.read(min(65536, self._body_left))
                    if not got:
                        self.close_connection = True
                        return
                    self._body_left -= len(got)

            def _cookie(self, name: str) -> str:
                for part in (self.headers.get("Cookie") or "").split(";"):
                    k, _, v = part.strip().partition("=")
                    if k == name:
                        return v
                return ""

            def _check_auth(self) -> bool:
                if not app.auth_token:
                    return True
                auth_hdr = (self.headers.get("Authorization") or "").strip()
                got = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else auth_hdr
                if not got:
                    q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
                    got = str(q.get("token", "")).strip()
                if hmac.compare_digest(got.encode("utf-8"), app.auth_token.encode("utf-8")):
                    return True
                if hmac.compare_digest(self._cookie("loona_auth").encode("utf-8"), app.auth_cookie().encode("utf-8")):
                    return True
                self._send_json({"ok": False, "reason": "unauthorized", "error": "Codul de acces lipsește sau e greșit",
                                 "error_en": "The access code is missing or wrong"}, status=401)
                return False

            def _host_name(self) -> str:
                try:
                    return urllib.parse.urlsplit("//" + (self.headers.get("Host") or "")).hostname or ""
                except ValueError:
                    return "invalid.host"

            def _refused_host(self) -> bool:
                """Without an access code, being on the home network is the only protection: only its names are answered."""
                if app.auth_token or _is_home_name(self._host_name()):
                    return False
                self._send_json({"ok": False, "reason": "other_site", "error": "Deschide pagina la adresa IP a robotului",
                                 "error_en": "Open this page at the robot's IP address"}, status=403)
                return True

            def _from_another_site(self) -> bool:
                """A page of somebody else's, open in the same browser, must not be able to drive Loona."""
                if (self.headers.get("Sec-Fetch-Site") or "").lower() == "cross-site":
                    return True
                origin = (self.headers.get("Origin") or "").strip()
                if not origin:
                    return False
                try:
                    return (urllib.parse.urlsplit(origin).hostname or "") != self._host_name()
                except ValueError:
                    return True

            def _send_bytes(
                self,
                data: bytes,
                content_type: str,
                status: int = 200,
                cache_control: str = "no-store",
                extra_headers: Optional[Dict[str, str]] = None,
            ) -> None:
                try:
                    self._skip_body()
                    self._answered = True
                    self.send_response(status)
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(len(data)))
                    self.send_header("Cache-Control", cache_control)
                    self.send_header("X-Content-Type-Options", "nosniff")
                    if self.close_connection:
                        self.send_header("Connection", "close")
                    for k, v in (extra_headers or {}).items():
                        self.send_header(k, v)
                    self.end_headers()
                    self.wfile.write(data)
                except OSError:
                    self.close_connection = True  # nobody is there any more

            def _start_stream(self, content_type: str, **headers: str) -> None:
                """An answer whose length is not known in advance: it ends when the connection does."""
                self._answered = True
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("X-Content-Type-Options", "nosniff")
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()

            def _send_json(self, obj: Any, status: int = 200) -> None:
                if isinstance(obj, dict) and obj.get("ok") is False and not obj.get("error"):
                    obj = {**obj, "error": str(obj.get("err") or obj.get("reason") or "failed")}
                self._send_bytes(_to_json(obj), "application/json; charset=utf-8", status=status)

            def _send_video(self, data: bytes) -> None:
                """In the pieces the player asks for: Safari plays nothing from a server that cannot do that."""
                m = re.match(r"bytes=(\d*)-(\d*)$", self.headers.get("Range") or "")
                extra = {"Accept-Ranges": "bytes"}
                if not m or not (m.group(1) or m.group(2)):
                    self._send_bytes(data, "video/mp4", cache_control="max-age=86400", extra_headers=extra)
                    return
                size = len(data)
                first = int(m.group(1)) if m.group(1) else max(0, size - int(m.group(2)))
                last = min(size - 1, int(m.group(2))) if m.group(1) and m.group(2) else size - 1
                if first > last:
                    self._send_bytes(b"", "video/mp4", status=416, extra_headers={"Content-Range": f"bytes */{size}"})
                    return
                extra["Content-Range"] = f"bytes {first}-{last}/{size}"
                self._send_bytes(data[first : last + 1], "video/mp4", status=206, cache_control="max-age=86400", extra_headers=extra)

            def _fail(self, where: str, p: str, exc: Exception) -> None:
                """One place that turns whatever went wrong into an answer the page can explain."""
                app.logger.warn(where, f"{p} error: {type(exc).__name__}: {exc}")
                if self._answered:
                    self.close_connection = True  # mid-stream there is no way to send an error any more
                    return
                if isinstance(exc, ApiError):
                    self._send_json(exc.as_dict(), status=exc.status)
                elif isinstance(exc, (TimeoutError, socket.timeout)):  # not the same class before Python 3.10
                    self._send_json({"ok": False, **_SLOW, "detail": str(exc)}, status=503)
                elif isinstance(exc, OSError) or str(exc).startswith("hald RPC"):
                    self._send_json({"ok": False, **_OFFLINE, "detail": str(exc)}, status=503)
                elif isinstance(exc, (ValueError, TypeError, KeyError, OverflowError)):
                    self._send_json({"ok": False, "reason": "bad_request", "error": "Cererea nu e validă",
                                     "error_en": "That request isn't valid", "detail": str(exc)}, status=400)
                else:
                    self._send_json({"ok": False, "reason": "failed", "error": str(exc)}, status=500)

            def _read_raw(self, max_bytes: int = 8 * 1024 * 1024) -> bytes:
                if self._body_left > max_bytes:
                    mb = max_bytes / (1024.0 * 1024.0)
                    raise ApiError(413, "too_large", f"Fișierul e prea mare (cel mult {mb:g} MB)", f"That file is too large ({mb:g} MB at most)")
                n, self._body_left = self._body_left, 0
                data = self.rfile.read(n) if n > 0 else b""
                if len(data) < n:
                    self.close_connection = True
                    raise ValueError("the body was cut short")
                return data

            def _read_json(self, max_bytes: int = 512 * 1024) -> Dict[str, Any]:
                raw = self._read_raw(max_bytes=max_bytes)
                if not raw:
                    return {}
                obj = json.loads(raw.decode("utf-8", "replace"))
                if not isinstance(obj, dict):
                    raise ValueError("JSON body must be an object")
                return obj

            def _send_event(self, no: int, ev: Dict[str, Any]) -> None:
                self.wfile.write(f"id: {app._boot_id}-{no}\ndata: ".encode("ascii") + _to_json(ev) + b"\n\n")

            def do_GET(self) -> None:
                parsed = urllib.parse.urlparse(self.path)
                p = parsed.path
                if p in _CAPTIVE_PROBE_PATHS and app.wifi.is_ap_active():
                    ap_cfg = app.wifi.get_ap_config()
                    target = f"http://{ap_cfg['ip']}:{app.port}/#wifi"
                    self._send_bytes(
                        f'<html><head><meta http-equiv="refresh" content="0;url={target}"></head><body>Redirecting...</body></html>'.encode("utf-8"),
                        "text/html; charset=utf-8",
                        status=302,
                        extra_headers={"Location": target},
                    )
                    return
                if self._refused_host():
                    return
                q = dict(urllib.parse.parse_qsl(parsed.query))

                if p in ("/", "/index.html"):
                    try:
                        html, packed, tag = app.page(static_html_path)
                    except OSError:
                        self._send_bytes(b"<h1>Loona: static/index.html is missing</h1>", "text/html; charset=utf-8", status=500)
                        return
                    head = {"ETag": tag, "Vary": "Accept-Encoding"}
                    if tag in (self.headers.get("If-None-Match") or ""):
                        self._send_bytes(b"", "text/html; charset=utf-8", status=304, cache_control="no-cache", extra_headers=head)
                    elif "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
                        self._send_bytes(packed, "text/html; charset=utf-8", cache_control="no-cache", extra_headers={**head, "Content-Encoding": "gzip"})
                    else:
                        self._send_bytes(html, "text/html; charset=utf-8", cache_control="no-cache", extra_headers=head)
                    return
                if p == "/manifest.json":
                    self._send_bytes(_MANIFEST_JSON, "application/manifest+json", cache_control="max-age=3600")
                    return
                if p == "/icon.svg":
                    self._send_bytes(_ICON_SVG, "image/svg+xml", cache_control="max-age=86400")
                    return
                if p.startswith("/static/i18n/"):
                    rest = p[len("/static/i18n/") :]
                    if not rest.endswith(".json"):
                        self._send_json({"ok": False, "reason": "bad_request", "error": "Cod de limbă invalid", "error_en": "Invalid language code"}, status=400)
                        return
                    code_safe = rest[: -len(".json")]
                    if not _I18N_CODE_RE.fullmatch(code_safe):
                        self._send_json({"ok": False, "reason": "bad_request", "error": "Cod de limbă invalid", "error_en": "Invalid language code"}, status=400)
                        return
                    pack = app._read_i18n_pack(code_safe)
                    if pack is None:
                        self._send_json({"ok": False, "reason": "not_found", "error": "Pachetul de limbă nu există", "error_en": "Language pack not found"}, status=404)
                        return
                    raw_i18n, packed_i18n = pack
                    if "gzip" in (self.headers.get("Accept-Encoding") or "").lower() and len(raw_i18n) > 1024:
                        self._send_bytes(
                            packed_i18n,
                            "application/json; charset=utf-8",
                            cache_control="no-cache",
                            extra_headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
                        )
                    else:
                        self._send_bytes(raw_i18n, "application/json; charset=utf-8", cache_control="no-cache")
                    return
                if p == "/health":
                    self._send_json({"ok": True, "service": "loona-webapp", "uptime_sec": round(time.time() - app.started_at, 1)})
                    return

                if p == "/ca.pem":  # public by nature: a phone installs it before it can trust the HTTPS page
                    try:
                        ca = (app._cfg.certs_dir / local_tls.CA_CERT).read_bytes()
                    except OSError:
                        self._send_json({"ok": False, "reason": "not_found", "error": "Certificatul nu e gata încă",
                                         "error_en": "The certificate isn't ready yet"}, status=404)
                        return
                    self._send_bytes(ca, "application/x-x509-ca-cert", extra_headers={
                        "Content-Disposition": 'attachment; filename="loona-local-ca.pem"'})
                    return

                if not self._check_auth():
                    return

                try:
                    if p == "/api/state":
                        self._send_json(app.collect_full_state())
                        return

                    if p == "/api/events":
                        sub_q: queue.Queue = queue.Queue(maxsize=128)
                        with app._sse_lock:
                            app._sse_clients.append(sub_q)
                            backlog = app._missed_events(self.headers.get("Last-Event-ID") or "")
                        try:
                            self._start_stream("text/event-stream; charset=utf-8")
                            # "replay" marks what already happened, so the page lists it without acting on it again
                            resumed = bool(self.headers.get("Last-Event-ID"))
                            for no, ev in backlog:
                                self._send_event(no, ev if resumed else {**ev, "replay": True})
                            self.wfile.flush()
                            quiet = 0
                            while not app._stop_ev.is_set():
                                try:
                                    self._send_event(*sub_q.get(timeout=2.0))
                                    quiet = 0
                                except queue.Empty:
                                    quiet += 1
                                    if quiet % 6:
                                        continue
                                    self.wfile.write(b": ping\n\n")
                                self.wfile.flush()
                        except OSError:
                            pass
                        finally:
                            with app._sse_lock:
                                if sub_q in app._sse_clients:
                                    app._sse_clients.remove(sub_q)
                        return

                    if p == "/api/catalog":
                        cats = sorted({str(i.get("category") or "Altele") for i in app._catalog_intents})
                        self._send_json({"ok": True, "modes": _MODE_META, "categories": cats, "intents": app._catalog_intents})
                        return

                    if p == "/api/memory":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "get_memory"}, timeout=2.0)
                        self._send_json(rep)
                        return

                    if p == "/api/objects":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "objects_status"}, timeout=2.5)
                        self._send_json(rep)
                        return

                    if p == "/api/screen/preview.bmp":
                        with app._screen_lock:
                            bmp = app._screen_bmp
                        self._send_bytes(bmp, "image/bmp", cache_control="no-store")
                        return

                    # ---- Real-Time Eye & Face Theme Engine (loona-hald C++) ----
                    if p == "/api/theme":
                        rep = app.hald.get_face_theme()
                        self._send_json(
                            {
                                "ok": bool(rep.get("ok", True)),
                                "theme": rep.get("theme") or {},
                                "packs": _FACE_PACKS_META,
                                "palettes": _FACE_PALETTES_META,
                                "modes": _FACE_MODES_META,
                            }
                        )
                        return

                    if p == "/api/theme/preview.bmp":
                        pk = str(q.get("pack") or "").strip()
                        pl = str(q.get("palette") or "").strip()
                        prev_path = f"/tmp/loona_face_prev_{os.getpid()}_{threading.get_ident()}.bmp"
                        rep = app.hald.get_face_preview(path=prev_path, pack=pk, palette=pl)
                        fp = pathlib.Path(str(rep.get("path") or prev_path))
                        if not rep.get("ok") or not fp.is_file():
                            self._send_json({"ok": False, "reason": "no_preview", "error": rep.get("err") or "preview_unavailable"}, status=503)
                            return
                        data_bmp = fp.read_bytes()
                        try:
                            fp.unlink()
                        except OSError:
                            pass
                        self._send_bytes(data_bmp, "image/bmp", cache_control=("max-age=60" if (pk or pl) else "no-store"))
                        return

                    if p == "/api/music/status":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "music_status"}, timeout=2.0)
                        st = rep.get("music") if isinstance(rep.get("music"), dict) else {"enabled": False, "state": "idle", "library_count": 0}
                        self._send_json({"ok": bool(rep.get("ok", True)), **st})
                        return

                    if p == "/api/music/library":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "music_library"}, timeout=2.5)
                        tracks = rep.get("tracks") if isinstance(rep.get("tracks"), list) else []
                        mu = rep.get("music") if isinstance(rep.get("music"), dict) else {}
                        self._send_json({"ok": True, "tracks": tracks, "total_mb": mu.get("library_mb", 0.0), "music": mu})
                        return

                    if p == "/api/radio/presets":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "radio_presets"}, timeout=2.0)
                        self._send_json({"ok": True, "stations": rep.get("presets") or []})
                        return

                    # ---- Native Gemini Live Voice ----
                    if p == "/api/live/status":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "live_status"}, timeout=2.0)
                        self._send_json({"ok": bool(rep.get("ok")), "live": rep.get("live") or {"active": False, "state": "idle"}})
                        return

                    # ---- Native Parrot / Papagal Mode ----
                    if p == "/api/parrot/status":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "parrot_status"}, timeout=2.0)
                        self._send_json(
                            {
                                "ok": bool(rep.get("ok")),
                                "parrot": rep.get("parrot") or {"active": False, "state": "idle", "style": "squeaky"},
                            }
                        )
                        return

                    # ---- Native Camera Snapshot, Live MJPEG Stream & Gallery ----
                    if p == "/api/camera/snapshot.jpg":
                        if self._from_another_site():
                            self._send_json({"ok": False, "reason": "other_site", "error": "Cererea a venit de pe alt site și a fost refuzată",
                                             "error_en": "That request came from another website and was refused"}, status=403)
                            return
                        qual = max(30, min(95, int(q.get("quality") or "82")))
                        snap = pathlib.Path(f"/tmp/loona_web_snap_{os.getpid()}_{secrets.token_hex(4)}.jpg")
                        try:
                            rep = app.perc.capture_snapshot(path=str(snap), quality=qual)
                            if not rep.get("ok") or not snap.is_file():
                                raise ApiError(503, "camera_unavailable", "Camera nu răspunde acum", "The camera isn't responding right now")
                            jpg = snap.read_bytes()
                        finally:
                            try:
                                snap.unlink()
                            except OSError:
                                pass
                        self._send_bytes(jpg, "image/jpeg", cache_control="no-store")
                        return

                    if p == "/api/camera/stream.mjpg":
                        if self._from_another_site():
                            self._send_json({"ok": False, "reason": "other_site", "error": "Cererea a venit de pe alt site și a fost refuzată",
                                             "error_en": "That request came from another website and was refused"}, status=403)
                            return
                        live = pathlib.Path(_CAM_LIVE)
                        fps = max(2, min(15, int(q.get("fps") or "8")))
                        vid = app.camera_join(fps, max(40, min(92, int(q.get("quality") or "72"))))
                        try:
                            self._start_stream("multipart/x-mixed-replace; boundary=loonaframe")
                            last_mtime = 0.0
                            last_new = woken = time.monotonic()
                            while not app._stop_ev.is_set():
                                now = time.monotonic()
                                try:
                                    mtime = live.stat().st_mtime
                                    # A picture left over from before this stream was started is not "live"
                                    data = live.read_bytes() if mtime != last_mtime and mtime >= app._cam_since - 0.05 else b""
                                except OSError:
                                    mtime, data = 0.0, b""
                                if len(data) >= 32 and data[:2] == b"\xff\xd8":
                                    last_mtime = mtime
                                    last_new = now
                                    self.wfile.write(
                                        b"--loonaframe\r\nContent-Type: image/jpeg\r\nContent-Length: "
                                        + str(len(data)).encode("ascii") + b"\r\n\r\n" + data + b"\r\n"
                                    )
                                    self.wfile.flush()
                                elif now - last_new > 20.0:
                                    break  # the page notices the end and offers to try again
                                elif now - max(last_new, woken) > 3.0:
                                    woken = now
                                    app.camera_wake()
                                time.sleep(0.5 / fps)
                        except OSError:
                            pass
                        finally:
                            app.camera_leave(vid)
                        return

                    if p in ("/api/camera/stream.mp4", "/api/camera/stream.h264"):
                        if self._from_another_site():
                            self._send_json({"ok": False, "reason": "other_site", "error": "Cererea a venit de pe alt site și a fost refuzată",
                                             "error_en": "That request came from another website and was refused"}, status=403)
                            return
                        res = "1600x1200" if str(q.get("res") or "") == "1600x1200" else "800x600"
                        fps = max(5, min(30, int(q.get("fps") or "20")))
                        vid, sock_path = app.h264_join(res, fps)
                        try:
                            # Wait briefly for perceptiond to finish binding the AF_UNIX broadcaster
                            wait_dl = time.monotonic() + 2.5
                            while not os.path.exists(sock_path) and time.monotonic() < wait_dl:
                                time.sleep(0.03)
                            if not os.path.exists(sock_path):
                                raise ApiError(503, "h264_unavailable", "Stream-ul H.264 nu a pornit", "The H.264 stream did not start")
                            if p == "/api/camera/stream.h264":
                                self._start_stream("video/H264")
                                for _pts, _flags, annexb in iter_h264_socket_packets(sock_path, connect_timeout=2.5, read_timeout=6.0):
                                    if app._stop_ev.is_set():
                                        break
                                    self.wfile.write(annexb)
                                    self.wfile.flush()
                            else:
                                mux = Fmp4Muxer(default_fps=fps)
                                started = False
                                for pts_us, _flags, annexb in iter_h264_socket_packets(sock_path, connect_timeout=2.5, read_timeout=4.0):
                                    if app._stop_ev.is_set():
                                        break
                                    segs = mux.feed_annexb(annexb, pts_us=pts_us)
                                    if not segs:
                                        continue
                                    if not started:
                                        self._start_stream("video/mp4", X_Loona_Codec=mux.mime_codec)
                                        started = True
                                    for seg in segs:
                                        self.wfile.write(seg)
                                    self.wfile.flush()
                                if not started:
                                    raise ApiError(503, "h264_unavailable", "Stream-ul H.264 nu a livrat cadre", "The H.264 stream delivered no frames")
                        except OSError:
                            pass
                        finally:
                            app.h264_leave(vid)
                        return

                    # ---- Multi-Wi-Fi & AP Captive Portal ----
                    if p == "/api/wifi/status":
                        self._send_json(app.wifi.get_status())
                        return

                    if p == "/api/wifi/scan":
                        self._send_json({"ok": True, "networks": app.wifi.scan_networks()})
                        return

                    # ---- Choreography / Macro Studio ----
                    if p == "/api/macros":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "macros_list"}, timeout=3.0)
                        if rep.get("ok"):
                            rep.update(_studio_facts())
                        self._send_json(rep, status=(200 if rep.get("ok") else 503))
                        return

                    if p == "/api/macros/status":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "macros_list"}, timeout=3.0)
                        self._send_json({"ok": bool(rep.get("ok")), "runner": rep.get("runner") or {"running": False}}, status=(200 if rep.get("ok") else 503))
                        return

                    if p.startswith("/api/tricks/") and p.endswith(".mp4"):
                        clip = app.trick_clip(p[len("/api/tricks/") : -4])
                        if clip is None:
                            self._send_json({"ok": False, "reason": "not_found", "error": "Nu mai există", "error_en": "It no longer exists"}, status=404)
                            return
                        self._send_video(clip.read_bytes())
                        return

                    if p == "/api/gallery":
                        rep = app._query_daemon_safe(
                            app.intent_socket,
                            {"id": 1, "cmd": "gallery_list", "limit": int(q.get("limit", "60") or "60")},
                            timeout=2.5,
                        )
                        self._send_json(rep)
                        return

                    if p.startswith("/api/gallery/"):
                        fname = pathlib.Path(urllib.parse.unquote(p[len("/api/gallery/") :])).name
                        gdir = app._resolve_gallery_dir()
                        if not fname or not fname.endswith(".jpg") or gdir is None:
                            self._send_json({"ok": False, "reason": "not_found", "error": "Nu mai există", "error_en": "It no longer exists"}, status=404)
                            return
                        fpath = gdir / fname
                        if not fpath.is_file():
                            self._send_json({"ok": False, "reason": "not_found", "error": "Nu mai există", "error_en": "It no longer exists"}, status=404)
                            return
                        self._send_bytes(fpath.read_bytes(), "image/jpeg", cache_control="max-age=300")
                        return

                    # ---- Native Face Enrollment ----
                    if p == "/api/faces":
                        self._send_json(app.list_faces())
                        return

                    # ---- Interactive Illustrated Stories ----
                    if p == "/api/stories":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "stories_list"}, timeout=3.0)
                        self._send_json(rep)
                        return

                    if p.startswith("/api/stories/"):
                        sid = urllib.parse.unquote(p[len("/api/stories/") :]).strip()
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "stories_get", "story_id": sid}, timeout=3.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 404))
                        return

                    if p == "/api/tts/status":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "tts_status"}, timeout=3.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 503))
                        return

                    # ---- Multilingual Language, TinyASR Models & TH1520 Wake Phrases ----
                    if p == "/api/language":
                        self._send_json(app.get_language_settings())
                        return

                    if p == "/api/stt/models":
                        self._send_json(app.get_stt_models_status())
                        return

                    if p == "/api/wake-phrases":
                        self._send_json(app.get_wake_phrases(preview_text=str(q.get("preview") or "").strip()))
                        return

                    if p == "/api/settings":
                        st = app.collect_full_state()
                        self._send_json(
                            {
                                "ok": True,
                                "volume": (st.get("hald") or {}).get("volume"),
                                "brightness": (st.get("hald") or {}).get("brightness"),
                                "deep_sleep_enabled": (st.get("hald") or {}).get("deep_sleep_enabled", False),
                                "kws_threshold": (st.get("hald") or {}).get("kws_threshold"),
                                "low_battery_config": (st.get("hald") or {}).get("low_battery_config"),
                                "ai": st.get("ai") or {},
                                "tts": st.get("tts") or {},
                            }
                        )
                        return

                    # ---- Native Full-Stack 2D/3D Spatial Home Map & SLAM GET Endpoints ----
                    if p == "/api/spatial/state":
                        inc3d = str(q.get("include_3d", "0")).lower() not in ("0", "false", "no")
                        rep = _unix_rpc(
                            app.intent_socket,
                            {"id": 1, "cmd": "spatial_state", "include_3d": inc3d},
                            timeout=6.0,
                        )
                        self._send_json(rep, status=(200 if rep.get("ok", True) else 503))
                        return
                    if p == "/api/spatial/maps":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "spatial_maps"}, timeout=4.0)
                        self._send_json({"ok": bool(rep.get("ok", True)), "maps": rep.get("maps") or []})
                        return
                    if p == "/api/spatial/maps/export":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "spatial_maps_export"}, timeout=10.0)
                        if not rep.get("ok"):
                            self._send_json(rep, status=500)
                            return
                        self._send_json(rep.get("map") or {})
                        return
                    if p == "/api/spatial/llm_context":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "spatial_llm_context"}, timeout=3.0)
                        self._send_json(rep.get("context") if isinstance(rep.get("context"), dict) else rep)
                        return
                    if p == "/api/spatial/calibration":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "spatial_calibration_get"}, timeout=3.0)
                        self._send_json({"ok": bool(rep.get("ok", True)), "calibration": rep.get("calibration") or {}})
                        return
                    if p == "/api/spatial/record/list":
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "spatial_record_list"}, timeout=4.0)
                        self._send_json(
                            {
                                "ok": bool(rep.get("ok", True)),
                                "status": rep.get("status") or {},
                                "sessions": rep.get("sessions") or [],
                            }
                        )
                        return
                    if p == "/api/spatial/record/download":
                        sid = str(q.get("id", "")).strip()
                        if not sid:
                            self._send_json({"ok": False, "reason": "bad_request", "error": "Lipsește înregistrarea", "error_en": "No recording was given"}, status=400)
                            return
                        rep = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "spatial_record_list"}, timeout=3.0)
                        rec_dir = pathlib.Path(str(rep.get("recordings_dir") or app._cfg.state_dir / "spatial" / "recordings"))
                        recorder = SpatialRecorder(rec_dir)
                        if not recorder.has_session(sid):
                            raise ApiError(404, "not_found", "Înregistrarea nu mai există", "That recording no longer exists")
                        safe = "".join(ch for ch in sid if ch.isascii() and (ch.isalnum() or ch in "_-")) or "recording"
                        # Written straight to the browser: a long recording is bigger than the robot's free memory
                        self._start_stream("application/zip", Content_Disposition=f'attachment; filename="loona_rec_{safe}.zip"')
                        recorder.write_zip(sid, self.wfile)
                        return

                    if p == "/api/logs":
                        res = query_logs(
                            app.log_dir,
                            component=str(q.get("component", "all")),
                            min_level=str(q.get("level", "DEBUG")),
                            search=str(q.get("search", "")),
                            limit=int(q.get("limit", "250") or "250"),
                            include_archives=str(q.get("archives", "0")).lower() in ("1", "true", "yes"),
                        )
                        self._send_json({"ok": True, **res})
                        return

                    if p == "/api/logs/download":
                        snaps = app.collect_full_state()
                        zdata = build_diagnostics_zip(app.log_dir, live_snapshots=snaps)
                        ts = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                        self._send_bytes(
                            zdata,
                            "application/zip",
                            extra_headers={"Content-Disposition": f'attachment; filename="loona_hal_diag_{ts}.zip"'},
                        )
                        return

                    self._send_json({"ok": False, "error": f"unknown endpoint {p}"}, status=404)
                except Exception as exc:
                    self._fail("webapp.get", p, exc)

            def do_POST(self) -> None:
                if self._refused_host():
                    return
                parsed = urllib.parse.urlparse(self.path)
                p = parsed.path
                if self._from_another_site():
                    self._send_json({"ok": False, "reason": "other_site", "error": "Comanda a venit de pe alt site și a fost refuzată",
                                     "error_en": "That command came from another website and was refused"}, status=403)
                    return
                if p == "/api/login":
                    try:
                        given = str(self._read_json(max_bytes=4096).get("token") or "").strip()
                    except Exception as exc:
                        self._fail("webapp.post", p, exc)
                        return
                    if app.auth_token and not hmac.compare_digest(given.encode("utf-8"), app.auth_token.encode("utf-8")):
                        time.sleep(0.7)  # makes guessing slow
                        self._send_json({"ok": False, "reason": "unauthorized", "error": "Codul de acces e greșit", "error_en": "That access code is wrong"}, status=401)
                        return
                    self._send_bytes(_to_json({"ok": True}), "application/json; charset=utf-8", extra_headers={
                        "Set-Cookie": f"loona_auth={app.auth_cookie() if app.auth_token else ''}; Path=/; Max-Age=31536000; HttpOnly; SameSite=Strict"})
                    return
                if not self._check_auth():
                    return
                q = dict(urllib.parse.parse_qsl(parsed.query))
                ct = (self.headers.get("Content-Type") or "").lower()

                try:
                    # ---- Binary-capable uploads: Walkie-Talkie & Screen Image ----
                    if p == "/api/walkie":
                        if "application/json" in ct:
                            body = self._read_json(max_bytes=8 * 1024 * 1024)
                            b64 = str(body.get("audio_b64") or "").strip()
                            if ";base64," in b64:
                                b64 = b64.split(";base64,", 1)[1]
                            raw_audio = base64.b64decode(b64) if b64 else b""
                            ext = str(body.get("ext") or "wav")
                            chirp = bool(body.get("chirp", True))
                        else:
                            raw_audio = self._read_raw(max_bytes=8 * 1024 * 1024)
                            ext = str(q.get("ext") or ("wav" if "wav" in ct else "webm"))
                            chirp = str(q.get("chirp", "1")).lower() not in ("0", "false")
                        pcm = _decode_walkie_to_pcm16_16k(raw_audio, ext=ext, chirp=chirp)
                        rep = app.hald.play_audio_pcm(pcm, sample_rate=16000, clear=True)
                        app.logger.info("webapp.walkie", f"Played walkie-talkie {len(pcm)} B PCM ({round(len(pcm)/32000.0, 2)}s)")
                        self._send_json({"ok": bool(rep.get("ok")), "pcm_bytes": len(pcm), "duration_sec": round(len(pcm) / 32000.0, 2), "hal": rep})
                        return

                    if p == "/api/screen/image":
                        if "application/json" in ct:
                            body = self._read_json(max_bytes=8 * 1024 * 1024)
                            b64 = str(body.get("image_b64") or "").strip()
                            if ";base64," in b64:
                                b64 = b64.split(";base64,", 1)[1]
                            raw_img = base64.b64decode(b64) if b64 else b""
                        else:
                            raw_img = self._read_raw(max_bytes=8 * 1024 * 1024)
                        nv12, bmp = convert_image_to_nv12(raw_img)
                        res = app._push_screen_nv12(nv12, bmp, "image", {"bytes": len(raw_img)})
                        self._send_json(res)
                        return

                    if p == "/api/music/upload":
                        raw_audio = self._read_raw(max_bytes=20 * 1024 * 1024)
                        fname = pathlib.Path(str(q.get("filename") or "upload.mp3")).name
                        tmp_up = pathlib.Path(f"/tmp/loona_web_upload_{os.getpid()}_{secrets.token_hex(4)}.bin")
                        tmp_up.write_bytes(raw_audio)
                        try:
                            rep = _unix_rpc(
                                app.intent_socket,
                                {
                                    "id": 1,
                                    "cmd": "music_upload",
                                    "temp_path": str(tmp_up),
                                    "filename": fname,
                                    "title": str(q.get("title") or ""),
                                    "artist": str(q.get("artist") or ""),
                                    "play_now": str(q.get("play", "0")).lower() in ("1", "true", "yes"),
                                },
                                timeout=20.0,
                            )
                        finally:
                            if tmp_up.exists():
                                try:
                                    tmp_up.unlink()
                                except OSError:
                                    pass
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return

                    max_json_bytes = 8 * 1024 * 1024 if p in ("/api/spatial/maps/import", "/api/spatial/record/frame") else 512 * 1024
                    body = self._read_json(max_bytes=max_json_bytes)

                    # ---- Direct HAL Motor / Head / Ears / LEDs / Stop / Autonomous ----
                    if p == "/api/control/drive":
                        wl = max(-900, min(900, int(body.get("wheel_l", 0))))
                        wr = max(-900, min(900, int(body.get("wheel_r", 0))))
                        seq = body.get("seq")
                        speed = None
                        if "v" in body or "w" in body:
                            v, w = float(body.get("v", 0)), float(body.get("w", 0))
                            if not (math.isfinite(v) and math.isfinite(w)):
                                raise ValueError("speed")
                            speed = (max(-0.6, min(0.6, v)), max(-3.0, min(3.0, w)))
                        self._send_json(app.drive(wl, wr, client=str(body.get("client") or "")[:40],
                                                  seq=(float(seq) if seq is not None else None), speed=speed))
                        return

                    if p == "/api/control/head":
                        # Real hardware waist angle range is 0..1200 (neutral 400; spi_protocol.hpp:73)
                        raw_w = int(body.get("waist_l", body.get("pitch", 400)))
                        waist = max(0, min(1200, raw_w))
                        rep = app.hald.set_motors(waist_l=waist, waist_r=waist)
                        self._send_json({"ok": bool(rep.get("ok")), "waist": waist, "pitch": waist})
                        return

                    if p == "/api/control/ears":
                        # Real hardware ear angle range is 0..3000 (neutral 1200; spi_protocol.hpp:75)
                        el = max(0, min(3000, int(body.get("ear_l", 1200))))
                        er = max(0, min(3000, int(body.get("ear_r", 1200))))
                        rep = app.hald.set_motors(ear_l=el, ear_r=er)
                        self._send_json({"ok": bool(rep.get("ok")), "ear_l": el, "ear_r": er})
                        return

                    if p == "/api/control/leds":
                        l_val = max(0, min(100, int(body.get("left", 0))))
                        r_val = max(0, min(100, int(body.get("right", 0))))
                        rep = app.hald.set_leds(l_val, r_val)
                        self._send_json({"ok": bool(rep.get("ok")), "left": l_val, "right": r_val})
                        return

                    if p == "/api/control/stop":
                        self._send_json(app.emergency_stop())
                        return

                    if p == "/api/control/stay":
                        self._send_json(app.stay())
                        return

                    if p == "/api/control/autonomous":
                        with app._drive_lock:
                            app._drive_active = False
                        app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "spatial_learning_stop", "release_control": True}, timeout=1.5)
                        app.hald.set_motors(wheel_l=0, wheel_r=0)
                        app.hald.stay(False)
                        rep = app.hald.switch_mode(MODE_GROUND)
                        with app._screen_lock:
                            app._screen_mode = "native"
                            app._screen_meta = {"mode": "native", "updated_at": round(time.time(), 3)}
                        app.logger.info("webapp.control", "Switched back to autonomous GROUND mode")
                        self._send_json({"ok": bool(rep.get("ok")), "hal": rep})
                        return

                    if p == "/api/control/wakeup":
                        score = float(body.get("score", 0.95))
                        rep = app.hald.inject_inner(400110, score=score, doa_raw=int(body.get("doa_raw", 0)))
                        app.logger.info("webapp.control", "Manual KWS wakeup triggered from Web App")
                        self._send_json({"ok": bool(rep.get("ok")), "hal": rep})
                        return

                    if p == "/api/audio/stop":
                        rep = app.hald.stop_audio()
                        self._send_json({"ok": bool(rep.get("ok")), "hal": rep})
                        return

                    # ---- Native Actions, Intents & Modes ----
                    if p == "/api/action/intent":
                        name = str(body.get("intent") or "").strip()
                        ev_code = int(body.get("event_code") or 0)
                        if ev_code <= 0 and name:
                            ev_code = int(VERIFIED_MATERIAL_DB_EVENTS.get(name, 0))
                            if ev_code <= 0:
                                for item in app._catalog_intents:
                                    if item["intent"].lower() == name.lower():
                                        ev_code = int(item["event_code"])
                                        break
                        if ev_code <= 0:
                            self._send_json({"ok": False, "reason": "unknown_intent", "error": f"Loona nu știe asta: {name}", "error_en": f"Loona doesn't know that one: {name}"}, status=400)
                            return
                        # Through the brain, or it takes the change of mode for a wake-up, listens and cuts the act short
                        rep = app._query_daemon_safe(
                            app.intent_socket, {"id": 1, "cmd": "play_event", "event_code": ev_code}, timeout=5.0
                        )
                        if not rep.get("handled"):
                            app.hald.switch_state(STATE_VOICE_STANDBY)
                            rep = app.hald.inject_event(ev_code)
                        app.logger.info("webapp.action", f"Executed intent={name} ev={ev_code} handled={rep.get('handled')}")
                        self._send_json({"ok": bool(rep.get("ok")), "handled": bool(rep.get("handled")), "intent": name, "event_code": ev_code, "hal": rep})
                        return

                    if p == "/api/action/mode":
                        mid = int(body.get("mode_id", MODE_GROUND))
                        if mid in (MODE_GROUND, MODE_FACE):  # picked by hand, so no longer told to stay
                            app.hald.stay(False)
                        if mid == MODE_DANCE:
                            rep = app.hald.switch_state(STATE_DANCE_SHOW)
                            if not rep.get("ok"):
                                rep = app.hald.switch_mode(MODE_DANCE)
                        else:
                            rep = app.hald.switch_mode(mid)
                        app.logger.info("webapp.action", f"Switched mode_id={mid} ok={rep.get('ok')}")
                        self._send_json({"ok": bool(rep.get("ok")), "mode_id": mid, "hal": rep})
                        return

                    # ---- AI Chat, TTS Speak, Web Search & Memory (via loona-intentd) ----
                    if p == "/api/chat":
                        text = str(body.get("text") or "").strip()
                        if not text:
                            self._send_json({"ok": False, "reason": "empty", "error": "Scrie mai întâi ceva", "error_en": "Type something first"}, status=400)
                            return
                        speak = bool(body.get("speak", True))
                        rep = _unix_rpc(
                            app.intent_socket,
                            {"id": 1, "cmd": "utterance", "text": text, "speak": speak, "lang": app._clean_opt_lang(body.get("lang"))},
                            timeout=60.0,
                        )
                        app.logger.info("webapp.chat", f"Chat '{text[:48]}' -> kind={rep.get('action_kind')} ok={rep.get('ok')}")
                        self._send_json(rep)
                        return

                    if p == "/api/speak":
                        text = str(body.get("text") or "").strip()
                        if not text:
                            self._send_json({"ok": False, "reason": "empty", "error": "Scrie mai întâi ceva", "error_en": "Type something first"}, status=400)
                            return
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "say", "text": text, "lang": app._clean_opt_lang(body.get("lang"))}, timeout=50.0)
                        app.logger.info("webapp.speak", f"Speak '{text[:48]}' ok={rep.get('ok')}")
                        self._send_json(rep)
                        return

                    if p == "/api/web/search":
                        query = str(body.get("query") or "").strip()
                        if not query:
                            self._send_json({"ok": False, "reason": "empty", "error": "Scrie ce să caut", "error_en": "Type what to look for"}, status=400)
                            return
                        speak = bool(body.get("speak", False))
                        if app._search_chat is None and not app.mock_providers:
                            raise ApiError(
                                503, "search_unavailable", "Căutarea pe internet nu e configurată", "Web search isn't set up"
                            )
                        cur_it = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "get_ai_config"}, timeout=1.0)
                        if (cur_it.get("ai") or {}).get("offline_mode"):
                            raise ApiError(
                                400,
                                "offline_mode_active",
                                "Căutarea pe internet este oprită în modul 100% Offline (Vacanță)",
                                "Web search is disabled in 100% Offline (Vacation) Mode",
                            )
                        eff_search_lang = app.text_lang(query, body.get("lang") or app.default_language())
                        if app._search_chat is None:
                            ans = f"[MOCK] Rezultat web pentru: {query}"
                            sources: List[Dict[str, str]] = []
                        else:
                            res_s = app._search_chat.search_web(query, lang=eff_search_lang)
                            ans = str(res_s.get("answer") or res_s.get("text") or "").strip()
                            sources = list(res_s.get("sources") or [])
                        tts_rep = None
                        if speak and ans:
                            try:
                                tts_rep = _unix_rpc(
                                    app.intent_socket,
                                    {"id": 1, "cmd": "say", "text": ans, "lang": app._clean_opt_lang(body.get("lang")) or eff_search_lang},
                                    timeout=50.0,
                                )
                            except Exception as exc:
                                tts_rep = {"ok": False, "err": str(exc)}
                        self._send_json({"ok": True, "query": query, "answer": ans, "sources": sources, "tts": tts_rep})
                        return

                    if p == "/api/memory":
                        action = str(body.get("action") or "add_note").strip()
                        if action == "clear":
                            rep = app._query_daemon_safe(
                                app.intent_socket,
                                {"id": 1, "cmd": "clear_memory", "clear_notes": bool(body.get("clear_notes", False))},
                                timeout=3.0,
                            )
                        elif action == "delete_note":
                            payload_dn: Dict[str, Any] = {"id": 1, "cmd": "delete_note"}
                            if "index" in body and body.get("index") is not None:
                                payload_dn["index"] = int(body["index"])
                            if body.get("note") or body.get("text"):
                                payload_dn["note"] = str(body.get("note") or body.get("text") or "").strip()
                            rep = app._query_daemon_safe(app.intent_socket, payload_dn, timeout=3.0)
                        else:
                            note = str(body.get("note") or "").strip()
                            if not note:
                                self._send_json({"ok": False, "reason": "empty", "error": "Scrie mai întâi ceva", "error_en": "Type something first"}, status=400)
                                return
                            rep = app._query_daemon_safe(
                                app.intent_socket,
                                {"id": 1, "cmd": "add_note", "note": note},
                                timeout=3.0,
                            )
                        self._send_json(rep)
                        return

                    # ---- Proactive Autonomy Controls ----
                    if p == "/api/proactive":
                        if "enabled" in body or "greet_family_by_name" in body:
                            pcfg_req: Dict[str, Any] = {"id": 1, "cmd": "proactive_config"}
                            if "enabled" in body:
                                pcfg_req["enabled"] = bool(body["enabled"])
                            if "greet_family_by_name" in body:
                                pcfg_req["greet_family_by_name"] = bool(body["greet_family_by_name"])
                            rep = app._query_daemon_safe(
                                app.intent_socket,
                                pcfg_req,
                                timeout=3.0,
                            )
                            self._send_json(rep)
                            return
                        rep = app._query_daemon_safe(
                            app.intent_socket,
                            {"id": 1, "cmd": "proactive_tick", "force": bool(body.get("force", True))},
                            timeout=10.0,
                        )
                        self._send_json(rep)
                        return

                    # ---- Local COCO-80 Funny Object Curiosity Controls ----
                    if p == "/api/objects":
                        action = str(body.get("action") or "").strip().lower()
                        if action == "boxes":
                            self._send_json(app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "objects_boxes"}, timeout=12.0))
                            return
                        if action == "scan" or body.get("scan"):
                            rep = app._query_daemon_safe(
                                app.intent_socket,
                                {
                                    "id": 1,
                                    "cmd": "objects_scan",
                                    "react": bool(body.get("react", True)),
                                    "force": bool(body.get("force", True)),
                                },
                                timeout=20.0,
                            )
                            self._send_json(rep)
                            return
                        cfg_req: Dict[str, Any] = {"id": 1, "cmd": "objects_config"}
                        for k in ("enabled", "voice_mode", "voice_enabled", "reaction_interval_sec", "scan_interval_sec", "min_conf"):
                            if k in body:
                                cfg_req[k] = body[k]
                        rep = app._query_daemon_safe(app.intent_socket, cfg_req, timeout=3.0)
                        self._send_json(rep)
                        return

                    # ---- Direct HAL System Settings ----
                    if p == "/api/settings":
                        out: Dict[str, Any] = {}
                        failed: List[str] = []

                        def _apply(key: str, fn: Any) -> None:
                            """One setting that can't be changed must not stop the others, nor pass for changed."""
                            try:
                                rep_s = fn()
                            except (ValueError, TypeError):
                                raise
                            except Exception as exc_s:
                                rep_s = {"ok": False, "err": str(exc_s)}
                            out[key] = rep_s
                            if rep_s is False or (isinstance(rep_s, dict) and rep_s.get("ok") is False):
                                failed.append(key)

                        if "volume" in body:
                            v = max(0, min(100, int(body["volume"])))
                            _apply("volume", lambda: app.hald.set_volume(v))
                        if "brightness" in body:
                            b = max(10, min(100, int(body["brightness"])))
                            _apply("brightness", lambda: app.hald.set_brightness(b))
                        if "behavior" in body or "version_flag" in body:
                            beh = int(body["behavior"]) if "behavior" in body else None
                            vf = int(body["version_flag"]) if "version_flag" in body else None
                            _apply("personality", lambda: app.hald.set_personality(beh, vf))
                        if isinstance(body.get("low_battery_config"), dict):
                            _apply("low_battery_config", lambda: app.hald.set_low_battery_config(body["low_battery_config"]))
                        if "proactive_enabled" in body:
                            _apply("proactive", lambda: app._query_daemon_safe(
                                app.intent_socket,
                                {"id": 1, "cmd": "proactive_config", "enabled": bool(body["proactive_enabled"])},
                                timeout=3.0,
                            ))
                        if "deep_sleep_enabled" in body:
                            _apply("deep_sleep", lambda: app.hald.set_deep_sleep(bool(body["deep_sleep_enabled"])))
                        if "kws_threshold" in body:
                            _apply("kws_threshold", lambda: app.hald.set_kws_threshold(float(body["kws_threshold"])))
                        if "audio_boost" in body:
                            _apply("audio_boost", lambda: app.hald.set_audio_boost(float(body["audio_boost"])))
                        ai_updates = dict(body["ai"]) if isinstance(body.get("ai"), dict) else {}
                        for k in (
                            "chat_backend",
                            "ollama_url",
                            "ollama_model",
                            "ollama_think",
                            "fallback_to_ollama",
                            "stt_backend",
                            "stt_beam",
                            "stt_threads",
                            "stt_fallback_cloud",
                            "offline_mode",
                        ):
                            if k in body:
                                ai_updates[k] = body[k]
                        if ai_updates:
                            _apply("ai", lambda: _unix_rpc(
                                app.intent_socket,
                                {**ai_updates, "id": 1, "cmd": "set_ai_config"},
                                timeout=5.0,
                            ))
                        app.logger.info("webapp.settings", f"Updated settings keys={list(body.keys())} failed={failed}")
                        out["ok"] = not failed
                        if failed:
                            out.update(failed=failed, reason="not_saved", error="Setarea nu a fost salvată. Mai încearcă.",
                                       error_en="The setting wasn't saved. Please try again.")
                        self._send_json(out)
                        return

                    # ---- Native 320x240 NV12 Screen Studio ----
                    if p == "/api/screen/message":
                        title = str(body.get("title") or body.get("text") or "Salut!").strip()
                        sub = str(body.get("subtitle") or "").strip()
                        theme = str(body.get("theme") or "cyan").strip().lower()
                        nv12, bmp = render_message_card(title, sub, theme=theme)
                        self._send_json(app._push_screen_nv12(nv12, bmp, "message", {"title": title, "theme": theme}))
                        return

                    if p == "/api/screen/clock":
                        theme = str(body.get("theme") or "cyan").strip().lower()
                        st = app.hald.state_snapshot()
                        nv12, bmp = render_clock_card(battery_pct=st.battery_pct, charging=(st.charge_type > 0), theme=theme)
                        self._send_json(app._push_screen_nv12(nv12, bmp, "clock", {"theme": theme}))
                        return

                    if p == "/api/screen/weather":
                        city = str(body.get("city") or "").strip()
                        temp_c: Optional[float] = None
                        feels_c: Optional[float] = None
                        cond = "SENIN"
                        if app._weather is not None:
                            cur_it = app._query_daemon_safe(app.intent_socket, {"id": 1, "cmd": "get_ai_config"}, timeout=1.0)
                            if (cur_it.get("ai") or {}).get("offline_mode"):
                                raise ApiError(
                                    400,
                                    "offline_mode_active",
                                    "Vremea online este oprită în modul 100% Offline (Vacanță)",
                                    "Online weather is disabled in 100% Offline (Vacation) Mode",
                                )
                            try:
                                w = app._weather.current_and_forecast(include_forecast=False)
                                loc = (w or {}).get("location") or {}
                                cur = (w or {}).get("current") or {}
                                city = str(loc.get("name") or city)
                                temp_c = cur.get("temp_c")
                                feels_c = cur.get("feelslike_c")
                                cond_obj = cur.get("condition") or {}
                                cond = str(cond_obj.get("text") if isinstance(cond_obj, dict) else cond_obj or cond)
                            except LocationNotSet:
                                raise ApiError(503, "no_location", "Orașul nu este setat în configurarea robotului",
                                               "The city isn't set in the robot's configuration") from None
                            except Exception as exc:
                                app.logger.warn("webapp.screen", f"Weather fetch failed: {exc}")
                            if temp_c is None:
                                raise ApiError(503, "no_weather", "Nu am putut afla vremea acum", "The weather isn't available right now")
                        else:
                            temp_c, feels_c, cond = 21.0, 20.0, "SENIN"
                        nv12, bmp = render_weather_card(city, temp_c, cond, feels_c=feels_c)
                        self._send_json(app._push_screen_nv12(nv12, bmp, "weather", {"city": city, "temp_c": temp_c}))
                        return

                    if p == "/api/screen/system":
                        st = app.hald.state_snapshot()
                        perc = app._query_daemon_safe(app.perc_socket, {"id": 1, "cmd": "status"}, timeout=0.6)
                        algs_n = len(perc.get("active_algs") or []) if isinstance(perc.get("active_algs"), list) else 0
                        nv12, bmp = render_system_card(
                            mode_id=st.mode_id,
                            state_id=st.state_id,
                            battery_pct=st.battery_pct,
                            ip_addr=app.lan_ip,
                            active_algs=algs_n,
                            port=app.port,
                        )
                        self._send_json(app._push_screen_nv12(nv12, bmp, "system", {"ip": app.lan_ip}))
                        return

                    if p == "/api/screen/clear":
                        # Return cleanly to autonomous animation rendering
                        rep = app.hald.switch_mode(MODE_GROUND)
                        with app._screen_lock:
                            app._screen_mode = "native"
                            app._screen_meta = {"mode": "native", "updated_at": round(time.time(), 3)}
                        self._send_json({"ok": bool(rep.get("ok")), "screen": dict(app._screen_meta)})
                        return

                    if p == "/api/screen/gallery":
                        fname = pathlib.Path(str(body.get("file") or "")).name
                        gdir = app._resolve_gallery_dir()
                        if not fname or not fname.endswith(".jpg") or gdir is None:
                            self._send_json({"ok": False, "reason": "not_found", "error": "Poza nu mai există", "error_en": "That photo no longer exists"}, status=400)
                            return
                        fpath = gdir / fname
                        if not fpath.is_file():
                            self._send_json({"ok": False, "reason": "not_found", "error": "Nu mai există", "error_en": "It no longer exists"}, status=404)
                            return
                        raw_img = fpath.read_bytes()
                        nv12, bmp = convert_image_to_nv12(raw_img)
                        res = app._push_screen_nv12(nv12, bmp, "gallery", {"file": fname, "bytes": len(raw_img)})
                        self._send_json(res)
                        return

                    # ---- Native Music, Radio, Dance & Visual Gestures (via loona-intentd) ----
                    if p == "/api/music/search":
                        rep = _unix_rpc(
                            app.intent_socket,
                            {"id": 1, "cmd": "music_search", "query": str(body.get("query") or ""), "limit": int(body.get("limit", 6))},
                            timeout=12.0,
                        )
                        cands = ((rep.get("results") or {}).get("candidates")) if isinstance(rep.get("results"), dict) else []
                        self._send_json({"ok": bool(rep.get("ok")), "results": cands or []})
                        return

                    if p == "/api/music/play":
                        tid = str(body.get("track_id") or body.get("id") or "").strip()
                        if tid:
                            rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "music_play_id", "track_id": tid}, timeout=12.0)
                        else:
                            q_str = str(body.get("url") or body.get("query") or "").strip()
                            rep = _unix_rpc(
                                app.intent_socket,
                                {"id": 1, "cmd": "music_play", "query": q_str, "force_download": bool(body.get("force_download", False))},
                                timeout=12.0,
                            )
                        self._send_json({"ok": bool(rep.get("ok")), "status": rep.get("music") or {}, **rep})
                        return

                    if p == "/api/music/stop":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "music_stop", "reason": "webapp"}, timeout=4.0)
                        self._send_json({"ok": bool(rep.get("ok")), "status": rep.get("music") or {}})
                        return

                    if p == "/api/music/next":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "music_next"}, timeout=4.0)
                        self._send_json({"ok": bool(rep.get("ok")), "status": rep.get("music") or {}})
                        return

                    if p == "/api/music/prev":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "music_prev"}, timeout=4.0)
                        self._send_json({"ok": bool(rep.get("ok")), "status": rep.get("music") or {}})
                        return

                    if p == "/api/music/volume":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "music_config", "volume": float(body.get("volume", 1.0))}, timeout=4.0)
                        self._send_json({"ok": bool(rep.get("ok")), "volume": (rep.get("music") or {}).get("volume"), "music": rep.get("music")})
                        return

                    if p == "/api/music/config":
                        rep = _unix_rpc(app.intent_socket, {**body, "id": 1, "cmd": "music_config"}, timeout=4.0)
                        self._send_json(rep)
                        return

                    if p == "/api/music/delete":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "music_delete", "track_id": str(body.get("track_id") or "")}, timeout=4.0)
                        self._send_json(rep)
                        return

                    if p == "/api/radio/search":
                        rep = _unix_rpc(
                            app.intent_socket,
                            {"id": 1, "cmd": "radio_search", "query": str(body.get("query") or ""), "limit": int(body.get("limit", 12))},
                            timeout=10.0,
                        )
                        self._send_json({"ok": bool(rep.get("ok")), "stations": rep.get("stations") or []})
                        return

                    if p == "/api/radio/play":
                        target = str(body.get("url") or body.get("station") or body.get("query") or "").strip()
                        if not target:
                            self._send_json({"ok": False, "reason": "empty", "error": "Alege un post de radio", "error_en": "Pick a radio station"}, status=400)
                            return
                        rep = _unix_rpc(
                            app.intent_socket,
                            {"id": 1, "cmd": "radio_play", "station": target, "name": str(body.get("name") or "")},
                            timeout=10.0,
                        )
                        self._send_json({"ok": bool(rep.get("ok")), "status": rep.get("music") or {}, **rep})
                        return

                    # ---- Native Gemini Live Voice ----
                    if p == "/api/live/start":
                        live_req: Dict[str, Any] = {"id": 1, "cmd": "live_start"}
                        for k in ("voice", "echo_mode", "model", "greeting"):
                            if k in body:
                                live_req[k] = body[k]
                        rep = _unix_rpc(app.intent_socket, live_req, timeout=20.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/live/stop":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "live_stop", "reason": "webapp"}, timeout=6.0)
                        self._send_json(rep)
                        return
                    if p == "/api/live/mute":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "live_mute", "muted": bool(body.get("muted", False))}, timeout=4.0)
                        self._send_json(rep)
                        return
                    if p == "/api/live/interrupt":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "live_interrupt"}, timeout=4.0)
                        self._send_json(rep)
                        return
                    if p == "/api/live/text":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "live_text", "text": str(body.get("text") or "")}, timeout=10.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/live/camera":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "live_send_camera", "prompt": str(body.get("prompt") or "")}, timeout=10.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/live/config":
                        rep = _unix_rpc(app.intent_socket, {**body, "id": 1, "cmd": "live_config"}, timeout=4.0)
                        self._send_json(rep)
                        return

                    # ---- Native Parrot / Papagal Mode ----
                    if p == "/api/parrot/start":
                        pr_req: Dict[str, Any] = {"id": 1, "cmd": "parrot_start"}
                        for k in ("style", "pitch", "play_chime"):
                            if k in body:
                                pr_req[k] = body[k]
                        rep = _unix_rpc(app.intent_socket, pr_req, timeout=10.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/parrot/stop":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "parrot_stop", "reason": "webapp"}, timeout=6.0)
                        self._send_json(rep)
                        return
                    if p == "/api/parrot/config":
                        pr_cfg: Dict[str, Any] = {"id": 1, "cmd": "parrot_config"}
                        for k in ("style", "pitch"):
                            if k in body:
                                pr_cfg[k] = body[k]
                        rep = _unix_rpc(app.intent_socket, pr_cfg, timeout=4.0)
                        self._send_json(rep)
                        return

                    # ---- Camera Vision ("Ce vezi?") & Gallery ----
                    if p == "/api/camera/look":
                        rep = _unix_rpc(
                            app.intent_socket,
                            {
                                "id": 1,
                                "cmd": "vision_look",
                                "prompt": str(body.get("prompt") or ""),
                                "take_photo_only": bool(body.get("take_photo_only", False)),
                                "speak": bool(body.get("speak", True)),
                                "save_gallery": bool(body.get("save_gallery", True)),
                                "lang": app._clean_opt_lang(body.get("lang")),
                            },
                            timeout=30.0,
                        )
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/gallery/delete":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "gallery_delete", "file": str(body.get("file") or "")}, timeout=4.0)
                        self._send_json(rep)
                        return

                    # ---- Native Face Enrollment ----
                    if p == "/api/faces/enroll":
                        res = app.enroll_face(
                            str(body.get("name") or ""),
                            role_index=int(body.get("role_index", 4)),
                            timeout_ms=int(body.get("timeout_ms", 15000)),
                        )
                        self._send_json(res, status=(200 if res.get("ok") else 400))
                        return
                    if p == "/api/faces/update":
                        uid = str(body.get("uid", body.get("index", ""))).strip()
                        name_val = body.get("name") if "name" in body else None
                        role_val = body.get("role_index") if "role_index" in body else None
                        res = app.update_face(uid, name=name_val, role_index=role_val)
                        self._send_json(res, status=(200 if res.get("ok") else 400))
                        return
                    if p == "/api/faces/delete":
                        uid = str(body.get("uid", body.get("index", ""))).strip()
                        res = app.delete_face(uid)
                        self._send_json(res)
                        return
                    if p == "/api/faces/claim":
                        uid = str(body.get("uid", body.get("index", ""))).strip()
                        res = app.claim_orphan_face(
                            uid,
                            str(body.get("name") or ""),
                            role_index=int(body.get("role_index", 4)),
                        )
                        self._send_json(res, status=(200 if res.get("ok") else 400))
                        return
                    if p == "/api/faces/greet":
                        req_g: Dict[str, Any] = {"id": 1, "cmd": "greet_face"}
                        if "uid" in body or "index" in body:
                            req_g["uid"] = str(body.get("uid", body.get("index", ""))).strip()
                        if body.get("name"):
                            req_g["name"] = str(body.get("name")).strip()
                        if body.get("lang"):
                            cl = app._clean_opt_lang(body.get("lang"))
                            if cl:
                                req_g["lang"] = cl
                        rep = app._query_daemon_safe(app.intent_socket, req_g, timeout=25.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return

                    # ---- Ollama Local Connectivity Test ----
                    if p == "/api/ollama/test":
                        base_url = str(body.get("url") or "http://127.0.0.1:11434").strip().rstrip("/")
                        if not (base_url.startswith("http://") or base_url.startswith("https://")):
                            self._send_json({"ok": False, "reason": "bad_url", "error": "Adresa trebuie să înceapă cu http://", "error_en": "The address must start with http://"}, status=400)
                            return
                        try:
                            class _NoRedirect(urllib.request.HTTPRedirectHandler):
                                def redirect_request(self, req, fp, code, msg, headers, newurl):
                                    raise urllib.error.HTTPError(req.full_url, code, "Redirects are disabled", headers, fp)

                            opener = urllib.request.build_opener(_NoRedirect())
                            req_o = urllib.request.Request(f"{base_url}/api/tags", method="GET")
                            with opener.open(req_o, timeout=3.0) as resp_o:
                                raw_o = resp_o.read(1024 * 1024 + 1)
                                if len(raw_o) > 1024 * 1024:
                                    raise ValueError("Ollama response exceeded 1 MB limit")
                                data_o = json.loads(raw_o.decode("utf-8", "replace"))
                            models = [str(m.get("name") or "") for m in (data_o.get("models") or []) if m.get("name")]
                            self._send_json({"ok": True, "url": base_url, "models": models})
                        except Exception as exc:
                            self._send_json({"ok": False, "url": base_url, "reason": "no_answer", "error": "Ollama nu răspunde la adresa asta",
                                             "error_en": "Ollama doesn't answer at this address", "detail": str(exc)}, status=502)
                        return

                    # ---- Live-Switchable TTS (Cloud ElevenLabs vs Local Supertonic 3) ----
                    if p == "/api/tts/config":
                        rep = _unix_rpc(
                            app.intent_socket,
                            {**body, "id": 1, "cmd": "tts_config"},
                            timeout=(45.0 if body.get("preload") else 15.0),
                        )
                        if not rep.get("ok") and "error" not in rep:
                            rep["error"] = rep.get("err") or "tts_config_failed"
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/tts/preload":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "tts_preload"}, timeout=45.0)
                        if not rep.get("ok") and "error" not in rep:
                            rep["error"] = rep.get("err") or "tts_preload_failed"
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/tts/unload":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "tts_unload"}, timeout=10.0)
                        if not rep.get("ok") and "error" not in rep:
                            rep["error"] = rep.get("err") or "tts_unload_failed"
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/tts/benchmark":
                        rep = _unix_rpc(
                            app.intent_socket,
                            {**body, "id": 1, "cmd": "tts_benchmark"},
                            timeout=60.0,
                        )
                        if not rep.get("ok") and "error" not in rep:
                            rep["error"] = rep.get("err") or "tts_benchmark_failed"
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return

                    # ---- Interactive Illustrated Stories ----
                    if p == "/api/stories/start":
                        st_req = {**body, "id": 1, "cmd": "stories_start"}
                        if "lang" in body:
                            st_req["lang"] = app._clean_opt_lang(body.get("lang"))
                        rep = _unix_rpc(app.intent_socket, st_req, timeout=60.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/stories/continue":
                        st_req = {**body, "id": 1, "cmd": "stories_continue"}
                        if "lang" in body:
                            st_req["lang"] = app._clean_opt_lang(body.get("lang"))
                        rep = _unix_rpc(app.intent_socket, st_req, timeout=60.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/stories/read":
                        st_req = {**body, "id": 1, "cmd": "stories_read"}
                        if "lang" in body:
                            st_req["lang"] = app._clean_opt_lang(body.get("lang"))
                        rep = _unix_rpc(app.intent_socket, st_req, timeout=20.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/stories/delete":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "stories_delete", "story_id": str(body.get("story_id") or "")}, timeout=5.0)
                        self._send_json(rep)
                        return

                    # ---- Real-Time Eye & Face Theme Engine Controls ----
                    if p == "/api/theme":
                        allowed = {
                            "pack", "palette", "mode", "lock_pack", "lock_palette",
                            "shuffle_interval_s", "intensity",
                            "fx_scanlines", "fx_sparkles", "fx_blush", "fx_aura",
                            "music_playing", "live_active",
                            "trigger_pet", "trigger_tap", "trigger_voice",
                        }
                        kw = {k: v for k, v in body.items() if k in allowed}
                        rep = app.hald.set_face_theme(**kw)
                        self._send_json({"ok": bool(rep.get("ok", True)), "theme": rep.get("theme") or {}})
                        return

                    if p == "/api/theme/random":
                        keep_locked = bool(body.get("keep_locked", False))
                        rep = app.hald.randomize_face_theme(keep_locked=keep_locked)
                        self._send_json({"ok": bool(rep.get("ok", True)), "theme": rep.get("theme") or {}})
                        return

                    # ---- Native Full-Stack 2D/3D Spatial Home Map & SLAM POST Endpoints ----
                    if p.startswith("/api/spatial/"):
                        sp_route_map = {
                            "/api/spatial/learning/start": ("spatial_learning_start", 8.0),
                            "/api/spatial/learning/stop": ("spatial_learning_stop", 5.0),
                            "/api/spatial/learning/optimize": ("spatial_learning_optimize", 15.0),
                            "/api/spatial/relocalize": ("spatial_relocalize", 6.0),
                            "/api/spatial/drive": ("spatial_drive", 2.0),
                            "/api/spatial/navigate/xy": ("spatial_navigate_xy", 8.0),
                            "/api/spatial/navigate/room": ("spatial_navigate_room", 8.0),
                            "/api/spatial/navigate/dock": ("spatial_navigate_dock", 8.0),
                            "/api/spatial/patrol": ("spatial_patrol", 8.0),
                            "/api/spatial/rooms/segment": ("spatial_rooms_segment", 10.0),
                            "/api/spatial/rooms/rename": ("spatial_rooms_rename", 5.0),
                            "/api/spatial/rooms/split": ("spatial_rooms_split", 8.0),
                            "/api/spatial/rooms/merge": ("spatial_rooms_merge", 8.0),
                            "/api/spatial/rooms/clear_dividers": ("spatial_rooms_clear_dividers", 8.0),
                            "/api/spatial/nogo/add": ("spatial_nogo_add", 5.0),
                            "/api/spatial/nogo/delete": ("spatial_nogo_delete", 5.0),
                            "/api/spatial/landmarks/add": ("spatial_landmarks_add", 5.0),
                            "/api/spatial/landmarks/delete": ("spatial_landmarks_delete", 5.0),
                            "/api/spatial/maps/save": ("spatial_maps_save", 12.0),
                            "/api/spatial/maps/load": ("spatial_maps_load", 12.0),
                            "/api/spatial/maps/delete": ("spatial_maps_delete", 6.0),
                            "/api/spatial/chat": ("spatial_chat", 8.0),
                            "/api/spatial/bridge": ("spatial_bridge", 8.0),
                            "/api/spatial/sim/speed": ("spatial_sim_speed", 4.0),
                            "/api/spatial/sim/lighting": ("spatial_sim_lighting", 4.0),
                            "/api/spatial/sim/kidnap": ("spatial_sim_kidnap", 4.0),
                            "/api/spatial/record/start": ("spatial_record_start", 5.0),
                            "/api/spatial/record/stop": ("spatial_record_stop", 8.0),
                            "/api/spatial/record/delete": ("spatial_record_delete", 5.0),
                            "/api/spatial/record/compare": ("spatial_record_compare", 5.0),
                            "/api/spatial/options": ("spatial_options", 4.0),
                            "/api/spatial/record/frame": ("spatial_record_frame", 5.0),
                            "/api/spatial/roam": ("spatial_roam_config", 4.0),
                        }
                        if p == "/api/spatial/maps/import":
                            rep = _unix_rpc(
                                app.intent_socket,
                                {"id": 1, "cmd": "spatial_maps_import", "map_data": body},
                                timeout=20.0,
                            )
                            self._send_json(rep, status=(200 if rep.get("ok", True) else 400))
                            return
                        if p == "/api/spatial/calibration":
                            rep = _unix_rpc(
                                app.intent_socket,
                                {"id": 1, "cmd": "spatial_calibration_set", "payload": body},
                                timeout=5.0,
                            )
                            self._send_json(rep, status=(200 if rep.get("ok", True) else 400))
                            return
                        if p in sp_route_map:
                            scmd, stmo = sp_route_map[p]
                            # "id" numbers the request on the socket, so a recording's id travels under its own name
                            req = {**body, "session_id": body.get("id"), "id": 1, "cmd": scmd}
                            rep = _unix_rpc(app.intent_socket, req, timeout=stmo)
                            self._send_json(rep, status=(200 if rep.get("ok", True) else 400))
                            return

                    # ---- Logs Maintenance ----
                    if p == "/api/logs/prune":
                        max_h = max(1, min(48, int(body.get("max_hours", 48))))
                        res = prune_all_logs(app.log_dir, max_age_seconds=max_h * 3600)
                        app.logger.info("webapp.logs", f"Manual log prune ({max_h}h): removed={len(res['removed'])}")
                        self._send_json({"ok": True, **res})
                        return

                    # ---- 100% Offline / Vacation Mode & OOM Relief ----
                    if p == "/api/offline":
                        rep = _unix_rpc(
                            app.intent_socket,
                            {"id": 1, "cmd": "set_offline_mode", "enabled": bool(body.get("enabled", False))},
                            timeout=10.0,
                        )
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return

                    if p == "/api/system/unload_models":
                        rep = _unix_rpc(
                            app.intent_socket,
                            {"id": 1, "cmd": "unload_idle_models", "force": bool(body.get("force", False)), "reason": "webapp"},
                            timeout=10.0,
                        )
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return

                    # ---- Multi-Wi-Fi & AP Captive Portal ----
                    if p == "/api/wifi/save":
                        ssid = str(body.get("ssid") or "").strip()
                        pw = body.get("password")
                        open_net = bool(body.get("open", False))
                        connect_now = bool(body.get("connect", False))
                        profs = app.wifi.save_profile(
                            ssid,
                            "" if pw is None else str(pw),
                            open_net=open_net,
                            prioritize=bool(body.get("priority_top", True)),
                        )
                        if connect_now and not app.mock_providers:
                            threading.Thread(
                                target=lambda: app.wifi.connect_sta(wait_seconds=25.0, fallback_to_ap=True),
                                name="webapp-wifi-conn",
                                daemon=True,
                            ).start()
                            self._send_json({"ok": True, "connecting": True, "profiles": profs, "status": app.wifi.get_status()})
                            return
                        if connect_now:
                            st_c = app.wifi.connect_sta(wait_seconds=1.0, fallback_to_ap=False)
                            self._send_json({"ok": True, "profiles": profs, "status": st_c})
                            return
                        self._send_json({"ok": True, "profiles": profs, "status": app.wifi.get_status()})
                        return

                    if p == "/api/wifi/delete":
                        ssid = str(body.get("ssid") or "").strip()
                        try:
                            profs = app.wifi.delete_profile(ssid)
                        except KeyError:
                            self._send_json({"ok": False, "reason": "not_found", "error": "Rețeaua nu a fost găsită", "error_en": "Network not found"}, status=404)
                            return
                        self._send_json({"ok": True, "profiles": profs, "status": app.wifi.get_status()})
                        return

                    if p == "/api/wifi/connect":
                        ssid = str(body.get("ssid") or "").strip()
                        if not ssid:
                            raise ValueError("missing ssid")
                        try:
                            profs = app.wifi.prioritize_profile(ssid)
                        except KeyError:
                            self._send_json({"ok": False, "reason": "not_found", "error": "Rețeaua nu este salvată", "error_en": "Network is not saved"}, status=404)
                            return
                        if app.mock_providers:
                            st_c = app.wifi.connect_sta(wait_seconds=1.0, fallback_to_ap=False)
                            self._send_json({"ok": True, "ssid": ssid, "profiles": profs, "status": st_c})
                        else:
                            threading.Thread(
                                target=lambda: app.wifi.connect_sta(wait_seconds=25.0, fallback_to_ap=True),
                                name="webapp-wifi-conn",
                                daemon=True,
                            ).start()
                            self._send_json({"ok": True, "connecting": True, "ssid": ssid, "profiles": profs, "status": app.wifi.get_status()})
                        return

                    if p == "/api/wifi/ap":
                        cfg_patch: Dict[str, Any] = {}
                        for k in ("ssid", "password", "channel", "auto_fallback"):
                            if k in body and body[k] is not None:
                                cfg_patch[k] = body[k]
                        ap_cfg = app.wifi.set_ap_config(**cfg_patch) if cfg_patch else app.wifi.get_ap_config()
                        if "active" in body:
                            want_ap = bool(body["active"])
                            if want_ap:
                                if app.mock_providers:
                                    res_ap = app.wifi.start_ap_mode(start_portal=False)
                                else:
                                    def _go_ap() -> None:
                                        r = app.wifi.start_ap_mode(start_portal=True)
                                        if r.get("ok"):
                                            try:
                                                nv12, bmp = render_wifi_ap_card(ap_cfg["ssid"], ap_cfg["password"], f"http://{ap_cfg['ip']}:{app.port}/#wifi")
                                                app._push_screen_nv12(nv12, bmp, "wifi_ap", {"ssid": ap_cfg["ssid"]})
                                            except Exception:
                                                pass
                                    threading.Thread(target=_go_ap, name="webapp-wifi-ap", daemon=True).start()
                                    res_ap = {"ok": True, "starting_ap": True, "status": app.wifi.get_status()}
                                self._send_json(res_ap)
                                return
                            else:
                                if app.mock_providers:
                                    st_sta = app.wifi.connect_sta(wait_seconds=1.0, fallback_to_ap=False)
                                    if not st_sta.get("ok"):
                                        app.wifi.stop_captive_portal()
                                        app.wifi._mock_mode_state = "sta"
                                        st_sta = app.wifi.get_status()
                                    self._send_json(st_sta)
                                else:
                                    threading.Thread(
                                        target=lambda: app.wifi.connect_sta(wait_seconds=25.0, fallback_to_ap=False),
                                        name="webapp-wifi-sta",
                                        daemon=True,
                                    ).start()
                                    self._send_json({"ok": True, "switching_to_sta": True, "status": app.wifi.get_status()})
                                return
                        self._send_json({"ok": True, "status": app.wifi.get_status()})
                        return

                    # ---- Multilingual Language, TinyASR Models & TH1520 Wake Phrases ----
                    if p == "/api/language":
                        st_l, res_l = app.set_language_settings(body)
                        self._send_json(res_l, status=st_l)
                        return

                    if p == "/api/stt/models/download":
                        mid = str(body.get("model_id") or "").strip()
                        if not mid or not _MODEL_ID_RE.fullmatch(mid):
                            raise ApiError(400, "bad_model_id", "ID de model invalid", "Invalid model ID")
                        want_async = bool(body.get("async", False))
                        rep = app._query_daemon_safe(
                            app.intent_socket,
                            {"id": 1, "cmd": "stt_model_download", "model_id": mid, "async": want_async},
                            timeout=(10.0 if want_async else 120.0),
                        )
                        if rep.get("ok"):
                            self._send_json(rep)
                        else:
                            status_c = 503 if not rep.get("online") else 400
                            self._send_json(rep, status=status_c)
                        return

                    if p == "/api/stt/models/delete":
                        mid = str(body.get("model_id") or "").strip()
                        if not mid or not _MODEL_ID_RE.fullmatch(mid):
                            raise ApiError(400, "bad_model_id", "ID de model invalid", "Invalid model ID")
                        rep = app._query_daemon_safe(
                            app.intent_socket,
                            {"id": 1, "cmd": "stt_model_delete", "model_id": mid},
                            timeout=15.0,
                        )
                        if rep.get("ok"):
                            self._send_json(rep)
                        else:
                            status_c = 503 if not rep.get("online") else 400
                            self._send_json(rep, status=status_c)
                        return

                    if p == "/api/wake-phrases":
                        st_w, res_w = app.update_wake_phrases(body)
                        self._send_json(res_w, status=st_w)
                        return

                    # ---- Choreography / Macro Studio ----
                    if p == "/api/macros/compose":
                        dl_mc = app.default_language()
                        mc_lang = resolve_lang_code(body.get("lang") or dl_mc, default=dl_mc)
                        rep = _unix_rpc(app.intent_socket, {
                            "id": 1, "cmd": "macros_compose", "prompt": str(body.get("prompt") or ""), "mode": str(body.get("mode") or "new"),
                            "macro": body.get("macro"), "lang": mc_lang,
                        }, timeout=75.0)
                        if not rep.get("ok"):
                            ro, en = _COMPOSE_ERRORS.get(str(rep.get("err")), _COMPOSE_ERRORS["ai_unavailable"])
                            rep.update(reason=str(rep.get("err") or "failed"), error=ro, error_en=en)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400 if rep.get("err") == "empty_prompt" else 503))
                        return
                    if p == "/api/macros/save":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "macros_save", "macro": body}, timeout=5.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/macros/delete":
                        rep = _unix_rpc(
                            app.intent_socket,
                            {"id": 1, "cmd": "macros_delete", "macro_id": str(body.get("macro_id") or body.get("id") or "")},
                            timeout=5.0,
                        )
                        self._send_json(rep, status=(200 if rep.get("ok") else 404))
                        return
                    if p == "/api/macros/run":
                        req_m: Dict[str, Any] = {"id": 1, "cmd": "macros_run"}
                        if isinstance(body.get("macro"), dict):
                            req_m["macro"] = body["macro"]
                        else:
                            req_m["macro_id"] = str(body.get("macro_id") or body.get("id") or "")
                        rep = _unix_rpc(app.intent_socket, req_m, timeout=8.0)
                        self._send_json(rep, status=(200 if rep.get("ok") else 400))
                        return
                    if p == "/api/macros/stop":
                        rep = _unix_rpc(app.intent_socket, {"id": 1, "cmd": "macros_stop", "reason": "webapp"}, timeout=5.0)
                        self._send_json(rep)
                        return

                    self._send_json({"ok": False, "error": f"unknown endpoint {p}"}, status=404)
                except Exception as exc:
                    self._fail("webapp.post", p, exc)

        self._httpd = _ThreadedHTTPServer((self.host, self.port), Handler)
        self._http_thr = threading.Thread(target=self._httpd.serve_forever, name="webapp-http", daemon=True)
        self._http_thr.start()
        self.logger.info(
            "webapp.boot",
            f"HTTP listening on http://{self.lan_ip}:{self.port} (hald={self.hald_socket} log_dir={self.log_dir})",
        )

        if self.https_port > 0:
            self._https_thr = threading.Thread(target=self._https_loop, args=(Handler,), name="webapp-https", daemon=True)
            self._https_thr.start()

    def _https_loop(self, handler_cls: Any) -> None:
        """Serve HTTPS once the clock and the address are known; follow the address when the router changes it."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        said = ""
        while not self._stop_ev.is_set():
            wait_s = 60.0
            try:
                if not local_tls.clock_is_set():
                    wait_s = 5.0
                else:
                    ip = self.lan_ip
                    cert, key, fresh = local_tls.ensure_server_cert(self._cfg.certs_dir, ip)
                    if fresh or self._httpsd is None:
                        ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))
                    if self._httpsd is None:
                        srv = _ThreadedHTTPSServer((self.host, self.https_port), handler_cls, ctx)
                        self._httpsd = srv
                        threading.Thread(target=srv.serve_forever, name="webapp-https-serve", daemon=True).start()
                        self.logger.info("webapp.boot", f"HTTPS listening on https://{ip}:{self.https_port}")
                    if ip == "127.0.0.1":
                        wait_s = 5.0  # re-check quickly while Wi-Fi DHCP finishes at boot
            except Exception as exc:
                if str(exc) != said:
                    said = str(exc)
                    self.logger.warn("webapp.https", f"HTTPS is not available: {exc}")
            self._stop_ev.wait(wait_s)

    def stop(self) -> None:
        self._stop_ev.set()
        try:
            self.wifi.stop_captive_portal()
        except Exception:
            pass
        for srv in (self._httpsd, self._httpd):
            if srv is not None:
                try:
                    srv.shutdown()
                    srv.server_close()
                except Exception:
                    pass
        self._httpd = None
        self._httpsd = None
        if self._watchdog_thr is not None and self._watchdog_thr.is_alive():
            self._watchdog_thr.join(timeout=1.0)
        self.hald.stop()
        self.logger.info("webapp.boot", "Stopped cleanly")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Loona Native HAL Web Control & Diagnostics Studio")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8095)
    ap.add_argument("--https-port", type=int, default=0)
    ap.add_argument("--hald-socket", default="/tmp/loona_hald.sock")
    ap.add_argument("--perc-socket", default="/tmp/loona_perceptiond.sock")
    ap.add_argument("--intent-socket", default="/tmp/loona_intentd.sock")
    ap.add_argument("--log-dir", default="")
    ap.add_argument("--config", default="", help="config.robot.json (default: the one of the project)")
    ap.add_argument("--secrets", default="", help="secrets.env (default: the one of the project)")
    ap.add_argument("--face-cfg", default="/userdata/MII/config/face_call_cfg")
    ap.add_argument("--face-db", default="/userdata/MII/config/LoonaFaceID_v0.0.1.db")
    ap.add_argument("--gallery-dir", default="")
    ap.add_argument("--mock-providers", action="store_true")
    args = ap.parse_args(argv)

    app = LoonaWebApp(
        host=args.host,
        port=args.port,
        https_port=args.https_port,
        hald_socket=args.hald_socket,
        perc_socket=args.perc_socket,
        intent_socket=args.intent_socket,
        log_dir=pathlib.Path(args.log_dir) if args.log_dir else None,
        config_path=args.config or None,
        secrets_path=args.secrets or None,
        face_cfg_path=args.face_cfg,
        face_db_path=args.face_db,
        gallery_dir=args.gallery_dir or None,
        mock_providers=args.mock_providers,
    )

    stop_ev = threading.Event()

    def _on_sig(signum: int, _frame: Any) -> None:
        stop_ev.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    app.start()
    try:
        while not stop_ev.wait(timeout=0.5):
            pass
    finally:
        app.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
