"""Typed configuration loader for the Loona daemons.

Secrets (API keys) are NEVER stored in config files — only env var names (their values live in ``secrets.env``).
"""
from __future__ import annotations

import copy
import json
import os
import pathlib
from typing import Any, Dict, Optional

PACKAGE_DIR = pathlib.Path(__file__).resolve().parent
PROJECT_DIR = PACKAGE_DIR.parent
DEFAULT_INTENT_DB = PACKAGE_DIR / "data" / "intent.sqlite3"

# On the robot the code is in <home>/app, which every install replaces; settings, state and models stay next to it
ROBOT_HOME = pathlib.Path("/userdata/loona_hal")
HOME_DIR = PROJECT_DIR.parent if PROJECT_DIR.name == "app" else PROJECT_DIR
CONFIG_FILE = HOME_DIR / "config" / "config.robot.json"
SECRETS_FILE = HOME_DIR / "config" / "secrets.env"

DEFAULT_CONFIG: Dict[str, Any] = {
    "state_dir": str(HOME_DIR / "state"),
    "intent_db_path": str(DEFAULT_INTENT_DB),
    # Where the robot lives, for the weather and the conversations; the owner fills it in
    "location": {"city": "", "region": "", "country": "", "lat": None, "lng": None, "timezone": ""},
    "language": {
        "default": "ro",
        "name": "Romanian",
        "force_chat_language": True,
        "force_tts_language": True,
        "tts_language_code": "ro",
        "tts_voice_id": "3z9q8Y7plHbvhDZehEII",
        "stt_language_code": "ron",
    },
    "providers": {
        "chat": {
            "backend": "gemini",  # gemini | ollama | mock
            "gemini_model": "gemini-3.6-flash",
            "gemini_api_key_env": "GEMINI_API_KEY",
            "gemini_thinking_level": "minimal",
            "gemini_thinking_budget": 0,
            "enable_web_search": True,
            "fallback_to_ollama": False,
            "ollama_url": "http://127.0.0.1:11434",
            "ollama_model": "qwen3.5:9b",
            "ollama_think": False,
            "timeout_seconds": 30.0,
        },
        "agent_intent": {
            "backend": "gemini",  # gemini | ollama | heuristic | mock
            "gemini_model": "gemini-3.5-flash-lite",
            "gemini_thinking_level": "minimal",
            "gemini_api_key_env": "GEMINI_API_KEY",
            "ollama_url": "http://127.0.0.1:11434",
            "ollama_model": "qwen3.5:9b",
            "timeout_seconds": 1.8,  # MII_app aborts AgentBase around 2.0s!
        },
        "resolve_intent": {
            "backend": "gemini",  # gemini | ollama | exact | mock
            "gemini_api_key_env": "GEMINI_API_KEY",
            "gemini_embed_model": "gemini-embedding-2",
            "gemini_embed_dim": 384,
            "ollama_url": "http://127.0.0.1:11434",
            "ollama_embed_model": "all-minilm:l6-v2",
            "threshold": 0.89,
            "max_semantic_words": 7,
            "timeout_seconds": 2.0,
            "preindex_on_startup": False,
        },
        "tts": {
            "backend": "elevenlabs",  # elevenlabs | supertonic | macos_say | mock
            "elevenlabs_api_key_env": "ELEVENLABS_API_KEY",
            "elevenlabs_model": "eleven_flash_v2_5",
            "default_voice_id": "3z9q8Y7plHbvhDZehEII",  # Antonia (native Romanian, ~390ms on Flash v2.5)
            "voice_map": {
                "ro-RO": "3z9q8Y7plHbvhDZehEII",
                "ro": "3z9q8Y7plHbvhDZehEII",
                "en-US": "cgSgspJ2msm6clMCkdW9",
                "en-GB": "Xb7hH8MSUJpSbSDYk0k2",
                "default": "3z9q8Y7plHbvhDZehEII",
            },
            "stability": 0.5,
            "similarity_boost": 0.75,
            "speed": 1.0,
            "timeout_seconds": 20.0,
            "fallback_to_cloud": True,
            "supertonic_worker_bin": "",
            "supertonic_model_dir": "",
            "supertonic_voice": "F1",  # F1..F5, M1..M5
            "supertonic_steps": 4,  # 2=fast, 3=balanced, 4=recommended, 5=quality, 8=max
            "supertonic_speed": 1.05,
            "supertonic_threads": 3,
            "supertonic_lang": "ro",
            "supertonic_timeout_seconds": 45.0,
        },
        "stt": {
            "backend": "elevenlabs",  # elevenlabs | gemini | mock
            "elevenlabs_api_key_env": "ELEVENLABS_API_KEY",
            "elevenlabs_model": "scribe_v2",
            "keyterms": [
                "Loona",
                "gata",
                "la revedere",
                "oprește-te",
                "ieși",
                "ieși din chat",
                "închide",
                "ajunge",
                "nu mai vorbim",
                "stop",
                "exit",
                "taci",
                "liniște",
                "vino aici",
                "plimbă-te",
                "dă-te înapoi",
                "întoarce-te",
                "învârte-te",
                "urmează-mă",
                "stai pe loc",
                "aleargă",
                "dansează",
                "cântă",
                "desenează",
                "poveste",
                "spune-mi o poveste",
                "vremea",
                "cum e vremea",
                "cât e ceasul",
                "fă-te mort",
                "bate palma",
                "du-te la încărcat",
                "încărcare",
                "baterie",
                "culcă-te",
                "somn",
                "ce vezi",
                "ce este asta",
                "ce țin în mână",
                "cine sunt",
                "pisică",
                "cățel",
                "câine",
                "lup",
                "dinozaur",
                "rață",
                "broască",
                "găină",
                "vacă",
                "porc",
                "panda",
                "tigru",
                "iepure",
                "coridă",
                "pescuit",
                "minge",
                "volum",
                "luminozitate",
                "caută melodia",
                "caută pe YouTube",
                "pune de pe YouTube",
                "YouTube",
                "pune melodia",
                "pune piesa",
                "redă melodia",
                "oprește muzica",
                "stop muzica",
                "pune radio",
                "oprește radioul",
                "Radio ZU",
                "Kiss FM",
                "Magic FM",
                "Europa FM",
                "Rock FM",
                "Digi FM",
                "Virgin Radio",
                "melodia",
                "piesa",
                "Moș Crăciun",
                "La mulți ani",
            ],
            "fallback_to_gemini": True,
            "gemini_api_key_env": "GEMINI_API_KEY",
            "gemini_model": "gemini-3.5-transcribe",
            "language_code": "ron",  # ISO 639-3 Romanian; empty = auto-detect
            "dedup_cache_seconds": 10.0,
            "timeout_seconds": 15.0,
        },
        "image": {
            "backend": "gemini",  # gemini | mock
            "gemini_api_key_env": "GEMINI_API_KEY",
            "gemini_model": "gemini-3.1-flash-lite-image",
            "max_size": 1024,
            "timeout_seconds": 45.0,
        },
        "weather": {
            "backend": "open_meteo",  # open_meteo | static
            "cache_ttl_seconds": 900,
            "timeout_seconds": 5.0,
            "static": {
                "temp_c": 18.0,
                "condition_text": "Partly cloudy",
                "humidity": 55,
                "wind_kph": 10.0,
            },
        },
    },
    "music": {
        "enabled": True,
        "sources": ["youtube"],
        "yt_dlp_bin": str(ROBOT_HOME / "yt_runtime" / "bin" / "yt-dlp-musl"),
        "query_correction_enabled": True,
        "playback_backend": "auto",  # auto | alsa_loop2jack | afplay | mock
        "alsa_device": "loop2jack",
        "volume": 1.0,
        "max_cache_mb": 300,
        "max_duration_seconds": 600,
        "download_timeout_seconds": 35.0,
        "play_chimes": True,
        "announce_errors": True,
        "visual_stop_enabled": True,
        "stop_gestures": ["fist"],  # fist | thumbs_up | thumbs_down | wave_palm | heart | victory | shush | rock | clap | finger_gun | point_right | point_left
        "gesture_actions": {
            "stop": ["fist"],
            "next": ["point_right"],
            "prev": ["point_left"],
            "vol_up": ["thumbs_up"],
            "vol_down": ["thumbs_down"],
        },
        "dance_enabled": True,
        "dance_style": "gentle",  # off | leds_only | gentle | party
        "gesture_arm_delay_seconds": 2.0,
    },
    "live_voice": {
        "model": "gemini-3.8-live",
        "fallback_model": "gemini-3.1-flash-live-preview",
        "gemini_api_key_env": "GEMINI_API_KEY",
        "voice": "Aoede",
        "echo_mode": "smart",  # smart | full_duplex | strict_half_duplex
        "silence_duration_ms": 550,
        "echo_tail_ms": 180,
        "barge_in_min_rms": 2800,
        "barge_in_ratio": 0.55,
        "idle_timeout_seconds": 600.0,
        "enable_google_search": True,
        "play_chimes": True,
    },
}


