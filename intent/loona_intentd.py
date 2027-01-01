#!/usr/bin/env python3
"""``loona-intentd`` — Autonomous Voice, Command & Proactive Intent Loop for Loona.

Connects directly to ``loona-hald`` via ``/tmp/loona_hald.sock`` and uses the
``loona_core`` providers (``LocalIntentEngine``, ``STTProvider`` ElevenLabs
Scribe v2 ``ron`` + Gemini fallback, ``GeminiChatProvider`` Gemini 3.6 Flash +
Search Grounding, ``TTSProvider`` ElevenLabs Flash v2.5 Romanian voice
``pcm_16000``, ``WeatherProvider``, ``ConversationMemory``), with 2-day rotating
structured logging.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import datetime
import io
import json
import math
import os
import pathlib
import re
import secrets
import signal
import socket
import struct
import sys
import threading
import time
import wave
import xml.sax.saxutils as xml_sax
from typing import Any, Dict, Iterator, List, Optional, Tuple

_THIS_DIR = pathlib.Path(__file__).resolve().parent
_HAL_DIR = _THIS_DIR.parent
if str(_HAL_DIR) not in sys.path:
    sys.path.insert(0, str(_HAL_DIR))

from intent.hald_client import HaldClient, PerceptionClient  # noqa: E402
from intent.intent_mapper import (  # noqa: E402
    EV_GPT_SERVER_FAILED,
    EV_GPT_VOICE_COMPLETE_1,
    EV_GPT_VOICE_REPLY,
    EV_VC_END_SPEECH,
    EV_VC_GPT_QUIT,
    IntentAction,
    IntentMapper,
    MODE_CHARGE_FG,
    MODE_DANCE,
    MODE_EAR_ABNORMAL,
    MODE_ERROR,
    MODE_FACE,
    MODE_GPT,
    MODE_GROUND,
    MODE_LAN_CONTROL,
    MODE_LOW_BATTERY,
    MODE_POWEROFF,
    MODE_QUIET,
    MODE_SLEEP,
    MODE_VOICE,
    STATE_DANCE_SHOW,
    STATE_GPT_ANALYSIS,
    STATE_GPT_LISTEN,
    STATE_GPT_REPLY,
    STATE_VOICE_STANDBY,
    fold_ro,
)
from intent.native_live_voice import NativeLiveVoiceService, build_chime_pcm16  # noqa: E402
from intent.parrot_mode import NativeParrotService, transform_squeaky_voice  # noqa: E402
from intent.stt_tinyasr import TinyASRLocalSTT, TinyASRModelManager, TinyLIDDetector  # noqa: E402
from intent.native_music_dance import NativeMusicDanceController  # noqa: E402
from intent.proactive_loop import (  # noqa: E402
    EV_EDGE_CLIFF,
    EV_FALL,
    EV_LOW_BATTERY_20,
    EV_MINI_OBSTACLE,
    EV_PAT_HEAD,
    EV_PICK_UP,
    ProactiveArbitrator,
    ProactiveConfig,
    personality_prompt,
)
from intent.object_curiosity import (  # noqa: E402
    ObjectCuriosityConfig,
    ObjectCuriosityEngine,
    ObjectReactionDecision,
    YoloWorkerClient,
    describe_detections,
    enrich_detections,
    tof_front_clearance_mm,
)
from logging_util import RotatingFileLog, RotatingJsonlLog, default_log_dir  # noqa: E402
from loona_core import choreography  # noqa: E402
from loona_core.choreography import ChoreographyRunner, ChoreographyStore  # noqa: E402
from loona_core.config import CONFIG_FILE, SECRETS_FILE, load_config  # noqa: E402
from loona_core.family_store import FamilyDirectory  # noqa: E402
from loona_core.intent_engine import LocalIntentEngine  # noqa: E402
from loona_core.json_store import save_json  # noqa: E402
from loona_core.languages import (  # noqa: E402
    LanguageSettingsStore,
    get_language,
    list_languages,
    resolve_lang_code,
)
from loona_core.locale_loader import (  # noqa: E402
    get_locale_pack,
    language_prompt_label,
    loaded_packs_for_languages,
)
from loona_core.memory_store import ConversationMemory  # noqa: E402
from loona_core.wake_phonemes import (  # noqa: E402
    compose_wake_phrases,
    text_to_th1520_phonemes,
    validate_phonemes,
)
from loona_core.providers.chat_gemini import GeminiChatProvider  # noqa: E402
from loona_core.providers.chat_ollama import OllamaChatProvider  # noqa: E402
from loona_core.providers.image_gemini import ImageProvider  # noqa: E402
from loona_core.providers.music_service import MusicService  # noqa: E402
from loona_core.providers.radio_service import list_radio_presets, search_radio_browser  # noqa: E402
from loona_core.providers.story_service import StoryService  # noqa: E402
from loona_core.providers.stt_elevenlabs import STTProvider  # noqa: E402
from loona_core.providers.tts_elevenlabs import TTSProvider  # noqa: E402
from loona_core.providers.weather import LocationNotSet, WeatherProvider  # noqa: E402
from loona_core.spatial.bridges import SimulatedLoonaBridge  # noqa: E402
from loona_core.spatial.manager import SpatialManager  # noqa: E402
from loona_core.spatial.models import Pose2D  # noqa: E402
from loona_core.spatial.spatial_chat import (  # noqa: E402
    _match_landmark_in_text,
    _match_room_names_in_text,
    furniture_asked,
    normalize_text,
)
from loona_core.text_lang import text_lang  # noqa: E402
from web.screen_renderer import convert_image_to_nv12, render_message_card, write_nv12_atomic  # noqa: E402


_EMOTION_TAG_RE = re.compile(r"^\s*\{([a-zA-Z_]{2,24})\}\s*")
_MD_STRIP_RE = re.compile(r"[\*`#_~]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

# Native IPC visual gesture event_code -> MusicService gesture key (alg 3 Gesture Recognition)
_GESTURE_EVENT_CODES: Dict[int, str] = {
    30010: "fist",
    30011: "heart",
    30013: "thumbs_up",
    30014: "rock",
    30015: "point_left",
    30016: "point_right",
    30019: "thumbs_down",
    30031: "shush",
    30032: "wave_palm",
    30035: "clap",
    30143: "finger_gun",
}

_PREV_MUSIC_RE = re.compile(
    r"\b(melodia anterioara|melodia precedenta|piesa anterioara|piesa precedenta|inapoi la melodia|previous song|previous track|last song)\b"
)
_BARE_YOUTUBE_RE = re.compile(
    r"^(?:pune(?:(?:-|\s)?mi)?|deschide|porneste|da(?:(?:-|\s)?mi)?|vreau)?\s*(?:muzica\s+)?(?:pe\s+|de\s+pe\s+)?youtube(?:\s+te\s+rog)?$"
)
_OFFLINE_ON_RE = re.compile(
    r"\b(?:activeaza|porneste|intra\s+in|treci\s+(?:pe|in)|enable|turn\s+on|start)\s+(?:modul\s+|mod\s+)?(?:100\s*%?\s*)?(?:offline|vacanta|vacation)\b"
    r"|\bmod(?:ul)?\s+(?:100\s*%?\s*)?(?:offline|vacanta)\b"
    r"|\boffline\s+mode\s+on\b|\bvacation\s+mode(?:\s+on)?\b"
)
_OFFLINE_OFF_RE = re.compile(
    r"\b(?:dezactiveaza|opreste|iesi\s+din|disable|turn\s+off|stop|exit)\s+(?:modul\s+|mod\s+)?(?:100\s*%?\s*)?(?:offline|vacanta|vacation)\b"
    r"|\b(?:revin|reveni|treci|trecem)\s+(?:pe\s+)?online\b"
    r"|\boffline\s+mode\s+off\b|\bvacation\s+mode\s+off\b"
)
_MACRO_STOP_RE = re.compile(
    r"\b(?:opreste|stop|anuleaza|cancel)\s+(?:coregrafia|sceneta|macro(?:ul)?|rutina|choreography|routine)\b"
)
_PARROT_DIRECT_STOP_RE = re.compile(
    r"^(?:gata|stop|opreste|opreste\s+te|ajunge|destul|inchide|iesi|pa|bye|done|enough|quit|exit)(?:\s+loona)?$"
)


class _OfflineModeError(RuntimeError):
    """Raised immediately (0 ms) when a cloud-only path is invoked during Offline/Vacation Mode."""


def _is_local_lan_url(url: str) -> bool:
    u = str(url or "").strip().lower()
    if not u.startswith(("http://", "https://")):
        return False
    host = u.split("://", 1)[1].split("/", 1)[0].split("@")[-1]
    if host.startswith("["):
        host = host.split("]", 1)[0].lstrip("[")
    else:
        host = host.split(":", 1)[0]
    if host in ("localhost", "127.0.0.1", "::1") or host.endswith(".local"):
        return True
    if host.startswith(("10.", "192.168.")):
        return True
    if host.startswith("172."):
        parts = host.split(".")
        if len(parts) >= 2 and parts[1].isdigit() and 16 <= int(parts[1]) <= 31:
            return True
    return False


class _NativeStoryScreenAdapter:
    """Zero-overlay 320x240 NV12 MIPI LCD screen adapter for ``StoryService``."""

    def __init__(self, hald: HaldClient, log_cb: Any = None):
        self._hald = hald
        self._log_cb = log_cb

    def show_image(self, jpg_bytes: bytes, caption: str = "", push_to_robot: bool = True) -> Dict[str, Any]:
        if not push_to_robot:
            return {"ok": True}
        nv12: bytes
        try:
            nv12, _ = convert_image_to_nv12(jpg_bytes)
        except Exception:
            nv12, _ = render_message_card(
                caption or "POVESTE ILUSTRATA",
                "LOONA STORYBOOK",
                theme="violet",
                badge="STORYBOOK",
            )
        path = write_nv12_atomic(nv12, "/tmp/loona_story_screen.nv12")
        return self._hald.show_screen_nv12(path)

_RO_WMO_MAP = {
    "Clear": "senin",
    "Mainly clear": "în mare parte senin",
    "Partly cloudy": "parțial înnorat",
    "Overcast": "înnorat",
    "Fog": "ceață",
    "Depositing rime fog": "ceață cu chiciură",
    "Light drizzle": "burniță ușoară",
    "Moderate drizzle": "burniță moderată",
    "Dense drizzle": "burniță densă",
    "Light rain": "ploaie ușoară",
    "Moderate rain": "ploaie moderată",
    "Heavy rain": "ploaie puternică",
    "Light snow": "ninsoare ușoară",
    "Moderate snow": "ninsoare moderată",
    "Heavy snow": "ninsoare puternică",
    "Light rain showers": "averse ușoare de ploaie",
    "Moderate rain showers": "averse de ploaie",
    "Heavy rain showers": "averse puternice de ploaie",
    "Light freezing drizzle": "burniță ușoară care îngheață",
    "Dense freezing drizzle": "burniță densă care îngheață",
    "Light freezing rain": "ploaie ușoară care îngheață",
    "Heavy freezing rain": "ploaie puternică care îngheață",
    "Snow grains": "ninsoare grăunțoasă",
    "Light snow showers": "averse ușoare de ninsoare",
    "Heavy snow showers": "averse puternice de ninsoare",
    "Thunderstorm with light hail": "furtună cu grindină ușoară",
    "Thunderstorm with heavy hail": "furtună cu grindină puternică",
    "Thunderstorm": "furtună cu descărcări electrice",
}

_RO_WEEKDAYS = ["luni", "marți", "miercuri", "joi", "vineri", "sâmbătă", "duminică"]
_RO_MONTHS = [
    "",
    "ianuarie",
    "februarie",
    "martie",
    "aprilie",
    "mai",
    "iunie",
    "iulie",
    "august",
    "septembrie",
    "octombrie",
    "noiembrie",
    "decembrie",
]

# Sensor events that immediately barge-in / cancel active TTS or mic capture
_BARGE_IN_SENSOR_CODES = {
    EV_PICK_UP,
    EV_FALL,
    EV_PAT_HEAD,
    EV_EDGE_CLIFF,
    EV_LOW_BATTERY_20,
}

# Modes whose external entry genuinely preempts an active voice/GPT session
# (NEVER includes normal MODE_GROUND=1 / MODE_FACE=2 return from 4114/431/452!)
_PREEMPT_MODES = {
    MODE_LOW_BATTERY,
    MODE_QUIET,
    MODE_EAR_ABNORMAL,
    MODE_LAN_CONTROL,
    MODE_SLEEP,
    MODE_CHARGE_FG,
    MODE_POWEROFF,
    MODE_ERROR,
}


def format_ro_time(now: datetime.datetime) -> str:
    wd = _RO_WEEKDAYS[now.weekday()]
    mo = _RO_MONTHS[now.month]
    if now.minute == 0:
        t_part = f"ora {now.hour} fix"
    elif now.minute == 1:
        t_part = f"ora {now.hour} și un minut"
    elif now.minute < 20:
        t_part = f"ora {now.hour} și {now.minute} minute"
    else:
        t_part = f"ora {now.hour} și {now.minute} de minute"
    return f"Este {t_part}, {wd}, {now.day} {mo}."


def clean_for_speech(text: str, max_chars: int = 500) -> Tuple[str, str]:
    """Extract optional leading ``{emotion}`` tag and clean markdown/whitespace for TTS."""
    s = str(text or "").strip()
    emotion = ""
    m = _EMOTION_TAG_RE.match(s)
    if m:
        emotion = m.group(1).lower()
        s = s[m.end() :]
    s = _MD_STRIP_RE.sub("", s)
    s = _MULTI_SPACE_RE.sub(" ", s).strip()
    if max_chars > 0 and len(s) > max_chars:
        cut = s[:max_chars]
        last_punct = max(cut.rfind("."), cut.rfind("!"), cut.rfind("?"))
        if last_punct >= int(max_chars * 0.55):
            s = cut[: last_punct + 1]
        else:
            s = cut.rsplit(" ", 1)[0] + "."
    return s, emotion


def make_ssml_ro(text: str, lang: str = "ro-RO") -> bytes:
    escaped = xml_sax.escape(str(text or "").strip())
    return f'<speak version="1.0" xml:lang="{lang}">{escaped}</speak>'.encode("utf-8")


def _synth_mock_pcm(duration_s: float = 0.25, freq_hz: float = 440.0, sr: int = 16000) -> bytes:
    n = int(sr * duration_s)
    buf = bytearray(n * 2)
    for i in range(n):
        env = min(1.0, i / 200.0, (n - i) / 200.0)
        val = int(8000 * env * math.sin(2.0 * math.pi * freq_hz * i / sr))
        struct.pack_into("<h", buf, i * 2, val)
    return bytes(buf)


def load_secrets_env_quiet(env_path: pathlib.Path) -> int:
    """Load KEY=VALUE pairs from ``secrets.env`` into ``os.environ`` without logging values."""
    if not env_path.exists():
        return 0
    loaded = 0
    try:
        for raw in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.strip()
            v = v.strip()
            # Strip exactly one matching outer quote pair, or strip trailing unquoted # comments
            if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
                v = v[1:-1]
            elif " #" in v:
                v = v.split(" #", 1)[0].strip()
            if k and v and not os.environ.get(k):
                os.environ[k] = v
                loaded += 1
    except OSError:
        pass
    return loaded


class MockChatProvider:
    def complete(self, req_json: Dict[str, Any]) -> Dict[str, Any]:
        user_txt = ""
        has_image = False
        for m in reversed(req_json.get("messages") or []):
            if m.get("role") == "user":
                c = m.get("content", "")
                if isinstance(c, list):
                    parts = []
                    for item in c:
                        if isinstance(item, dict):
                            if item.get("type") == "text":
                                parts.append(str(item.get("text") or ""))
                            elif item.get("type") == "image_url":
                                has_image = True
                    user_txt = " ".join(parts)
                else:
                    user_txt = str(c)
                break
        if has_image:
            reply = "{curiosity} Văd camera activă: o cameră luminoasă în față și totul pare în ordine!"
        else:
            reply = f"{{joy}} Am înțeles: {user_txt[:80]}. Sunt Loona și funcționez complet autonom!"
        return {
            "model": "mock-gemini",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}],
            "usage": {"total_tokens": 24},
        }


class MockSTTProvider:
    def __init__(self, initial_text: str = "Salut Loona, cum te simți azi?"):
        self._lock = threading.Lock()
        self._queue: List[str] = []
        self._default_text = initial_text

    def set_next_text(self, text: str) -> None:
        with self._lock:
            self._queue.append(str(text))

    def transcribe(self, content_type: str, body: bytes) -> Tuple[str, Dict[str, str]]:
        with self._lock:
            txt = self._queue.pop(0) if self._queue else self._default_text
        return txt, {"backend": "mock_stt", "bytes": str(len(body))}


class MockTTSProvider:
    def __init__(self) -> None:
        self._backend = "mock"
        self._fallback_to_cloud = True
        self._speed = 1.0
        self._voice = "F1"
        self._steps = 4
        self._st_speed = 1.05
        self._threads = 3
        self._lang = "ro"
        self._running = False
        self._synth_count = 0
        self._last_result: Dict[str, Any] = {}

    def status(self) -> Dict[str, Any]:
        return {
            "backend": self._backend,
            "fallback_to_cloud": self._fallback_to_cloud,
            "speed": self._speed,
            "elevenlabs": {
                "configured": True,
                "model": "eleven_flash_v2_5",
                "voice_id": "mock_voice",
            },
            "supertonic": {
                "installed": True,
                "install_status": "ok",
                "running": self._running,
                "pid": 9999 if self._running else None,
                "worker_bin": "/mock/supertonic_worker",
                "model_dir": "/mock/supertonic3_q8",
                "voice": self._voice,
                "steps": self._steps,
                "speed": self._st_speed,
                "threads": self._threads,
                "lang": self._lang,
                "load_ms": 12.5 if self._running else 0.0,
                "rss_mb": 265.0 if self._running else 0.0,
                "synth_count": self._synth_count,
                "last_metrics": dict(self._last_result),
                "last_error": "",
                "voices": [
                    {"id": "F1", "label": "F1 — Feminină, caldă & clară"},
                    {"id": "F2", "label": "F2 — Feminină, expresivă & naturală"},
                    {"id": "F3", "label": "F3 — Feminină, calmă"},
                    {"id": "F4", "label": "F4 — Feminină, energică"},
                    {"id": "F5", "label": "F5 — Feminină, radiofonică"},
                    {"id": "M1", "label": "M1 — Masculină, naturală"},
                ],
            },
            "last_result": dict(self._last_result),
        }

    def update_config(
        self,
        *,
        backend: Optional[str] = None,
        supertonic_voice: Optional[str] = None,
        supertonic_steps: Optional[int] = None,
        supertonic_speed: Optional[float] = None,
        supertonic_threads: Optional[int] = None,
        supertonic_lang: Optional[str] = None,
        fallback_to_cloud: Optional[bool] = None,
        speed: Optional[float] = None,
        preload: bool = False,
    ) -> Dict[str, Any]:
        if backend is not None:
            b = str(backend).strip().lower()
            if b not in ("elevenlabs", "supertonic", "macos_say", "mock"):
                raise ValueError(f"backend TTS invalid: {backend!r}")
            prev = self._backend
            self._backend = b
            if prev == "supertonic" and b != "supertonic":
                self._running = False
        if supertonic_voice is not None and str(supertonic_voice).strip():
            self._voice = str(supertonic_voice).strip().upper()
        if supertonic_steps is not None:
            self._steps = max(1, min(16, int(supertonic_steps)))
        if supertonic_speed is not None:
            self._st_speed = max(0.7, min(1.5, float(supertonic_speed)))
        if supertonic_threads is not None:
            self._threads = max(1, min(8, int(supertonic_threads)))
        if supertonic_lang is not None and str(supertonic_lang).strip():
            self._lang = str(supertonic_lang).strip().lower()
        if fallback_to_cloud is not None:
            self._fallback_to_cloud = bool(fallback_to_cloud)
        if speed is not None:
            self._speed = max(0.7, min(1.3, float(speed)))
        if preload and self._backend == "supertonic":
            self._running = True
        return self.status()

    def preload_local(self) -> Dict[str, Any]:
        self._running = True
        return self.status()

    def unload_local(self) -> Dict[str, Any]:
        self._running = False
        return self.status()

    def close(self) -> None:
        self._running = False

    def benchmark(
        self,
        text: str = "Bună! Eu sunt Loona, robotul tău.",
        *,
        backend: Optional[str] = None,
        voice: Optional[str] = None,
        steps: Optional[int] = None,
        speed: Optional[float] = None,
    ) -> Dict[str, Any]:
        clean = (text or "").strip() or "Bună! Eu sunt Loona, robotul tău."
        eff_backend = str(backend or self._backend).strip().lower()
        eff_voice = str(voice or self._voice).strip().upper()
        if eff_backend == "supertonic":
            self._running = True
        self._synth_count += 1
        pcm = _synth_mock_pcm(0.25)
        self._last_result = {
            "backend": eff_backend,
            "voice": eff_voice if eff_backend == "supertonic" else "mock_voice",
            "wall_ms": 18.0,
            "audio_s": 0.25,
            "rtf": 0.07,
            "rss_mb": 265.0 if eff_backend == "supertonic" else 0.0,
            "fallback": False,
        }
        return {
            "ok": True,
            "silent": True,
            "text": clean,
            "backend": eff_backend,
            "wall_ms": 18.0,
            "audio_s": 0.25,
            "rtf": 0.07,
            "pcm_bytes": len(pcm),
            "meta": {
                "backend": eff_backend,
                "voice": eff_voice if eff_backend == "supertonic" else "mock_voice",
                "steps": steps or self._steps,
                "speed": speed or self._st_speed,
                "dp_ms": 1.0,
                "enc_ms": 2.0,
                "flow_ms": 10.0,
                "voc_ms": 5.0,
                "rss_mb": 265.0 if eff_backend == "supertonic" else 0.0,
            },
            "tts": self.status(),
        }

    def synthesize_ssml(self, ssml_bytes: bytes, *, asked_lang: Optional[str] = None) -> Tuple[bytes, Dict[str, str]]:
        return _synth_mock_pcm(0.25), {"lang": asked_lang or self._lang, "backend": self._backend or "mock_tts", "bytes": "8000"}


class MockWeatherProvider:
    def current_and_forecast(self, include_forecast: bool) -> Dict[str, Any]:
        return {
            "location": {"name": "Paris"},
            "current": {"temp_c": 18.0, "condition": {"text": "Partly cloudy"}, "humidity": 52, "wind_kph": 9.0},
            "forecast": {"forecastday": [{"day": {"maxtemp_c": 21.0, "mintemp_c": 11.0}}]},
        }


class LoonaIntentDaemon:
    """Coordinates HAL events, Voice/GPT multi-turn intent loop, and Proactive Arbitrator."""

    def __init__(
        self,
        *,
        hald_socket: str = "/tmp/loona_hald.sock",
        perc_socket: str = "/tmp/loona_perceptiond.sock",
        ctl_socket: str = "/tmp/loona_intentd.sock",
        config_path: Optional[str] = None,
        secrets_path: Optional[str] = None,
        memory_path: Optional[str] = None,
        face_cfg_path: str = "/userdata/MII/config/face_call_cfg",
        state_dir: Optional[str] = None,
        spatial_state_dir: Optional[str] = None,
        log_dir: Optional[str] = None,
        metrics_log: Optional[str] = None,
        mock_providers: bool = False,
        mock_stt_text: str = "Salut Loona, cum te simți azi?",
        proactive_cfg: Optional[ProactiveConfig] = None,
        object_cfg: Optional[ObjectCuriosityConfig] = None,
        yolo_worker_bin: Optional[str] = None,
        yolo_model_path: Optional[str] = None,
        yolo_labels_path: Optional[str] = None,
        allow_poweroff: bool = False,
        max_gpt_turns: int = 8,
        wake_settle_ms: int = 700,
        echo_tail_ms: int = 200,
        capture_rms_thresh: int = 450,
    ):
        self.hald_socket = hald_socket
        self.perc_socket = perc_socket
        self.ctl_socket = ctl_socket
        self.mock_providers = bool(mock_providers)
        self.allow_poweroff = bool(allow_poweroff)
        self.max_gpt_turns = max(1, int(max_gpt_turns))
        self.wake_settle_ms = max(0, int(wake_settle_ms))
        self.echo_tail_ms = max(0, int(echo_tail_ms))
        self.capture_rms_thresh = max(50, int(capture_rms_thresh))

        self.log_dir = pathlib.Path(log_dir) if log_dir else default_log_dir()
        self._logger = RotatingFileLog(
            self.log_dir,
            "intentd.log",
            max_bytes=2 * 1024 * 1024,
            max_backups=5,
            max_age_seconds=48 * 3600,
            mirror_stderr=not self.mock_providers,
        )
        if metrics_log:
            mp = pathlib.Path(metrics_log)
            self._metrics = RotatingJsonlLog(mp.parent, mp.name, max_bytes=2 * 1024 * 1024, max_backups=4)
        else:
            self._metrics = RotatingJsonlLog(self.log_dir, "intent_metrics.jsonl", max_bytes=2 * 1024 * 1024, max_backups=4)

        self._stop_ev = threading.Event()
        self._reply = threading.local()
        self._hald = HaldClient(socket_path=hald_socket, log_cb=self._on_sub_log)
        self._perc = PerceptionClient(socket_path=perc_socket)
        self._family = FamilyDirectory(pathlib.Path(face_cfg_path))
        self._proactive = ProactiveArbitrator(
            proactive_cfg or ProactiveConfig(),
            family_dir=self._family,
            reply_lang_fn=self._reply_lang,
        )
        self._obj_curiosity = ObjectCuriosityEngine(object_cfg or ObjectCuriosityConfig())
        self._yolo_worker = YoloWorkerClient(
            worker_bin=self._resolve_yolo_worker_bin(yolo_worker_bin),
            model_path=self._resolve_yolo_model_path(yolo_model_path),
            labels_path=yolo_labels_path,
            threads=2,
            conf=self._obj_curiosity.cfg.min_conf,
            log_cb=self._on_sub_log,
        )
        self._obj_scan_lock = threading.Lock()  # one picture file for all scans
        self._boxes_lock = threading.Lock()
        self._boxes: Dict[str, Any] = {}
        self._boxes_mono = 0.0
        self._obstacle_inspect_lock = threading.Lock()
        self._last_obstacle_inspect_mono = 0.0
        self._obstacle_inspect_active = False

        self._secrets_loaded = 0
        if not self.mock_providers:
            self._secrets_loaded = load_secrets_env_quiet(pathlib.Path(secrets_path) if secrets_path else SECRETS_FILE)

        cfg_file = pathlib.Path(config_path) if config_path else CONFIG_FILE
        if not cfg_file.exists():
            self._logger.warn("intentd.boot", f"No config at {cfg_file}: using the defaults")
        self._cfg = load_config(str(cfg_file) if cfg_file.exists() else None, create_dirs=False)
        # Ensure writable state/music/gallery directories (isolated under state_dir when passed in tests!)
        if state_dir:
            sdir = pathlib.Path(state_dir)
            self._cfg.state_dir = sdir
            self._cfg.music_dir = sdir / "music"
            self._cfg.gallery_dir = sdir / "gallery"
        elif self.mock_providers and not os.access(str(self._cfg.state_dir.parent), os.W_OK):
            sdir = self.log_dir / "state"
            self._cfg.state_dir = sdir
            self._cfg.music_dir = sdir / "music"
            self._cfg.gallery_dir = sdir / "gallery"
        for d in (self._cfg.state_dir, self._cfg.music_dir, self._cfg.gallery_dir):
            d.mkdir(parents=True, exist_ok=True)
        self._gallery_dir = pathlib.Path(self._cfg.gallery_dir)

        # Persisted multilingual preference store (defaults cleanly to config.language.default -> "ro")
        self._lang_store = LanguageSettingsStore(
            self._cfg.state_dir,
            config_default=str((self._cfg.language or {}).get("default") or "ro"),
        )
        self._sync_cfg_language(self._lang_store.default_language)

        # Load persisted native AI & classic-STT settings (never affects Gemini Live Voice)
        self._ai_lock = threading.Lock()
        self._ai_settings_path = pathlib.Path(self._cfg.state_dir) / "intent_settings.json"
        self._fallback_to_ollama = False
        self._stt_backend = "mock" if self.mock_providers else str(self._cfg.providers.get("stt", {}).get("backend", "elevenlabs")).strip().lower()
        if self._stt_backend not in ("elevenlabs", "tinyasr", "mock"):
            self._stt_backend = "elevenlabs"
        self._stt_beam = 1
        self._stt_threads = 4
        self._stt_fallback_cloud = True
        self._spatial_roam_enabled = False
        self._offline_mode = False
        self._offline_prev: Dict[str, Any] = {}
        self._last_stt_mono = time.monotonic()
        self._last_tts_mono = time.monotonic()
        self._load_ai_settings()

        # Defer heavy Gemini embedding pre-indexing to background thread AFTER ctl socket binds!
        self._want_bg_preindex = (
            bool(self._cfg.providers.get("resolve_intent", {}).get("preindex_on_startup", False))
            and not self.mock_providers
            and not self._offline_mode
        )
        self._cfg.providers["resolve_intent"]["preindex_on_startup"] = False
        if self.mock_providers:
            self._cfg.providers["resolve_intent"]["backend"] = "exact"
            self._cfg.providers["agent_intent"]["backend"] = "heuristic"
            self._cfg.providers["stt"]["backend"] = "mock"
            self._cfg.providers["tts"]["backend"] = "mock"
            self._cfg.providers["chat"]["backend"] = "mock"
            self._cfg.providers["image"]["backend"] = "mock"
            self._cfg.providers["weather"]["backend"] = "static"
            self._cfg.music["playback_backend"] = "mock"
            self._cfg.music["gesture_arm_delay_seconds"] = 0.0
            self._cfg.music["play_chimes"] = False

        enabled_langs = self._lang_store.enabled_languages()
        default_lang = self._lang_store.default_language

        self._intent_engine = LocalIntentEngine(self._cfg)
        self._intent_engine.reload_languages(enabled_langs)
        self._intent_engine.offline_mode = bool(self._offline_mode)
        self._mapper = IntentMapper(
            self._cfg.intent_db_path.parent / "voice_intents.json",
            log_cb=self._on_sub_log,
            languages=enabled_langs,
        )

        mem_file = (
            pathlib.Path(memory_path)
            if memory_path
            else pathlib.Path(self._cfg.state_dir) / "conversation_memory.json"
        )
        self._memory = ConversationMemory(mem_file)

        if self.mock_providers:
            self._stt: Any = MockSTTProvider(mock_stt_text)
            self._local_stt: Optional[TinyASRLocalSTT] = None
            self._stt_model_mgr = TinyASRModelManager(log_cb=self._on_sub_log)
            self._lid: Optional[TinyLIDDetector] = None
            self._tts: Any = MockTTSProvider()
            st_lang_m = get_language(default_lang).supertonic_lang
            if st_lang_m:
                self._tts.update_config(supertonic_lang=st_lang_m)
            self._chat: Any = MockChatProvider()
            self._weather: Any = MockWeatherProvider()
        else:
            self._stt = STTProvider(self._cfg)
            if hasattr(self._stt, "set_language"):
                try:
                    self._stt.set_language(default_lang)
                except Exception:
                    pass
            self._local_stt = TinyASRLocalSTT(
                language=default_lang,
                threads=self._stt_threads,
                beam=self._stt_beam,
                pad_ms=260,
                use_context=False,
                log_cb=self._on_sub_log,
            )
            self._stt_model_mgr = self._local_stt.manager
            self._lid = TinyLIDDetector(threads=2, log_cb=self._on_sub_log)
            self._tts = TTSProvider(self._cfg)
            st_lang = get_language(default_lang).supertonic_lang
            if st_lang and hasattr(self._tts, "update_config"):
                try:
                    self._tts.update_config(supertonic_lang=st_lang)
                except Exception:
                    pass
            self._chat = self._build_chat_provider()
            self._weather = WeatherProvider(self._cfg)
        self._image = ImageProvider(self._cfg)

        # Native Music + Radio + Beat-Reactive Dance + IPC Visual Gestures (single owner!)
        self._music = MusicService(
            self._cfg,
            tts_provider=self._tts,
            audit_cb=self._on_music_audit,
            dance_factory=lambda enabled, style: NativeMusicDanceController(
                self._hald,
                enabled=enabled,
                style=style,
                now_playing_screen=not self.mock_providers,
                track_provider=lambda: (self._music.status().get("track")),
                log_cb=self._on_sub_log,
            ),
        )
        self._music.set_languages(enabled_langs)
        self._music.set_track_change_callback(self._on_music_track_change)
        # Route MusicService.speak_text & notices natively through loona-hald JACK TTS ringbuffer!
        self._music.speak_text = self._native_music_speak_text  # type: ignore[method-assign]
        self._gesture_arm_until = 0.0
        self._gesture_last_ts: Dict[str, float] = {}
        self._gesture_pin_active = False
        self._ear_hint_last_ts = 0.0
        self._awaiting_music_query_until = 0.0

        # Native Illustrated Storybook (Gemini/Ollama + ImageProvider + native NV12 LCD + native JACK TTS)
        self._story_screen = _NativeStoryScreenAdapter(self._hald, log_cb=self._on_sub_log)
        self._story = StoryService(
            self._cfg,
            self._chat,
            self._image,
            music_service=self._music,
            gallery_saver=self.save_gallery_image,
            audit_cb=self._on_story_audit,
        )
        self._story.set_languages(enabled_langs)
        self._story.set_screen_provider(lambda: self._story_screen)
        self._story.images_allowed = lambda: not self._offline_mode

        # Native Full-Duplex Gemini Live Voice (zero arecord/aplay/:9676!)
        self._live_voice = NativeLiveVoiceService(
            cfg=self._cfg,
            hald=self._hald,
            perception=self._perc,
            mapper=self._mapper,
            music=self._music,
            weather=self._weather,
            memory=self._memory,
            story=self._story,
            family=self._family,
            scene_context_fn=lambda lang: self._obj_curiosity.format_for_prompt(lang=lang, max_age_sec=90.0),
            mock_mode=self.mock_providers,
            log_cb=self._on_sub_log,
        )

        # Native 100%-Local Parrot / Papagal Mode (squeaky high-pitched kids' repeat voice)
        self._parrot = NativeParrotService(
            cfg=self._cfg,
            hald=self._hald,
            mock_mode=self.mock_providers,
            on_start_preempt=self._on_parrot_start_preempt,
            stop_phrase_checker=self._check_parrot_stop_phrase,
            on_voice_stop=self._on_parrot_voice_stop,
            log_cb=self._on_sub_log,
            rms_thresh=(450 if self.mock_providers else max(650, self.capture_rms_thresh)),
            echo_tail_ms=(0 if self.mock_providers else 480),
        )

        # Native Full-Stack 2D/3D SLAM & Autonomous Room Navigation (single owner!)
        sp_dir = (
            pathlib.Path(spatial_state_dir)
            if spatial_state_dir
            else (pathlib.Path(self._cfg.state_dir) / "spatial")
        )
        sp_dir.mkdir(parents=True, exist_ok=True)
        self._spatial_dir = sp_dir
        self._spatial = SpatialManager(
            state_dir=sp_dir,
            tick_hz=10.0,
            auto_load_latest=True,
            live_bridge_factory=self._make_native_spatial_bridge,
        )
        self._spatial.resume_guard = self._spatial_may_resume

        # Choreography / Macro Studio store & cancellable runner
        self._macro_store = ChoreographyStore(pathlib.Path(self._cfg.state_dir) / "choreographies.json")
        self._macro_runner = ChoreographyRunner(
            hald=self._hald,
            say_fn=self._say_in_macro,
            prepare_fn=self._prepare_macro_speech,
            clearance_fn=self._macro_clearance,
            intent_fn=self._run_macro_intent,
            screen_fn=self._show_macro_screen,
            clear_screen_fn=self._clear_macro_screen,
            log_cb=self._on_sub_log,
        )
        self._tts.offline = bool(self._offline_mode)
        if self._offline_mode and hasattr(self._tts, "update_config"):
            try:
                self._tts.update_config(fallback_to_cloud=False)
            except Exception:
                pass

        # Unified Voice/GPT/RPC session serialization & barge-in coordination
        self._session_lock = threading.Lock()
        self._turn_lock = threading.Lock()
        self._session_active = False
        self._pending_rewake = False
        self._session_cancel = threading.Event()
        self._internal_voice_jump_until = 0.0
        self._last_wake_mono = 0.0
        self._session_thread: Optional[threading.Thread] = None

        # Telemetry & diagnostic counters
        self._stats_lock = threading.Lock()
        self._stats: Dict[str, Any] = {
            "started_at": round(time.time(), 2),
            "mock_providers": self.mock_providers,
            "secrets_loaded": self._secrets_loaded,
            "voice_sessions": 0,
            "utterances_processed": 0,
            "native_commands_exec": 0,
            "local_shortcuts_exec": 0,
            "chat_turns_exec": 0,
            "proactive_actions_exec": 0,
            "object_reactions_exec": 0,
            "barge_ins": 0,
            "capture_timeouts": 0,
            "stt_empty_count": 0,
            "errors": 0,
            "last_error": None,
            "last_barge_in_reason": "",
            "last_capture_meta": {},
            "last_stt_backend": "",
            "last_stt_ms": 0,
            "last_transcript": "",
            "last_intent": "",
            "last_action_kind": "",
            "last_reply": "",
            "last_latency_ms": {},
        }

        self._ctl_sock: Optional[socket.socket] = None
        self._ctl_thread: Optional[threading.Thread] = None
        self._ctl_sem = threading.BoundedSemaphore(16)
        self._proactive_thread: Optional[threading.Thread] = None

    def _on_sub_log(self, level: str, tag: str, msg: str) -> None:
        self._logger.log(level, f"intentd.{tag}", msg)

    @staticmethod
    def _resolve_yolo_worker_bin(override: Optional[str]) -> str:
        if override:
            return str(override)
        for cand in (
            "/userdata/loona_hal/bin/yolo_worker",
            "/tmp/yolo_worker",
            str(_HAL_DIR / "build" / "aarch64" / "yolo_worker"),
            str(_HAL_DIR / "build" / "yolo_worker"),
        ):
            if os.path.isfile(cand) and os.access(cand, os.X_OK):
                return cand
        return "/userdata/loona_hal/bin/yolo_worker"

    @staticmethod
    def _resolve_yolo_model_path(override: Optional[str]) -> str:
        if override:
            return str(override)
        # Prefer custom floor-level models (320x320 native match for Loona's 320x240 camera) when present,
        # falling back cleanly to the stock COCO-80 yolo26n_416.onnx checkpoint.
        model_names = ("loona_floor_320.onnx", "loona_floor_416.onnx", "yolo26n_416.onnx")
        search_dirs = ("/userdata/loona_hal/models", "/tmp", str(_HAL_DIR / "models"))
        for fname in model_names:
            for d in search_dirs:
                cand = os.path.join(d, fname)
                if os.path.isfile(cand):
                    return cand
        return "/userdata/loona_hal/models/loona_floor_320.onnx"

    def _make_native_spatial_bridge(self, calibration: Any) -> Any:
        from intent.native_spatial_bridge import NativeHalBridge

        return NativeHalBridge(
            self._hald,
            self._perc,
            calibration=calibration,
            preempt_cb=self._on_spatial_acquire_preempt,
            waist_deg=30,
            enable_camera_vision=not self.mock_providers,
            detect_cb=self._detect_furniture,
            log_cb=self._on_sub_log,
        )

    def _detect_furniture(self, image_path: str) -> List[Dict[str, Any]]:
        """What YOLO sees in a picture taken while mapping (also feeds scene memory & proactive drives)."""
        if not self._yolo_worker.is_available():
            return []
        res = self._yolo_worker.detect(image_path, conf=0.38)
        if not res.get("ok") or res.get("dark") or res.get("blur"):
            return []
        dets = list(res.get("detections") or [])
        if dets:
            try:
                enriched = self._obj_curiosity.note_external_detections(dets, tof_snap=self._tof_or_none())
                if self._obj_curiosity.cfg.enabled:
                    self._proactive.observe_scene(enriched)
            except Exception:
                pass
        return dets

    def _on_spatial_acquire_preempt(self, reason: str) -> None:
        """Stop conversations and choreographies before Spatial drives the robot. Music plays on (without the dance)."""
        try:
            if self._macro_runner.is_running:
                self._macro_runner.stop(reason=f"spatial:{reason}")
        except Exception:
            pass
        try:
            if self._live_voice.is_active:
                self._live_voice.stop(reason=f"spatial:{reason}", play_chime=False)
        except Exception:
            pass
        try:
            if self._parrot.is_active:
                self._parrot.stop(reason=f"spatial:{reason}", play_chime=False)
        except Exception:
            pass

    def _on_parrot_start_preempt(self, reason: str) -> None:
        """Stop exclusive audio/motion modes before Parrot Mode claims the mic & speaker."""
        try:
            if self._macro_runner.is_running:
                self._macro_runner.stop(reason=reason)
        except Exception:
            pass
        try:
            self._stop_spatial_if_active(release_control=True, reason=reason)
        except Exception:
            pass
        try:
            if self._music.is_active():
                self._music.stop(reason=reason)
        except Exception:
            pass
        try:
            if self._live_voice.is_active:
                self._live_voice.stop(reason=reason, play_chime=False)
        except Exception:
            pass

    def _check_parrot_stop_phrase(self, pcm16: bytes, sr: int) -> bool:
        """Hands-free offline stop-word check during Parrot Mode (runs ONLY if TinyASR is already loaded)."""
        loc = self._local_stt
        if loc is None or not loc.status().get("loaded"):
            return False
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(max(8000, int(sr)))
            wf.writeframes(pcm16)
        txt, _ = loc.transcribe("audio/wav", buf.getvalue())
        folded = fold_ro(txt or "")
        if not folded:
            return False
        if _PARROT_DIRECT_STOP_RE.match(folded):
            self._logger.info("intentd.parrot", f"Matched direct stop word: {txt!r}")
            return True
        if self._mapper.map_intent(txt, "").kind == "local_parrot_stop":
            self._logger.info("intentd.parrot", f"Matched parrot_stop phrase: {txt!r}")
            return True
        return False

    def _on_parrot_voice_stop(self) -> None:
        msg = self._tmsg(
            "parrot_stopped",
            ro="Am oprit modul papagal!",
            en="Parrot mode is off!",
        )
        try:
            self.speak_text(msg, allow_barge_in=True)
        except Exception:
            pass

    def _spatial_may_resume(self) -> bool:
        """After a short interruption mapping goes on by itself, unless the robot is talking."""
        return not (self._session_active or self._live_voice.is_active or self._parrot.is_active)

    def _stop_spatial_if_active(self, *, release_control: bool = False, reason: str = "") -> None:
        try:
            if self._spatial.mode != "idle" or getattr(self._spatial.bridge, "_acquired", False):
                self._logger.info("intentd.spatial", f"Stopping active spatial mode={self._spatial.mode} ({reason})")
                self._spatial.stop_all(release_control=release_control)
        except Exception as exc:
            self._logger.warn("intentd.spatial", f"stop_all({reason}) failed: {exc}")

    def _spatial_compact_status(self) -> Dict[str, Any]:
        try:
            s = self._spatial.get_summary()
            cur = s.get("current_room")
            br = s.get("bridge") or {}
            return {
                "mode": s.get("mode", "idle"),
                "map_id": s.get("map_id", ""),
                "map_name": s.get("map_name", ""),
                "current_room": cur.get("name") if isinstance(cur, dict) else None,
                "rooms_count": len(s.get("rooms") or []),
                "area_m2": float((s.get("stats") or {}).get("area_m2", 0.0)),
                "keyframes": int((s.get("slam") or {}).get("keyframes", 0)),
                "confidence": float(s.get("localization_confidence", 0.0)),
                "bridge_type": br.get("bridge_type", "live_loona"),
                "backend": br.get("backend", "native_hal"),
                "tof_active": bool(br.get("tof_8x8_active", False)),
                "nav_goal_label": s.get("nav_goal_label", ""),
                "roam_enabled": bool(self._spatial_roam_enabled),
            }
        except Exception:
            return {"mode": "idle", "roam_enabled": bool(self._spatial_roam_enabled)}

    def _try_handle_spatial_utterance(self, clean_text: str, folded_u: str) -> Optional[Dict[str, Any]]:
        """Route explicit Romanian/English spatial SLAM & room commands directly to SpatialChatEngine."""
        try:
            norm = normalize_text(clean_text)
            if not norm:
                return None

            # Only intercept generic stop/pause when spatial navigation/mapping is actively running
            if re.search(r"\b(opreste|opreste te|stop|pauza|pause|stai pe loc|anuleaza|cancel)\b", norm):
                if self._spatial.mode != "idle":
                    return self._spatial.chat_try_handle(clean_text, lang=self._utterance_lang(norm))
                return None

            explicit_spatial = bool(
                re.search(
                    r"(?:aici este|aici e|suntem in|camera asta e(?:ste)?|numeste camera(?: asta)?|"
                    r"marcheaza(?: camera asta)? ca|tag(?: this room as)?|this is(?: the)?)\s+[a-z0-9\s]{2,28}$",
                    norm,
                )
                or re.search(
                    r"\b(unde esti|unde te afli|in ce camera|pozitia|where are you|"
                    r"ce camere|lista camere|cat ai mapat|cat ai explorat|stare harta|list rooms|map status|"
                    r"invata casa|invata camera|incepe explorarea|continua explorarea|continua invatarea|"
                    r"exploreaza|learning mode|start mapping|extinde harta|"
                    r"relocalizeaza|gaseste te|unde m am trezit|relocalize|"
                    r"patruleaza|patrol|fa o tura|tura prin|verifica casa|verifica camerele)\b",
                    norm,
                )
            )
            if explicit_spatial:
                return self._spatial.chat_try_handle(clean_text, lang=self._utterance_lang(norm))

            # Furniture ("du-te la canapea", "unde e patul"). "Vino la masă" is about a table only if she knows one.
            eff_lang = self._utterance_lang(norm)
            wanted = furniture_asked(norm, lang=eff_lang)
            if wanted and (self._spatial.furniture(wanted[1]) or not re.search(r"\b(vino|come)\b", norm)):
                return self._spatial.chat_try_handle(clean_text, lang=eff_lang)

            # Room / Landmark navigation commands when matching a mapped room or landmark
            if re.search(r"\b(du te|mergi|vino|navigheaza|verifica|go to|come to|navigate|move to)\b", norm) or (
                eff_lang not in ("ro", "en") and len(norm.split()) <= 6
            ):
                summary = self._spatial.get_summary()
                rooms = summary.get("rooms") or []
                landmarks = summary.get("landmarks") or []
                if _match_room_names_in_text(norm, rooms, lang=eff_lang):
                    return self._spatial.chat_try_handle(clean_text, lang=eff_lang)
                lm = _match_landmark_in_text(norm, landmarks, lang=eff_lang)
                if lm is not None and (lm.get("kind") != "dock" or int((summary.get("slam") or {}).get("keyframes", 0)) > 0):
                    return self._spatial.chat_try_handle(clean_text, lang=eff_lang)
        except Exception as exc:
            self._logger.warn("intentd.spatial", f"Spatial voice routing failed: {exc}")
        return None

    def _utterance_lang(self, norm: str) -> str:
        """Pick the reply language for spatial commands (preserving exact RO/EN behavior by default)."""
        cur = self._reply_lang()
        if cur != "ro":
            return cur
        english = r"\b(where are you|this is|tag|list rooms|map status|start mapping|learning mode|relocalize|patrol|" \
                  r"go to|come to|navigate to|move to|where is|where s|the|stop|cancel)\b"
        romanian = r"\b(du te|mergi|vino|la|in|te|harta|camera|casa|opreste|stai)\b"
        if re.search(english, norm) and not re.search(romanian, norm):
            return "en"
        return "ro"

    def _run_proactive_roam(self) -> Dict[str, Any]:
        """Use native SLAM room navigation during proactive roam when enabled & map has rooms; else GROUND."""
        if self._spatial_roam_enabled:
            try:
                summary = self._spatial.get_summary()
                rooms = summary.get("rooms") or []
                if rooms and self._spatial.mode == "idle":
                    cur = summary.get("current_room")
                    cur_id = int(cur["room_id"]) if isinstance(cur, dict) and "room_id" in cur else -1
                    others = [r for r in rooms if int(r["room_id"]) != cur_id]
                    target = others[secrets.randbelow(len(others))] if others else rooms[0]
                    res = self._spatial.navigate_to_room(int(target["room_id"]))
                    if res.get("ok"):
                        self._logger.info("intentd.spatial", f"Proactive SLAM roam -> room '{target.get('name')}'")
                        return {"ok": True, "spatial_roam": True, "room": target.get("name"), "result": res}
            except Exception as exc:
                self._logger.warn("intentd.spatial", f"Proactive SLAM roam fallback to GROUND: {exc}")
        return self._hald.switch_mode(MODE_GROUND, face_cooldown_ms=45000)

    def _dispatch_spatial_ctl(self, cmd: str, req: Dict[str, Any]) -> Dict[str, Any]:

        if cmd == "spatial_state":
            inc3d = bool(req.get("include_3d", False))
            st = self._spatial.get_full_ui_state(include_3d=inc3d)
            st["roam_enabled"] = bool(self._spatial_roam_enabled)
            st["ok"] = True
            return st

        if cmd == "spatial_summary":
            st = self._spatial.get_summary()
            st["roam_enabled"] = bool(self._spatial_roam_enabled)
            st["ok"] = True
            return st

        if cmd == "spatial_maps":
            return {"ok": True, "maps": self._spatial.list_saved_maps()}

        if cmd == "spatial_maps_export":
            return {"ok": True, "map": self._spatial.slam.to_dict()}

        if cmd == "spatial_maps_save":
            return self._spatial.save_map(req.get("name"))

        if cmd == "spatial_maps_load":
            try:
                return {"ok": True, "state": self._spatial.load_map(str(req.get("map_id") or ""))}
            except FileNotFoundError:
                return {"ok": False, "reason": "map_not_found", "err": "map_not_found"}
            except ValueError as exc:
                return {"ok": False, "reason": "bad_map", "err": f"bad_map: {exc}"}

        if cmd == "spatial_maps_import":
            try:
                return self._spatial.import_map(req.get("map_data") if "map_data" in req else req)
            except ValueError as exc:
                return {"ok": False, "reason": "bad_map", "err": f"bad_map: {exc}"}

        if cmd == "spatial_maps_delete":
            return self._spatial.delete_map(str(req.get("map_id") or ""))

        if cmd == "spatial_llm_context":
            return {"ok": True, "context": self._spatial.chat.get_llm_context()}

        if cmd == "spatial_calibration_get":
            return {"ok": True, "calibration": self._spatial.get_calibration()}

        if cmd == "spatial_calibration_set":
            payload = req.get("payload") if isinstance(req.get("payload"), dict) else req
            return self._spatial.update_calibration(payload)

        if cmd == "spatial_learning_start":
            hint_d = req.get("pose_hint")
            hint = Pose2D.from_dict(hint_d) if isinstance(hint_d, dict) else None
            return self._spatial.start_learning(
                auto_explore=bool(req.get("auto_explore", True)),
                additive=bool(req.get("additive", False)),
                map_name=req.get("map_name"),
                pose_hint=hint,
                trusted_pose=bool(req.get("trusted_pose", False)),
            )

        if cmd == "spatial_learning_stop":
            return self._spatial.stop_all(release_control=bool(req.get("release_control", True)))

        if cmd == "spatial_learning_optimize":
            return self._spatial.optimize_now()

        if cmd == "spatial_relocalize":
            hint_d = req.get("pose_hint")
            hint = Pose2D.from_dict(hint_d) if isinstance(hint_d, dict) else None
            return self._spatial.relocalize(pose_hint=hint)

        if cmd == "spatial_drive":
            return self._spatial.set_manual_drive(
                float(req.get("v", 0.0)),
                float(req.get("w", 0.0)),
                duration_s=float(req.get("duration", 0.45)),
                record_to_map=bool(req.get("record", False)),
            )

        if cmd == "spatial_navigate_xy":
            return self._spatial.navigate_to_xy(
                float(req["x"]),
                float(req["y"]),
                label=str(req.get("label", "")),
                is_dock=bool(req.get("is_dock", False)),
            )

        if cmd == "spatial_navigate_room":
            return self._spatial.navigate_to_room(int(req["room_id"]))

        if cmd == "spatial_navigate_dock":
            return self._spatial.navigate_to_dock()

        if cmd == "spatial_patrol":
            rids = [int(x) for x in (req.get("room_ids") or [])]
            return self._spatial.start_patrol(rids)

        if cmd == "spatial_rooms_segment":
            return {"ok": True, "rooms": self._spatial.auto_segment_rooms()}

        if cmd == "spatial_rooms_rename":
            try:
                updated = self._spatial.rename_room(
                    int(req["room_id"]),
                    str(req.get("name") or ""),
                    color=req.get("color"),
                    icon=req.get("icon"),
                )
            except KeyError:
                return {"ok": False, "reason": "room_not_found", "err": "room_not_found"}
            return {"ok": True, "room": updated}

        if cmd == "spatial_rooms_split":
            rooms = self._spatial.split_room(
                float(req["x1"]),
                float(req["y1"]),
                float(req["x2"]),
                float(req["y2"]),
            )
            return {"ok": True, "rooms": rooms}

        if cmd == "spatial_rooms_merge":
            try:
                merged = self._spatial.merge_two_rooms(
                    int(req["room_id_a"]),
                    int(req["room_id_b"]),
                    new_name=req.get("name"),
                )
            except KeyError:
                return {"ok": False, "reason": "room_not_found", "err": "room_not_found"}
            return {"ok": True, "room": merged}

        if cmd == "spatial_rooms_clear_dividers":
            return {"ok": True, "rooms": self._spatial.clear_dividers()}

        if cmd == "spatial_nogo_add":
            z = self._spatial.add_nogo_zone(
                str(req.get("kind", "rect")),
                float(req["x1"]),
                float(req["y1"]),
                float(req["x2"]),
                float(req["y2"]),
                label=str(req.get("label", "Zonă interzisă")),
            )
            return {"ok": True, "zone": z}

        if cmd == "spatial_nogo_delete":
            return {"ok": self._spatial.delete_nogo_zone(str(req["zone_id"]))}

        if cmd == "spatial_landmarks_add":
            lm = self._spatial.add_landmark(
                str(req["name"]),
                float(req["x"]),
                float(req["y"]),
                kind=str(req.get("kind", "poi")),
                icon=str(req.get("icon", "📍")),
            )
            return {"ok": True, "landmark": lm}

        if cmd == "spatial_landmarks_delete":
            return {"ok": self._spatial.delete_landmark(str(req["landmark_id"]))}

        if cmd == "spatial_chat":
            msg = str(req.get("message") if "message" in req else req.get("text", ""))
            sp_lang = resolve_lang_code(req.get("lang") or self._lang_store.default_language, default=self._lang_store.default_language)
            return self._spatial.chat_send(msg, lang=sp_lang)

        if cmd == "spatial_bridge":
            btype = str(req.get("type") or req.get("bridge") or "live_loona")
            return self._spatial.switch_bridge(btype)

        if cmd == "spatial_sim_speed":
            self._spatial.sim_speed = max(0.5, min(6.0, float(req.get("speed", 1.0))))
            return {"ok": True, "sim_speed": self._spatial.sim_speed}

        if cmd == "spatial_sim_lighting":
            if isinstance(self._spatial.bridge, SimulatedLoonaBridge):
                lm = self._spatial.bridge.set_lighting(str(req.get("mode", "good")))
                return {"ok": True, "lighting_condition": lm}
            return {"ok": False, "reason": "simulator_only", "error": "Disponibil doar în modul Simulator 3D",
                    "error_en": "Only available in 3D simulator mode"}

        if cmd == "spatial_sim_kidnap":
            if isinstance(self._spatial.bridge, SimulatedLoonaBridge):
                tp = Pose2D(
                    float(req.get("x", 3.5)),
                    float(req.get("y", 2.0)),
                    float(req.get("theta", 1.5)),
                )
                self._spatial.bridge.teleport_true_pose(
                    tp, reset_odom=True, signal_pickup=bool(req.get("signal_pickup", True))
                )
                return {"ok": True, "teleported": tp.to_dict()}
            return {"ok": False, "reason": "simulator_only", "error": "Disponibil doar în modul Simulator 3D",
                    "error_en": "Only available in 3D simulator mode"}

        if cmd == "spatial_record_start":
            return self._spatial.start_recording(
                label=str(req.get("label") or ""), with_mapping=bool(req.get("with_mapping", False))
            )

        if cmd == "spatial_record_stop":
            return self._spatial.stop_recording()

        if cmd == "spatial_record_list":
            return {
                "ok": True,
                "status": self._spatial.recorder.status(),
                "sessions": self._spatial.list_recordings(),
                "recordings_dir": str(self._spatial.recorder.root),
            }

        if cmd == "spatial_options":
            if "algorithm" in req or "objects" in req:
                return self._spatial.set_slam_options(algorithm=req.get("algorithm"), objects=req.get("objects"))
            return {"ok": True, "options": self._spatial.get_slam_options()}

        if cmd == "spatial_record_compare":
            return self._spatial.compare_recording(str(req.get("session_id") or ""), start=bool(req.get("start", False)))

        if cmd == "spatial_record_delete":
            return {"ok": self._spatial.delete_recording(str(req.get("session_id") or ""))}

        if cmd == "spatial_record_frame":
            ok = self._spatial.recording_frame(
                str(req.get("image_b64") or ""),
                source=str(req.get("source") or "browser"),
            )
            return {"ok": ok}

        if cmd == "spatial_roam_config":
            if "enabled" in req:
                self._spatial_roam_enabled = bool(req["enabled"])
                self._save_ai_settings()
                self._logger.info("intentd.spatial", f"spatial_roam_enabled={self._spatial_roam_enabled}")
            return {
                "ok": True,
                "enabled": bool(self._spatial_roam_enabled),
                "roam_enabled": bool(self._spatial_roam_enabled),
            }

        return {"ok": False, "err": f"unknown_spatial_cmd: {cmd}"}

    def _on_music_audit(self, ev: Dict[str, Any]) -> None:
        ev_name = str(ev.get("event") or "")
        self._logger.info("intentd.music", f"{ev_name}: {json.dumps(ev, ensure_ascii=False)[:200]}")
        if ev_name in ("stopped", "play_error") and self._gesture_pin_active:
            self._set_gesture_pin(False)

    def _on_story_audit(self, ev: Dict[str, Any]) -> None:
        self._logger.info("intentd.story", f"{ev.get('event')}: {json.dumps(ev, ensure_ascii=False)[:200]}")

    def _native_music_speak_text(self, text: str, *, volume: Optional[float] = None, lang: Optional[str] = None) -> Dict[str, Any]:
        del volume
        if self._music.is_active():
            self._music.duck_for_voice(8.0, reason="speak")
        try:
            return self.speak_text(text, allow_barge_in=True, lang=lang)
        finally:
            if self._music.is_active():
                self._music.clear_voice_duck(0.6)

    def _set_gesture_pin(self, enable: bool) -> None:
        if enable == self._gesture_pin_active:
            return
        self._gesture_pin_active = enable
        try:
            self._hald.pin_alg(3, enable=enable)
        except Exception as exc:
            self._logger.warn("intentd.music", f"pin_alg(3, {enable}) failed: {exc}")

    def _on_music_track_change(self, info: Dict[str, Any]) -> None:
        ev = str(info.get("event") or "")
        if ev == "playing":
            arm = float(self._cfg.music.get("gesture_arm_delay_seconds", 2.0))
            self._gesture_arm_until = time.monotonic() + max(0.0, arm)
            self._set_gesture_pin(True)
            self._music.dance.push_now_playing_card(info.get("track"))
        elif not self._music.is_active():  # the end of the previous song may be reported after the next one started
            self._set_gesture_pin(False)
        self._tell_music_state()

    def _tell_music_state(self) -> None:
        """The robot's own sounds are played at half volume while there is music."""
        try:
            self._hald.set_face_theme(music_playing=bool(self._music.is_active()))
        except Exception as exc:
            self._logger.warn("intentd.music", f"Telling loona-hald about the music failed: {exc}")

    # ── AI Backend Configuration (Gemini / Ollama / Mock + Fallback) ─────────

    def _load_ai_settings(self) -> None:
        if not self._ai_settings_path.exists():
            return
        try:
            data = json.loads(self._ai_settings_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return
            chat_cfg = self._cfg.providers["chat"]
            if data.get("chat_backend") in ("gemini", "ollama", "mock"):
                chat_cfg["backend"] = str(data["chat_backend"])
            if data.get("ollama_url"):
                chat_cfg["ollama_url"] = str(data["ollama_url"]).strip()
            if data.get("ollama_model"):
                chat_cfg["ollama_model"] = str(data["ollama_model"]).strip()
            if "ollama_think" in data:
                chat_cfg["ollama_think"] = bool(data["ollama_think"])
            if "fallback_to_ollama" in data:
                self._fallback_to_ollama = bool(data["fallback_to_ollama"])
            if not self.mock_providers:
                sb = str(data.get("stt_backend") or "").strip().lower()
                if sb in ("elevenlabs", "tinyasr"):
                    self._stt_backend = sb
                if "stt_beam" in data:
                    try:
                        self._stt_beam = max(1, min(4, int(data["stt_beam"])))
                    except (TypeError, ValueError):
                        pass
                if "stt_threads" in data:
                    try:
                        self._stt_threads = max(1, min(4, int(data["stt_threads"])))
                    except (TypeError, ValueError):
                        pass
                if "stt_fallback_cloud" in data:
                    self._stt_fallback_cloud = bool(data["stt_fallback_cloud"])
            if "spatial_roam_enabled" in data:
                self._spatial_roam_enabled = bool(data["spatial_roam_enabled"])
            if "object_curiosity_enabled" in data:
                self._obj_curiosity.update_config(enabled=bool(data["object_curiosity_enabled"]))
            if "object_curiosity_voice_mode" in data:
                self._obj_curiosity.update_config(voice_mode=str(data["object_curiosity_voice_mode"]))
            elif "object_curiosity_voice" in data:
                self._obj_curiosity.update_config(voice_enabled=bool(data["object_curiosity_voice"]))
            for key in ("object_reaction_interval_sec", "object_scan_interval_sec", "object_min_conf"):
                if key in data:
                    try:
                        self._obj_curiosity.update_config(**{key[len("object_"):]: float(data[key])})
                    except (TypeError, ValueError):
                        pass
            if "offline_mode" in data:
                self._offline_mode = bool(data["offline_mode"])
                if self._offline_mode:
                    self._stt_fallback_cloud = False
            if isinstance(data.get("offline_prev"), dict):
                self._offline_prev = dict(data["offline_prev"])
            if "proactive_enabled" in data and self._proactive.cfg.enabled:  # --no-proactive wins
                self._proactive.set_enabled(bool(data["proactive_enabled"]))
            if "greet_family_by_name" in data:
                self._proactive.set_greet_family_by_name(bool(data["greet_family_by_name"]))
        except Exception:
            pass

    def _save_ai_settings(self) -> None:
        try:
            cfg = self.get_ai_config()
            cfg.pop("stt_local", None)
            cfg["spatial_roam_enabled"] = bool(self._spatial_roam_enabled)
            cfg["object_curiosity_enabled"] = bool(self._obj_curiosity.cfg.enabled)
            cfg["object_curiosity_voice_mode"] = str(self._obj_curiosity.cfg.voice_mode)
            cfg["object_curiosity_voice"] = bool(self._obj_curiosity.cfg.voice_mode != "animal")
            cfg["object_reaction_interval_sec"] = float(self._obj_curiosity.cfg.reaction_interval_sec)
            cfg["object_scan_interval_sec"] = float(self._obj_curiosity.cfg.scan_interval_sec)
            cfg["object_min_conf"] = float(self._obj_curiosity.cfg.min_conf)
            cfg["offline_mode"] = bool(self._offline_mode)
            cfg["offline_prev"] = dict(self._offline_prev)
            cfg["proactive_enabled"] = bool(self._proactive.cfg.enabled)
            cfg["greet_family_by_name"] = bool(self._proactive.cfg.greet_family_by_name)
            save_json(self._ai_settings_path, cfg)
        except Exception as exc:
            self._logger.warn("intentd.ai", f"Failed saving intent_settings.json: {exc}")

    # ── OOM Relief / Idle Model Unload & 100% Offline / Vacation Mode ────────

    def unload_idle_models(self, *, force: bool = False, reason: str = "manual", yolo_idle_sec: float = 0.0) -> Dict[str, Any]:
        """Free RAM from idle local models (YOLO, TinyASR, Supertonic 3) on OOM pressure or sleep.

        With ``yolo_idle_sec`` YOLO only goes if it has not looked at a picture for that long.
        """
        unloaded: List[str] = []
        with self._session_lock:
            busy = bool(self._session_active)
        try:
            if yolo_idle_sec > 0:
                gone = self._yolo_worker.unload_if_idle(idle_sec=yolo_idle_sec)
            else:
                gone = self._yolo_worker.unload(reason=reason)
            if gone:
                unloaded.append("yolo")
        except Exception as exc:
            self._logger.warn("intentd.oom", f"YOLO unload failed ({reason}): {exc}")

        if force or not busy:
            if self._local_stt is not None:
                try:
                    if self._local_stt.status().get("loaded"):
                        self._local_stt.unload()
                        unloaded.append("tinyasr")
                except Exception as exc:
                    self._logger.warn("intentd.oom", f"TinyASR unload failed ({reason}): {exc}")
            if self._lid is not None:
                try:
                    if self._lid.status().get("loaded"):
                        self._lid.unload()
                        unloaded.append("tinylid")
                except Exception as exc:
                    self._logger.warn("intentd.oom", f"TinyLID unload failed ({reason}): {exc}")
            if hasattr(self._tts, "unload_local"):
                try:
                    st_tts = self.get_tts_status()
                    if (st_tts.get("supertonic") or {}).get("running"):
                        self._tts.unload_local()
                        unloaded.append("supertonic")
                except Exception as exc:
                    self._logger.warn("intentd.oom", f"Supertonic unload failed ({reason}): {exc}")

        if unloaded:
            self._logger.info("intentd.oom", f"Unloaded idle models ({reason}): {', '.join(unloaded)}")
        return {"ok": True, "unloaded": unloaded, "reason": reason, "busy_skipped": bool(busy and not force)}

    def set_offline_mode(self, enabled: bool) -> Dict[str, Any]:
        """Toggle 100% Offline / Vacation Mode (zero cloud calls, auto local TinyASR + Supertonic)."""
        want = bool(enabled)
        tts_st = self.get_tts_status()
        with self._ai_lock:
            was = bool(self._offline_mode)
            if want and not was:
                self._offline_prev = {
                    "stt_backend": self._stt_backend,
                    "stt_fallback_cloud": bool(self._stt_fallback_cloud),
                    "tts_backend": str(tts_st.get("backend") or "elevenlabs"),
                    "tts_fallback_to_cloud": bool(tts_st.get("fallback_to_cloud", True)),
                }
                self._offline_mode = True
                self._stt_fallback_cloud = False
                if not self.mock_providers and self._local_stt is not None and self._local_stt.is_available():
                    self._stt_backend = "tinyasr"
            elif not want and was:
                self._offline_mode = False
                prev = dict(self._offline_prev)
                prev_stt = str(prev.get("stt_backend") or "")
                if prev_stt in ("elevenlabs", "tinyasr", "mock"):
                    if not (prev_stt == "mock" and not self.mock_providers):
                        self._stt_backend = prev_stt
                if "stt_fallback_cloud" in prev:
                    self._stt_fallback_cloud = bool(prev["stt_fallback_cloud"])
            else:
                self._offline_mode = want

        if want:
            try:
                if self._live_voice.is_active:
                    self._live_voice.stop(reason="offline_mode", play_chime=False)
            except Exception:
                pass
            if hasattr(self._tts, "update_config"):
                try:
                    st_info = (tts_st.get("supertonic") or {})
                    use_local_tts = bool(st_info.get("installed"))
                    self._tts.update_config(
                        backend="supertonic" if use_local_tts else None,
                        fallback_to_cloud=False,
                    )
                except Exception as exc:
                    self._logger.warn("intentd.offline", f"Switch TTS to offline failed: {exc}")
        elif not want and self._offline_prev:
            if hasattr(self._tts, "update_config"):
                try:
                    prev_tts = self._offline_prev.get("tts_backend")
                    prev_fb = self._offline_prev.get("tts_fallback_to_cloud")
                    self._tts.update_config(
                        backend=str(prev_tts) if prev_tts else None,
                        fallback_to_cloud=bool(prev_fb) if prev_fb is not None else None,
                    )
                except Exception as exc:
                    self._logger.warn("intentd.offline", f"Restore TTS after offline failed: {exc}")

        self._intent_engine.offline_mode = bool(self._offline_mode)
        self._tts.offline = bool(self._offline_mode)
        self._save_ai_settings()
        self._logger.info("intentd.offline", f"100% Offline / Vacation Mode -> {self._offline_mode}")
        return {
            "ok": True,
            "offline_mode": bool(self._offline_mode),
            "ai": self.get_ai_config(),
            "tts": self.get_tts_status(),
        }

    def _story_needs_cloud(self) -> bool:
        """True in Offline Mode when a new chapter could only be written by a cloud AI."""
        if not self._offline_mode or self.mock_providers:
            return False
        chat = self._cfg.providers["chat"]
        local = str(chat.get("backend", "gemini")).lower() == "ollama" and _is_local_lan_url(str(chat.get("ollama_url", "")))
        return not local

    def _run_macro_intent(self, intent_name: str) -> Dict[str, Any]:
        if intent_name == "Dance":
            rep = self._hald.switch_state(STATE_DANCE_SHOW)
            return rep if rep.get("ok") else self._hald.switch_mode(MODE_DANCE)
        trick = choreography.TRICKS.get(intent_name)
        if trick is None:
            return {"ok": False, "err": f"unknown_intent:{intent_name}"}
        return self._exec_native_voice_event(int(trick["event"]))

    def _prepare_macro_speech(self, text: str, lang: Optional[str] = None) -> bytes:
        clean_txt, _ = clean_for_speech(text)
        return self._synthesize(clean_txt, lang)[0] if clean_txt else b""

    def _say_in_macro(self, text: str, lang: Optional[str] = None, pcm: bytes = b"") -> Dict[str, Any]:
        """Spoken from what was prepared at the start of the choreography, so she talks right when she moves."""
        with self._session_lock:
            if not self._session_active:
                self._session_cancel.clear()  # may still be set by whoever interrupted her last
        return self._play_prebaked_pcm(pcm) if pcm else self.speak_text(text, allow_barge_in=True, lang=lang)

    def _macro_clearance(self) -> Optional[int]:
        return tof_front_clearance_mm(self._perc.get_tof())

    def compose_macro(self, req: Dict[str, Any]) -> Dict[str, Any]:
        """A choreography written by the AI from a description; nothing is saved or performed."""
        prompt = " ".join(str(req.get("prompt") or "").split())[:1500]
        if len(prompt) < 3:
            return {"ok": False, "err": "empty_prompt"}
        mode = str(req.get("mode") or "new")
        current = req.get("macro") if isinstance(req.get("macro"), dict) else None
        lang = str(req.get("lang") or self._reply_lang())
        msgs = choreography.ai_messages(prompt, mode=mode, current=current, lang=lang)
        ask = {**self._chat_request(msgs, temperature=0.9, max_tokens=8000), "response_mime_type": "application/json",
               "thinking_level": "low", "skip_language_override": True, "web_search": False}
        t0 = time.monotonic()
        err: Optional[Exception] = None
        for _ in range(2):  # now and then an answer is cut short or is not JSON
            try:
                comp = self._complete_chat_with_fallback(ask)
            except _OfflineModeError:
                return {"ok": False, "err": "offline_mode_active"}
            except Exception as exc:
                self._record_error("compose", exc)
                return {"ok": False, "err": "ai_unavailable"}
            try:
                answer = str(((comp.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                macro, notes, idea = choreography.macro_from_ai(answer, current=current, mode=mode)
            except ValueError as exc:
                err = exc
                continue
            self._logger.info("intentd.macro", f"composed {len(macro['steps'])} steps ({mode}) in {time.monotonic() - t0:.1f}s, {len(notes)} adjusted")
            return {"ok": True, "macro": macro, "notes": notes, "idea": idea, "seconds": choreography.total_seconds(macro["steps"])}
        self._record_error("compose", err or ValueError("no answer"))
        return {"ok": False, "err": "ai_bad_answer"}

    def _show_macro_screen(self, title: str, body: str, theme: str = "cyan") -> Dict[str, Any]:
        nv12, _ = render_message_card(title, body, theme=theme, badge="CHOREOGRAPHY")
        path = write_nv12_atomic(nv12, "/tmp/loona_macro_screen.nv12")
        return self._hald.show_screen_nv12(path)

    def _clear_macro_screen(self) -> None:
        try:
            self._hald.clear_screen()
        except Exception:
            pass

    def _bg_preload_local_stt(self) -> None:
        loc = self._local_stt
        if loc is None:
            return
        try:
            loc.ensure_loaded()
        except Exception as exc:
            self._logger.warn("intentd.stt", f"TinyASR background preload failed: {exc}")

    def _bg_preload_local_tts(self) -> None:
        try:
            if hasattr(self._tts, "preload_local"):
                st = self._tts.preload_local()
                st_info = (st or {}).get("supertonic") or {}
                self._logger.info(
                    "intentd.tts",
                    f"Supertonic 3 preloaded (voice={st_info.get('voice')} load={st_info.get('load_ms')}ms rss={st_info.get('rss_mb')}MB)",
                )
        except Exception as exc:
            self._logger.warn("intentd.tts", f"Supertonic 3 background preload failed: {exc}")

    def get_tts_status(self) -> Dict[str, Any]:
        if hasattr(self._tts, "status"):
            return self._tts.status()
        return {"backend": "mock" if self.mock_providers else "elevenlabs"}

    def update_tts_config(self, req: Dict[str, Any]) -> Dict[str, Any]:
        if not hasattr(self._tts, "update_config"):
            raise RuntimeError("TTS provider does not support runtime configuration")
        st = self._tts.update_config(
            backend=req.get("backend"),
            supertonic_voice=req.get("supertonic_voice") or req.get("voice"),
            supertonic_steps=req.get("supertonic_steps") if "supertonic_steps" in req else req.get("steps"),
            supertonic_speed=req.get("supertonic_speed") if "supertonic_speed" in req else None,
            supertonic_threads=req.get("supertonic_threads") if "supertonic_threads" in req else req.get("threads"),
            supertonic_lang=req.get("supertonic_lang") if "supertonic_lang" in req else None,
            fallback_to_cloud=req.get("fallback_to_cloud") if "fallback_to_cloud" in req else None,
            speed=req.get("speed") if "speed" in req else None,
            preload=bool(req.get("preload", False)),
        )
        st_sub = (st or {}).get("supertonic") or {}
        self._logger.info(
            "intentd.tts",
            f"Updated TTS backend={st.get('backend')} voice={st_sub.get('voice')} "
            f"steps={st_sub.get('steps')} threads={st_sub.get('threads')} speed={st_sub.get('speed')} "
            f"fallback={st.get('fallback_to_cloud')}",
        )
        return st

    def preload_local_tts(self) -> Dict[str, Any]:
        if not hasattr(self._tts, "preload_local"):
            raise RuntimeError("TTS provider does not support local preload")
        st = self._tts.preload_local()
        st_sub = (st or {}).get("supertonic") or {}
        self._logger.info(
            "intentd.tts",
            f"Supertonic 3 loaded in RAM: rss={st_sub.get('rss_mb')}MB load={st_sub.get('load_ms')}ms",
        )
        return st

    def unload_local_tts(self) -> Dict[str, Any]:
        if not hasattr(self._tts, "unload_local"):
            raise RuntimeError("TTS provider does not support local unload")
        st = self._tts.unload_local()
        self._logger.info("intentd.tts", "Supertonic 3 unloaded from RAM")
        return st

    def benchmark_tts(self, req: Dict[str, Any]) -> Dict[str, Any]:
        if not hasattr(self._tts, "benchmark"):
            raise RuntimeError("TTS provider does not support silent benchmark")
        res = self._tts.benchmark(
            text=str(req.get("text") or "Bună! Eu sunt Loona, robotul tău."),
            backend=req.get("backend"),
            voice=req.get("voice"),
            steps=int(req["steps"]) if req.get("steps") is not None else None,
            speed=float(req["speed"]) if req.get("speed") is not None else None,
        )
        self._logger.info(
            "intentd.tts",
            f"Silent TTS benchmark backend={res.get('backend')} wall={res.get('wall_ms')}ms "
            f"audio={res.get('audio_s')}s rtf={res.get('rtf')}",
        )
        return res

    def _build_chat_provider(self, override_backend: Optional[str] = None) -> Any:
        chat_cfg = self._cfg.providers["chat"]
        backend = str(override_backend or chat_cfg.get("backend") or "gemini").strip().lower()
        if backend == "mock":
            return MockChatProvider()
        if backend == "ollama":
            return OllamaChatProvider(self._cfg)
        return GeminiChatProvider(self._cfg)

    def get_ai_config(self) -> Dict[str, Any]:
        with self._ai_lock:
            c = self._cfg.providers["chat"]
            loc_st = self._local_stt.status() if self._local_stt is not None else {
                "available": False,
                "loaded": False,
                "model": "",
                "threads": self._stt_threads,
                "beam": self._stt_beam,
            }
            return {
                "chat_backend": str(c.get("backend", "mock" if self.mock_providers else "gemini")),
                "gemini_model": str(c.get("gemini_model", "gemini-3.6-flash")),
                "ollama_url": str(c.get("ollama_url", "http://127.0.0.1:11434")),
                "ollama_model": str(c.get("ollama_model", "qwen3.5:9b")),
                "ollama_think": bool(c.get("ollama_think", False)),
                "fallback_to_ollama": bool(self._fallback_to_ollama),
                "stt_backend": str(self._stt_backend),
                "stt_beam": int(self._stt_beam),
                "stt_threads": int(self._stt_threads),
                "stt_fallback_cloud": bool(self._stt_fallback_cloud),
                "stt_local": loc_st,
                "offline_mode": bool(self._offline_mode),
            }

    def set_ai_config(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        preload_local = False
        unload_local = False
        with self._ai_lock:
            c = self._cfg.providers["chat"]
            if "chat_backend" in updates:
                b = str(updates["chat_backend"]).strip().lower()
                if b not in ("gemini", "ollama", "mock"):
                    raise ValueError(f"Backend invalid: {b}")
                c["backend"] = b
            if "ollama_url" in updates and str(updates["ollama_url"]).strip():
                c["ollama_url"] = str(updates["ollama_url"]).strip().rstrip("/")
            if "ollama_model" in updates and str(updates["ollama_model"]).strip():
                c["ollama_model"] = str(updates["ollama_model"]).strip()
            if "ollama_think" in updates:
                c["ollama_think"] = bool(updates["ollama_think"])
            if "fallback_to_ollama" in updates:
                self._fallback_to_ollama = bool(updates["fallback_to_ollama"])
            if "stt_backend" in updates:
                sb = str(updates["stt_backend"]).strip().lower()
                allowed_stt = ("elevenlabs", "tinyasr", "mock") if self.mock_providers else ("elevenlabs", "tinyasr")
                if sb not in allowed_stt:
                    raise ValueError(f"STT backend invalid: {sb}")
                if sb == "tinyasr" and not self.mock_providers and (self._local_stt is None or not self._local_stt.is_available()):
                    raise ValueError("Modelul local de recunoaștere a vorbirii (models/*.tzf) sau libtinyasr_loona.so nu este instalat pe robot")
                prev_sb = self._stt_backend
                self._stt_backend = sb
                if sb == "tinyasr" and not self.mock_providers:
                    preload_local = True
                elif prev_sb == "tinyasr" and sb != "tinyasr" and self._local_stt is not None:
                    unload_local = True
            if "stt_beam" in updates:
                self._stt_beam = max(1, min(4, int(updates["stt_beam"])))
            if "stt_threads" in updates:
                self._stt_threads = max(1, min(4, int(updates["stt_threads"])))
            if "stt_fallback_cloud" in updates:
                self._stt_fallback_cloud = bool(updates["stt_fallback_cloud"])
            if self._local_stt is not None:
                self._local_stt.configure(threads=self._stt_threads, beam=self._stt_beam)
            self._chat = self._build_chat_provider()
            if hasattr(self, "_story") and self._story is not None:
                self._story.chat = self._chat
        if preload_local:
            threading.Thread(target=self._bg_preload_local_stt, name="intent-tinyasr-init", daemon=True).start()
        elif unload_local and self._local_stt is not None:
            threading.Thread(target=self._local_stt.unload, name="intent-tinyasr-unload", daemon=True).start()
        if "offline_mode" in updates:
            self.set_offline_mode(bool(updates["offline_mode"]))
        self._save_ai_settings()
        cfg = self.get_ai_config()
        self._logger.info(
            "intentd.ai",
            f"Updated AI chat={cfg['chat_backend']} stt={cfg['stt_backend']} beam={cfg['stt_beam']} "
            f"threads={cfg['stt_threads']} stt_fb={cfg['stt_fallback_cloud']} ollama={cfg['ollama_url']}",
        )
        return cfg

    # ── Multilingual Configuration, Wake Phrases & TinyASR Model Helpers ────

    def _sync_cfg_language(self, lang: str) -> None:
        code = resolve_lang_code(lang, default="ro")
        prof = get_language(code)
        lcfg = self._cfg.language
        if lcfg is None:
            self._cfg.language = {}
            lcfg = self._cfg.language
        # Keep untouched RO defaults 100% identical when default_language == "ro"
        if code == "ro" and str(lcfg.get("default") or "ro").lower() == "ro":
            lcfg.setdefault("default", "ro")
            lcfg.setdefault("name", "Romanian")
            lcfg.setdefault("stt_language_code", "ron")
            lcfg.setdefault("tts_language_code", "ro")
            return
        lcfg["default"] = prof.code
        lcfg["name"] = prof.english_name
        lcfg["stt_language_code"] = prof.iso639_3
        lcfg["tts_language_code"] = prof.code
        lcfg["bcp47"] = prof.bcp47

    def _push_wake_phrases_to_hald(
        self,
        phrases: List[Dict[str, Any]],
        thresh: Optional[float] = None,
    ) -> int:
        if not phrases or not hasattr(self._hald, "set_wake_phrases"):
            return 0
        try:
            rep = self._hald.set_wake_phrases(phrases, thresh=thresh)
            if isinstance(rep, dict) and rep.get("ok"):
                return int(rep.get("applied") or len(phrases))
        except Exception as exc:
            self._logger.warn("intentd.lang", f"hald.set_wake_phrases skipped ({exc})")
        return 0

    def _apply_language_settings(self, updated: Dict[str, Any]) -> int:
        default_lang = str(updated.get("default_language") or "ro")
        enabled = self._lang_store.enabled_languages()
        prof = get_language(default_lang)
        self._sync_cfg_language(default_lang)
        self._intent_engine.reload_languages(enabled)
        self._mapper.set_languages(enabled)
        if hasattr(self._music, "set_languages"):
            self._music.set_languages(enabled)
        if hasattr(self._story, "set_languages"):
            self._story.set_languages(enabled)
        if self._local_stt is not None and hasattr(self._local_stt, "set_language"):
            try:
                self._local_stt.set_language(default_lang)
            except Exception as exc:
                self._logger.warn("intentd.lang", f"local_stt.set_language({default_lang}) failed: {exc}")
        if hasattr(self._stt, "set_language"):
            try:
                self._stt.set_language(default_lang)
            except Exception as exc:
                self._logger.warn("intentd.lang", f"stt.set_language({default_lang}) failed: {exc}")
        if prof.supertonic_lang and hasattr(self._tts, "update_config"):
            try:
                self._tts.update_config(supertonic_lang=prof.supertonic_lang)
            except Exception as exc:
                self._logger.warn("intentd.lang", f"tts.update_config(supertonic_lang={prof.supertonic_lang}) failed: {exc}")
        applied = self._push_wake_phrases_to_hald(list(updated.get("wake_phrases") or []))
        self._logger.info(
            "intentd.lang",
            f"Active language -> {default_lang} (enabled={enabled}, wake_applied={applied})",
        )
        return applied

    def _stt_models_summary(self) -> List[Dict[str, Any]]:
        if self._local_stt is not None and hasattr(self._local_stt, "list_catalog_models"):
            try:
                return self._local_stt.list_catalog_models()
            except Exception:
                pass
        if self._stt_model_mgr is not None:
            try:
                return self._stt_model_mgr.list_catalog_models()
            except Exception:
                pass
        return []

    def _tinylid_status(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "id": "tinylid",
            "available": False,
            "loaded": False,
            "installed": False,
            "downloading": False,
            "progress": 0.0,
            "error": "",
        }
        mgr = (
            getattr(self._local_stt, "manager", None)
            if self._local_stt is not None
            else None
        ) or self._stt_model_mgr
        if mgr is not None and hasattr(mgr, "tinylid_status"):
            try:
                out.update(mgr.tinylid_status())
            except Exception:
                pass
        if self._lid is not None:
            try:
                lid_st = self._lid.status()
                out["available"] = bool(lid_st.get("available", False))
                out["loaded"] = bool(lid_st.get("loaded", False))
                out["has_vad"] = bool(lid_st.get("has_vad", False))
                if lid_st.get("last_error"):
                    out["last_error"] = lid_st["last_error"]
                if lid_st.get("model") and not out.get("filename"):
                    out["filename"] = lid_st["model"]
            except Exception:
                pass
        return out

    def _match_locale_patterns(self, attr: str, folded_u: str) -> bool:
        for pack in loaded_packs_for_languages(self._lang_store.enabled_languages()):
            if pack.code in ("ro", "en"):
                continue
            for pat in getattr(pack, attr, ()) or ():
                if pat.search(folded_u):
                    return True
        return False

    def _transcribe_wav(self, wav_bytes: bytes) -> Tuple[str, Dict[str, str]]:
        self._last_stt_mono = time.monotonic()
        if self.mock_providers:
            return self._stt.transcribe("audio/wav", wav_bytes)
        with self._ai_lock:
            backend = self._stt_backend
            allow_fb = self._stt_fallback_cloud and (not self._offline_mode)
            offline = bool(self._offline_mode)
            loc = self._local_stt

        detected_lang = ""
        detected_conf = 0.0
        lang_state = self._lang_store.get()
        if bool(lang_state.get("auto_detect_speech")) and self._lid is not None and self._lid.is_available():
            try:
                det_l, det_c = self._lid.detect(wav_bytes, self._lang_store.enabled_languages())
                if det_l and det_c >= 0.45:
                    detected_lang = det_l
                    detected_conf = det_c
                    if loc is not None and loc.language != det_l and hasattr(loc, "set_language"):
                        loc.set_language(det_l)
            except Exception as exc:
                self._logger.warn("intentd.stt", f"TinyLID detection failed: {exc}")

        if offline:
            if loc is not None and loc.is_available():
                txt, meta = loc.transcribe("audio/wav", wav_bytes)
                if detected_lang:
                    meta = dict(meta or {})
                    meta["detected_lang"] = detected_lang
                    meta["detected_conf"] = f"{detected_conf:.2f}"
                return txt, meta
            raise _OfflineModeError("offline_mode_tinyasr_unavailable")
        if backend == "tinyasr" and loc is not None:
            try:
                txt, meta = loc.transcribe("audio/wav", wav_bytes)
                if detected_lang:
                    meta = dict(meta or {})
                    meta["detected_lang"] = detected_lang
                    meta["detected_conf"] = f"{detected_conf:.2f}"
                return txt, meta
            except Exception as exc:
                self._logger.warn("intentd.stt", f"TinyASR local failed ({exc}); fallback_cloud={allow_fb}")
                if allow_fb:
                    txt, meta = self._stt.transcribe("audio/wav", wav_bytes)
                    meta = dict(meta or {})
                    meta["fallback_from"] = "tinyasr_local"
                    if detected_lang:
                        meta["detected_lang"] = detected_lang
                    return txt, meta
                raise
        txt, meta = self._stt.transcribe("audio/wav", wav_bytes)
        if detected_lang:
            meta = dict(meta or {})
            meta["detected_lang"] = detected_lang
            meta["detected_conf"] = f"{detected_conf:.2f}"
        return txt, meta

    def _complete_chat_with_fallback(self, req_json: Dict[str, Any]) -> Dict[str, Any]:
        with self._ai_lock:
            primary = self._chat
            backend = str(self._cfg.providers["chat"].get("backend", "gemini")).lower()
            ollama_url = str(self._cfg.providers["chat"].get("ollama_url", ""))
            allow_fb = bool(self._fallback_to_ollama)
            offline = bool(self._offline_mode)
        if offline:
            if backend == "ollama" and _is_local_lan_url(ollama_url):
                return primary.complete(req_json)
            raise _OfflineModeError("offline_mode_active")
        try:
            return primary.complete(req_json)
        except Exception as primary_exc:
            if allow_fb and backend == "gemini" and not self.mock_providers:
                self._logger.warn("intentd.ai", f"Gemini chat failed ({primary_exc}); falling back to Ollama")
                fb = OllamaChatProvider(self._cfg)
                return fb.complete(req_json)
            raise

    # ── Camera Gallery & Vision ("Ce vezi?") ─────────────────────────────────

    def save_gallery_image(
        self,
        jpg_bytes: bytes,
        prompt: str = "",
        meta: Optional[Dict[str, Any]] = None,
    ) -> str:
        ts = int(time.time())
        src = str((meta or {}).get("source") or "camera")
        prefix = "loona_story" if src == "story" else "loona_cam"
        fname = f"{prefix}_{ts}_{secrets.token_hex(4)}.jpg"
        self._gallery_dir.mkdir(parents=True, exist_ok=True)
        out = self._gallery_dir / fname
        tmp = self._gallery_dir / (fname + ".tmp")
        tmp.write_bytes(jpg_bytes)
        os.replace(str(tmp), str(out))
        meta_obj = {
            "ts": ts,
            "file": fname,
            "bytes": len(jpg_bytes),
            "prompt": str(prompt or "")[:500],
            "meta": dict(meta or {}),
        }
        (self._gallery_dir / (fname + ".json")).write_text(
            json.dumps(meta_obj, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return fname

    def list_gallery(self, limit: int = 60) -> List[Dict[str, Any]]:
        if not self._gallery_dir.exists():
            return []
        items: List[Dict[str, Any]] = []
        for p in sorted(self._gallery_dir.glob("*.jpg"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            meta_p = self._gallery_dir / (p.name + ".json")
            rec: Dict[str, Any] = {"file": p.name, "ts": int(p.stat().st_mtime), "bytes": p.stat().st_size, "prompt": "", "meta": {}}
            if meta_p.exists():
                try:
                    loaded = json.loads(meta_p.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        rec.update(loaded)
                except Exception:
                    pass
            items.append(rec)
        return items

    def delete_gallery_image(self, filename: str) -> bool:
        clean = pathlib.Path(str(filename or "")).name
        if not clean or not clean.endswith(".jpg"):
            return False
        target = self._gallery_dir / clean
        if not target.exists():
            return False
        try:
            target.unlink()
            mp = self._gallery_dir / (clean + ".json")
            if mp.exists():
                mp.unlink()
            return True
        except OSError:
            return False

    def look_with_camera(
        self,
        *,
        prompt: str = "",
        take_photo_only: bool = False,
        speak: bool = True,
        save_gallery: bool = True,
    ) -> Dict[str, Any]:
        snap_path = "/tmp/loona_vision_snap.jpg"
        rep = self._perc.capture_snapshot(path=snap_path, quality=84)
        if not rep.get("ok") or not pathlib.Path(snap_path).exists():
            err = str(rep.get("err") or "camera_unavailable")
            msg = self._tx("Nu am reușit să fac o poză cu camera acum.", "I couldn't take a picture right now.")
            if speak:
                self.speak_text(msg, allow_barge_in=True)
            return {"ok": False, "action_kind": "local_vision", "err": err, "reply": msg}

        jpg = pathlib.Path(snap_path).read_bytes()
        tof_snap = self._tof_or_none()
        img_file = (
            self.save_gallery_image(jpg, prompt or "Snapshot cameră", {"source": "camera"})
            if save_gallery
            else None
        )
        if take_photo_only:
            msg = self._tx("Gata, am făcut o poză și am salvat-o în galerie!", "Done, I took a picture and saved it in the gallery!")
            tts_res = self.speak_text(msg, allow_barge_in=True) if speak else None
            return {
                "ok": True,
                "action_kind": "local_vision",
                "image_file": img_file,
                "bytes": len(jpg),
                "reply": msg,
                "tts": tts_res,
            }

        b64 = base64.b64encode(jpg).decode("ascii")
        vlang = self._reply_lang()
        if vlang == "ro":
            default_q = "Descrie scurt, cald și natural în limba română (1-3 propoziții) ce vezi în imaginea din fața ta."
            vision_sys = (
                "Ești Loona, un roboțel simpatic care se uită prin camera sa frontală. "
                "Descrie natural, clar și prietenos în limba română (1-3 propoziții fără markdown/emoji) ce vezi în imagine. "
                "Începe cu un tag de emoție precum {curiosity} sau {joy}."
            )
        elif vlang == "en":
            default_q = "Describe what you see in front of you, warmly and briefly (1-3 sentences)."
            vision_sys = (
                "You are Loona, a lovable little robot looking through her front camera. "
                "Say in natural, clear and friendly English (1-3 sentences, no markdown or emoji) what you see in the picture. "
                "Start with an emotion tag such as {curiosity} or {joy}."
            )
        else:
            vll = language_prompt_label(vlang)
            default_q = f"Describe what you see in front of you warmly and briefly (1-3 sentences) strictly in {vll}."
            vision_sys = (
                f"You are Loona, a lovable little robot looking through her front camera. "
                f"Describe what you see in the picture strictly in natural, clear, friendly {vll} "
                f"(1-3 sentences, no markdown or emoji). Start with an English emotion tag such as {{curiosity}} or {{joy}}."
            )
        q_text = str(prompt or "").strip() or default_q
        msgs = [
            {
                "role": "system",
                "content": vision_sys,
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": q_text},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
                ],
            },
        ]
        try:
            comp = self._complete_chat_with_fallback(self._chat_request(msgs, temperature=0.4, max_tokens=220))
            raw = str(((comp.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            reply, emotion = clean_for_speech(raw, max_chars=420)
        except _OfflineModeError:
            reply = self._describe_locally(snap_path, tof_snap) or self._tmsg(
                "vision_offline",
                ro="Am făcut poza și am salvat-o în galerie! Descrierea AI prin internet este oprită în modul 100% Offline.",
                en="I took the picture and saved it in the gallery! Cloud AI image description is disabled in 100% Offline Mode.",
            )
            emotion = "joy"
        except Exception as exc:
            self._record_error("vision", exc)
            reply = self._describe_locally(snap_path, tof_snap)
            emotion = "curiosity"
            if not reply:
                reply = self._tmsg(
                    "vision_error",
                    ro="Am salvat poza, dar nu am putut analiza imaginea acum.",
                    en="I saved the picture, but I can't make sense of it right now.",
                )
                emotion = "confusion"

        if not reply:
            reply = self._tmsg(
                "vision_interesting",
                ro="Văd ceva interesant în fața mea!",
                en="I see something interesting in front of me!",
            )
        self._memory.add_turn("user", q_text, channel="vision")
        self._memory.add_turn("assistant", reply, channel="vision", meta={"image_file": img_file, "emotion": emotion})
        tts_res = self.speak_text(reply, allow_barge_in=True) if speak else None
        return {
            "ok": True,
            "action_kind": "local_vision",
            "image_file": img_file,
            "bytes": len(jpg),
            "reply": reply,
            "description": reply,
            "emotion": emotion,
            "tts": tts_res,
        }

    def _tof_or_none(self) -> Optional[Dict[str, Any]]:
        try:
            return self._perc.get_tof()
        except Exception:
            return None

    def _describe_locally(self, image_path: str, tof_snap: Optional[Dict[str, Any]]) -> str:
        """What YOLO on the robot recognises in a picture, as a sentence; empty when it cannot look."""
        if not self._yolo_worker.is_available():
            return ""
        min_conf = self._obj_curiosity.cfg.min_conf
        res = self._yolo_worker.detect(image_path, conf=min_conf)
        if not res.get("ok"):
            return ""
        if res.get("dark"):
            return self._tmsg("camera_dark", ro="E prea întuneric aici, nu văd mai nimic.", en="It's too dark here, I can hardly see a thing.")
        if res.get("blur"):
            return self._tmsg("camera_blur", ro="Imaginea a ieșit mișcată. Mai întreabă-mă o dată!", en="The picture came out blurry. Ask me once more!")
        seen = describe_detections(enrich_detections(res.get("detections") or [], tof_snap), self._reply_lang(), min_conf)
        if not seen:
            return self._tmsg("camera_nothing", ro="Nu recunosc niciun obiect în fața mea.", en="I don't recognize anything in front of me.")
        return self._tmsg("camera_see", ro="Văd {seen}.", en="I see {seen}.", seen=seen)

    def _scan_camera(self) -> Optional[Dict[str, Any]]:
        """One picture through YOLO, or None when the camera gives none."""
        snap_path = "/tmp/loona_obj_scan.jpg"
        with self._obj_scan_lock:
            cap = self._perc.capture_snapshot(path=snap_path, quality=78)
            if not cap.get("ok") or not os.path.isfile(snap_path):
                return None
            return self._yolo_worker.detect(snap_path, conf=self._obj_curiosity.cfg.min_conf)

    def object_boxes(self) -> Dict[str, Any]:
        """Boxes to draw over the live camera. Everybody who watches shares a scan, and curiosity is left alone."""
        with self._boxes_lock:
            if time.monotonic() - self._boxes_mono > 0.7:
                res = (self._scan_camera() if self._yolo_worker.is_available() else None) or {"ok": False, "err": "no_picture"}
                tof_snap = self._tof_or_none()
                dets = enrich_detections(res.get("detections") or [], tof_snap)
                self._boxes = {
                    "ok": bool(res.get("ok")),
                    "detections": dets,
                }
                if not res.get("ok"):
                    self._boxes["err"] = str(res.get("err") or "scan_failed")
                self._boxes_mono = time.monotonic()
            return dict(self._boxes)

    # ── Mode 700 (EAR_ABNORMAL) Vocal Guidance & IPC Visual Gestures ─────────

    def _speak_ear_hint_async(self, inner_code: int = 0, payload: str = "") -> None:
        if self._live_voice.is_active or self._parrot.is_active:
            return
        now = time.monotonic()
        if (now - self._ear_hint_last_ts) < 10.0:
            return
        self._ear_hint_last_ts = now
        p_low = str(payload or "").lower()
        if "left" in p_low or "l_" in p_low:
            hint = self._tmsg(
                "ear_hint_left",
                ro="Urechea mea stângă s-a rotit prea mult. Te rog învârte-o ușor înapoi până revine la normal.",
                en="My left ear twisted too far. Please gently turn it back into place.",
            )
        elif "right" in p_low or "r_" in p_low:
            hint = self._tmsg(
                "ear_hint_right",
                ro="Urechea mea dreaptă s-a rotit prea mult. Te rog învârte-o ușor înapoi până revine la normal.",
                en="My right ear twisted too far. Please gently turn it back into place.",
            )
        else:
            hint = self._tmsg(
                "ear_hint_generic",
                ro="Una dintre urechile mele s-a răsucit prea mult. Te rog rotește-o ușor înapoi până se așază la loc.",
                en="One of my ears twisted too far. Please gently turn it back into place.",
            )
        self._logger.info("intentd.ear", f"Mode 700 ear hint (code={inner_code} payload={payload!r})")
        threading.Thread(
            target=lambda: self.speak_text(hint, allow_barge_in=True),
            name="intent-ear-hint",
            daemon=True,
        ).start()

    def _handle_music_visual_gesture(self, gesture_key: str) -> bool:
        if not self._music.is_active():
            return False
        st = self._music.status()
        if not st.get("visual_stop_enabled", True):
            return False
        now = time.monotonic()
        if now < self._gesture_arm_until:
            return False
        act_map = st.get("gesture_actions") or {}
        matched_act = ""
        for act_name in ("stop", "next", "prev", "vol_up", "vol_down"):
            if gesture_key in (act_map.get(act_name) or []):
                matched_act = act_name
                break
        if not matched_act:
            return False
        if (now - self._gesture_last_ts.get(matched_act, 0.0)) < 1.2:
            return False
        self._gesture_last_ts[matched_act] = now
        self._logger.info("intentd.gesture", f"Visual gesture '{gesture_key}' -> music action '{matched_act}'")

        def _exec() -> None:
            try:
                if matched_act == "stop":
                    self._music.stop(reason=f"visual_gesture:{gesture_key}", gesture=gesture_key)
                    if not self.mock_providers:
                        self._hald.play_audio_pcm(build_chime_pcm16([(659.25, 0.09), (440.0, 0.12)]), clear=True)
                elif matched_act == "vol_up":
                    self._music.set_volume(float(self._music.status().get("volume", 1.0)) + 0.15)
                    if not self.mock_providers:
                        self._hald.play_audio_pcm(build_chime_pcm16([(660.0, 0.07), (880.0, 0.08)]), clear=False)
                elif matched_act == "vol_down":
                    self._music.set_volume(float(self._music.status().get("volume", 1.0)) - 0.15)
                    if not self.mock_providers:
                        self._hald.play_audio_pcm(build_chime_pcm16([(660.0, 0.07), (440.0, 0.08)]), clear=False)
                elif matched_act == "next":
                    self._music.play_next(trigger=f"visual_gesture:{gesture_key}")
                elif matched_act == "prev":
                    self._music.play_prev(trigger=f"visual_gesture:{gesture_key}")
            except Exception as exc:
                self._logger.warn("intentd.gesture", f"Gesture action '{matched_act}' failed: {exc}")

        threading.Thread(target=_exec, name="intent-music-gesture", daemon=True).start()
        return True

    def _record_error(self, where: str, err: Any) -> None:
        msg = str(err)
        self._logger.error(f"intentd.{where}", msg)
        with self._stats_lock:
            self._stats["errors"] += 1
            self._stats["last_error"] = {"ts": round(time.time(), 2), "where": where, "msg": msg[:240]}

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def start(self) -> None:
        self._stop_ev.clear()
        self._hald.add_event_listener(self._on_hald_event)
        self._hald.start()

        for _ in range(15):
            if self._hald.ping():
                try:
                    self._hald.get_state()
                    self._hald.audio_status()
                    lst = self._lang_store.get()
                    if lst.get("default_language") != "ro" or lst.get("secondary_languages") or lst.get("custom_wake_phrases"):
                        self._push_wake_phrases_to_hald(list(lst.get("wake_phrases") or []))
                except Exception as exc:
                    self._logger.warn("intentd.boot", f"Initial hald sync failed: {exc}")
                break
            time.sleep(0.1)

        self._start_ctl_server()
        self._spatial.start_background_loop()
        self._proactive_thread = threading.Thread(target=self._proactive_loop, name="intent-proactive", daemon=True)
        self._proactive_thread.start()

        if self._want_bg_preindex:
            threading.Thread(target=self._bg_preindex_embeddings, name="intent-embed-init", daemon=True).start()
        if not self.mock_providers and self._stt_backend == "tinyasr" and self._local_stt is not None:
            threading.Thread(target=self._bg_preload_local_stt, name="intent-tinyasr-init", daemon=True).start()
        tts_be = str(self.get_tts_status().get("backend") or "elevenlabs").lower()
        if not self.mock_providers and tts_be == "supertonic":
            threading.Thread(target=self._bg_preload_local_tts, name="intent-supertonic-init", daemon=True).start()

        self._logger.info(
            "intentd.boot",
            f"Started ({'MOCK' if self.mock_providers else 'LIVE'}) hald={self.hald_socket} "
            f"ctl={self.ctl_socket} log_dir={self.log_dir} stt={self._stt_backend} tts={tts_be} proactive={self._proactive.cfg.enabled}",
        )

    def _bg_preindex_embeddings(self) -> None:
        try:
            t0 = time.monotonic()
            ok = self._intent_engine.ensure_embedding_index()
            dt = int((time.monotonic() - t0) * 1000)
            self._logger.info("intentd.embed", f"Background embedding index ready={ok} ({dt} ms)")
        except Exception as exc:
            self._logger.warn("intentd.embed", f"Background embedding preindex failed: {exc}")

    def stop(self) -> None:
        self._stop_ev.set()
        self._session_cancel.set()
        try:
            self._macro_runner.stop(reason="daemon_stop")
        except Exception:
            pass
        try:
            self._spatial.stop_background_loop()
        except Exception:
            pass
        try:
            self._perc.close()
        except Exception:
            pass
        try:
            if self._live_voice.is_active:
                self._live_voice.stop(reason="daemon_stop", play_chime=False)
        except Exception:
            pass
        try:
            if self._parrot.is_active:
                self._parrot.stop(reason="daemon_stop", play_chime=False)
        except Exception:
            pass
        try:
            self._music.stop(reason="daemon_stop")
            self._set_gesture_pin(False)
        except Exception:
            pass
        self._hald.wake_waiters()
        self._stop_ctl_server()
        if self._session_thread is not None and self._session_thread.is_alive():
            self._session_thread.join(timeout=2.0)
        if self._proactive_thread is not None and self._proactive_thread.is_alive():
            self._proactive_thread.join(timeout=2.0)
        if self._local_stt is not None:
            try:
                self._local_stt.close()
            except Exception:
                pass
        if self._lid is not None:
            try:
                self._lid.close()
            except Exception:
                pass
        if hasattr(self._tts, "close"):
            try:
                self._tts.close()
            except Exception:
                pass
        try:
            self._yolo_worker.close()
        except Exception:
            pass
        self._hald.stop()
        self._logger.info("intentd.boot", "Stopped cleanly")

    def _log_metric(self, kind: str, data: Dict[str, Any]) -> None:
        rec = {"ts": round(time.time(), 3), "kind": kind}
        rec.update(data)
        self._metrics.write(rec)

    # ── Live HAL Event Bus Handler ───────────────────────────────────────────

    def _on_hald_event(self, ev: Dict[str, Any]) -> None:
        self._proactive.on_hald_event(ev)
        ev_name = str(ev.get("event", ""))
        now = time.monotonic()

        # Notify native spatial bridge immediately on every HAL broadcast
        br = self._spatial.bridge
        if hasattr(br, "on_hald_event"):
            try:
                br.on_hald_event(ev)
            except Exception:
                pass

        if ev_name == "spatial_preempt":
            reason = str(ev.get("reason") or "hald_preempt")
            self._logger.warn("intentd.spatial", f"HAL spatial_preempt received: reason={reason}")
            if not hasattr(br, "on_hald_event"):  # the simulator is running: the real robot's wheels are not involved
                return
            # The bridge has noted the reason; the manager decides at its next tick whether to pause or to stop
            self._spatial.wake()
            return

        if ev_name == "kws_wakeup":
            passed = bool(ev.get("passed", False))
            score = ev.get("score", 0.0)
            doa = ev.get("doa_deg", 0)
            self._logger.info("intentd.voice", f"kws_wakeup passed={passed} score={score} doa={doa}")
            if not passed:
                return
            if self._macro_runner.is_running:
                threading.Thread(
                    target=self._macro_runner.stop,
                    kwargs={"reason": "kws_wakeup"},
                    name="intent-macro-kws-stop",
                    daemon=True,
                ).start()
            if self._spatial.mode != "idle" and hasattr(br, "on_hald_event"):
                threading.Thread(
                    target=self._spatial.interrupted,
                    args=("kws_wakeup",),
                    name="intent-spatial-kws-stop",
                    daemon=True,
                ).start()
            if self._live_voice.is_active:
                self._logger.info("intentd.voice", "Ignoring classic KWS while Native Live Voice is active")
                return
            if self._parrot.is_active:
                self._logger.info("intentd.voice", "Stopping Parrot Mode on KWS wakeup to listen for voice command")
                try:
                    self._parrot.stop(reason="kws_wakeup", play_chime=False)
                except Exception:
                    pass
            if self._music.is_active():
                self._music.duck_for_voice(12.0, reason="kws_wakeup")
            with self._session_lock:
                if self._session_active:
                    # Ignore same-wakeup duplicate pair when mode_changed(->4) fired <0.35s earlier!
                    if (now - self._last_wake_mono) < 0.35:
                        return
                    self._last_wake_mono = now
                    # Genuine barge-in! Cancel current TTS/capture AND schedule immediate re-wake!
                    self._pending_rewake = True
                    self._session_cancel.set()
                    self._hald.wake_waiters()
                    with self._stats_lock:
                        self._stats["barge_ins"] += 1
                        self._stats["last_barge_in_reason"] = "kws_wakeup"
                    self._logger.info("intentd.voice", "Barge-in via KWS; cancelling active turn & queueing re-wake")
                    return
                if (now - self._last_wake_mono) < 0.25:
                    return
                self._last_wake_mono = now
            self._spawn_voice_session(trigger="kws_wakeup")
            return

        if ev_name == "ear_hint":
            ic = int(ev.get("inner_code", 0) or 0)
            if ic in (411004, 411005):
                self._speak_ear_hint_async(ic, str(ev.get("payload") or ""))
            return

        if ev_name == "mode_changed":
            new_mode = int(ev.get("new_mode", 0) or 0)
            old_mode = int(ev.get("old_mode", 0) or 0)
            if new_mode == MODE_EAR_ABNORMAL:
                self._speak_ear_hint_async(700, str(ev.get("param_hex") or ""))
            if new_mode in (MODE_SLEEP, MODE_CHARGE_FG, MODE_LOW_BATTERY, MODE_POWEROFF):
                threading.Thread(
                    target=self.unload_idle_models,
                    kwargs={"reason": f"mode_{new_mode}"},
                    name="intent-idle-unload",
                    daemon=True,
                ).start()
            if new_mode == MODE_VOICE:
                if self._live_voice.is_active:
                    return
                if self._parrot.is_active:
                    with self._session_lock:
                        if now < self._internal_voice_jump_until:
                            return
                    try:
                        self._parrot.stop(reason="mode_voice", play_chime=False)
                    except Exception:
                        pass
                if self._music.is_active():
                    self._music.duck_for_voice(12.0, reason="mode_voice")
                with self._session_lock:
                    if now < self._internal_voice_jump_until:
                        return
                    if self._session_active or (now - self._last_wake_mono) < 0.35:
                        return
                    self._last_wake_mono = now
                self._spawn_voice_session(trigger="mode_voice")
            elif new_mode in _PREEMPT_MODES:
                if new_mode == MODE_LAN_CONTROL and (self._macro_runner.is_running or self._parrot.is_starting_or_active):
                    return  # choreography or parrot mode holds her quietly in LAN_CONTROL
                if self._macro_runner.is_running:
                    threading.Thread(
                        target=self._macro_runner.stop,
                        kwargs={"reason": f"preempt_mode_{new_mode}"},
                        name="intent-macro-preempt",
                        daemon=True,
                    ).start()
                if self._parrot.is_active:
                    threading.Thread(
                        target=self._parrot.stop,
                        kwargs={"reason": f"preempt_mode_{new_mode}", "play_chime": False},
                        name="intent-parrot-preempt",
                        daemon=True,
                    ).start()
                # Abort any active voice/GPT/object session on genuine preemption/safety/sleep/charge modes!
                with self._session_lock:
                    if self._session_active:
                        self._pending_rewake = False
                        self._session_cancel.set()
                        self._hald.wake_waiters()
                        with self._stats_lock:
                            self._stats["barge_ins"] += 1
                            self._stats["last_barge_in_reason"] = f"preempt_mode_{new_mode}"
                        self._logger.info("intentd.voice", f"Preempted active session due to mode {old_mode} -> {new_mode}")
            return

        if ev_name == "sensor_event":
            code = int(ev.get("code", 0) or 0)
            gkey = _GESTURE_EVENT_CODES.get(code)
            if gkey is not None and self._handle_music_visual_gesture(gkey):
                return
            if code == EV_MINI_OBSTACLE and ev.get("handled") is not False:
                raw_mode = ev.get("mode_id")
                ev_mode = int(raw_mode) if raw_mode else int(self._hald.state_snapshot().mode_id)
                if ev_mode == MODE_GROUND:
                    self._spawn_obstacle_inspect()
            if code in _BARGE_IN_SENSOR_CODES:
                if code != EV_PAT_HEAD and self._parrot.is_active:
                    threading.Thread(
                        target=self._parrot.stop,
                        kwargs={"reason": f"sensor_{code}", "play_chime": False},
                        name="intent-parrot-sensor-stop",
                        daemon=True,
                    ).start()
                if self._macro_runner.is_running:
                    threading.Thread(
                        target=self._macro_runner.stop,
                        kwargs={"reason": f"sensor_{code}"},
                        name="intent-macro-sensor-stop",
                        daemon=True,
                    ).start()
                with self._session_lock:
                    if self._session_active:
                        self._pending_rewake = False
                        self._session_cancel.set()
                        self._hald.wake_waiters()
                        with self._stats_lock:
                            self._stats["barge_ins"] += 1
                            self._stats["last_barge_in_reason"] = f"sensor_{code}"
                        self._logger.info("intentd.voice", f"Barge-in cancelled active session on sensor event {code}")

    def _end_session_locked(self) -> None:
        self._session_active = False
        if not self._stop_ev.is_set():
            self._session_cancel.clear()  # it was meant for this session; left set, it would silence stories and notices

    def _spawn_voice_session(self, *, trigger: str) -> None:
        with self._session_lock:
            if self._session_active:
                return
            self._session_active = True
            self._pending_rewake = False
            self._session_cancel.clear()
            with self._stats_lock:
                self._stats["voice_sessions"] += 1

        t = threading.Thread(
            target=self._run_voice_session,
            kwargs={"trigger": trigger},
            name="intent-voice-session",
            daemon=True,
        )
        self._session_thread = t
        t.start()

    # ── Core Audio Capture & TTS Helpers ─────────────────────────────────────

    def _capture_and_transcribe(
        self,
        *,
        max_ms: int = 8500,
        silence_ms: int = 850,
        start_timeout_ms: int = 5500,
        min_speech_ms: int = 240,
        echo_tail_ms: int = 0,
    ) -> Tuple[str, Dict[str, Any]]:
        wav_path = "/tmp/loona_intent_utt.wav"
        t0 = time.monotonic()
        try:
            rep = self._hald.start_capture(
                path=wav_path,
                max_ms=max_ms,
                silence_ms=silence_ms,
                start_timeout_ms=start_timeout_ms,
                min_speech_ms=min_speech_ms,
                rms_thresh=self.capture_rms_thresh,
                echo_tail_ms=echo_tail_ms,
            )
        except Exception as exc:
            self._record_error("capture", exc)
            return "", {"ok": False, "err": str(exc)}

        if not rep.get("ok"):
            return "", {"ok": False, "err": rep.get("err", "start_capture_failed")}
        seq = int(rep.get("seq", 0))
        ev = self._hald.wait_for_event_seq(
            "capture_done",
            seq,
            timeout=(max_ms + echo_tail_ms) / 1000.0 + 3.0,
            cancel_ev=self._session_cancel,
        )
        if ev is None:
            try:
                self._hald.stop_capture()
            except Exception as exc:
                self._logger.warn("intentd.capture", f"stop_capture cleanup failed: {exc}")
            if not self._session_cancel.is_set():
                with self._stats_lock:
                    self._stats["capture_timeouts"] += 1
            return "", {"ok": False, "cancelled": self._session_cancel.is_set(), "err": "capture_timeout_or_cancel"}

        meta_base = {
            "ok": True,
            "speech_detected": bool(ev.get("speech_detected", False)),
            "cancelled": bool(ev.get("cancelled", False)),
            "voiced_ms": int(ev.get("voiced_ms", 0)),
            "duration_ms": int(ev.get("duration_ms", 0)),
            "peak_rms": int(ev.get("peak_rms", 0)),
            "noise_floor": int(ev.get("noise_floor", 0)),
        }
        with self._stats_lock:
            self._stats["last_capture_meta"] = dict(meta_base)

        if not meta_base["speech_detected"] or meta_base["cancelled"]:
            self._logger.info(
                "intentd.capture",
                f"No speech (seq={seq} cancelled={meta_base['cancelled']} voiced={meta_base['voiced_ms']}ms "
                f"peak={meta_base['peak_rms']} floor={meta_base['noise_floor']})",
            )
            return "", meta_base

        cap_ms = int((time.monotonic() - t0) * 1000)
        # Transition Loona to thinking animation while STT runs
        try:
            self._hald.inject_event(EV_VC_END_SPEECH)
        except Exception as exc:
            self._logger.warn("intentd.capture", f"inject EV_VC_END_SPEECH failed: {exc}")

        try:
            wav_bytes = pathlib.Path(str(ev.get("path") or wav_path)).read_bytes()
        except OSError as exc:
            self._record_error("capture_read", exc)
            return "", {"ok": False, "err": f"read_wav_failed: {exc}"}

        t_stt = time.monotonic()
        try:
            text, stt_meta = self._transcribe_wav(wav_bytes)
        except Exception as exc:
            self._record_error("stt", exc)
            return "", {"ok": False, "err": f"stt_failed: {exc}"}
        stt_ms = int((time.monotonic() - t_stt) * 1000)
        clean = str(text or "").strip()
        stt_be = str((stt_meta or {}).get("backend") or self._stt_backend)
        with self._stats_lock:
            self._stats["last_stt_backend"] = stt_be
            self._stats["last_stt_ms"] = stt_ms
            if not clean:
                self._stats["stt_empty_count"] += 1
        self._logger.info(
            "intentd.stt",
            f"backend={stt_be} transcript='{clean[:100]}' stt={stt_ms}ms cap={cap_ms}ms voiced={meta_base['voiced_ms']}ms peak={meta_base['peak_rms']}",
        )
        meta_base.update({"capture_ms": cap_ms, "stt_ms": stt_ms, "stt_backend": stt_be, "stt_meta": stt_meta})
        return clean, meta_base

    # ── Reply language ───────────────────────────────────────────────────────
    # Loona defaults to the persisted default_language ("ro" on fresh/legacy state).
    # A request typed on the page may ask for another language; that holds only for
    # the thread answering it, so her own remarks never switch by accident.

    @contextlib.contextmanager
    def _replying_in(self, lang: str) -> Iterator[None]:
        before = getattr(self._reply, "lang", None)
        self._reply.lang = resolve_lang_code(lang, default=self._lang_store.default_language)
        try:
            yield
        finally:
            self._reply.lang = before

    def _asked_lang(self, req: Dict[str, Any], text: Any) -> str:
        """Without ``lang`` (voice, older clients) use default_language (or auto-detect if enabled)."""
        if not req.get("lang"):
            if bool(self._lang_store.get().get("auto_detect_speech")) and str(text or "").strip():
                return text_lang(
                    str(text or ""),
                    default=self._lang_store.default_language,
                    allowed=self._lang_store.enabled_languages(),
                )
            return self._lang_store.default_language
        return text_lang(
            str(text or ""),
            default=str(req["lang"]),
            allowed=self._lang_store.enabled_languages(),
        )

    def _reply_lang(self) -> str:
        return str(getattr(self._reply, "lang", None) or self._lang_store.default_language)

    def _tx(self, ro: str, en: str) -> str:
        return ro if self._reply_lang() == "ro" else en

    def _tmsg(self, key: str, ro: str = "", en: str = "", **kwargs: Any) -> str:
        lang = self._reply_lang()
        if lang == "ro" and ro:
            return ro.format(**kwargs) if kwargs else ro
        if lang == "en" and en:
            return en.format(**kwargs) if kwargs else en
        fb = (en.format(**kwargs) if (en and kwargs) else en)
        return get_locale_pack(lang).msg(key, default=fb, **kwargs)

    def _synthesize(self, clean_txt: str, lang: Optional[str] = None) -> Tuple[bytes, Dict[str, str]]:
        self._last_tts_mono = time.monotonic()
        eff = resolve_lang_code(lang or self._reply_lang(), default=self._lang_store.default_language)
        bcp47 = get_language(eff).bcp47
        ssml = make_ssml_ro(clean_txt, bcp47)
        if eff == "ro" and self._lang_store.default_language == "ro":
            return self._tts.synthesize_ssml(ssml)
        return self._tts.synthesize_ssml(ssml, asked_lang=eff)

    def speak_text(self, text: str, *, allow_barge_in: bool = True, lang: Optional[str] = None) -> Dict[str, Any]:
        """Synthesize speech with the configured voice and play it natively over JACK."""
        clean_txt, emotion = clean_for_speech(text)
        if not clean_txt:
            return {"ok": False, "err": "empty_text"}

        t0 = time.monotonic()
        try:
            pcm, tts_meta = self._synthesize(clean_txt, lang)
        except Exception as exc:
            self._record_error("tts", exc)
            return {"ok": False, "err": f"tts_failed: {exc}"}
        tts_ms = int((time.monotonic() - t0) * 1000)
        if not pcm:
            return {"ok": False, "err": "empty_tts_pcm", "tts_ms": tts_ms}

        try:
            rep = self._hald.play_audio_pcm(
                pcm,
                sample_rate=16000,
                clear=True,
                cancel_ev=self._session_cancel if allow_barge_in else None,
            )
        except Exception as exc:
            self._record_error("play_audio", exc)
            return {"ok": False, "err": str(exc), "tts_ms": tts_ms}

        if not rep.get("ok"):
            return {"ok": False, "err": rep.get("err", "play_audio_failed"), "tts_ms": tts_ms}

        seq = int(rep.get("seq", 0))
        est_sec = max(2.0, (len(pcm) / 32000.0) + 4.0)
        done_ev = self._hald.wait_for_event_seq(
            "audio_done",
            seq,
            timeout=est_sec,
            cancel_ev=self._session_cancel if allow_barge_in else None,
        )
        interrupted = False
        if done_ev is None and allow_barge_in and self._session_cancel.is_set():
            interrupted = True
            try:
                self._hald.stop_audio()
            except Exception as exc:
                self._logger.warn("intentd.tts", f"stop_audio on barge-in failed: {exc}")

        self._logger.info(
            "intentd.tts",
            f"spoke chars={len(clean_txt)} bytes={len(pcm)} tts={tts_ms}ms interrupted={interrupted} "
            f"reason={(done_ev or {}).get('reason', 'timeout')}",
        )
        return {
            "ok": True,
            "text": clean_txt,
            "emotion": emotion,
            "tts_ms": tts_ms,
            "pcm_bytes": len(pcm),
            "interrupted": interrupted,
            "reason": (done_ev or {}).get("reason", "interrupted" if interrupted else "timeout"),
            "tts_meta": tts_meta,
        }

    # ── Utterance Routing & Execution ────────────────────────────────────────

    def _exec_native_voice_event(self, event_code: int) -> Dict[str, Any]:
        with self._session_lock:
            self._internal_voice_jump_until = time.monotonic() + 1.5
        st = self._hald.state_snapshot()
        if st.state_id != STATE_VOICE_STANDBY:
            self._hald.switch_state(STATE_VOICE_STANDBY)
        rep = self._hald.inject_event(event_code)
        # If cached state_id was stale (e.g. hald just exited 411), force switch_state(411) and retry once!
        if not rep.get("handled"):
            with self._session_lock:
                self._internal_voice_jump_until = time.monotonic() + 1.5
            self._hald.switch_state(STATE_VOICE_STANDBY)
            rep = self._hald.inject_event(event_code)
        return rep

    def _exec_proactive_event(self, event_code: int) -> Dict[str, Any]:
        """Run an autonomous proactive animation via Mode 2 state 211 (F_stare_at_1)
        so Loona never flashes Mode 4 (VOICE / listening eyes) during idle self-play.
        Falls back to STATE_VOICE_STANDBY only if state 211 does not handle the event."""
        st = self._hald.state_snapshot()
        if st.state_id != 211:
            self._hald.switch_state(211)
        rep = self._hald.inject_event(event_code)
        if not rep.get("handled"):
            self._hald.switch_state(211)
            rep = self._hald.inject_event(event_code)
        if not rep.get("handled"):
            rep = self._exec_native_voice_event(event_code)
        return rep

    def _exit_voice_or_gpt_cleanly(self, *, in_gpt: bool = False) -> None:
        try:
            st = self._hald.state_snapshot()
            if in_gpt or st.mode_id == MODE_GPT:
                r = self._hald.inject_event(EV_VC_GPT_QUIT)
                if not r.get("handled"):
                    self._hald.switch_mode(MODE_GROUND)
            elif st.mode_id == MODE_VOICE:
                # Never inject EV_VC_END_SPEECH (40100) to exit Mode 4: in material.db
                # state 411 maps 40100 -> 4114 (L_think_1, ~35s) -> 452/453 -> state 2101
                # (F_find_owner_2), leaving Loona stuck in Mode 4 listening/thinking eyes.
                self._hald.switch_mode(MODE_GROUND)
        except Exception as exc:
            self._logger.warn("intentd.voice", f"Clean exit from voice/GPT failed: {exc}")

    def _weather_sentence(self) -> str:
        lang = self._reply_lang()
        if self._offline_mode:
            return self._tmsg(
                "weather_offline",
                ro="Sunt în modul 100% Offline (Vacanță), așa că nu pot verifica prognoza meteo pe internet.",
                en="I'm in 100% Offline (Vacation) Mode, so I can't fetch online weather forecasts.",
            )
        try:
            w = self._weather.current_and_forecast(include_forecast=True)
        except LocationNotSet:
            return self._tmsg(
                "weather_no_location",
                ro="Nu știu încă în ce oraș locuim, așa că nu pot afla vremea.",
                en="I don't know which city we live in yet, so I can't check the weather.",
            )
        except Exception as exc:
            self._record_error("local_weather", exc)
            return self._tmsg(
                "weather_error",
                ro="Nu am putut afla vremea acum.",
                en="I couldn't check the weather right now.",
            )
        loc = str((w.get("location") or {}).get("name") or "") or self._tmsg("weather_area", ro="zona noastră", en="our area")
        cur = w.get("current") or {}
        temp = round(float(cur["temp_c"]))
        cond_en = str((cur.get("condition") or {}).get("text") or "Partly cloudy")
        cond_ro = _RO_WMO_MAP.get(cond_en, cond_en.lower())
        days = (w.get("forecast") or {}).get("forecastday") or []
        if lang == "ro":
            if not days:
                return f"În {loc} sunt acum {temp} grade și cer {cond_ro}."
            today = days[0].get("day") or {}
            hi = round(float(today.get("maxtemp_c", temp + 2)))
            lo = round(float(today.get("mintemp_c", temp - 3)))
            return f"În {loc} sunt acum {temp} grade, {cond_ro}, cu maximă de {hi} și minimă de {lo} grade azi."
        if lang == "en":
            if not days:
                return f"It's {temp} degrees in {loc} right now, {cond_en.lower()}."
            today = days[0].get("day") or {}
            hi = round(float(today.get("maxtemp_c", temp + 2)))
            lo = round(float(today.get("mintemp_c", temp - 3)))
            return f"It's {temp} degrees in {loc} right now, {cond_en.lower()}, with a high of {hi} and a low of {lo} today."
        pack = get_locale_pack(lang)
        cond_loc = pack.wmo_text(cond_en)
        if not days:
            return pack.msg(
                "weather_now",
                default=f"It's {temp} degrees in {loc} right now, {cond_loc}.",
                temp=temp,
                loc=loc,
                cond=cond_loc,
            )
        today = days[0].get("day") or {}
        hi = round(float(today.get("maxtemp_c", temp + 2)))
        lo = round(float(today.get("mintemp_c", temp - 3)))
        return pack.msg(
            "weather_full",
            default=f"It's {temp} degrees in {loc} right now, {cond_loc}, with a high of {hi} and a low of {lo} today.",
            temp=temp,
            loc=loc,
            cond=cond_loc,
            hi=hi,
            lo=lo,
        )

    def _handle_local_shortcut(self, action: IntentAction, *, speak_confirm: bool = True) -> Dict[str, Any]:
        confirm_text = ""
        hal_res: Dict[str, Any] = {"ok": True}

        try:
            if action.kind == "local_volume":
                cur_vol = self._hald.get_volume()
                if "set" in action.params:
                    new_vol = max(0, min(100, int(action.params["set"])))
                else:
                    new_vol = max(0, min(100, cur_vol + int(action.params.get("delta", 0))))
                hal_res = self._hald.set_volume(new_vol)
                confirm_text = (
                    self._tmsg("sound_off", ro="Am oprit sonorul.", en="Sound is off.")
                    if new_vol == 0
                    else self._tmsg(
                        "volume_set",
                        ro="Am setat volumul la {val} la sută.",
                        en="Volume is at {val} percent.",
                        val=new_vol,
                    )
                )

            elif action.kind == "local_brightness":
                cur_br = self._hald.get_brightness()
                if "set" in action.params:
                    new_br = max(10, min(100, int(action.params["set"])))
                else:
                    new_br = max(10, min(100, cur_br + int(action.params.get("delta", 0))))
                hal_res = self._hald.set_brightness(new_br)
                confirm_text = self._tmsg(
                    "brightness_set",
                    ro="Am reglat luminozitatea ecranului la {val} la sută.",
                    en="Screen brightness is at {val} percent.",
                    val=new_br,
                )

            elif action.kind == "local_battery":
                st = self._hald.get_state()
                pct = int(st.get("battery_pct", 80))
                chg = int(st.get("charge_type", 0))
                hal_res = self._exec_native_voice_event(action.event_code)
                if chg > 0:
                    confirm_text = self._tmsg(
                        "battery_charging",
                        ro="Sunt la încărcat și am {pct} la sută baterie.",
                        en="I'm charging, my battery is at {pct} percent.",
                        pct=pct,
                    )
                else:
                    confirm_text = self._tmsg(
                        "battery_level",
                        ro="Mai am {pct} la sută baterie.",
                        en="My battery is at {pct} percent.",
                        pct=pct,
                    )

            elif action.kind == "local_weather":
                confirm_text = self._weather_sentence()

            elif action.kind == "local_time":
                now = datetime.datetime.now()
                lang = self._reply_lang()
                if lang == "ro":
                    confirm_text = format_ro_time(now)
                elif lang == "en":
                    confirm_text = f"It's {now:%H:%M}, {now:%A}, {now.day} {now:%B}."
                else:
                    confirm_text = get_locale_pack(lang).format_time(now)

            elif action.kind == "local_dance":
                # Jump directly to active dance state 631 (avoids 611 Da_waiting_1 infinite wait loop!)
                hal_res = self._hald.switch_state(STATE_DANCE_SHOW)
                if not hal_res.get("ok"):
                    hal_res = self._hald.switch_mode(MODE_DANCE)
                confirm_text = ""
        except Exception as exc:
            self._record_error("local_shortcut", exc)
            self._exit_voice_or_gpt_cleanly(in_gpt=False)
            return {"ok": False, "action_kind": action.kind, "intent": action.intent_name, "err": str(exc)}

        tts_res: Optional[Dict[str, Any]] = None
        if speak_confirm and confirm_text:
            tts_res = self.speak_text(confirm_text, allow_barge_in=True)

        if action.kind in ("local_volume", "local_brightness", "local_weather", "local_time"):
            st_after = self._hald.state_snapshot()
            if st_after.mode_id == MODE_VOICE:
                try:
                    self._hald.switch_mode(MODE_GROUND)
                except Exception as exc:
                    self._logger.warn("intentd.shortcut", f"Return to GROUND failed: {exc}")

        with self._stats_lock:
            self._stats["local_shortcuts_exec"] += 1
            if confirm_text:
                self._stats["last_reply"] = confirm_text

        return {
            "ok": bool(hal_res.get("ok", True)),
            "action_kind": action.kind,
            "intent": action.intent_name,
            "reply": confirm_text,
            "hal": hal_res,
            "tts": tts_res,
        }

    def _robot_personality(self) -> int:
        """The personality chosen in the app, which loona-hald keeps."""
        try:
            self._hald.get_state()
            return int(self._hald.state_snapshot().personality)
        except Exception:
            return 1

    def _build_chat_messages(self, user_text: str) -> List[Dict[str, str]]:
        st = self._hald.state_snapshot()
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        mem_ctx = self._memory.format_for_prompt(max_turns=12, max_chars=1600)
        lang = self._reply_lang()
        ro = lang == "ro"
        en = lang == "en"
        if ro:
            chg_str = "la încărcat" if st.charge_type > 0 else "pe baterie"
            sys_prompt = (
                "Ești Loona, un roboțel simpatic, jucăuș, cald și inteligent care vorbește natural în limba română. "
                "Răspunde scurt, expresiv și prietenos (1-3 propoziții clare, perfecte pentru a fi rostite cu voce tare, "
                "fără emoji, fără markdown și fără liste lungi, cu excepția cazului în care utilizatorul cere o poveste). "
                "Începe răspunsul cu un tag de emoție în engleză între acolade din lista: "
                "{joy}, {excitement}, {amusement}, {curiosity}, {caring}, {approval}, {sadness}, {confusion}, {realization}. "
                f"Starea ta curentă: baterie {st.battery_pct}% ({chg_str}), ora locală {now_str}."
            )
        elif en:
            sys_prompt = (
                "You are Loona, a lovable, playful, warm and clever little robot. Answer in natural English. "
                "Keep it short, expressive and friendly (1-3 clear sentences that sound good out loud, "
                "no emoji, no markdown and no long lists, unless the person asks for a story). "
                "Begin with one emotion tag in braces from this list: "
                "{joy}, {excitement}, {amusement}, {curiosity}, {caring}, {approval}, {sadness}, {confusion}, {realization}. "
                f"Your state: battery {st.battery_pct}% ({'charging' if st.charge_type > 0 else 'on battery'}), local time {now_str}. "
                "The notes below may be in Romanian; your answer is still in English."
            )
        else:
            pack = get_locale_pack(lang)
            ll = language_prompt_label(lang)
            chg_loc = (
                pack.msg("charging_state", default="charging")
                if st.charge_type > 0
                else pack.msg("battery_state", default="on battery")
            )
            sys_prompt = (
                f"You are Loona, a lovable, playful, warm and clever little robot. Answer strictly in natural {ll}. "
                "Keep it short, expressive and friendly (1-3 clear sentences that sound good out loud, "
                "no emoji, no markdown and no long lists, unless the person asks for a story). "
                "Begin with one English emotion tag in braces from this list: "
                "{joy}, {excitement}, {amusement}, {curiosity}, {caring}, {approval}, {sadness}, {confusion}, {realization}. "
                f"Your state: battery {st.battery_pct}% ({chg_loc}), local time {now_str}. "
                f"Even if some notes below are in another language, your reply MUST be in {ll}."
            )
        sys_prompt += "\n" + personality_prompt(self._robot_personality(), lang)
        if mem_ctx:
            sys_prompt += "\n\n" + mem_ctx
        try:
            fam_ctx = self._family.format_for_prompt(lang=lang)
            if fam_ctx:
                sys_prompt += "\n\n" + fam_ctx
        except Exception:
            pass
        try:
            sp_ctx = self._spatial.chat.get_llm_context()
            if float(sp_ctx.get("explored_area_m2", 0.0)) > 0.2 or sp_ctx.get("rooms"):
                rnames = ", ".join(str(r.get("name", "")) for r in (sp_ctx.get("rooms") or [])[:10] if r.get("name"))
                if ro:
                    sys_prompt += (
                        f"\n\nContext spațial casă (hartă '{sp_ctx.get('map_name', 'Casa Mea')}', "
                        f"{sp_ctx.get('explored_area_m2', 0.0):.1f} m²): te afli în {sp_ctx.get('current_room', 'zonă necunoscută')}"
                        + (f"; camere cunoscute: {rnames}." if rnames else ".")
                    )
                else:
                    unk = "an unknown area" if en else get_locale_pack(lang).msg("unknown_room", default="an unknown area")
                    sys_prompt += (
                        f"\n\nThe house map '{sp_ctx.get('map_name', 'My Home')}' ({sp_ctx.get('explored_area_m2', 0.0):.1f} m²): "
                        f"you are in {sp_ctx.get('current_room') or unk}"
                        + (f"; rooms you know: {rnames}." if rnames else ".")
                    )
        except Exception:
            pass
        try:
            scene_ctx = self._obj_curiosity.format_for_prompt(lang=lang, max_age_sec=90.0)
            if scene_ctx:
                sys_prompt += "\n\n" + scene_ctx
        except Exception:
            pass

        msgs: List[Dict[str, str]] = [{"role": "system", "content": sys_prompt}]
        for turn in self._memory.to_openai_messages(max_turns=6):
            msgs.append(turn)
        msgs.append({"role": "user", "content": user_text})
        return msgs

    def _chat_request(self, msgs: List[Dict[str, Any]], *, temperature: float, max_tokens: int) -> Dict[str, Any]:
        req: Dict[str, Any] = {"messages": msgs, "temperature": temperature, "max_tokens": max_tokens}
        if self._reply_lang() != "ro" or self._lang_store.default_language != "ro":
            req["skip_language_override"] = True  # the system prompt already sets the exact reply language
        return req

    def _ask_llm(self, user_text: str) -> Tuple[str, str]:
        """One answer from the language model, as ``(text, emotion)``."""
        msgs = self._build_chat_messages(user_text)
        try:
            comp = self._complete_chat_with_fallback(self._chat_request(msgs, temperature=0.7, max_tokens=280))
        except _OfflineModeError:
            return (
                self._tmsg(
                    "offline_reply",
                    ro=(
                        "Sunt în modul 100% Offline, așa că nu folosesc internetul acum. "
                        "Îți pot face trucuri, coregrafii, poze, navigație sau muzică salvată local!"
                    ),
                    en=(
                        "I'm in 100% Offline Mode right now, so I'm not using the internet. "
                        "I can still do tricks, choreographies, photos, room navigation, and local saved music!"
                    ),
                ),
                "joy",
            )
        raw_reply = str(((comp.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        clean_reply, emotion = clean_for_speech(raw_reply, max_chars=480)
        if not clean_reply:
            clean_reply = self._tmsg(
                "no_answer",
                ro="Nu am găsit un răspuns bun acum, mai spune-mi o dată!",
                en="I couldn't find a good answer, please ask me again!",
            )
        return clean_reply, emotion

    def _handle_silent_chat_turn(self, user_text: str) -> Dict[str, Any]:
        """Answer in writing only: no voice, and the robot stays in whatever it was doing."""
        t0 = time.monotonic()
        try:
            clean_reply, emotion = self._ask_llm(user_text)
        except Exception as exc:
            self._record_error("chat_llm", exc)
            return {"ok": False, "action_kind": "chat", "err": f"chat_failed: {exc}"}
        llm_ms = int((time.monotonic() - t0) * 1000)
        self._memory.add_turn("user", user_text, channel="web_chat")
        self._memory.add_turn("assistant", clean_reply, channel="web_chat", meta={"emotion": emotion})
        with self._stats_lock:
            self._stats["chat_turns_exec"] += 1
            self._stats["last_reply"] = clean_reply
            self._stats["last_latency_ms"] = {"llm_ms": llm_ms, "tts_ms": 0}
        return {
            "ok": True, "action_kind": "chat", "intent": "GPT", "reply": clean_reply, "emotion": emotion,
            "llm_ms": llm_ms, "spoken": False, "stay_in_gpt": False,
        }

    def _handle_chat_turn(self, user_text: str, *, in_gpt_mode: bool, multi_turn: bool) -> Dict[str, Any]:
        t0 = time.monotonic()
        st = self._hald.state_snapshot()
        if not in_gpt_mode or st.mode_id != MODE_GPT:
            self._hald.switch_state(STATE_GPT_ANALYSIS)
        elif st.state_id == STATE_GPT_LISTEN:
            r_e = self._hald.inject_event(EV_VC_END_SPEECH)
            if not r_e.get("handled"):
                self._hald.switch_state(STATE_GPT_ANALYSIS)
        elif st.state_id != STATE_GPT_ANALYSIS:
            self._hald.switch_state(STATE_GPT_ANALYSIS)

        try:
            clean_reply, emotion = self._ask_llm(user_text)
        except Exception as exc:
            self._record_error("chat_llm", exc)
            try:
                r_f = self._hald.inject_event(EV_GPT_SERVER_FAILED)
                if not r_f.get("handled"):
                    self._hald.switch_mode(MODE_GROUND)
            except Exception:
                pass
            return {"ok": False, "action_kind": "chat", "err": f"chat_failed: {exc}"}

        llm_ms = int((time.monotonic() - t0) * 1000)
        t_tts = time.monotonic()
        try:
            pcm, tts_meta = self._synthesize(clean_reply)
        except Exception as exc:
            self._record_error("chat_tts", exc)
            try:
                r_f = self._hald.inject_event(EV_GPT_SERVER_FAILED)
                if not r_f.get("handled"):
                    self._hald.switch_mode(MODE_GROUND)
            except Exception:
                pass
            return {"ok": False, "action_kind": "chat", "err": f"tts_failed: {exc}"}
        tts_ms = int((time.monotonic() - t_tts) * 1000)

        if self._session_cancel.is_set():
            return {"ok": True, "action_kind": "chat", "cancelled": True, "reply": clean_reply}

        st_now = self._hald.state_snapshot()
        if st_now.state_id == STATE_GPT_ANALYSIS:
            r_rep = self._hald.inject_event(EV_GPT_VOICE_REPLY)
            if not r_rep.get("handled"):
                self._hald.switch_state(STATE_GPT_REPLY)
        else:
            self._hald.switch_state(STATE_GPT_REPLY)

        play_rep = self._hald.play_audio_pcm(pcm, sample_rate=16000, clear=True, cancel_ev=self._session_cancel)
        if not play_rep.get("ok"):
            self._record_error("chat_play_audio", play_rep.get("err", "play_audio_failed"))
            self._exit_voice_or_gpt_cleanly(in_gpt=True)
            return {"ok": False, "action_kind": "chat", "reply": clean_reply, "err": play_rep.get("err", "play_audio_failed")}

        seq = int(play_rep.get("seq", 0))
        self._memory.add_turn("user", user_text, channel="mii_voice")
        self._memory.add_turn("assistant", clean_reply, channel="mii_voice", meta={"emotion": emotion})

        est_sec = max(2.0, (len(pcm) / 32000.0) + 4.0)
        done_ev = self._hald.wait_for_event_seq(
            "audio_done",
            seq,
            timeout=est_sec,
            cancel_ev=self._session_cancel,
        )
        interrupted = False
        if done_ev is None and self._session_cancel.is_set():
            interrupted = True
            try:
                self._hald.stop_audio()
            except Exception as exc:
                self._logger.warn("intentd.gpt", f"stop_audio on interrupt failed: {exc}")

        if not interrupted:
            r_done = self._hald.inject_event(EV_GPT_VOICE_COMPLETE_1)
            if not r_done.get("handled") and multi_turn:
                self._hald.switch_state(STATE_GPT_LISTEN)
            if not multi_turn:
                r_quit = self._hald.inject_event(EV_VC_GPT_QUIT)
                if not r_quit.get("handled"):
                    self._hald.switch_mode(MODE_GROUND)

        self._logger.info(
            "intentd.gpt",
            f"turn ok emotion={emotion or 'none'} llm={llm_ms}ms tts={tts_ms}ms interrupted={interrupted} reply='{clean_reply[:90]}'",
        )
        with self._stats_lock:
            self._stats["chat_turns_exec"] += 1
            self._stats["last_reply"] = clean_reply
            self._stats["last_latency_ms"] = {"llm_ms": llm_ms, "tts_ms": tts_ms}

        return {
            "ok": True,
            "action_kind": "chat",
            "intent": "GPT",
            "reply": clean_reply,
            "emotion": emotion,
            "llm_ms": llm_ms,
            "tts_ms": tts_ms,
            "interrupted": interrupted,
            "stay_in_gpt": bool(multi_turn and not interrupted),
            "tts_meta": tts_meta,
        }

    def process_utterance(
        self,
        text: str,
        *,
        in_gpt_mode: bool = False,
        multi_turn: bool = False,
        speak_confirm: bool = True,
    ) -> Dict[str, Any]:
        """Route one transcribed or injected utterance through LocalIntentEngine -> HAL / GPT."""
        clean_text = " ".join(str(text or "").split()).strip()
        if not clean_text:
            return {"ok": True, "empty": True}

        self._proactive.on_voice_interaction()
        t_route = time.monotonic()
        folded_u = fold_ro(clean_text)

        # 0a0. 100% Offline / Vacation Mode voice toggle (works offline & online!)
        is_off_off = bool(_OFFLINE_OFF_RE.search(folded_u)) or self._match_locale_patterns("offline_off_patterns", folded_u)
        is_off_on = bool(_OFFLINE_ON_RE.search(folded_u)) or self._match_locale_patterns("offline_on_patterns", folded_u)
        if is_off_off or is_off_on:
            enable_off = not is_off_off
            off_res = self.set_offline_mode(enable_off)
            msg_off = (
                self._tx(
                    "Am activat modul 100% Offline (Vacanță). Totul rulează local, fără internet!",
                    "100% Offline (Vacation) Mode is now enabled. Everything runs locally with zero internet!",
                )
                if enable_off
                else self._tx(
                    "Am dezactivat modul Offline și am revenit la setările online.",
                    "Offline Mode is now off, and online settings have been restored.",
                )
            )
            tts_res = self.speak_text(msg_off, allow_barge_in=True) if speak_confirm else None
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            route_ms = int((time.monotonic() - t_route) * 1000)
            with self._stats_lock:
                self._stats["utterances_processed"] += 1
                self._stats["local_shortcuts_exec"] += 1
                self._stats["last_transcript"] = clean_text
                self._stats["last_intent"] = "OfflineModeOn" if enable_off else "OfflineModeOff"
                self._stats["last_action_kind"] = "local_offline_mode"
                self._stats["last_reply"] = msg_off
            res_off = {
                "ok": True,
                "action_kind": "local_offline_mode",
                "intent": "OfflineModeOn" if enable_off else "OfflineModeOff",
                "offline_mode": bool(off_res.get("offline_mode")),
                "reply": msg_off,
                "tts": tts_res,
                "stay_in_gpt": False,
                "transcript": clean_text,
                "route_ms": route_ms,
            }
            self._log_metric("utterance", res_off)
            return res_off

        # 0a1. Stop running choreography OR trigger custom choreography/macro by voice
        if self._macro_runner.is_running and (
            _MACRO_STOP_RE.search(folded_u) or self._match_locale_patterns("macro_stop_patterns", folded_u)
        ):
            self._macro_runner.stop(reason="voice")
            msg_ms = self._tx("Am oprit coregrafia.", "I stopped the choreography.")
            tts_res = self.speak_text(msg_ms, allow_barge_in=True) if speak_confirm else None
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            route_ms = int((time.monotonic() - t_route) * 1000)
            res_ms = {
                "ok": True,
                "action_kind": "local_macro",
                "intent": "MacroStop",
                "reply": msg_ms,
                "tts": tts_res,
                "stay_in_gpt": False,
                "transcript": clean_text,
                "route_ms": route_ms,
            }
            self._log_metric("utterance", res_ms)
            return res_ms

        macro_hit = self._macro_store.match_voice_command(clean_text)
        if macro_hit is not None:
            self._stop_spatial_if_active(release_control=True, reason="macro_voice")
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            run_st = self._macro_runner.start(macro_hit)
            route_ms = int((time.monotonic() - t_route) * 1000)
            with self._stats_lock:
                self._stats["utterances_processed"] += 1
                self._stats["local_shortcuts_exec"] += 1
                self._stats["last_transcript"] = clean_text
                self._stats["last_intent"] = f"Macro:{macro_hit['id']}"
                self._stats["last_action_kind"] = "local_macro"
                self._stats["last_reply"] = macro_hit["name"]
            res_mc = {
                "ok": True,
                "action_kind": "local_macro",
                "intent": f"Macro:{macro_hit['id']}",
                "macro": macro_hit,
                "runner": run_st,
                "reply": self._tx(f"Rulez coregrafia {macro_hit['name']}!", f"Running choreography {macro_hit['name']}!"),
                "stay_in_gpt": False,
                "transcript": clean_text,
                "route_ms": route_ms,
            }
            self._log_metric("utterance", res_mc)
            return res_mc

        # 0a2. Our own songs, scenes and games, before YouTube takes "cântă melodia ..." and the eye themes take "fă o față ..."
        extra_act = "" if time.monotonic() < self._awaiting_music_query_until else self._intent_engine.match_extra_act(clean_text)
        if extra_act:
            ev_code = self._mapper.intent_to_event[extra_act]
            hal_res = self._exec_native_voice_event(ev_code)
            self._memory.add_turn("action", f"{clean_text} -> {extra_act} ({ev_code})", channel="mii_voice")
            route_ms = int((time.monotonic() - t_route) * 1000)
            with self._stats_lock:
                self._stats["utterances_processed"] += 1
                self._stats["native_commands_exec"] += 1
                self._stats["last_transcript"] = clean_text
                self._stats["last_intent"] = extra_act
                self._stats["last_action_kind"] = "native_voice_event"
            res_ex = {
                "ok": bool(hal_res.get("ok", True)),
                "action_kind": "native_voice_event",
                "intent": extra_act,
                "event_code": ev_code,
                "stay_in_gpt": False,
                "hal": hal_res,
                "transcript": clean_text,
                "route_ms": route_ms,
            }
            self._log_metric("utterance", res_ex)
            return res_ex

        # 0a. Explicit Illustrated Interactive Story voice trigger
        story_hit = None if self._offline_mode else self._story.intercept_voice_text(clean_text)
        if story_hit is not None:
            route_ms = int((time.monotonic() - t_route) * 1000)
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            with self._stats_lock:
                self._stats["utterances_processed"] += 1
                self._stats["local_shortcuts_exec"] += 1
                self._stats["last_transcript"] = clean_text
                self._stats["last_intent"] = "StoryStart"
                self._stats["last_action_kind"] = "local_story"
            res_st = {
                "ok": True,
                "action_kind": "local_story",
                "intent": "StoryStart",
                "story_trigger": story_hit,
                "reply": self._tx(
                    f"Încep o poveste ilustrată despre {story_hit.get('theme', 'Loona')}!",
                    f"I'm starting an illustrated story about {story_hit.get('theme', 'Loona')}!",
                ),
                "stay_in_gpt": False,
                "transcript": clean_text,
                "route_ms": route_ms,
            }
            self._log_metric("utterance", res_st)
            return res_st

        # 0b. Native Music / Radio / Previous-Track / Bare YouTube follow-up voice interception
        music_hit: Optional[Dict[str, Any]] = None
        if not self._offline_mode:
            if time.monotonic() < self._awaiting_music_query_until:
                self._awaiting_music_query_until = 0.0
                if not re.search(r"\b(nu|nimic|gata|opreste|lasa|pa|anuleaza|cancel|stop)\b", folded_u):
                    self._music.play_query(clean_text, trigger="voice")
                    music_hit = {"action": "play_followup", "query": clean_text}
            if music_hit is None and _BARE_YOUTUBE_RE.match(folded_u):
                self._awaiting_music_query_until = time.monotonic() + 20.0
                prompt_msg = self._tx("Ce melodie sau artist vrei să pun de pe YouTube?", "Which song or artist should I play from YouTube?")
                tts_res = self.speak_text(prompt_msg, allow_barge_in=True) if speak_confirm else None
                route_ms = int((time.monotonic() - t_route) * 1000)
                with self._stats_lock:
                    self._stats["utterances_processed"] += 1
                    self._stats["local_shortcuts_exec"] += 1
                    self._stats["last_transcript"] = clean_text
                    self._stats["last_intent"] = "Music:AskQuery"
                    self._stats["last_action_kind"] = "local_music_prompt"
                    self._stats["last_reply"] = prompt_msg
                res_mp = {
                    "ok": True,
                    "action_kind": "local_music_prompt",
                    "intent": "Music:AskQuery",
                    "reply": prompt_msg,
                    "tts": tts_res,
                    "stay_in_gpt": bool(multi_turn),
                    "transcript": clean_text,
                    "route_ms": route_ms,
                }
                self._log_metric("utterance", res_mp)
                return res_mp
        if music_hit is None and self._music.is_active() and _PREV_MUSIC_RE.search(folded_u):
            self._music.play_prev(trigger="voice")
            music_hit = {"action": "play_prev", "query": ""}
        elif music_hit is None and not self._offline_mode:
            music_hit = self._music.intercept_voice_text(clean_text)
        if music_hit is not None:
            route_ms = int((time.monotonic() - t_route) * 1000)
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            with self._stats_lock:
                self._stats["utterances_processed"] += 1
                self._stats["local_shortcuts_exec"] += 1
                self._stats["last_transcript"] = clean_text
                self._stats["last_intent"] = f"Music:{music_hit.get('action')}"
                self._stats["last_action_kind"] = "local_music"
            res_mu = {
                "ok": True,
                "action_kind": "local_music",
                "intent": f"Music:{music_hit.get('action')}",
                "music": music_hit,
                "music_status": self._music.status(),
                "stay_in_gpt": False,
                "transcript": clean_text,
                "route_ms": route_ms,
            }
            self._log_metric("utterance", res_mu)
            return res_mu

        # 0c. Native Face & Eye Theme voice commands ("fă ochii turcoaz", "super pisicuțe", "păienjenel / spin", "schimbă ochii")
        _has_eye_kw = bool(re.search(r"\b(ochi|ochii|ochilor|fata|tem[ae]\s+ochi|masca|costum)\b", folded_u))
        _has_kids_hero_kw = bool(
            not re.search(r"\b(poveste|povest\w*|basm|deseneaz\w*|canta|melodie)\b", folded_u)
            and re.search(
                r"\b(super\s*pisic\w*|superkitt\w*|paienjenel|paianjen|poianjen\w*|poiangen\w*|poian\s*gen\w*|spidey|spider\w*|ghost\s*spider)\b",
                folded_u,
            )
        )
        if _has_kids_hero_kw or (
            _has_eye_kw and re.search(
                r"\b(fa|schimba|pune|seteaza|random|aleator|surpriza|turcoaz|albastr|cyan|rosu|rosii|crimson|eroic|violet|mov|roz|sakura|verde|smarald|auriu|galben|solar|curcubeu|aurora|cyber|kawaii|anime|vulpe|pisic\w*|kitty|fox|pixel|arcade|retro|spin|supererou|clasic|original|normal)\b",
                folded_u,
            )
        ):
            try:
                is_rand = bool(re.search(r"\b(random|aleator|surpriza|altii|alta\s+culoare)\b", folded_u))
                upd: Dict[str, Any] = {}
                if re.search(r"\b(turcoaz|cyan|albastr)\b", folded_u):
                    upd["palette"] = "turquoise"
                elif re.search(r"\b(rosu|rosii|crimson|eroic)\b", folded_u):
                    upd["palette"] = "crimson"
                elif re.search(r"\b(violet|mov|purpuriu)\b", folded_u):
                    upd["palette"] = "violet"
                elif re.search(r"\b(roz|sakura|pink)\b", folded_u):
                    upd["palette"] = "sakura"
                elif re.search(r"\b(verde|verzi|smarald|emerald)\b", folded_u):
                    upd["palette"] = "emerald"
                elif re.search(r"\b(auriu|aurii|galben|solar)\b", folded_u):
                    upd["palette"] = "solar"
                elif re.search(r"\b(curcubeu|aurora|rainbow|colorati)\b", folded_u):
                    upd["palette"] = "rainbow"
                elif re.search(r"\b(original|clasic|normal)\b", folded_u):
                    upd["pack"] = "classic"
                    upd["palette"] = "original"

                if re.search(r"\b(super\s*pisic\w*|superkitt\w*|pisic\w*|kitty)\b", folded_u):
                    upd["pack"] = "super_kitty"
                    if "palette" not in upd:
                        upd["palette"] = "solar"
                elif re.search(r"\b(ghost\s*spider)\b", folded_u):
                    upd["pack"] = "spider_hero"
                    if "palette" not in upd:
                        upd["palette"] = "violet"
                elif re.search(r"\b(spin)\b", folded_u):
                    upd["pack"] = "spider_hero"
                    if "palette" not in upd:
                        upd["palette"] = "turquoise"
                elif re.search(r"\b(paienjenel|paianjen|poianjen\w*|poiangen\w*|poian\s*gen\w*|spidey|spider\w*|supererou)\b", folded_u):
                    upd["pack"] = "spider_hero"
                    if "palette" not in upd:
                        upd["palette"] = "crimson"
                elif re.search(r"\b(cyber|visor|robot|futuristic)\b", folded_u):
                    upd["pack"] = "cyber_visor"
                elif re.search(r"\b(kawaii|anime|stelute|stele)\b", folded_u):
                    upd["pack"] = "kawaii_star"
                elif re.search(r"\b(vulpe|fox|felin)\b", folded_u):
                    upd["pack"] = "neon_fox"
                elif re.search(r"\b(pixel|arcade|retro|matrice)\b", folded_u):
                    upd["pack"] = "pixel_arcade"

                if is_rand or not upd:
                    th_rep = self._hald.randomize_face_theme(keep_locked=False)
                    msg_th = self._tx("Gata, mi-am schimbat ochii cu o surpriză nouă!", "Ta-da, new eyes!")
                else:
                    th_rep = self._hald.set_face_theme(**upd)
                    if upd.get("pack") == "super_kitty":
                        msg_th = self._tx("Miau! Sunt o Super Pisicuță gata de aventură!", "Meow! I'm a Super Kitty, ready for adventure!")
                    elif upd.get("pack") == "spider_hero":
                        if upd.get("palette") == "turquoise":
                            msg_th = self._tx("Bzzzt! Mod Spin electric activat! Hai la joacă!", "Bzzzt! Electric Spin mode is on! Let's play!")
                        elif upd.get("palette") == "violet":
                            msg_th = self._tx("Mod Ghost Spider activat! Arăt super tare!", "Ghost Spider mode is on! I look so cool!")
                        else:
                            msg_th = self._tx("Țâșnesc pânzele! Mod Păienjenel activat!", "Webs away! Little Spider mode is on!")
                    else:
                        msg_th = self._tx("Gata, mi-am schimbat aspectul ochilor! Cum arăt?", "Done, my eyes look different now! How do I look?")
                tts_res = self.speak_text(msg_th, allow_barge_in=True) if speak_confirm else None
                self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
                route_ms = int((time.monotonic() - t_route) * 1000)
                with self._stats_lock:
                    self._stats["utterances_processed"] += 1
                    self._stats["local_shortcuts_exec"] += 1
                    self._stats["last_transcript"] = clean_text
                    self._stats["last_intent"] = "FaceTheme"
                    self._stats["last_action_kind"] = "local_face_theme"
                    self._stats["last_reply"] = msg_th
                res_ft = {
                    "ok": bool(th_rep.get("ok", True)),
                    "action_kind": "local_face_theme",
                    "intent": "FaceTheme",
                    "reply": msg_th,
                    "theme": th_rep.get("theme"),
                    "tts": tts_res,
                    "stay_in_gpt": False,
                    "transcript": clean_text,
                    "route_ms": route_ms,
                }
                self._log_metric("utterance", res_ft)
                return res_ft
            except Exception as exc:
                self._logger.warn("intentd.theme", f"Voice face theme failed: {exc}")

        # 0d. Native Spatial SLAM & Room Navigation voice commands
        sp_hit = self._try_handle_spatial_utterance(clean_text, folded_u)
        if sp_hit is not None:
            route_ms = int((time.monotonic() - t_route) * 1000)
            sp_reply = str(sp_hit.get("reply") or "")
            sp_intent = str(sp_hit.get("intent") or "spatial")
            sp_act_type = str((sp_hit.get("action") or {}).get("type") or "")
            started_motion = sp_act_type in (
                "learning_start",
                "learning_additive",
                "navigate_room",
                "navigate_landmark",
                "patrol",
                "relocalize",
            )
            tts_res = self.speak_text(sp_reply, allow_barge_in=True) if (speak_confirm and sp_reply) else None
            if not started_motion:
                self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            with self._stats_lock:
                self._stats["utterances_processed"] += 1
                self._stats["local_shortcuts_exec"] += 1
                self._stats["last_transcript"] = clean_text
                self._stats["last_intent"] = f"Spatial:{sp_intent}"
                self._stats["last_action_kind"] = "local_spatial"
                self._stats["last_reply"] = sp_reply
            res_sp = {
                "ok": True,
                "action_kind": "local_spatial",
                "intent": f"Spatial:{sp_intent}",
                "reply": sp_reply,
                "spatial": sp_hit,
                "tts": tts_res,
                "stay_in_gpt": False,
                "transcript": clean_text,
                "route_ms": route_ms,
            }
            self._log_metric("utterance", res_sp)
            return res_sp

        res_intent = self._intent_engine.resolve_intent(clean_text)
        data = res_intent.get("data") or {}
        intent_name = str(data.get("intent") or "").strip()
        conf = float(data.get("dis") or 0.0)

        agent_decision: Optional[Dict[str, str]] = None
        if not intent_name:
            try:
                ar = self._intent_engine.route_agent_intent(
                    {"messages": [{"role": "user", "content": clean_text}]}
                )
                content = str(((ar.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
                if content:
                    agent_decision = json.loads(content)
            except Exception as exc:
                self._logger.warn("intentd.route", f"route_agent_intent failed: {exc}")
                agent_decision = None

        action = self._mapper.map_intent(clean_text, intent_name, conf, agent_decision)
        route_ms = int((time.monotonic() - t_route) * 1000)

        self._logger.info(
            "intentd.route",
            f"text='{clean_text[:80]}' -> kind={action.kind} intent={action.intent_name} "
            f"ev={action.event_code} conf={action.confidence:.2f} route={route_ms}ms",
        )

        with self._stats_lock:
            self._stats["utterances_processed"] += 1
            self._stats["last_transcript"] = clean_text
            self._stats["last_intent"] = action.intent_name
            self._stats["last_action_kind"] = action.kind

        result: Dict[str, Any]
        if action.kind == "exit_gpt":
            st = self._hald.state_snapshot()
            if st.mode_id == MODE_GPT:
                hal_res = self._hald.inject_event(EV_VC_GPT_QUIT)
                if not hal_res.get("handled"):
                    hal_res = self._hald.switch_mode(MODE_GROUND)
            else:
                hal_res = self._hald.switch_mode(MODE_GROUND)
            result = {
                "ok": bool(hal_res.get("ok", True)),
                "action_kind": "exit_gpt",
                "intent": "EndGPT",
                "stay_in_gpt": False,
                "hal": hal_res,
            }
        elif action.kind == "poweroff":
            if self.allow_poweroff:
                hal_res = self._exec_native_voice_event(action.event_code)
                result = {"ok": bool(hal_res.get("ok", True)), "action_kind": "poweroff", "hal": hal_res}
            else:
                msg = self._tx(
                    "Pentru siguranță, oprirea prin voce este dezactivată. Poți folosi butonul de alimentare.",
                    "To be safe, I can't be switched off by voice. Please use the power button.",
                )
                tts_res = self.speak_text(msg, allow_barge_in=True) if speak_confirm else None
                if self._hald.state_snapshot().mode_id == MODE_VOICE:
                    try:
                        self._hald.switch_mode(MODE_GROUND)
                    except Exception:
                        pass
                result = {"ok": True, "action_kind": "poweroff_blocked", "reply": msg, "tts": tts_res}
        elif action.kind == "local_vision":
            result = self.look_with_camera(
                prompt=clean_text,
                take_photo_only=bool(action.params.get("take_photo_only", False)),
                speak=speak_confirm,
            )
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
        elif action.kind == "local_live_start":
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            if self._offline_mode:
                msg = self._tx(
                    "Modul Gemini Live necesită internet și este dezactivat în modul 100% Offline.",
                    "Gemini Live requires internet and is disabled in 100% Offline Mode.",
                )
                if speak_confirm:
                    self.speak_text(msg, allow_barge_in=True)
                result = {"ok": False, "action_kind": "local_live_start", "err": "offline_mode_active", "reply": msg, "stay_in_gpt": False}
            else:
                try:
                    if self._parrot.is_active:
                        self._parrot.stop(reason="live_start", play_chime=False)
                    self.unload_idle_models(reason="live_voice_start")
                    lv = self._live_voice.start()
                    result = {"ok": True, "action_kind": "local_live_start", "intent": "LiveStart", "live": lv.get("live"), "stay_in_gpt": False}
                except Exception as exc:
                    msg = self._tx(f"Nu am putut porni modul Live: {exc}", f"I couldn't start the live conversation: {exc}")
                    if speak_confirm:
                        self.speak_text(msg, allow_barge_in=True)
                    result = {"ok": False, "action_kind": "local_live_start", "err": str(exc), "reply": msg, "stay_in_gpt": False}
        elif action.kind == "local_live_stop":
            lv = self._live_voice.stop(reason="voice")
            result = {"ok": True, "action_kind": "local_live_stop", "intent": "LiveStop", "live": lv.get("live"), "stay_in_gpt": False}
        elif action.kind == "local_parrot_start":
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            req_style = action.params.get("style")
            eff_style = str(req_style or self._parrot.style or "squeaky")
            msg = self._tmsg(
                "parrot_started",
                ro="Mod papagal activat! Spune ceva și repet! Când vrei să mă opresc, spune gata sau oprește papagalul.",
                en="Parrot mode is on! Say something and I'll repeat it! Say stop whenever you're done.",
            )
            intro_pcm: Optional[bytes] = None
            if speak_confirm:
                try:
                    clean_intro, _ = clean_for_speech(msg)
                    raw_pcm, _meta = self._synthesize(clean_intro)
                    if raw_pcm:
                        intro_pcm = transform_squeaky_voice(raw_pcm, sample_rate=16000, style=eff_style) or None
                except Exception:
                    intro_pcm = None
            try:
                pr = self._parrot.start(style=req_style, play_chime=(intro_pcm is None), intro_pcm=intro_pcm)
                with self._stats_lock:
                    self._stats["local_shortcuts_exec"] += 1
                    self._stats["last_reply"] = msg
                result = {
                    "ok": True,
                    "action_kind": "local_parrot_start",
                    "intent": "ParrotStart",
                    "reply": msg,
                    "parrot": pr.get("parrot"),
                    "stay_in_gpt": False,
                }
            except Exception as exc:
                err_msg = self._tx(
                    f"Nu am putut porni modul papagal: {exc}",
                    f"I couldn't start parrot mode: {exc}",
                )
                if speak_confirm:
                    self.speak_text(err_msg, allow_barge_in=True)
                result = {
                    "ok": False,
                    "action_kind": "local_parrot_start",
                    "intent": "ParrotStart",
                    "err": str(exc),
                    "reply": err_msg,
                    "stay_in_gpt": False,
                }
        elif action.kind == "local_parrot_stop":
            pr = self._parrot.stop(reason="voice", play_chime=False)
            msg = self._tmsg(
                "parrot_stopped",
                ro="Am oprit modul papagal!",
                en="Parrot mode is off!",
            )
            tts_res = self.speak_text(msg, allow_barge_in=True) if speak_confirm else None
            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt_mode)
            with self._stats_lock:
                self._stats["local_shortcuts_exec"] += 1
                self._stats["last_reply"] = msg
            result = {
                "ok": True,
                "action_kind": "local_parrot_stop",
                "intent": "ParrotStop",
                "reply": msg,
                "parrot": pr.get("parrot"),
                "tts": tts_res,
                "stay_in_gpt": False,
            }
        elif action.kind.startswith("local_"):
            result = self._handle_local_shortcut(action, speak_confirm=speak_confirm)
        elif action.kind == "native_voice_event":
            hal_res = self._exec_native_voice_event(action.event_code)
            self._memory.add_turn("action", f"{clean_text} -> {action.intent_name} ({action.event_code})", channel="mii_voice")
            with self._stats_lock:
                self._stats["native_commands_exec"] += 1
            result = {
                "ok": bool(hal_res.get("ok", True)),
                "action_kind": "native_voice_event",
                "intent": action.intent_name,
                "event_code": action.event_code,
                "stay_in_gpt": False,
                "hal": hal_res,
            }
        elif not speak_confirm:
            result = self._handle_silent_chat_turn(clean_text)
        else:
            result = self._handle_chat_turn(clean_text, in_gpt_mode=in_gpt_mode, multi_turn=multi_turn)

        result["transcript"] = clean_text
        result["route_ms"] = route_ms
        self._log_metric("utterance", result)
        return result

    # ── Full Voice & Multi-Turn GPT Lifecycle ────────────────────────────────

    def _run_voice_session(self, *, trigger: str) -> None:
        while not self._stop_ev.is_set():
            with self._turn_lock:
                in_gpt = False
                try:
                    if self.wake_settle_ms > 0:
                        if self._session_cancel.wait(timeout=self.wake_settle_ms / 1000.0):
                            pass
                    for turn_idx in range(self.max_gpt_turns):
                        if self._stop_ev.is_set() or self._session_cancel.is_set():
                            break

                        text, cap_meta = self._capture_and_transcribe(
                            max_ms=9500,
                            silence_ms=900 if turn_idx == 0 else 750,
                            start_timeout_ms=6000 if not in_gpt else 6500,
                            min_speech_ms=260 if turn_idx == 0 else 200,
                            echo_tail_ms=0 if turn_idx == 0 else self.echo_tail_ms,
                        )
                        if self._session_cancel.is_set() or self._stop_ev.is_set():
                            break

                        # Auto-retry ONCE on turn 0 if a brief wake-chime bleed (<450ms voiced) gave empty STT!
                        if (
                            not text
                            and turn_idx == 0
                            and cap_meta.get("speech_detected")
                            and int(cap_meta.get("voiced_ms", 0)) < 450
                            and not self.mock_providers
                        ):
                            self._logger.info(
                                "intentd.voice",
                                f"Short wake-tail empty STT (voiced={cap_meta.get('voiced_ms')}ms); re-arming mic once",
                            )
                            try:
                                self._hald.switch_state(STATE_VOICE_STANDBY)
                            except Exception:
                                pass
                            text, cap_meta = self._capture_and_transcribe(
                                max_ms=9500,
                                silence_ms=900,
                                start_timeout_ms=5500,
                                min_speech_ms=260,
                                echo_tail_ms=100,
                            )
                            if self._session_cancel.is_set() or self._stop_ev.is_set():
                                break

                        if not text:
                            self._exit_voice_or_gpt_cleanly(in_gpt=in_gpt)
                            in_gpt = False
                            break

                        det_lang = str(((cap_meta.get("stt_meta") or {}).get("detected_lang")) or "").strip()
                        if det_lang:
                            turn_lang = det_lang
                        elif bool(self._lang_store.get().get("auto_detect_speech")):
                            turn_lang = text_lang(
                                text,
                                default=self._lang_store.default_language,
                                allowed=self._lang_store.enabled_languages(),
                            )
                        else:
                            turn_lang = self._lang_store.default_language

                        with self._replying_in(turn_lang):
                            res = self.process_utterance(
                                text,
                                in_gpt_mode=in_gpt,
                                multi_turn=True,
                                speak_confirm=True,
                            )
                        if not res.get("stay_in_gpt"):
                            in_gpt = False
                            break
                        in_gpt = True

                    # Cleanly exit Mode 200 if max_gpt_turns cap was reached without explicit quit
                    if in_gpt and not self._session_cancel.is_set():
                        self._exit_voice_or_gpt_cleanly(in_gpt=True)
                except Exception as exc:
                    self._record_error("voice_session", exc)
                    self._log_metric("voice_session_error", {"trigger": trigger, "err": str(exc)})
                finally:
                    if self._music.is_active():
                        self._music.clear_voice_duck(0.8)

            # Check if a genuine KWS barge-in requested an immediate re-wake!
            with self._session_lock:
                if self._pending_rewake and not self._stop_ev.is_set():
                    self._pending_rewake = False
                    self._session_cancel.clear()
                    with self._stats_lock:
                        self._stats["voice_sessions"] += 1
                    self._logger.info("intentd.voice", "Executing queued KWS re-wake session immediately")
                    continue
                self._end_session_locked()
                self._last_wake_mono = 0.0
                break

    # ── Layer-3 Proactive Autonomous Loop ────────────────────────────────────

    def run_proactive_tick(self, *, force: bool = False) -> Optional[Dict[str, Any]]:
        try:
            self._hald.get_state()
        except Exception as exc:
            self._logger.warn("intentd.proactive", f"get_state failed: {exc}")
            return None
        st = self._hald.state_snapshot()
        self._proactive.set_personality(st.personality % 10)
        with self._session_lock:
            if (
                self._session_active
                or self._live_voice.is_active
                or self._parrot.is_active
                or self._music.is_active()
                or self._macro_runner.is_running
                or self._spatial.mode != "idle"
            ):
                self._proactive.evaluate(
                    mode_id=st.mode_id,
                    battery_pct=st.battery_pct,
                    charge_type=st.charge_type,
                    busy=True,
                    tts_playing=st.tts_playing,
                    capturing=st.capturing,
                    posture=st.posture,
                    force=force,
                )
                return None
            dec = self._proactive.evaluate(
                mode_id=st.mode_id,
                battery_pct=st.battery_pct,
                charge_type=st.charge_type,
                busy=False,
                tts_playing=st.tts_playing,
                capturing=st.capturing,
                posture=st.posture,
                force=force,
            )
            if dec is None:
                return None
            # Reserve execution slot atomically so concurrent KWS/RPC can't collide!
            self._session_active = True
            self._session_cancel.clear()

        try:
            with self._turn_lock:
                if getattr(dec, "action_kind", "voice_event") == "roam_ground":
                    hal_res = self._run_proactive_roam()
                else:
                    hal_res = self._exec_proactive_event(dec.event_code)
                if dec.say_text:
                    self.speak_text(dec.say_text, allow_barge_in=True)
        except Exception as exc:
            self._record_error("proactive_exec", exc)
            return None
        finally:
            with self._session_lock:
                self._end_session_locked()

        with self._stats_lock:
            self._stats["proactive_actions_exec"] += 1

        self._logger.info(
            "intentd.proactive",
            f"Triggered reason={dec.reason} intent={dec.intent_name} ev={dec.event_code}"
            + (f" person={dec.person_name!r}" if getattr(dec, "person_name", "") else "")
            + f" drives={dec.drives}",
        )
        out = {
            "ok": bool(hal_res.get("ok", True)),
            "reason": dec.reason,
            "intent": dec.intent_name,
            "event_code": dec.event_code,
            "person_name": getattr(dec, "person_name", ""),
            "say_text": dec.say_text,
            "drives": dec.drives,
            "hal": hal_res,
        }
        self._log_metric("proactive", out)
        return out

    # ── COCO-80 Local Object Curiosity & Natural Animal-Like Interaction Loop ─

    def _sleep_cancelable(self, sec: float) -> bool:
        """Sleep up to ``sec`` seconds, returning True immediately if cancelled."""
        return self._session_cancel.wait(timeout=max(0.0, float(sec)))

    def _perform_animal_notice_reflex(
        self,
        dec: ObjectReactionDecision,
        origin_mode: int,
        tof_snap: Optional[Dict[str, Any]],
    ) -> None:
        """Lifelike puppy/pet micro-choreography BEFORE playing the animation punchline.

        Uses verified safe servo clamps (waist 340..500, ears 920..1700, wheels <= 190):
          - Asymmetric curious ear perk / playful wiggle / startled perk-up / sleepy droop
          - Smooth head/waist pitch toward the object's vertical frame position (cy)
          - Proportional in-place zero-translation pivot toward horizontal offset (cx)
          - ToF-verified micro-creep forward (curious sniff) OR tiny startled hop-back
        """
        st = dec.stance
        w_target = max(340, min(500, int(dec.look_waist)))
        try:
            # 1. Ear perk + head pitch + warm LED expression (instant animal notice!)
            if st == "startled":
                self._hald.set_leds(100, 100)
                self._hald.set_motors(waist_l=min(500, w_target + 30), waist_r=min(500, w_target + 30), ear_l=1700, ear_r=1700)
                if self._sleep_cancelable(0.14):
                    return
                self._hald.set_leds(20, 20)
                if self._sleep_cancelable(0.08):
                    return
                self._hald.set_leds(100, 100)
            elif st == "playful":
                self._hald.set_leds(100, 35)
                self._hald.set_motors(waist_l=w_target, waist_r=w_target, ear_l=1620, ear_r=940)
                if self._sleep_cancelable(0.14):
                    return
                self._hald.set_leds(35, 100)
                self._hald.set_motors(ear_l=940, ear_r=1620)
                if self._sleep_cancelable(0.14):
                    return
                self._hald.set_leds(95, 95)
            elif st == "affection":
                self._hald.set_leds(75, 75)
                self._hald.set_motors(waist_l=w_target, waist_r=max(340, w_target - 25), ear_l=1460, ear_r=1080)
                if self._sleep_cancelable(0.18):
                    return
            elif st == "sleepy":
                self._hald.set_leds(40, 40)
                self._hald.set_motors(waist_l=355, waist_r=355, ear_l=980, ear_r=980)
                if self._sleep_cancelable(0.20):
                    return
            else:
                # "curious": classic puppy asymmetric ear tilt!
                self._hald.set_leds(95, 30)
                self._hald.set_motors(waist_l=w_target, waist_r=w_target, ear_l=1580, ear_r=1020)
                if self._sleep_cancelable(0.15):
                    return
                self._hald.set_leds(30, 95)
                self._hald.set_motors(ear_l=1040, ear_r=1560)
                if self._sleep_cancelable(0.14):
                    return
                self._hald.set_leds(85, 85)

            if self._session_cancel.is_set():
                return

            # 2. Proportional strictly in-place pivot toward off-center object (MODE_GROUND only, ToF-safe)
            clear_mm = tof_front_clearance_mm(tof_snap)
            if origin_mode == MODE_GROUND and abs(dec.turn_err) >= 0.12 and (clear_mm is None or clear_mm >= 180):
                mag = min(0.45, abs(dec.turn_err))
                spd = int(135 + mag * 110)  # 148..185 (gentle, natural pet turn)
                dur = 0.12 + mag * 0.45     # 0.17..0.32s proportional to angle offset
                wl = -spd if dec.turn_err < 0 else spd
                wr = -wl
                try:
                    self._hald.set_motors(wheel_l=wl, wheel_r=wr)
                    self._sleep_cancelable(dur)
                finally:
                    try:
                        self._hald.set_motors(wheel_l=0, wheel_r=0)
                    except Exception:
                        pass

            if self._session_cancel.is_set():
                return

            # 3. Distance-aware micro-step (ONLY when ToF confirmed clear!)
            if origin_mode == MODE_GROUND and dec.step_mode == "creep":
                # Gentle 3-4 cm curious lean-in sniff (only when ToF front clearance >= 500 mm!)
                try:
                    self._hald.set_motors(wheel_l=115, wheel_r=115)
                    self._sleep_cancelable(0.22)
                finally:
                    try:
                        self._hald.set_motors(wheel_l=0, wheel_r=0)
                    except Exception:
                        pass
            elif origin_mode == MODE_GROUND and dec.step_mode == "recoil":
                # Cute tiny startled step back (~3 cm)
                try:
                    self._hald.set_motors(wheel_l=-125, wheel_r=-125)
                    self._sleep_cancelable(0.18)
                finally:
                    try:
                        self._hald.set_motors(wheel_l=0, wheel_r=0)
                    except Exception:
                        pass
        except Exception:
            try:
                self._hald.set_motors(wheel_l=0, wheel_r=0)
            except Exception:
                pass

    def _play_prebaked_pcm(self, pcm: bytes) -> Dict[str, Any]:
        """Play pre-synthesized 16 kHz mono PCM over JACK with instant barge-in support."""
        if not pcm or self._session_cancel.is_set():
            return {"ok": False, "cancelled": True}
        rep = self._hald.play_audio_pcm(
            pcm,
            sample_rate=16000,
            clear=True,
            cancel_ev=self._session_cancel,
        )
        if not rep.get("ok"):
            return {"ok": False, "err": rep.get("err", "play_audio_failed")}
        seq = int(rep.get("seq", 0))
        est_sec = max(1.8, (len(pcm) / 32000.0) + 3.0)
        done_ev = self._hald.wait_for_event_seq(
            "audio_done",
            seq,
            timeout=est_sec,
            cancel_ev=self._session_cancel,
        )
        interrupted = False
        if done_ev is None and self._session_cancel.is_set():
            interrupted = True
            try:
                self._hald.stop_audio()
            except Exception:
                pass
        return {"ok": True, "interrupted": interrupted, "bytes": len(pcm)}

    def _execute_object_reaction(
        self,
        dec: ObjectReactionDecision,
        st: Any,
        tof_snap: Optional[Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Natural pet sequence: curious stare + ear/waist/turn reflex -> direct animation -> optional zero-lag quip."""
        hal_res: Dict[str, Any] = {"ok": True}
        tts_res: Optional[Dict[str, Any]] = None
        origin_mode = int(st.mode_id)
        paused_in_face = False

        # Start pre-synthesizing optional short Romanian quip in background right away (0 ms added lag!)
        tts_box: Dict[str, Any] = {"pcm": b""}
        tts_thr: Optional[threading.Thread] = None
        if dec.quip_ro:
            def _synth_bg() -> None:
                try:
                    clean_txt, _ = clean_for_speech(dec.quip_ro)
                    if clean_txt and not self._session_cancel.is_set():
                        pcm, _meta = self._synthesize(clean_txt)
                        tts_box["pcm"] = pcm or b""
                except Exception as exc:
                    self._logger.warn("intentd.objects", f"Background quip TTS failed: {exc}")
            tts_thr = threading.Thread(target=_synth_bg, name="intent-obj-tts", daemon=True)
            tts_thr.start()

        try:
            # 1. Pause GROUND roam smoothly using state 211 (F_stare_at_1 wide curious eyes — ZERO listening flash!)
            if origin_mode == MODE_GROUND:
                self._hald.switch_state(211)
                paused_in_face = True

            # 2. Lifelike puppy notice reflex (ears, head tilt, proportional pivot, ToF-safe creep/recoil)
            self._perform_animal_notice_reflex(dec, origin_mode, tof_snap)

            if self._session_cancel.is_set():
                if paused_in_face:
                    self._hald.switch_mode(MODE_GROUND, face_cooldown_ms=45000)
                return {"ok": True, "cancelled": True}

            # 3. Direct material.db state switch (ZERO Mode 4 listening-face flash!)
            hal_res = self._hald.switch_state(dec.direct_state_id)
            if not hal_res.get("ok") and dec.event_code > 0:
                hal_res = self._exec_proactive_event(dec.event_code)

            # 4. If an occasional quip was selected, wait cleanly for the pet animation to finish, then speak!
            if tts_thr is not None and not self._session_cancel.is_set():
                anim_deadline = time.monotonic() + 4.4
                # Wait at least 1.0s so the animation starts & plays, then detect exit from direct_state_id
                self._sleep_cancelable(1.0)
                while not self._session_cancel.is_set() and time.monotonic() < anim_deadline:
                    cur_st = self._hald.state_snapshot()
                    if cur_st.state_id != dec.direct_state_id:
                        break
                    self._sleep_cancelable(0.12)
                tts_thr.join(timeout=2.5)
                if tts_box["pcm"] and not self._session_cancel.is_set():
                    tts_res = self._play_prebaked_pcm(tts_box["pcm"])

            # 5. Gently restore normal roaming with face cooldown so Loona keeps exploring the room!
            if not self._session_cancel.is_set() and origin_mode == MODE_GROUND and dec.direct_state_id >= 2000:
                # Mode 2 states exit into 2101 (find owner) -> Mode 1; only nudge if still stuck in 211 after quip
                if tts_thr is not None:
                    cur_st = self._hald.state_snapshot()
                    if cur_st.mode_id == MODE_FACE and cur_st.state_id in (211, 2101):
                        self._hald.switch_mode(MODE_GROUND, face_cooldown_ms=60000)

            return {"ok": bool(hal_res.get("ok", True)), "hal": hal_res, "tts": tts_res}
        except Exception as exc:
            self._record_error("object_reaction_exec", exc)
            try:
                self._hald.set_motors(wheel_l=0, wheel_r=0)
            except Exception:
                pass
            if paused_in_face:
                try:
                    self._hald.switch_mode(MODE_GROUND, face_cooldown_ms=45000)
                except Exception:
                    pass
            return {"ok": False, "err": str(exc)}

    def _spawn_obstacle_inspect(self, settle_sec: float = 0.90) -> bool:
        """Debounced event-driven YOLO look right when Loona pauses at a small floor obstacle (shoe/toy/sock/cable)."""
        if self._stop_ev.is_set() or not self._obj_curiosity.cfg.enabled or not self._yolo_worker.is_available():
            return False
        now = time.monotonic()
        with self._obstacle_inspect_lock:
            if self._obstacle_inspect_active or (now - self._last_obstacle_inspect_mono) < 4.5:
                return False
            self._obstacle_inspect_active = True
            self._last_obstacle_inspect_mono = now

        def _worker() -> None:
            try:
                if settle_sec > 0 and self._stop_ev.wait(timeout=settle_sec):
                    return
                self.run_object_curiosity_tick(force=False, react=True, obstacle_triggered=True)
            except Exception as exc:
                self._record_error("obstacle_inspect", exc)
            finally:
                with self._obstacle_inspect_lock:
                    self._obstacle_inspect_active = False

        threading.Thread(target=_worker, name="intent-obstacle-inspect", daemon=True).start()
        return True

    def run_object_curiosity_tick(
        self,
        *,
        force: bool = False,
        react: bool = True,
        obstacle_triggered: bool = False,
        mock_detections: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Capture one frame, run local floor/household YOLO26n, feed all loops, and react naturally if novel.

        ``force`` always looks; when a reaction is not safe (charging, held, asleep, busy) she looks without reacting.
        ``obstacle_triggered`` fires right after ``EV_MINI_OBSTACLE`` so Loona inspects what stopped her on the floor.
        """
        if not obstacle_triggered:
            if not self._obj_curiosity.should_scan(force=force):
                self._yolo_worker.unload_if_idle(idle_sec=300.0)
                return None
        elif not self._obj_curiosity.cfg.enabled:
            return None
        if mock_detections is None and not self._yolo_worker.is_available():
            return None

        try:
            self._hald.get_state()
        except Exception as exc:
            self._logger.warn("intentd.objects", f"get_state failed: {exc}")
            return None
        st = self._hald.state_snapshot()

        if st.mode_id in (MODE_SLEEP, MODE_CHARGE_FG, MODE_LOW_BATTERY, MODE_POWEROFF) or st.charge_type > 0:
            if not force:
                self._yolo_worker.unload_if_idle(idle_sec=30.0)  # not at once: somebody may be watching the boxes
                return None

        with self._session_lock:
            busy = bool(
                self._session_active
                or self._live_voice.is_active
                or self._parrot.is_active
                or self._music.is_active()
                or self._spatial.mode != "idle"
            )

        safe_ok, _block_reason = self._proactive.is_safe_for_object_curiosity(
            mode_id=st.mode_id,
            state_id=st.state_id,
            battery_pct=st.battery_pct,
            charge_type=st.charge_type,
            busy=busy,
            tts_playing=st.tts_playing,
            capturing=st.capturing,
            posture=st.posture,
            face_idle_sec=self._obj_curiosity.cfg.face_idle_sec,
            min_battery_pct=self._obj_curiosity.cfg.min_battery_pct,
            obstacle_inspect=obstacle_triggered,
            force=force,
        )
        if not safe_ok and not force:
            return None

        tof_snap = self._tof_or_none()
        if mock_detections is not None:
            scan_res: Dict[str, Any] = {
                "ok": True,
                "infer_ms": 1.0,
                "total_ms": 1.0,
                "luma": 120.0,
                "edge": 20.0,
                "dark": False,
                "blur": False,
                "detections": list(mock_detections),
            }
        else:
            shot = self._scan_camera()
            if shot is None:
                return None
            scan_res = shot

        dec: Optional[ObjectReactionDecision] = None
        with self._session_lock:
            still_busy = bool(
                self._session_active
                or self._live_voice.is_active
                or self._parrot.is_active
                or self._music.is_active()
                or self._spatial.mode != "idle"
            )
            can_react = bool(react and safe_ok and not still_busy)
            dec = self._obj_curiosity.ingest_scan(
                scan_res,
                tof_snap=tof_snap,
                allow_react=can_react,
                force_react=bool(force and can_react),
                obstacle_triggered=obstacle_triggered,
                lang=self._reply_lang(),
            )
            # Feed filtered sightings into Layer-3 proactive drives when curiosity didn't react directly
            if (
                dec is None
                and self._obj_curiosity.cfg.enabled
                and scan_res.get("ok")
                and not scan_res.get("dark")
                and not scan_res.get("blur")
            ):
                self._proactive.observe_scene(self._obj_curiosity.snapshot().get("last_detections") or [])
            if dec is None:
                return None
            self._session_active = True
            self._session_cancel.clear()

        try:
            with self._turn_lock:
                exec_res = self._execute_object_reaction(dec, st, tof_snap)
        finally:
            with self._session_lock:
                self._end_session_locked()

        self._proactive.note_object_interaction()
        with self._stats_lock:
            self._stats["object_reactions_exec"] += 1

        self._logger.info(
            "intentd.objects",
            f"Pet reaction: {dec.label} ({dec.ro_name}, conf={dec.conf:.2f}, dist={dec.distance_mm}mm) "
            f"-> {dec.intent_name} (st={dec.direct_state_id}, stance={dec.stance}, step={dec.step_mode}) "
            f"quip='{dec.quip_ro[:48]}'",
        )
        out = {
            "ok": bool(exec_res.get("ok", True)),
            "label": dec.label,
            "ro_name": dec.ro_name,
            "conf": round(dec.conf, 3),
            "distance_mm": dec.distance_mm,
            "intent": dec.intent_name,
            "direct_state_id": dec.direct_state_id,
            "event_code": dec.event_code,
            "stance": dec.stance,
            "step_mode": dec.step_mode,
            "quip_ro": dec.quip_ro,
            "turn_err": dec.turn_err,
            "exec": exec_res,
        }
        self._log_metric("object_reaction", out)
        return out

    def _proactive_loop(self) -> None:
        tick = max(1.0, float(self._proactive.cfg.tick_sec))
        last_theme_music: Optional[bool] = None
        last_theme_live: Optional[bool] = None
        last_reconnects = 0
        while not self._stop_ev.wait(timeout=tick):
            try:
                cur_m = bool(self._music.is_active())
                cur_l = bool(self._live_voice.is_active or self._parrot.is_active)
                reconnects = self._hald.state_snapshot().reconnects  # a restarted loona-hald has forgotten both
                if cur_m != last_theme_music or cur_l != last_theme_live or reconnects != last_reconnects:
                    try:
                        self._hald.set_face_theme(music_playing=cur_m, live_active=cur_l)
                        last_reconnects = reconnects
                        last_theme_music = cur_m
                        last_theme_live = cur_l
                    except Exception:
                        pass
                # 1. Auto-unload local STT/TTS after 10 minutes without voice to keep RAM headroom high. YOLO has its own
                #    clock: curiosity uses it every few seconds just when nobody talks, and would reload it each time.
                now_m = time.monotonic()
                if (now_m - max(self._last_stt_mono, self._last_tts_mono)) >= 600.0:
                    self.unload_idle_models(reason="idle_10m", yolo_idle_sec=300.0)
                # 2. Check for interesting COCO-80 household objects first!
                obj_res = self.run_object_curiosity_tick(force=False)
                # 3. Only evaluate generic idle tricks if no object reaction fired this tick
                if obj_res is None:
                    self.run_proactive_tick(force=False)
            except Exception as exc:
                self._record_error("proactive_loop", exc)

    # ── Local Control Unix Socket Server (/tmp/loona_intentd.sock) ───────────

    def _start_ctl_server(self) -> None:
        if not self.ctl_socket:
            return
        if os.path.exists(self.ctl_socket):
            # Probe before unlinking so we never hijack another live intentd instance
            probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                probe.settimeout(0.3)
                probe.connect(self.ctl_socket)
                probe.close()
                raise RuntimeError(f"Live process already listening on {self.ctl_socket}")
            except OSError:
                try:
                    probe.close()
                except OSError:
                    pass
                try:
                    os.unlink(self.ctl_socket)
                except OSError:
                    pass
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        srv.bind(self.ctl_socket)
        os.chmod(self.ctl_socket, 0o660)
        srv.listen(16)
        srv.settimeout(0.5)
        self._ctl_sock = srv
        self._ctl_thread = threading.Thread(target=self._ctl_accept_loop, name="intent-ctl", daemon=True)
        self._ctl_thread.start()

    def _stop_ctl_server(self) -> None:
        s = self._ctl_sock
        self._ctl_sock = None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass
        if self._ctl_thread is not None and self._ctl_thread.is_alive():
            self._ctl_thread.join(timeout=1.5)
        if self.ctl_socket:
            try:
                os.unlink(self.ctl_socket)
            except OSError:
                pass

    def _ctl_accept_loop(self) -> None:
        while not self._stop_ev.is_set() and self._ctl_sock is not None:
            try:
                conn, _ = self._ctl_sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            if not self._ctl_sem.acquire(blocking=False):
                try:
                    conn.close()
                except OSError:
                    pass
                continue
            t = threading.Thread(target=self._handle_ctl_client, args=(conn,), daemon=True)
            t.start()

    def _handle_ctl_client(self, conn: socket.socket) -> None:
        try:
            conn.settimeout(35.0)
            buf = bytearray()
            while not self._stop_ev.is_set():
                chunk = conn.recv(16384)
                if not chunk:
                    break
                buf.extend(chunk)
                if len(buf) > 12 * 1024 * 1024:
                    conn.sendall(b'{"ok":false,"err":"line_too_large"}\n')
                    break
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    raw = bytes(buf[:nl]).decode("utf-8", "replace").strip()
                    del buf[: nl + 1]
                    if not raw:
                        continue
                    rep = self._dispatch_ctl_rpc(raw)
                    conn.sendall((json.dumps(rep, ensure_ascii=False) + "\n").encode("utf-8"))
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass
            self._ctl_sem.release()

    def _dispatch_ctl_rpc(self, raw: str) -> Dict[str, Any]:
        req_id: Any = 0
        try:
            req = json.loads(raw)
            if not isinstance(req, dict):
                return {"ok": False, "err": "invalid_json"}
            req_id = req.get("id", 0)
            cmd = str(req.get("cmd", "")).strip()

            if cmd == "ping":
                return {"id": req_id, "ok": True, "pong": True}

            if cmd == "status":
                try:
                    self._hald.get_state()
                    self._hald.audio_status()
                except Exception as exc:
                    self._logger.warn("intentd.ctl", f"status hald refresh failed: {exc}")
                st = self._hald.state_snapshot()
                with self._stats_lock:
                    st_copy = dict(self._stats)
                with self._session_lock:
                    sess_act = self._session_active
                return {
                    "id": req_id,
                    "ok": True,
                    "hald_connected": st.connected,
                    "hald_reconnects": st.reconnects,
                    "session_active": sess_act,
                    "log_dir": str(self.log_dir),
                    "hald_state": {
                        "mode_id": st.mode_id,
                        "state_id": st.state_id,
                        "rsp_id": st.rsp_id,
                        "rsp_name": st.rsp_name,
                        "battery_pct": st.battery_pct,
                        "charge_type": st.charge_type,
                        "posture": st.posture,
                        "has_mic": st.has_mic,
                        "tts_playing": st.tts_playing,
                        "capturing": st.capturing,
                        "sample_rate": st.sample_rate,
                    },
                    "proactive": self._proactive.snapshot(),
                    "family": self._family.snapshot(),
                    "objects": self._obj_curiosity.snapshot(self._yolo_worker.status()),
                    "ai": self.get_ai_config(),
                    "language": self._lang_store.get(),
                    "offline_mode": bool(self._offline_mode),
                    "tts": self.get_tts_status(),
                    "music": self._music.status(),
                    "live": self._live_voice.status(),
                    "parrot": self._parrot.status(),
                    "macros": self._macro_runner.status(),
                    "spatial": self._spatial_compact_status(),
                    "stats": st_copy,
                }

            if cmd == "utterance":
                text = str(req.get("text", "")).strip()
                if not text:
                    return {"id": req_id, "ok": False, "err": "missing_text"}
                multi_turn = bool(req.get("multi_turn", False))
                speak_confirm = bool(req.get("speak_confirm", req.get("speak", True)))
                # Cancel any in-flight voice session and serialize cleanly under _turn_lock
                self._session_cancel.set()
                self._hald.wake_waiters()
                with self._turn_lock:
                    with self._session_lock:
                        self._session_active = True
                        self._session_cancel.clear()
                    try:
                        st = self._hald.state_snapshot()
                        with self._replying_in(self._asked_lang(req, text)):
                            res = self.process_utterance(
                                text,
                                in_gpt_mode=(st.mode_id == MODE_GPT),
                                multi_turn=multi_turn,
                                speak_confirm=speak_confirm,
                            )
                    finally:
                        with self._session_lock:
                            self._end_session_locked()
                res["id"] = req_id
                return res

            if cmd == "say":
                text = str(req.get("text", "")).strip()
                if not text:
                    return {"id": req_id, "ok": False, "err": "missing_text"}
                self._session_cancel.set()
                self._hald.wake_waiters()
                with self._turn_lock:
                    with self._session_lock:
                        self._session_active = True
                        self._session_cancel.clear()
                    try:
                        res = self.speak_text(text, allow_barge_in=True, lang=self._asked_lang(req, text))
                    finally:
                        with self._session_lock:
                            self._end_session_locked()
                res["id"] = req_id
                return res

            if cmd == "play_event":  # a button in the app: played like a spoken request, without opening the microphone
                self._proactive.on_voice_interaction()
                return {"id": req_id, **self._exec_native_voice_event(int(req.get("event_code") or 0))}

            if cmd == "proactive_tick":
                force = bool(req.get("force", False))
                res = self.run_proactive_tick(force=force)
                return {
                    "id": req_id,
                    "ok": True,
                    "triggered": res is not None,
                    "decision": res,
                    "proactive": self._proactive.snapshot(),
                }

            if cmd == "proactive_config":
                if "enabled" in req:
                    self._proactive.set_enabled(bool(req["enabled"]))
                    self._save_ai_settings()
                if "greet_family_by_name" in req:
                    self._proactive.set_greet_family_by_name(bool(req["greet_family_by_name"]))
                    self._save_ai_settings()
                return {"id": req_id, "ok": True, "proactive": self._proactive.snapshot()}

            if cmd == "reload_faces":
                self._family.reload(force=True)
                return {"id": req_id, "ok": True, "family": self._family.snapshot()}

            if cmd == "greet_face":
                self._family.reload(force=False)
                member: Optional[Dict[str, Any]] = None
                if "uid" in req and str(req.get("uid", "")).strip().isdigit():
                    member = self._family.lookup_uid(int(str(req["uid"]).strip()))
                custom_name = " ".join(str(req.get("name") or "").split()).strip()[:40]
                if member is None and custom_name:
                    member = {"uid": -1, "name": custom_name, "role": "Friend", "role_index": 4, "role_ro": "Prieten", "role_en": "Friend"}
                elif member is not None and custom_name and not member.get("name"):
                    member["name"] = custom_name
                lang = str(req.get("lang") or self._reply_lang() or "ro")
                greet_txt = FamilyDirectory.greeting_text(member, lang=lang)
                with self._turn_lock:
                    with self._session_lock:
                        self._session_active = True
                        self._session_cancel.clear()
                    try:
                        hal_res = self._exec_native_voice_event(47014)
                        tts_res = self.speak_text(greet_txt, allow_barge_in=True, lang=lang)
                    finally:
                        with self._session_lock:
                            self._end_session_locked()
                return {
                    "id": req_id,
                    "ok": True,
                    "person": FamilyDirectory.display_name(member, lang=lang),
                    "text": greet_txt,
                    "hal": hal_res,
                    "tts": tts_res,
                }

            if cmd == "objects_status":
                return {"id": req_id, "ok": True, "objects": self._obj_curiosity.snapshot(self._yolo_worker.status())}

            if cmd == "objects_config":
                self._obj_curiosity.update_config(
                    enabled=req.get("enabled") if "enabled" in req else None,
                    voice_mode=req.get("voice_mode") if "voice_mode" in req else None,
                    voice_enabled=req.get("voice_enabled") if "voice_enabled" in req else None,
                    reaction_interval_sec=req.get("reaction_interval_sec") if "reaction_interval_sec" in req else None,
                    scan_interval_sec=req.get("scan_interval_sec") if "scan_interval_sec" in req else None,
                    min_conf=req.get("min_conf") if "min_conf" in req else None,
                )
                self._save_ai_settings()
                return {"id": req_id, "ok": True, "objects": self._obj_curiosity.snapshot(self._yolo_worker.status())}

            if cmd == "objects_boxes":
                return {"id": req_id, **self.object_boxes()}

            if cmd == "objects_scan":
                want_react = bool(req.get("react", True))
                want_force = bool(req.get("force", True))
                mock_dets = req.get("mock_detections") if self.mock_providers else None
                looks_before = self._obj_curiosity.looks_count
                res = self.run_object_curiosity_tick(
                    force=want_force,
                    react=want_react,
                    mock_detections=mock_dets,
                )
                return {
                    "id": req_id,
                    "ok": True,
                    "looked": self._obj_curiosity.looks_count != looks_before,
                    "reacted": res is not None,
                    "reaction": res,
                    "objects": self._obj_curiosity.snapshot(self._yolo_worker.status()),
                }

            if cmd == "get_memory":
                return {"id": req_id, "ok": True, "memory": self._memory.summary()}

            if cmd == "add_note":
                note = str(req.get("note", "")).strip()
                if not note:
                    return {"id": req_id, "ok": False, "err": "missing_note"}
                item = self._memory.add_note(note, category=str(req.get("category", "family")))
                return {"id": req_id, "ok": True, "note": item, "memory": self._memory.summary()}

            if cmd == "delete_note":
                removed = self._memory.delete_note(
                    index=req.get("index") if "index" in req else None,
                    text=str(req.get("note") or req.get("text") or "") or None,
                )
                return {"id": req_id, "ok": True, "removed": removed, "memory": self._memory.summary()}

            if cmd == "clear_memory":
                clear_notes = bool(req.get("clear_notes", False))
                summary = self._memory.clear(clear_notes=clear_notes)
                return {"id": req_id, "ok": True, "memory": summary}

            if cmd == "cancel":
                self._pending_rewake = False
                self._session_cancel.set()
                self._hald.wake_waiters()
                if self._parrot.is_active:
                    self._parrot.stop(reason="cancel", play_chime=False)
                self._macro_runner.stop(reason="cancel", stay=bool(req.get("stay", False)))
                self._stop_spatial_if_active(release_control=False, reason="cancel")
                try:
                    self._hald.stop_capture()
                    self._hald.stop_audio()
                except Exception as exc:
                    self._logger.warn("intentd.ctl", f"cancel RPC hald stop failed: {exc}")
                with self._session_lock:
                    if not self._session_active and not self._stop_ev.is_set():
                        self._session_cancel.clear()
                return {"id": req_id, "ok": True}

            if cmd == "set_mock_stt" and isinstance(self._stt, MockSTTProvider):
                self._stt.set_next_text(str(req.get("text", "")))
                return {"id": req_id, "ok": True}

            # ── Multilingual Language, TinyASR Model Manager & TH1520 Wake Phrases ──
            if cmd == "get_language":
                return {
                    "id": req_id,
                    "ok": True,
                    "language": self._lang_store.get(),
                    "languages": list_languages(),
                    "stt_models": self._stt_models_summary(),
                }
            if cmd == "set_language":
                try:
                    upd_lang = self._lang_store.update(
                        default_language=(
                            req.get("default_language")
                            if "default_language" in req
                            else req.get("lang")
                        ),
                        secondary_languages=(
                            req.get("secondary_languages") if "secondary_languages" in req else None
                        ),
                        ui_language=(req.get("ui_language") if "ui_language" in req else None),
                        auto_detect_speech=(
                            req.get("auto_detect_speech") if "auto_detect_speech" in req else None
                        ),
                        custom_wake_phrases=(
                            req.get("custom_wake_phrases") if "custom_wake_phrases" in req else None
                        ),
                    )
                except ValueError as exc:
                    return {"id": req_id, "ok": False, "err": str(exc)}
                applied = self._apply_language_settings(upd_lang)
                return {
                    "id": req_id,
                    "ok": True,
                    "language": upd_lang,
                    "wake_applied": applied,
                }
            if cmd == "stt_models_status":
                lang_snap = self._lang_store.get()
                models_list = self._stt_models_summary()
                active_mid = ""
                for _m in models_list:
                    if isinstance(_m, dict) and _m.get("active"):
                        active_mid = str(_m.get("id") or "")
                        break
                return {
                    "id": req_id,
                    "ok": True,
                    "language": self._lang_store.default_language,
                    "default_language": self._lang_store.default_language,
                    "auto_detect_speech": bool(lang_snap.get("auto_detect_speech", False)),
                    "active_model": active_mid,
                    "models": models_list,
                    "tinylid": self._tinylid_status(),
                }
            if cmd == "stt_model_download":
                if self._offline_mode:
                    return {"id": req_id, "ok": False, "err": "offline_mode_active"}
                mid = str(req.get("model_id") or "").strip()
                if not mid:
                    return {"id": req_id, "ok": False, "err": "missing_model_id"}
                want_async = bool(req.get("async", False))
                mgr = (
                    getattr(self._local_stt, "manager", None)
                    if self._local_stt is not None
                    else None
                ) or self._stt_model_mgr
                if want_async and mgr is not None:
                    try:
                        entry = mgr._catalog_entry(mid)
                        if entry.get("bundled") and not entry.get("url"):
                            return {"id": req_id, "ok": False, "err": f"Bundled model {mid!r} does not need download"}
                    except Exception as exc:
                        return {"id": req_id, "ok": False, "err": str(exc)}
                    # Already installed? Refresh active language and return immediately
                    existing = mgr.find_installed(mid)
                    if existing is not None and existing.is_file():
                        if self._local_stt is not None and hasattr(self._local_stt, "set_language"):
                            try:
                                self._local_stt.set_language(self._lang_store.default_language, auto_unload=True)
                            except Exception:
                                pass
                        return {
                            "id": req_id,
                            "ok": True,
                            "model_id": mid,
                            "installed": True,
                            "downloading": False,
                            "models": self._stt_models_summary(),
                            "tinylid": self._tinylid_status(),
                        }
                    def _bg_dl(target_mid: str = mid) -> None:
                        try:
                            if self._local_stt is not None and hasattr(self._local_stt, "download_model"):
                                self._local_stt.download_model(target_mid)
                            else:
                                mgr.download_model(target_mid)
                        except Exception as exc:
                            self._logger.warn("intentd.stt", f"Async TinyASR download failed ({target_mid}): {exc}")

                    threading.Thread(target=_bg_dl, name=f"tinyasr-dl-{mid}", daemon=True).start()
                    time.sleep(0.05)  # allow manager lock to flip downloading=True before returning snapshot
                    return {
                        "id": req_id,
                        "ok": True,
                        "model_id": mid,
                        "downloading": True,
                        "models": self._stt_models_summary(),
                        "tinylid": self._tinylid_status(),
                    }
                try:
                    if self._local_stt is not None and hasattr(self._local_stt, "download_model"):
                        dl_res = self._local_stt.download_model(mid)
                    elif self._stt_model_mgr is not None:
                        dest = self._stt_model_mgr.download_model(mid)
                        dl_res = {"ok": True, "model_id": mid, "filename": dest.name, "path": str(dest), "installed": dest.is_file()}
                    else:
                        return {"id": req_id, "ok": False, "err": "stt_manager_unavailable"}
                except Exception as exc:
                    return {"id": req_id, "ok": False, "err": str(exc)}
                dl_res["id"] = req_id
                dl_res["models"] = self._stt_models_summary()
                dl_res["tinylid"] = self._tinylid_status()
                return dl_res
            if cmd == "stt_model_delete":
                mid = str(req.get("model_id") or "").strip()
                if not mid:
                    return {"id": req_id, "ok": False, "err": "missing_model_id"}
                try:
                    if self._local_stt is not None and hasattr(self._local_stt, "delete_model"):
                        del_res = self._local_stt.delete_model(mid)
                    elif self._stt_model_mgr is not None:
                        removed = self._stt_model_mgr.delete_model(mid)
                        del_res = {"ok": True, "model_id": mid, "deleted": bool(removed)}
                    else:
                        return {"id": req_id, "ok": False, "err": "stt_manager_unavailable"}
                except Exception as exc:
                    return {"id": req_id, "ok": False, "err": str(exc)}
                del_res["id"] = req_id
                del_res["models"] = self._stt_models_summary()
                del_res["tinylid"] = self._tinylid_status()
                return del_res
            if cmd == "set_wake_phrases":
                preview_txt = str(req.get("preview_text") or "").strip()
                if preview_txt:
                    ph = text_to_th1520_phonemes(preview_txt)
                    ok_ph, norm_or_err = validate_phonemes(ph)
                    return {
                        "id": req_id,
                        "ok": True,
                        "preview_text": preview_txt,
                        "phonemes": norm_or_err if ok_ph else ph,
                        "valid": ok_ph,
                        "error": "" if ok_ph else norm_or_err,
                    }
                raw_custom = (
                    req.get("custom_wake_phrases")
                    if "custom_wake_phrases" in req
                    else req.get("phrases")
                )
                if raw_custom is None or not isinstance(raw_custom, list):
                    return {"id": req_id, "ok": False, "err": "missing_custom_wake_phrases"}
                validated: List[Dict[str, Any]] = []
                for item in raw_custom[:6]:
                    if not isinstance(item, dict):
                        continue
                    label = str(item.get("label") or "").strip()[:40]
                    raw_ph = str(item.get("phonemes") or "").strip()
                    if not raw_ph and label:
                        raw_ph = text_to_th1520_phonemes(label)
                    ok_ph, norm_or_err = validate_phonemes(raw_ph)
                    if not ok_ph:
                        return {"id": req_id, "ok": False, "err": f"invalid_wake_phrase ({label or raw_ph}): {norm_or_err}"}
                    validated.append(
                        {
                            "label": label or norm_or_err,
                            "phonemes": norm_or_err,
                            "thresh_offset": max(-0.15, min(0.15, float(item.get("thresh_offset", -0.05) or -0.05))),
                            "major": int(item.get("major", 1) or 1),
                        }
                    )
                upd_lang = self._lang_store.update(custom_wake_phrases=validated)
                wake_list = list(upd_lang.get("wake_phrases") or [])
                thresh_val = float(req["thresh"]) if req.get("thresh") is not None else None
                applied = self._push_wake_phrases_to_hald(wake_list, thresh=thresh_val)
                return {
                    "id": req_id,
                    "ok": True,
                    "language": upd_lang,
                    "phrases": wake_list,
                    "wake_phrases": wake_list,
                    "custom_wake_phrases": list(upd_lang.get("custom_wake_phrases") or []),
                    "applied": applied,
                }

            # ── AI Backend (Gemini / Ollama) + Offline/Vacation Mode + OOM Unload ──
            if cmd == "get_ai_config":
                return {"id": req_id, "ok": True, "ai": self.get_ai_config()}
            if cmd == "set_ai_config":
                return {"id": req_id, "ok": True, "ai": self.set_ai_config(req)}
            if cmd == "set_offline_mode":
                out_off = self.set_offline_mode(bool(req.get("enabled", False)))
                out_off["id"] = req_id
                return out_off
            if cmd == "unload_idle_models":
                out_ul = self.unload_idle_models(
                    force=bool(req.get("force", False)),
                    reason=str(req.get("reason") or "rpc"),
                )
                out_ul["id"] = req_id
                return out_ul

            # ── Choreography / Macro Studio ──
            if cmd == "macros_list":
                return {
                    "id": req_id,
                    "ok": True,
                    "macros": self._macro_store.list_macros(),
                    "runner": self._macro_runner.status(),
                }
            if cmd == "macros_compose":
                return {**self.compose_macro(req), "id": req_id}
            if cmd == "macros_save":
                raw_m = req.get("macro") if isinstance(req.get("macro"), dict) else req
                try:
                    _, notes = choreography.check_macro(raw_m)
                    saved_m = self._macro_store.save(raw_m)
                except ValueError as exc:
                    return {"id": req_id, "ok": False, "err": str(exc)}
                return {
                    "id": req_id,
                    "ok": True,
                    "macro": saved_m,
                    "notes": notes,
                    "macros": self._macro_store.list_macros(),
                }
            if cmd == "macros_delete":
                mid = str(req.get("macro_id") or req.get("target_id") or "").strip()
                ok_d = self._macro_store.delete(mid)
                return {
                    "id": req_id,
                    "ok": ok_d,
                    "macros": self._macro_store.list_macros(),
                }
            if cmd == "macros_run":
                macro_obj = req.get("macro") if isinstance(req.get("macro"), dict) else None
                if macro_obj is None:
                    mid = str(req.get("macro_id") or req.get("target_id") or "").strip()
                    macro_obj = self._macro_store.get(mid)
                if macro_obj is None:
                    return {"id": req_id, "ok": False, "err": "macro_not_found"}
                self._stop_spatial_if_active(release_control=True, reason="macros_run")
                try:
                    if self._music.is_active():
                        self._music.stop(reason="macros_run")
                    if self._live_voice.is_active:
                        self._live_voice.stop(reason="macros_run", play_chime=False)
                    if self._parrot.is_active:
                        self._parrot.stop(reason="macros_run", play_chime=False)
                except Exception:
                    pass
                try:
                    st_r = self._macro_runner.start(macro_obj, blocking=bool(req.get("blocking", False)))
                except ValueError as exc:
                    return {"id": req_id, "ok": False, "err": str(exc)}
                return {"id": req_id, "ok": True, "runner": st_r}
            if cmd == "macros_stop":
                st_r = self._macro_runner.stop(reason=str(req.get("reason") or "rpc"), stay=bool(req.get("stay", False)))
                return {"id": req_id, "ok": True, "runner": st_r}

            # ── Live-Switchable TTS (ElevenLabs Cloud vs Local Supertonic 3) ──
            if cmd == "tts_status":
                return {"id": req_id, "ok": True, "tts": self.get_tts_status()}
            if cmd == "tts_config":
                return {"id": req_id, "ok": True, "tts": self.update_tts_config(req)}
            if cmd == "tts_preload":
                return {"id": req_id, "ok": True, "tts": self.preload_local_tts()}
            if cmd == "tts_unload":
                return {"id": req_id, "ok": True, "tts": self.unload_local_tts()}
            if cmd == "tts_benchmark":
                res = self.benchmark_tts(req)
                res["id"] = req_id
                return res

            # ── Music & Radio (single native owner) ──
            if cmd == "music_status":
                return {"id": req_id, "ok": True, "music": self._music.status()}
            if cmd == "music_library":
                return {"id": req_id, "ok": True, "tracks": self._music.library.list_tracks(), "music": self._music.status()}
            if cmd == "music_search":
                if self._offline_mode:
                    return {"id": req_id, "ok": False, "err": "offline_mode_active", "results": []}
                q = str(req.get("query") or "").strip()
                limit = max(1, min(10, int(req.get("limit") or 5)))
                res = self._music.downloader.search_with_confidence(q, limit=limit)
                return {"id": req_id, "ok": True, "results": res}
            if cmd in ("music_play", "music_play_id", "radio_play", "live_start"):
                self._macro_runner.stop(reason=cmd)
                if self._parrot.is_active:
                    self._parrot.stop(reason=cmd, play_chime=False)
                # Music goes on while she maps, navigates or is driven by hand. A conversation does not: then she goes
                # back to her normal behavior, not left standing still in remote-control mode once it is over
                if cmd == "live_start":
                    self._stop_spatial_if_active(release_control=True, reason=cmd)
            if cmd == "music_play":
                q = str(req.get("query") or "").strip()
                if self._offline_mode:
                    q_low = fold_ro(q)
                    hit = None
                    for tr in self._music.library.list_tracks():
                        hay = fold_ro(f"{tr.get('title', '')} {tr.get('artist', '')}")
                        if q_low and q_low in hay:
                            hit = tr
                            break
                    if hit is None:
                        return {"id": req_id, "ok": False, "err": "offline_mode_active", "music": self._music.status()}
                    st = self._music.play_track_id(str(hit["id"]), trigger="web")
                    return {"id": req_id, "ok": True, "music": st}
                st = self._music.play_query(q, force_download=bool(req.get("force_download", False)), trigger="web")
                return {"id": req_id, "ok": True, "music": st}
            if cmd == "music_play_id":
                tid = str(req.get("track_id") or "").strip()
                st = self._music.play_track_id(tid, trigger="web")
                return {"id": req_id, "ok": True, "music": st}
            if cmd == "music_stop":
                r = self._music.stop(reason=str(req.get("reason") or "web"))
                return {"id": req_id, "ok": True, "result": r, "music": self._music.status()}
            if cmd == "music_next":
                st = self._music.play_next(trigger="web")
                return {"id": req_id, "ok": st is not None, "music": st or self._music.status()}
            if cmd == "music_prev":
                st = self._music.play_prev(trigger="web")
                return {"id": req_id, "ok": st is not None, "music": st or self._music.status()}
            if cmd == "music_delete":
                tid = str(req.get("track_id") or "").strip()
                ok = self._music.library.delete(tid)
                return {"id": req_id, "ok": ok, "music": self._music.status()}
            if cmd == "music_config":
                if "now_playing_screen" in req:
                    self._music.dance.configure(now_playing_screen=bool(req["now_playing_screen"]))
                st = self._music.update_config(
                    stop_gestures=req.get("stop_gestures"),
                    gesture_actions=req.get("gesture_actions"),
                    visual_stop_enabled=req.get("visual_stop_enabled"),
                    volume=req.get("volume"),
                    dance_enabled=req.get("dance_enabled"),
                    dance_style=req.get("dance_style"),
                )
                return {"id": req_id, "ok": True, "music": st}
            if cmd == "music_upload":
                tpath = str(req.get("temp_path") or "").strip()
                if not tpath.startswith("/tmp/") or ".." in tpath or not pathlib.Path(tpath).is_file():
                    return {"id": req_id, "ok": False, "err": "invalid_temp_path"}
                raw_b = pathlib.Path(tpath).read_bytes()
                try:
                    pathlib.Path(tpath).unlink()
                except OSError:
                    pass
                out = self._music.upload_track(
                    raw_b,
                    str(req.get("filename") or "upload.mp3"),
                    title=str(req.get("title") or ""),
                    artist=str(req.get("artist") or ""),
                    play_now=bool(req.get("play_now", False)),
                )
                out["id"] = req_id
                out["music"] = self._music.status()
                return out
            if cmd == "radio_presets":
                rl = resolve_lang_code(req.get("lang") or self._lang_store.default_language, default=self._lang_store.default_language)
                return {"id": req_id, "ok": True, "presets": list_radio_presets(lang=rl)}
            if cmd == "radio_search":
                if self._offline_mode:
                    return {"id": req_id, "ok": False, "err": "offline_mode_active", "stations": []}
                q = str(req.get("query") or "").strip()
                rl = resolve_lang_code(req.get("lang") or self._lang_store.default_language, default=self._lang_store.default_language)
                return {
                    "id": req_id,
                    "ok": True,
                    "stations": search_radio_browser(q, country=get_language(rl).country, limit=int(req.get("limit") or 12)),
                }
            if cmd == "radio_play":
                if self._offline_mode:
                    return {"id": req_id, "ok": False, "err": "offline_mode_active", "music": self._music.status()}
                raw_st = str(req.get("station") or req.get("url") or "").strip()
                if not raw_st:
                    rl_def = self._lang_store.default_language
                    presets_def = list_radio_presets(lang=rl_def)
                    raw_st = str(presets_def[0].get("name") or "Radio ZU") if presets_def else "Radio ZU"
                st = self._music.play_radio(raw_st, name=str(req.get("name") or ""), trigger="web")
                return {"id": req_id, "ok": True, "music": st}

            # ── Native Gemini Live Voice ──
            if cmd == "live_status":
                return {"id": req_id, "ok": True, "live": self._live_voice.status()}
            if cmd == "live_start":
                if self._offline_mode:
                    return {"id": req_id, "ok": False, "err": "offline_mode_active", "live": self._live_voice.status()}
                self.unload_idle_models(reason="live_voice_start")
                res = self._live_voice.start(
                    voice=req.get("voice"),
                    echo_mode=req.get("echo_mode"),
                    model=req.get("model"),
                    greeting=bool(req.get("greeting", True)),
                    ws_url_override=(req.get("ws_url_override") if self.mock_providers else None),
                )
                res["id"] = req_id
                return res
            if cmd == "live_stop":
                res = self._live_voice.stop(reason=str(req.get("reason") or "web"))
                res["id"] = req_id
                return res
            if cmd == "live_mute":
                res = self._live_voice.set_muted(bool(req.get("muted", False)))
                res["id"] = req_id
                return res
            if cmd == "live_interrupt":
                res = self._live_voice.interrupt()
                res["id"] = req_id
                return res
            if cmd == "live_text":
                res = self._live_voice.send_text(str(req.get("text") or ""))
                res["id"] = req_id
                return res
            if cmd == "live_send_camera":
                res = self._live_voice.send_camera_frame(str(req.get("prompt") or ""))
                res["id"] = req_id
                return res
            if cmd == "live_config":
                st = self._live_voice.update_config(
                    voice=req.get("voice"),
                    echo_mode=req.get("echo_mode"),
                    model=req.get("model"),
                    silence_ms=req.get("silence_ms"),
                )
                return {"id": req_id, "ok": True, "live": st}

            # ── Native Parrot / Papagal Mode (100% Local Squeaky Kids' Repeat) ──
            if cmd == "parrot_status":
                return {"id": req_id, "ok": True, "parrot": self._parrot.status()}
            if cmd == "parrot_start":
                with self._session_lock:
                    self._pending_rewake = False
                    if self._session_active:
                        self._session_cancel.set()
                self._hald.wake_waiters()
                res = self._parrot.start(
                    style=req.get("style"),
                    pitch=req.get("pitch"),
                    play_chime=bool(req.get("play_chime", True)),
                )
                res["id"] = req_id
                return res
            if cmd == "parrot_stop":
                res = self._parrot.stop(
                    reason=str(req.get("reason") or "web"),
                    play_chime=bool(req.get("play_chime", True)),
                )
                res["id"] = req_id
                return res
            if cmd == "parrot_config":
                st = self._parrot.update_config(
                    style=req.get("style"),
                    pitch=req.get("pitch"),
                )
                return {"id": req_id, "ok": True, "parrot": st}

            # ── Camera Vision ("Ce vezi?") & Gallery ──
            if cmd == "vision_look":
                with self._replying_in(self._asked_lang(req, req.get("prompt"))):
                    res = self.look_with_camera(
                        prompt=str(req.get("prompt") or ""),
                        take_photo_only=bool(req.get("take_photo_only", False)),
                        speak=bool(req.get("speak", True)),
                        save_gallery=bool(req.get("save_gallery", True)),
                    )
                res["id"] = req_id
                return res
            if cmd == "gallery_list":
                return {
                    "id": req_id,
                    "ok": True,
                    "gallery_dir": str(self._gallery_dir),
                    "items": self.list_gallery(limit=int(req.get("limit") or 60)),
                }
            if cmd == "gallery_delete":
                ok = self.delete_gallery_image(str(req.get("file") or ""))
                return {"id": req_id, "ok": ok}

            # ── Interactive Illustrated Stories ──
            if cmd == "stories_list":
                return {"id": req_id, "ok": True, "stories": self._story.list_stories()}
            if cmd == "stories_get":
                st = self._story.get_story(str(req.get("story_id") or ""))
                return {"id": req_id, "ok": st is not None, "story": st}
            if cmd == "stories_start":
                if self._story_needs_cloud():
                    return {"id": req_id, "ok": False, "err": "offline_mode_active"}
                st = self._story.start_story(
                    str(req.get("theme") or ""),
                    hero=str(req.get("hero") or ""),
                    age=int(req.get("age") or 7),
                    max_chapters=int(req.get("max_chapters") or 4),
                    speak=bool(req.get("speak", True)),
                    show_on_screen=bool(req.get("show_on_screen", True)),
                    lang=self._asked_lang(req, req.get("theme")),
                )
                return {"id": req_id, "ok": True, "story": st}
            if cmd == "stories_continue":
                if self._story_needs_cloud():
                    return {"id": req_id, "ok": False, "err": "offline_mode_active"}
                st = self._story.continue_story(
                    str(req.get("story_id") or ""),
                    str(req.get("choice") or ""),
                    speak=bool(req.get("speak", True)),
                    show_on_screen=bool(req.get("show_on_screen", True)),
                )
                return {"id": req_id, "ok": True, "story": st}
            if cmd == "stories_read":
                r = self._story.read_chapter(
                    str(req.get("story_id") or ""),
                    req.get("chapter_num"),
                    show_on_screen=bool(req.get("show_on_screen", True)),
                )
                r["id"] = req_id
                return r
            if cmd == "stories_delete":
                ok = self._story.delete_story(str(req.get("story_id") or ""))
                return {"id": req_id, "ok": ok}

            # ── Native Full-Stack 2D/3D SLAM & Room Navigation ──
            if cmd.startswith("spatial_"):
                out = self._dispatch_spatial_ctl(cmd, req)
                out["id"] = req_id
                return out

            return {"id": req_id, "ok": False, "err": f"unknown_cmd: {cmd}"}
        except Exception as exc:
            self._record_error("ctl_rpc", exc)
            return {"id": req_id, "ok": False, "err": str(exc)}


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="loona-intentd: Autonomous Voice & Proactive Intent Loop")
    ap.add_argument("--hald-socket", default="/tmp/loona_hald.sock", help="loona-hald Unix socket")
    ap.add_argument("--perc-socket", default="/tmp/loona_perceptiond.sock", help="loona-perceptiond Unix socket")
    ap.add_argument("--ctl-socket", default="/tmp/loona_intentd.sock", help="Control Unix socket")
    ap.add_argument("--config", default=None, help="Path to config.robot.json")
    ap.add_argument("--secrets", default=None, help="Path to secrets.env")
    ap.add_argument("--memory-path", default=None, help="Path to conversation_memory.json")
    ap.add_argument("--face-cfg", default="/userdata/MII/config/face_call_cfg", help="Path to face_call_cfg")
    ap.add_argument("--state-dir", default=None, help="Override state/music/gallery directory")
    ap.add_argument("--spatial-state-dir", default=None, help="Override spatial SLAM maps/recordings directory")
    ap.add_argument("--log-dir", default=None, help="2-day rotating log directory")
    ap.add_argument("--metrics-log", default=None, help="Override metrics JSONL path")
    ap.add_argument("--mock-providers", action="store_true", help="Offline deterministic mock STT/LLM/TTS/Weather")
    ap.add_argument("--mock-stt-text", default="Salut Loona, cum te simți azi?", help="Default mock STT transcript")
    ap.add_argument("--no-proactive", action="store_true", help="Disable Layer-3 proactive autonomous impulses")
    ap.add_argument("--proactive-interval", type=float, default=55.0, help="Min seconds between proactive actions")
    ap.add_argument("--proactive-tick", type=float, default=5.0, help="Proactive evaluator tick seconds")
    ap.add_argument("--proactive-voice", action="store_true", help="Allow brief proactive Romanian voice greetings")
    ap.add_argument("--no-objects", action="store_true", help="Disable local COCO-80 object curiosity loop")
    ap.add_argument("--object-voice-mode", choices=["animal", "rare", "chatty"], default="rare", help="Object reaction voice style")
    ap.add_argument("--no-object-voice", action="store_true", help="Shortcut for --object-voice-mode animal")
    ap.add_argument("--yolo-worker", default=None, help="Path to native C++ yolo_worker binary")
    ap.add_argument("--yolo-model", default=None, help="Path to YOLO ONNX model (floor or COCO-80)")
    ap.add_argument("--yolo-labels", default=None, help="Optional labels.txt path for custom YOLO model")
    ap.add_argument("--allow-poweroff", action="store_true", help="Allow voice PowerOff command")
    ap.add_argument("--wake-settle-ms", type=int, default=700, help="Delay after KWS before mic capture")
    ap.add_argument("--echo-tail-ms", type=int, default=200, help="Delay after TTS before follow-up capture")
    ap.add_argument("--rms-thresh", type=int, default=450, help="Mic VAD RMS threshold")
    ap.add_argument("--text-cmd", default=None, help="Run a single utterance one-shot and exit")
    args = ap.parse_args(argv)

    stop_flag = threading.Event()

    def _on_sig(_signum: int, _frame: Any) -> None:
        stop_flag.set()

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    pcfg = ProactiveConfig(
        enabled=not args.no_proactive,
        tick_sec=args.proactive_tick,
        min_interval_sec=args.proactive_interval,
        proactive_voice=args.proactive_voice,
    )
    ocfg = ObjectCuriosityConfig(
        enabled=not args.no_objects,
        voice_mode="animal" if args.no_object_voice else args.object_voice_mode,
    )
    daemon = LoonaIntentDaemon(
        hald_socket=args.hald_socket,
        perc_socket=args.perc_socket,
        ctl_socket="" if args.text_cmd else args.ctl_socket,
        config_path=args.config,
        secrets_path=args.secrets,
        memory_path=args.memory_path,
        face_cfg_path=args.face_cfg,
        state_dir=args.state_dir,
        spatial_state_dir=args.spatial_state_dir,
        log_dir=args.log_dir,
        metrics_log=args.metrics_log,
        mock_providers=args.mock_providers,
        mock_stt_text=args.mock_stt_text,
        proactive_cfg=pcfg,
        object_cfg=ocfg,
        yolo_worker_bin=args.yolo_worker,
        yolo_model_path=args.yolo_model,
        yolo_labels_path=args.yolo_labels,
        allow_poweroff=args.allow_poweroff,
        wake_settle_ms=args.wake_settle_ms,
        echo_tail_ms=args.echo_tail_ms,
        capture_rms_thresh=args.rms_thresh,
    )

    if args.text_cmd:
        daemon.start()
        try:
            res = daemon.process_utterance(args.text_cmd, in_gpt_mode=False, multi_turn=False, speak_confirm=True)
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0 if res.get("ok") else 1
        finally:
            daemon.stop()

    daemon.start()
    print(
        f"[intentd] Running ({'MOCK' if args.mock_providers else 'LIVE'}) | "
        f"hald={args.hald_socket} ctl={args.ctl_socket} logs={daemon.log_dir} "
        f"proactive={'on' if pcfg.enabled else 'off'}",
        flush=True,
    )
    try:
        while not stop_flag.is_set():
            stop_flag.wait(timeout=0.5)
    finally:
        print("[intentd] Shutting down cleanly...", flush=True)
        daemon.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