def deep_merge(base: Dict[str, Any], override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def resolve_secret(env_name: str) -> str:
    if not env_name:
        return ""
    return os.environ.get(env_name, "").strip()


class LoonaConfig:
    """Validated configuration with derived runtime paths."""

    def __init__(self, raw: Dict[str, Any], source_path: Optional[pathlib.Path] = None, create_dirs: bool = True):
        self.raw = deep_merge(DEFAULT_CONFIG, raw)
        self.source_path = source_path
        self.state_dir = self._resolve(self.raw["state_dir"])
        self.certs_dir = self.state_dir / "certs"
        self.gallery_dir = self.state_dir / "gallery"
        self.music_dir = self.state_dir / "music"
        self.intent_db_path = self._resolve(self.raw["intent_db_path"])
        if create_dirs:
            for d in (self.state_dir, self.gallery_dir, self.music_dir):
                d.mkdir(parents=True, exist_ok=True)

    def _resolve(self, value: Any) -> pathlib.Path:
        """Relative paths count from the config file, or from the project when there is none."""
        p = pathlib.Path(str(value)).expanduser()
        if p.is_absolute():
            return p
        return ((self.source_path.parent if self.source_path else PROJECT_DIR) / p).resolve()

    @property
    def location(self) -> Dict[str, Any]:
        return self.raw["location"]

    @property
    def language(self) -> Dict[str, Any]:
        return self.raw["language"]

    @property
    def music(self) -> Dict[str, Any]:
        return self.raw["music"]

    @property
    def live_voice(self) -> Dict[str, Any]:
        return self.raw["live_voice"]

    @property
    def providers(self) -> Dict[str, Any]:
        return self.raw["providers"]


def load_config(
    path: Optional[str] = None,
    overrides: Optional[Dict[str, Any]] = None,
    create_dirs: bool = True,
) -> LoonaConfig:
    raw: Dict[str, Any] = {}
    src: Optional[pathlib.Path] = None
    if path:
        src = pathlib.Path(path).expanduser().resolve()
        raw = json.loads(src.read_text(encoding="utf-8"))
    if overrides:
        raw = deep_merge(raw, overrides)
    return LoonaConfig(raw, source_path=src, create_dirs=create_dirs)
