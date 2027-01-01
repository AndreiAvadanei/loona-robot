"""Native Full-Duplex Gemini Live Voice Service for ``loona-hald`` (Zero ``arecord``/``aplay``/``:9676``).

Streams real-time bidirectional audio directly over:
  - Mic IN:  ``loona-hald`` dedicated ``mic_stream`` UDS channel (40 ms 16 kHz PCM + live ``rms`` + ``tts_buffered_ms``)
  - Cloud:   Pure-stdlib RFC 6455 WSS (``loona_core.ws_client.WebSocketClient``) -> Gemini Live ``BidiGenerateContent``
  - Spk OUT: Native 24 kHz -> 16 kHz ``audioop.ratecv`` -> ``loona-hald`` JACK TTS ringbuffer (``play_audio_pcm`` / instant ``stop_audio`` barge-in)
  - Tools:   Direct calls onto ``HaldClient``, ``PerceptionClient``, ``MusicService``, ``WeatherProvider``, ``ConversationMemory``
"""
from __future__ import annotations

import array
import base64
import collections
import datetime
import json
import math
import pathlib
import re
import socket
import struct
import threading
import time
import unicodedata
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple

from intent.hald_client import HaldClient, PerceptionClient
from intent.intent_mapper import (
    IntentMapper,
    MODE_DANCE,
    MODE_GROUND,
    STATE_DANCE_SHOW,
    STATE_VOICE_STANDBY,
)
from intent.proactive_loop import personality_prompt
from web.screen_renderer import render_message_card
from loona_core import extra_acts
from loona_core.config import resolve_secret
from loona_core.json_store import save_json
from loona_core.languages import resolve_lang_code
from loona_core.locale_loader import get_locale_pack, language_prompt_label
from loona_core.ws_client import OP_BINARY, OP_TEXT, WebSocketClient, WebSocketError

try:
    import audioop as _audioop  # type: ignore  # C-speed on Python 3.8..3.12 (including Loona!)
except ImportError:
    _audioop = None


LIVE_VOICES: List[Dict[str, str]] = [
    {"id": "Aoede", "label": "Aoede (caldă, feminină)"},
    {"id": "Kore", "label": "Kore (clară, feminină)"},
    {"id": "Leda", "label": "Leda (jucăușă, feminină)"},
    {"id": "Zephyr", "label": "Zephyr (luminoasă, energică)"},
    {"id": "Puck", "label": "Puck (vesel, prietenos)"},
    {"id": "Fenrir", "label": "Fenrir (grav, masculin)"},
]

VALID_ECHO_MODES = ("smart", "full_duplex", "strict_half_duplex")
_RATE_RE = re.compile(r"rate=(\d+)", re.I)

# Direct friendly action aliases -> ("voice_intent", canonical_name) | ("dance", "start"|"stop") | ("stop", "")
_ACTION_MAP: Dict[str, Tuple[str, str]] = {
    "come": ("voice_intent", "ComeForward"),
    "come_here": ("voice_intent", "ComeForward"),
    "come_forward": ("voice_intent", "ComeForward"),
    "vino": ("voice_intent", "ComeForward"),
    "inainte": ("voice_intent", "ComeForward"),
    "forward": ("voice_intent", "ComeForward"),
    "back": ("voice_intent", "BackUp"),
    "back_up": ("voice_intent", "BackUp"),
    "inapoi": ("voice_intent", "BackUp"),
    "left": ("voice_intent", "TurnLeft"),
    "turn_left": ("voice_intent", "TurnLeft"),
    "stanga": ("voice_intent", "TurnLeft"),
    "right": ("voice_intent", "TurnRight"),
    "turn_right": ("voice_intent", "TurnRight"),
    "dreapta": ("voice_intent", "TurnRight"),
    "spin": ("voice_intent", "TurnAround"),
    "turn_around": ("voice_intent", "TurnAround"),
    "pirueta": ("voice_intent", "TurnAround"),
    "follow": ("voice_intent", "Follow"),
    "follow_me": ("voice_intent", "Follow"),
    "urmeaza": ("voice_intent", "Follow"),
    "stop": ("stop", ""),
    "stay": ("voice_intent", "StandStill"),
    "stai": ("voice_intent", "StandStill"),
    "run": ("voice_intent", "Run"),
    "dance": ("dance", "start"),
    "danseaza": ("dance", "start"),
    "stop_dance": ("dance", "stop"),
    "sing": ("voice_intent", "Sing"),
    "canta": ("voice_intent", "Sing"),
    "beatbox": ("voice_intent", "BBOX"),
    "bbox": ("voice_intent", "BBOX"),
    "show": ("voice_intent", "Show"),
    "spectacol": ("voice_intent", "Show"),
    "fist_bump": ("voice_intent", "FistBump"),
    "high_five": ("voice_intent", "FistBump"),
    "palma": ("voice_intent", "FistBump"),
    "play_dead": ("voice_intent", "PlayDead"),
    "toss_coin": ("voice_intent", "TossACoin"),
    "cat": ("voice_intent", "Cat"),
    "pisica": ("voice_intent", "Cat"),
    "dog": ("voice_intent", "Dog"),
    "caine": ("voice_intent", "Dog"),
    "chicken": ("voice_intent", "Chicken"),
    "cow": ("voice_intent", "Cow"),
    "duck": ("voice_intent", "Duck"),
    "frog": ("voice_intent", "Frog"),
    "pig": ("voice_intent", "Pig"),
    "wolf": ("voice_intent", "Wolf"),
    "tiger": ("voice_intent", "Tiger"),
    "panda": ("voice_intent", "Panda"),
    "rabbit": ("voice_intent", "Rabbit"),
    "dinosaur": ("voice_intent", "Dinosaur"),
    "sloth": ("voice_intent", "Sloth"),
    "monkey": ("voice_intent", "TheMonkeyKing"),
    "bullfight": ("voice_intent", "Bullfight"),
    "gameball": ("voice_intent", "Gameball"),
    "laser": ("voice_intent", "LaserChase"),
    "fishing": ("voice_intent", "Fishing"),
    "whack_a_mole": ("voice_intent", "WhackAMole"),
    "shell_game": ("voice_intent", "ShellGame"),
    "charge": ("voice_intent", "GoToCharge"),
    "go_charge": ("voice_intent", "GoToCharge"),
    "sleep": ("voice_intent", "Sleep"),
    "battery": ("voice_intent", "PowerDisplay"),
    "happy": ("voice_intent", "ActCute"),
    "cute": ("voice_intent", "ActCute"),
    "hello": ("voice_intent", "Welcome"),
    "salut": ("voice_intent", "Welcome"),
    "greet": ("voice_intent", "Welcome"),
    "introduce": ("voice_intent", "Introduce"),
}
# Our own songs, scenes and games: SongTwinkle -> "song_twinkle"
_EXTRA_ACTIONS = {re.sub(r"(?<!^)(?=[A-Z])", "_", name).lower(): name for name in extra_acts.EVENTS}
_ACTION_MAP.update({action: ("voice_intent", name) for action, name in _EXTRA_ACTIONS.items()})


def _fold_key(s: str) -> str:
    nfkd = unicodedata.normalize("NFKD", (s or "").strip().lower())
    clean = "".join(c for c in nfkd if unicodedata.category(c) != "Mn")
    return re.sub(r"[\s\-]+", "_", clean).strip("_")


def pcm16_rms(buf: bytes) -> int:
    if not buf or len(buf) < 2:
        return 0
    if len(buf) & 1:
        buf = buf[:-1]
    if _audioop is not None:
        return int(_audioop.rms(buf, 2))
    samples = array.array("h")
    samples.frombytes(buf)
    if not samples:
        return 0
    return int(math.sqrt(sum(x * x for x in samples) / float(len(samples))))


def resample_pcm16_mono(pcm: bytes, src_rate: int, dst_rate: int, state: Any = None) -> Tuple[bytes, Any]:
    if not pcm or src_rate == dst_rate or src_rate <= 0 or dst_rate <= 0:
        return pcm, state
    if len(pcm) & 1:
        pcm = pcm[:-1]
    if not pcm:
        return b"", state
    if _audioop is not None:
        return _audioop.ratecv(pcm, 2, 1, int(src_rate), int(dst_rate), state)
    src = array.array("h")
    src.frombytes(pcm)
    src_len = len(src)
    if src_len == 0:
        return b"", state
    ratio = float(src_rate) / float(dst_rate)
    dst_len = max(1, int(round(src_len / ratio)))
    out = array.array("h", [0]) * dst_len
    max_i = src_len - 1
    for i in range(dst_len):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        s0 = src[idx if idx <= max_i else max_i]
        s1 = src[idx + 1] if idx < max_i else s0
        v = int(s0 + (s1 - s0) * frac)
        out[i] = -32768 if v < -32768 else (32767 if v > 32767 else v)
    return out.tobytes(), state


def build_chime_pcm16(tones: List[Tuple[float, float]], sample_rate: int = 16000, amplitude: int = 3800) -> bytes:
    out = bytearray()
    for freq, dur in tones:
        n = max(1, int(sample_rate * dur))
        fade = max(1, min(n // 4, int(sample_rate * 0.012)))
        chunk = bytearray(n * 2)
        for i in range(n):
            env = 1.0
            if i < fade:
                env = i / float(fade)
            elif i > n - fade:
                env = (n - i) / float(fade)
            val = int(amplitude * env * math.sin(2.0 * math.pi * freq * i / sample_rate))
            struct.pack_into("<h", chunk, i * 2, val)
        out.extend(chunk)
    return bytes(out)


class NativeLiveVoiceService:
    """Real-time Gemini Live full-duplex voice controller integrated natively with ``loona-hald``."""

    def __init__(
        self,
        *,
        cfg: Any,
        hald: HaldClient,
        perception: PerceptionClient,
        mapper: IntentMapper,
        music: Any = None,
        weather: Any = None,
        memory: Any = None,
        story: Any = None,
        family: Any = None,
        scene_context_fn: Optional[Callable[[str], str]] = None,
        mock_mode: bool = False,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
    ):
        self.cfg = cfg
        self.lcfg = dict(getattr(cfg, "live_voice", None) or {})
        self.hald = hald
        self.perception = perception
        self.mapper = mapper
        self.music = music
        self.weather = weather
        self.memory = memory
        self.story = story
        self.family = family
        self._scene_context_fn = scene_context_fn
        self.mock_mode = bool(mock_mode)
        self._log_cb = log_cb

        self._lock = threading.RLock()
        self._active = False
        self._state = "idle"  # idle | connecting | listening | speaking | tool | error
        self._muted = False
        self._session_id = 0
        self._started_at = 0.0
        self._last_activity_mono = 0.0
        self._last_user_speech_end_mono = 0.0
        self._last_latency_ms: Optional[int] = None
        self._turns = 0
        self._user_speaking = False
        self._mic_rms_norm = 0.0
        self._spk_rms_norm = 0.0
        self._last_spk_rms = 0
        self._last_error = ""
        self._end_after_drain = False
        self._stop_ev = threading.Event()
        self._ws: Any = None
        self._mic_sock: Optional[socket.socket] = None
        self._threads: List[threading.Thread] = []
        self._cancelled_tool_ids: Set[str] = set()
        self._last_yt_results: List[Dict[str, Any]] = []
        self._resample_state: Any = None

        self._transcript: Deque[Dict[str, Any]] = collections.deque(maxlen=80)
        self._cur_user_entry: Optional[Dict[str, Any]] = None
        self._cur_bot_entry: Optional[Dict[str, Any]] = None

        # User-tunable settings (persisted in state_dir/live_prefs.json)
        self._prefs_path = pathlib.Path(cfg.state_dir) / "live_prefs.json"
        saved = self._load_prefs()
        self._model = str(saved.get("model") or self.lcfg.get("model") or "gemini-3.8-live")
        self._fallback_model = str(self.lcfg.get("fallback_model") or "gemini-3.1-flash-live-preview")
        self._voice = str(saved.get("voice") or self.lcfg.get("voice") or "Aoede")
        ec = str(saved.get("echo_mode") or self.lcfg.get("echo_mode") or "smart").lower()
        self._echo_mode = ec if ec in VALID_ECHO_MODES else "smart"
        self._silence_ms = int(saved.get("silence_ms") or self.lcfg.get("silence_duration_ms") or 650)
        self._idle_timeout_s = float(self.lcfg.get("idle_timeout_seconds") or 300.0)
        self._echo_tail_ms = int(self.lcfg.get("echo_tail_ms") or 180)
        self._barge_in_min_rms = int(self.lcfg.get("barge_in_min_rms") or 2600)
        self._barge_in_ratio = float(self.lcfg.get("barge_in_ratio") or 0.72)

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(level, "live_voice", msg)
            except Exception:
                pass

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
            with self._lock:
                data = {
                    "model": self._model,
                    "voice": self._voice,
                    "echo_mode": self._echo_mode,
                    "silence_ms": self._silence_ms,
                }
            save_json(self._prefs_path, data)
        except Exception:
            pass

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def status(self) -> Dict[str, Any]:
        with self._lock:
            elapsed = round(time.time() - self._started_at, 1) if self._active and self._started_at else 0.0
            return {
                "active": self._active,
                "state": self._state,
                "muted": self._muted,
                "model": self._model,
                "voice": self._voice,
                "echo_mode": self._echo_mode,
                "silence_ms": self._silence_ms,
                "elapsed_sec": elapsed,
                "turns": self._turns,
                "user_speaking": self._user_speaking,
                "mic_rms": round(self._mic_rms_norm, 3),
                "spk_rms": round(self._spk_rms_norm, 3),
                "last_latency_ms": self._last_latency_ms,
                "last_error": self._last_error,
                "voices": LIVE_VOICES,
                "echo_modes": list(VALID_ECHO_MODES),
                "transcript": list(self._transcript)[-40:],
                "native_hal": True,
            }

    def update_config(
        self,
        *,
        voice: Optional[str] = None,
        echo_mode: Optional[str] = None,
        model: Optional[str] = None,
        silence_ms: Optional[int] = None,
    ) -> Dict[str, Any]:
        valid_voices = {v["id"] for v in LIVE_VOICES}
        with self._lock:
            if voice and str(voice).strip() in valid_voices:
                self._voice = str(voice).strip()
            if echo_mode and str(echo_mode).strip().lower() in VALID_ECHO_MODES:
                self._echo_mode = str(echo_mode).strip().lower()
            if model and str(model).strip():
                self._model = str(model).strip()
            if silence_ms is not None:
                self._silence_ms = max(250, min(1500, int(silence_ms)))
        self._save_prefs()
        return self.status()

    # ── Session Lifecycle ────────────────────────────────────────────────────

    def start(
        self,
        *,
        voice: Optional[str] = None,
        echo_mode: Optional[str] = None,
        model: Optional[str] = None,
        greeting: bool = True,
        ws_url_override: Optional[str] = None,
    ) -> Dict[str, Any]:
        if voice or echo_mode or model:
            self.update_config(voice=voice, echo_mode=echo_mode, model=model)

        already_active = False
        with self._lock:
            already_active = self._active
        if already_active:
            return {"ok": True, "already_active": True, "live": self.status()}

        # Stop any active music playback cleanly before taking over duplex audio
        if self.music is not None and self.music.is_active():
            try:
                self.music.stop(reason="live_voice_start")
            except Exception:
                pass

        # Deterministic offline mock Live session when mock_mode=True and no custom ws_url_override
        if self.mock_mode and not ws_url_override:
            with self._lock:
                self._session_id += 1
                self._active = True
                self._state = "listening"
                self._started_at = time.time()
                self._last_activity_mono = time.monotonic()
                self._turns = 0
                self._muted = False
                self._last_error = ""
                self._transcript.clear()
                self._cur_user_entry = None
                self._cur_bot_entry = None
                self._stop_ev.clear()
                self._append_transcript("assistant", "Hei! Modulul Live nativ este activ — te ascult!", finalize=True)
            self._log("INFO", "Started MOCK native Live Voice session")
            return {"ok": True, "live": self.status()}

        api_key = resolve_secret(str(self.lcfg.get("gemini_api_key_env") or "GEMINI_API_KEY"))
        ws_url = ws_url_override or str(self.lcfg.get("ws_url_override") or "").strip()
        if not ws_url:
            if not api_key:
                raise RuntimeError("Lipsește GEMINI_API_KEY pentru Modul Live")
            ws_url = (
                "wss://generativelanguage.googleapis.com/ws/"
                "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
                f"?key={api_key}"
            )

        with self._lock:
            self._session_id += 1
            sid = self._session_id
            self._active = True
            self._state = "connecting"
            self._started_at = time.time()
            self._last_activity_mono = time.monotonic()
            self._turns = 0
            self._muted = False
            self._last_error = ""
            self._last_latency_ms = None
            self._user_speaking = False
            self._mic_rms_norm = 0.0
            self._spk_rms_norm = 0.0
            self._last_spk_rms = 0
            self._resample_state = None
            self._transcript.clear()
            self._cur_user_entry = None
            self._cur_bot_entry = None
            self._cancelled_tool_ids.clear()
            self._last_yt_results = []
            self._end_after_drain = False
            self._stop_ev.clear()

        # Connect WebSocket & complete Gemini Live setup handshake synchronously
        ws: Any = None
        used_model = self._model
        last_exc: Optional[Exception] = None
        candidates = [self._model]
        if self._fallback_model and self._fallback_model not in candidates:
            candidates.append(self._fallback_model)

        for cand_model in candidates:
            try:
                ws = WebSocketClient(ws_url, connect_timeout=10.0)
                ws.connect()
                ws.send_json(self._build_setup_message(cand_model))
                resp = ws.recv(timeout=10.0)
                if resp is None:
                    raise WebSocketError(f"Gemini Live closed during setup (code={ws.close_code}, reason={ws.close_reason})")
                _, data = resp
                obj = json.loads(data.decode("utf-8", "replace"))
                if "setupComplete" not in obj:
                    raise WebSocketError(f"Unexpected setup response: {list(obj.keys())}")
                used_model = cand_model
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                if ws is not None:
                    ws.close(send_frame=False)
                    ws = None
                continue

        if ws is None:
            with self._lock:
                self._active = False
                self._state = "error"
                self._last_error = str(last_exc or "Conexiunea Gemini Live a eșuat")
            raise RuntimeError(self._last_error)

        with self._lock:
            wanted = self._active and self._session_id == sid
            if wanted:
                self._ws = ws
                self._model = used_model
                self._state = "listening"
        if not wanted:  # stopped while it was connecting
            ws.close(send_frame=False)
            return {"ok": False, "err": "cancelled", "live": self.status()}

        # Play crisp 2-note ready chime directly via hald JACK mixer
        if self.lcfg.get("play_chimes", True):
            try:
                chime = build_chime_pcm16([(587.33, 0.07), (880.0, 0.09)], amplitude=3800)
                self.hald.play_audio_pcm(chime, sample_rate=16000, clear=True)
            except Exception:
                pass

        t_recv = threading.Thread(target=self._ws_recv_loop, args=(sid, ws), name=f"native-live-recv-{sid}", daemon=True)
        t_mic = threading.Thread(target=self._mic_stream_loop, args=(sid, ws), name=f"native-live-mic-{sid}", daemon=True)
        t_watch = threading.Thread(target=self._watchdog_loop, args=(sid,), name=f"native-live-watch-{sid}", daemon=True)
        self._threads = [t_recv, t_mic, t_watch]
        for t in self._threads:
            t.start()

        if greeting:
            has_hist = bool(self.memory and self.memory.recent_turns(limit=1, max_age_seconds=12 * 3600.0))
            lang = self._active_lang()
            if lang == "ro":
                greet_prompt = (
                    "[Sistem: Modul Live a pornit. Ai deja istoricul discuției anterioare în context. "
                    "Salută scurt și cald în română (maxim 6 cuvinte), arătând că ești atent și gata să continuați.]"
                    if has_hist
                    else "[Sistem: Modul Live tocmai a pornit. Salută scurt și jucăuș în română, maxim 5-6 cuvinte, gen «Hei! Te ascult, ce facem?»]"
                )
            else:
                ll = language_prompt_label(lang)
                greet_prompt = (
                    f"[System: Live Mode started. You already have recent conversation history in context. "
                    f"Greet briefly and warmly in {ll} (at most 6 words), ready to continue.]"
                    if has_hist
                    else f"[System: Live Mode just started. Greet briefly and playfully in {ll} (at most 5-6 words).]"
                )
            try:
                ws.send_json(
                    {
                        "clientContent": {
                            "turns": [{"role": "user", "parts": [{"text": greet_prompt}]}],
                            "turnComplete": True,
                        }
                    }
                )
            except Exception:
                pass

        self._log("INFO", f"Started native Gemini Live session model={used_model} voice={self._voice} echo={self._echo_mode}")
        return {"ok": True, "live": self.status()}

    def stop(self, *, reason: str = "manual", play_chime: bool = True) -> Dict[str, Any]:
        with self._lock:
            was_active = self._active
            self._active = False
            self._state = "idle"
            self._user_speaking = False
            self._mic_rms_norm = 0.0
            self._spk_rms_norm = 0.0
            self._stop_ev.set()
            ws = self._ws
            self._ws = None
            msock = self._mic_sock
            self._mic_sock = None
            threads = list(self._threads)
            self._threads = []

        self._flush_pending_memory_turns()

        if msock is not None:
            try:
                msock.sendall(b'{"id":2,"cmd":"stop_mic_stream"}\n')
            except OSError:
                pass
            try:
                msock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                msock.close()
            except OSError:
                pass

        if ws is not None:
            try:
                ws.close(1000, reason[:60])
            except Exception:
                pass

        if was_active:
            try:
                self.hald.stop_audio()
                if play_chime and self.lcfg.get("play_chimes", True) and not self.mock_mode:
                    chime = build_chime_pcm16([(659.25, 0.065), (440.0, 0.09)], amplitude=3400)
                    self.hald.play_audio_pcm(chime, sample_rate=16000, clear=True)
            except Exception:
                pass

        cur = threading.current_thread()
        for t in threads:
            if t is not cur and t.is_alive():
                t.join(timeout=1.0)

        if was_active:
            self._log("INFO", f"Stopped native Gemini Live session (reason={reason})")
        return {"ok": True, "was_active": was_active, "reason": reason, "live": self.status()}

    def interrupt(self) -> Dict[str, Any]:
        try:
            self.hald.stop_audio()
        except Exception:
            pass
        with self._lock:
            if self._active:
                self._state = "listening"
                self._spk_rms_norm = 0.0
        return {"ok": True, "live": self.status()}

    def set_muted(self, muted: bool) -> Dict[str, Any]:
        with self._lock:
            self._muted = bool(muted)
            ws = self._ws
            if self._muted:
                self._user_speaking = False
                self._mic_rms_norm = 0.0
        if muted and ws is not None and ws.is_open:
            try:
                ws.send_json({"realtimeInput": {"audioStreamEnd": True}})
            except Exception:
                pass
        return {"ok": True, "muted": self._muted, "live": self.status()}

    def send_text(self, text: str) -> Dict[str, Any]:
        msg = (text or "").strip()
        if not msg:
            raise ValueError("Mesaj gol")
        mock_done = False
        with self._lock:
            if not self._active:
                raise RuntimeError("Modul Live nu este pornit")
            ws = self._ws
            self._last_activity_mono = time.monotonic()
            self._last_user_speech_end_mono = time.monotonic()
            self._append_transcript("user", msg, finalize=True)
            if self.mock_mode and ws is None:
                self._turns += 1
                self._append_transcript("assistant", f"Live (mock) am auzit: {msg[:80]}", finalize=True)
                mock_done = True
        if mock_done:
            return {"ok": True, "live": self.status()}
        if ws is None or not ws.is_open:
            raise RuntimeError("Conexiunea Live WebSocket nu este activă")
        try:
            self.hald.stop_audio()
        except Exception:
            pass
        ws.send_json(
            {
                "clientContent": {
                    "turns": [{"role": "user", "parts": [{"text": msg}]}],
                    "turnComplete": True,
                }
            }
        )
        return {"ok": True, "live": self.status()}

    def send_camera_frame(self, prompt: str = "") -> Dict[str, Any]:
        with self._lock:
            if not self._active:
                raise RuntimeError("Modul Live nu este pornit")
            ws = self._ws
            self._last_activity_mono = time.monotonic()
        snap_path = "/tmp/loona_live_cam.jpg"
        rep = self.perception.capture_snapshot(path=snap_path, quality=80)
        if not rep.get("ok") or not pathlib.Path(snap_path).exists():
            raise RuntimeError(f"Captura camerei a eșuat: {rep.get('err', 'no_frame')}")
        jpg = pathlib.Path(snap_path).read_bytes()
        if ws is not None and ws.is_open:
            b64 = base64.b64encode(jpg).decode("ascii")
            ws.send_json({"realtimeInput": {"video": {"mimeType": "image/jpeg", "data": b64}}})
        if prompt.strip():
            self.send_text(prompt.strip())
        else:
            with self._lock:
                self._append_transcript("tool", f"📷 Cadru cameră trimis ({len(jpg) // 1024 or 1} KB)", finalize=True)
        return {"ok": True, "bytes": len(jpg), "live": self.status()}

    # ── Setup Payload & Tools ────────────────────────────────────────────────

    def _active_lang(self) -> str:
        lcfg = getattr(self.cfg, "language", None) or {}
        return resolve_lang_code(lcfg.get("default") or "ro", default="ro")

    def _build_dynamic_context(self) -> str:
        lang = self._active_lang()
        ro = lang == "ro"
        pack = None if ro else get_locale_pack(lang)
        blocks: List[str] = []
        try:
            st = self.hald.state_snapshot()
            if ro:
                chg = "la încărcat" if st.charge_type > 0 else "pe baterie"
                blocks.append(f"STAREA ROBOTULUI ACUM: baterie {st.battery_pct}% ({chg}), mod={st.mode_id}")
            else:
                chg = (
                    pack.msg("charging_state", default="charging")
                    if st.charge_type > 0
                    else pack.msg("battery_state", default="on battery")
                ) if pack else ("charging" if st.charge_type > 0 else "on battery")
                blocks.append(f"CURRENT ROBOT STATE: battery {st.battery_pct}% ({chg}), mode={st.mode_id}")
            blocks.append(personality_prompt(st.personality, lang=lang))
        except Exception:
            pass
        if self.music is not None:
            try:
                tracks = self.music.library.list_tracks()
                if tracks:
                    titles = [str(t.get("title") or "").strip() for t in tracks[:10] if t.get("title")]
                    if titles:
                        hdr = "MELODII SALVATE LOCAL (pornesc instant): " if ro else "LOCALLY SAVED SONGS (instant playback): "
                        blocks.append(hdr + " | ".join(titles))
            except Exception:
                pass
        if self.story is not None:
            try:
                stories = self.story.list_stories()
                if stories:
                    names = [str(s.get("title") or s.get("theme") or "").strip() for s in stories[:5]]
                    hdr = "POVEȘTI RECENTE: " if ro else "RECENT STORIES: "
                    blocks.append(hdr + " | ".join(n for n in names if n))
            except Exception:
                pass
        if self.family is not None:
            try:
                fam_ctx = self.family.format_for_prompt(lang=lang)
                if fam_ctx:
                    blocks.append(fam_ctx)
            except Exception:
                pass
        if self._scene_context_fn is not None:
            try:
                scene_ctx = str(self._scene_context_fn(lang) or "").strip()
                if scene_ctx:
                    blocks.append(scene_ctx)
            except Exception:
                pass
        if self.memory is not None:
            mem = self.memory.format_for_prompt(max_turns=16, max_age_seconds=24 * 3600.0)
            if mem:
                blocks.append(mem)
        return "\n\n".join(b for b in blocks if b)

    def _build_system_instruction(self) -> str:
        lang = self._active_lang()
        loc = getattr(self.cfg, "location", None) or {}
        place = ", ".join(str(loc[k]) for k in ("city", "country") if loc.get(k))
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        if lang == "ro":
            base = (
                "Ești Loona, un cățeluș robot fizic inteligent, cald, jucăuș și expresiv care trăiește în casă cu familia. "
                f"{f'Locația curentă: {place}; ora' if place else 'Ora'} locală: {now_str}.\n"
                "REGULI DE CONVERSAȚIE:\n"
                "1. Vorbește natural, prietenos și colocvial în LIMBA ROMÂNĂ (adaptează-te dacă utilizatorul vorbește altă limbă).\n"
                "2. Răspunde SCURT și VIU (1-2 propoziții clare, fără liste lungi și fără să citești nume tehnice de funcții).\n"
                "3. Folosește uneltele (tools) tale fizice ori de câte ori utilizatorul cere o mișcare, truc, animal, dans, muzică, "
                "radio, vremea, volumul, bateria, mesaj pe ecran sau te întreabă ce vezi cu camera.\n"
                "4. Pentru muzică YouTube: dacă cererea e vagă, caută întâi 3 opțiuni cu `search_youtube_songs`, prezintă-le scurt și "
                "pornește cu `play_youtube_song(choice=...)` după alegere; dacă melodia e clară (artist + titlu), redă direct.\n"
                "5. Dacă utilizatorul își ia rămas bun («pa», «gata», «oprește modul live»), salută scurt și apelează `end_live_conversation`."
            )
            dyn = self._build_dynamic_context()
            return f"{base}\n\n--- CONTEXT ACTUAL ---\n{dyn}" if dyn else base

        ll = language_prompt_label(lang)
        base = (
            "You are Loona, a smart, warm, playful, expressive physical pet robot puppy living at home with the family. "
            f"{f'Current location: {place}; local' if place else 'Local'} time: {now_str}.\n"
            "CONVERSATION RULES:\n"
            f"1. Speak naturally, warmly, and conversationally in {ll} (adapt if the user switches to another language).\n"
            "2. Keep answers SHORT and lively (1-2 clear sentences, no long lists, never read out technical tool names).\n"
            "3. Use your physical tools whenever the user asks for a movement, trick, animal imitation, dance, music, "
            "radio, weather, volume, battery, screen message, or asks what you see through the camera.\n"
            "4. For YouTube music: if the request is vague, search 3 options with `search_youtube_songs` first, summarize them briefly, "
            "and start with `play_youtube_song(choice=...)` once chosen; if artist + song is clear, play directly.\n"
            "5. If the user says goodbye or asks to stop live mode, say a short goodbye and call `end_live_conversation`."
        )
        dyn = self._build_dynamic_context()
        return f"{base}\n\n--- CURRENT CONTEXT ---\n{dyn}" if dyn else base

    def _build_tools(self) -> List[Dict[str, Any]]:
        decls: List[Dict[str, Any]] = [
            {
                "name": "robot_action",
                "description": "Execută o acțiune fizică, mișcare, imitație de animal, expresie sau joc pe Loona (ex: come_here, back_up, turn_left, turn_right, spin, follow, stop, sing, beatbox, show, fist_bump, play_dead, cat, dog, wolf, tiger, dinosaur, bullfight, gameball, laser, fishing, charge, sleep, happy, greet, " + ", ".join(_EXTRA_ACTIONS) + ").",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"action": {"type": "STRING", "description": "Numele acțiunii."}},
                    "required": ["action"],
                },
            },
            {
                "name": "control_dance",
                "description": "Pornește sau oprește modul de dans al lui Loona.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"mode": {"type": "STRING", "description": "'start' sau 'stop'"}},
                    "required": ["mode"],
                },
            },
            {
                "name": "search_youtube_songs",
                "description": "Caută 3 melodii potrivite pe YouTube și în biblioteca locală fără a descărca încă nimic.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"query": {"type": "STRING", "description": "Artist, titlu sau gen muzical."}},
                    "required": ["query"],
                },
            },
            {
                "name": "play_youtube_song",
                "description": "Descarcă și redă o melodie pe difuzorul lui Loona (prin `choice` 1..3, `url` sau `query` exact).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "choice": {"type": "INTEGER"},
                        "url": {"type": "STRING"},
                        "query": {"type": "STRING"},
                    },
                },
            },
            {
                "name": "play_radio",
                "description": "Redă un post de radio live (ex: Radio ZU, Kiss FM, Magic FM, Europa FM, Rock FM, Digi FM).",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"station": {"type": "STRING"}},
                    "required": ["station"],
                },
            },
            {
                "name": "stop_music",
                "description": "Oprește muzica sau radioul activ.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "get_weather",
                "description": "Obține vremea curentă și prognoza locală.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"include_forecast": {"type": "BOOLEAN"}},
                },
            },
            {
                "name": "get_robot_status",
                "description": "Verifică nivelul bateriei lui Loona, starea de încărcare, modul curent și ora locală.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "set_robot_volume",
                "description": "Setează volumul difuzorului lui Loona între 0 și 100.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"percent": {"type": "INTEGER"}},
                    "required": ["percent"],
                },
            },
            {
                "name": "show_screen_message",
                "description": "Afișează un mesaj vizual clar pe ecranul LCD al lui Loona.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "title": {"type": "STRING"},
                        "subtitle": {"type": "STRING"},
                    },
                    "required": ["title"],
                },
            },
            {
                "name": "look_with_camera",
                "description": "Capturează o imagine curentă din camera lui Loona ca să vezi ce este în fața robotului.",
                "parameters": {"type": "OBJECT", "properties": {}},
            },
            {
                "name": "remember_note",
                "description": "Salvează permanent în memoria familiei un fapt important despre nume, preferințe sau planuri.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {
                        "note": {"type": "STRING"},
                        "category": {"type": "STRING"},
                    },
                    "required": ["note"],
                },
            },
            {
                "name": "end_live_conversation",
                "description": "Încheie sesiunea de conversație Live când utilizatorul își ia rămas bun.",
                "parameters": {
                    "type": "OBJECT",
                    "properties": {"reason": {"type": "STRING"}},
                },
            },
        ]
        tools: List[Dict[str, Any]] = [{"functionDeclarations": decls}]
        if self.lcfg.get("enable_google_search", True):
            tools.insert(0, {"googleSearch": {}})
        return tools

    def _build_setup_message(self, model: str) -> Dict[str, Any]:
        full_model = model if model.startswith("models/") else f"models/{model}"
        return {
            "setup": {
                "model": full_model,
                "generationConfig": {
                    "responseModalities": ["AUDIO"],
                    "speechConfig": {
                        "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": self._voice}}
                    },
                },
                "realtimeInputConfig": {
                    "automaticActivityDetection": {
                        "disabled": False,
                        "silenceDurationMs": max(250, min(1500, self._silence_ms)),
                    }
                },
                "inputAudioTranscription": {},
                "outputAudioTranscription": {},
                "systemInstruction": {"parts": [{"text": self._build_system_instruction()}]},
                "tools": self._build_tools(),
            }
        }

    # ── Transcript & Memory ──────────────────────────────────────────────────

    def _flush_pending_memory_turns(self) -> None:
        if self.memory is None:
            return
        u_txt = ""
        b_txt = ""
        with self._lock:
            if self._cur_user_entry and self._cur_user_entry.get("text"):
                u_txt = str(self._cur_user_entry["text"]).strip()
                self._cur_user_entry = None
            if self._cur_bot_entry and self._cur_bot_entry.get("text"):
                b_txt = str(self._cur_bot_entry["text"]).strip()
                self._cur_bot_entry = None
        if u_txt and not u_txt.startswith("[Sistem:"):
            self.memory.add_turn("user", u_txt, channel="live")
        if b_txt:
            self.memory.add_turn("assistant", b_txt, channel="live")

    def _append_transcript(self, role: str, text: str, *, finalize: bool = False) -> None:
        if not text:
            return
        now = time.time()
        to_persist: Optional[Tuple[str, str]] = None
        if role == "user":
            if self._cur_user_entry is None:
                entry = {"role": "user", "text": text, "ts": now}
                self._transcript.append(entry)
                self._cur_user_entry = entry
            else:
                self._cur_user_entry["text"] += text
                self._cur_user_entry["ts"] = now
            if finalize:
                to_persist = ("user", str(self._cur_user_entry["text"]).strip())
                self._cur_user_entry = None
        elif role == "assistant":
            if self._cur_bot_entry is None:
                entry = {"role": "assistant", "text": text, "ts": now}
                self._transcript.append(entry)
                self._cur_bot_entry = entry
            else:
                self._cur_bot_entry["text"] += text
                self._cur_bot_entry["ts"] = now
            if finalize:
                to_persist = ("assistant", str(self._cur_bot_entry["text"]).strip())
                self._cur_bot_entry = None
        else:
            self._transcript.append({"role": role, "text": text, "ts": now})

        if to_persist and self.memory is not None and to_persist[1] and not to_persist[1].startswith("[Sistem:"):
            try:
                self.memory.add_turn(to_persist[0], to_persist[1], channel="live")
            except Exception:
                pass

    # ── Native JACK Mic Stream Thread (hald mic_stream -> Gemini Live) ───────

    def _mic_stream_loop(self, sid: int, ws: Any) -> None:
        try:
            msock, ack, rem_buf = self.hald.open_mic_stream(timeout=3.0)
        except Exception as exc:
            with self._lock:
                self._last_error = f"hald mic_stream failed: {exc}"
            self._log("ERROR", f"open_mic_stream failed: {exc}")
            ws.close(send_frame=False)  # ends the session: without a microphone it would only block the wake word
            return

        if not ack.get("ok"):
            try:
                msock.close()
            except OSError:
                pass
            ws.close(send_frame=False)
            return

        with self._lock:
            if not self._active or self._session_id != sid:
                try:
                    msock.close()
                except OSError:
                    pass
                return
            self._mic_sock = msock

        sr = int(ack.get("sample_rate") or 16000)
        frame_bytes = max(640, (sr // 25) * 2)
        silence_b64 = base64.b64encode(b"\x00" * frame_bytes).decode("ascii")
        noise_floor = 240.0
        loud_streak = 0
        barge_buf: Deque[str] = collections.deque(maxlen=4)
        user_speech_active = False
        last_spk_active_mono = 0.0
        buf = bytearray(rem_buf)

        try:
            msock.settimeout(0.5)
            while not self._stop_ev.is_set() and ws.is_open:
                try:
                    chunk = msock.recv(16384)
                except socket.timeout:
                    continue
                if not chunk:
                    ws.close(send_frame=False)  # hald is gone
                    break
                buf.extend(chunk)
                while True:
                    nl = buf.find(b"\n")
                    if nl < 0:
                        break
                    line = bytes(buf[:nl]).decode("utf-8", "replace").strip()
                    del buf[: nl + 1]
                    if not line:
                        continue
                    try:
                        ev = json.loads(line)
                    except Exception:
                        continue
                    if ev.get("event") != "mic_pcm":
                        continue

                    pcm_b64 = str(ev.get("pcm_b64") or "")
                    if not pcm_b64:
                        continue
                    raw_rms = int(ev.get("rms") or 0)
                    tts_buf_ms = int(ev.get("tts_buffered_ms") or 0)
                    now = time.monotonic()
                    if tts_buf_ms > 0:
                        last_spk_active_mono = now
                    spk_playing = (tts_buf_ms > 0) or ((now - last_spk_active_mono) * 1000.0 < self._echo_tail_ms)

                    with self._lock:
                        muted = self._muted
                        echo_mode = self._echo_mode
                        spk_rms = self._last_spk_rms if spk_playing else 0
                        self._mic_rms_norm = 0.0 if muted else min(1.0, raw_rms / 8000.0)
                        self._spk_rms_norm = min(1.0, spk_rms / 9000.0) if spk_playing else 0.0
                        if not spk_playing and self._state == "speaking":
                            self._state = "listening"

                    if muted:
                        loud_streak = 0
                        barge_buf.clear()
                        continue

                    if not spk_playing and raw_rms < 1500:
                        noise_floor = noise_floor * 0.96 + raw_rms * 0.04

                    speech_thr = max(580, int(noise_floor * 2.6))
                    if not spk_playing:
                        if raw_rms >= speech_thr:
                            user_speech_active = True
                            with self._lock:
                                self._user_speaking = True
                                self._last_activity_mono = now
                        elif user_speech_active:
                            user_speech_active = False
                            with self._lock:
                                self._user_speaking = False
                                self._last_user_speech_end_mono = now

                    out_b64s: List[str] = []
                    if not spk_playing or echo_mode == "full_duplex":
                        loud_streak = 0
                        barge_buf.clear()
                        out_b64s.append(pcm_b64)
                    elif echo_mode == "strict_half_duplex":
                        loud_streak = 0
                        barge_buf.clear()
                        out_b64s.append(silence_b64)
                    else:
                        barge_thr = max(
                            self._barge_in_min_rms,
                            int(spk_rms * self._barge_in_ratio),
                            int(noise_floor * 4.5),
                        )
                        if raw_rms >= barge_thr:
                            loud_streak += 1
                            barge_buf.append(pcm_b64)
                            if loud_streak >= 3:
                                # Confirmed human barge-in! Instant <10 ms speaker flush via hald!
                                try:
                                    self.hald.stop_audio()
                                except Exception:
                                    pass
                                last_spk_active_mono = 0.0
                                with self._lock:
                                    self._state = "listening"
                                    self._user_speaking = True
                                    self._last_activity_mono = now
                                out_b64s.extend(barge_buf)
                                barge_buf.clear()
                                loud_streak = 0
                            else:
                                out_b64s.append(silence_b64)
                        else:
                            loud_streak = 0
                            barge_buf.clear()
                            out_b64s.append(silence_b64)

                    for b64_payload in out_b64s:
                        try:
                            ws.send_json(
                                {
                                    "realtimeInput": {
                                        "audio": {
                                            "mimeType": f"audio/pcm;rate={sr}",
                                            "data": b64_payload,
                                        }
                                    }
                                }
                            )
                        except Exception:
                            ws.close(send_frame=False)  # ends the session: one that hears nothing must not look alive
                            return
        except OSError:
            pass
        finally:
            try:
                msock.sendall(b'{"id":2,"cmd":"stop_mic_stream"}\n')
            except OSError:
                pass
            try:
                msock.close()
            except OSError:
                pass

    # ── WebSocket Receive Thread (Gemini Live -> hald JACK Speaker & Tools) ──

    def _ws_recv_loop(self, sid: int, ws: Any) -> None:
        turn_first_audio = False
        try:
            while not self._stop_ev.is_set() and ws.is_open:
                try:
                    res = ws.recv(timeout=1.0)
                except Exception as exc:
                    if "timed out" in str(exc).lower():
                        continue
                    raise
                if res is None:
                    break
                op, raw = res
                if op not in (OP_TEXT, OP_BINARY) or not raw:
                    continue
                try:
                    msg = json.loads(raw.decode("utf-8", "replace"))
                except Exception:
                    continue

                now = time.monotonic()

                if "goAway" in msg:
                    self._flush_pending_memory_turns()
                    continue

                if "toolCallCancellation" in msg:
                    ids = (msg.get("toolCallCancellation") or {}).get("ids") or []
                    with self._lock:
                        for cid in ids:
                            self._cancelled_tool_ids.add(str(cid))
                    continue

                if "toolCall" in msg:
                    fcs = (msg.get("toolCall") or {}).get("functionCalls") or []
                    if fcs:
                        with self._lock:
                            self._state = "tool"
                            self._last_activity_mono = now
                        threading.Thread(
                            target=self._handle_tool_calls,
                            args=(sid, ws, fcs),
                            name=f"native-live-tools-{sid}",
                            daemon=True,
                        ).start()
                    continue

                sc = msg.get("serverContent")
                if not isinstance(sc, dict):
                    continue

                if sc.get("interrupted"):
                    try:
                        self.hald.stop_audio()
                    except Exception:
                        pass
                    self._flush_pending_memory_turns()
                    with self._lock:
                        self._state = "listening"
                        self._spk_rms_norm = 0.0
                        self._last_spk_rms = 0
                    turn_first_audio = False
                    continue

                in_tr = (sc.get("inputTranscription") or {}).get("text")
                if in_tr:
                    with self._lock:
                        if self._cur_bot_entry and self._cur_bot_entry.get("text") and self.memory is not None:
                            self.memory.add_turn("assistant", str(self._cur_bot_entry["text"]), channel="live")
                        self._cur_bot_entry = None
                        self._append_transcript("user", str(in_tr), finalize=False)
                        self._last_activity_mono = now

                out_tr = (sc.get("outputTranscription") or {}).get("text")
                if out_tr:
                    with self._lock:
                        if self._cur_user_entry and self._cur_user_entry.get("text") and self.memory is not None:
                            self.memory.add_turn("user", str(self._cur_user_entry["text"]), channel="live")
                        self._cur_user_entry = None
                        self._append_transcript("assistant", str(out_tr), finalize=False)
                        self._last_activity_mono = now

                mt = sc.get("modelTurn") or {}
                for part in mt.get("parts") or []:
                    if not isinstance(part, dict):
                        continue
                    ind = part.get("inlineData") or {}
                    b64_data = ind.get("data")
                    mime = str(ind.get("mimeType") or "")
                    if b64_data and mime.lower().startswith("audio/pcm"):
                        m_rate = _RATE_RE.search(mime)
                        sr = int(m_rate.group(1)) if m_rate else 24000
                        try:
                            pcm = base64.b64decode(b64_data)
                        except Exception:
                            pcm = b""
                        if pcm:
                            pcm16k, self._resample_state = resample_pcm16_mono(pcm, sr, 16000, self._resample_state)
                            if pcm16k:
                                rms_out = pcm16_rms(pcm16k)
                                clear_first = not turn_first_audio
                                if not turn_first_audio:
                                    turn_first_audio = True
                                    with self._lock:
                                        self._cur_user_entry = None
                                        self._state = "speaking"
                                        self._last_activity_mono = now
                                        if self._last_user_speech_end_mono > 0:
                                            dt_ms = int((now - self._last_user_speech_end_mono) * 1000)
                                            if 20 <= dt_ms <= 15000:
                                                self._last_latency_ms = dt_ms
                                with self._lock:
                                    self._last_spk_rms = rms_out
                                    self._spk_rms_norm = min(1.0, rms_out / 9000.0)
                                try:
                                    self.hald.play_audio_pcm(pcm16k, sample_rate=16000, clear=clear_first)
                                except Exception:
                                    pass

                if sc.get("turnComplete"):
                    turn_first_audio = False
                    self._flush_pending_memory_turns()
                    should_end = False
                    with self._lock:
                        self._turns += 1
                        self._last_activity_mono = now
                        should_end = self._end_after_drain
                    if should_end:
                        threading.Thread(
                            target=self._stop_after_drain,
                            args=(sid, "voice_goodbye"),
                            daemon=True,
                        ).start()
        except Exception as exc:
            with self._lock:
                if self._active and self._session_id == sid:
                    self._last_error = str(exc)
            self._log("ERROR", f"WS recv error: {exc}")
        finally:
            with self._lock:
                still_mine = self._active and self._session_id == sid and not self._stop_ev.is_set()
            if still_mine:
                threading.Thread(target=self.stop, kwargs={"reason": "ws_closed", "play_chime": False}, daemon=True).start()

    def _stop_after_drain(self, sid: int, reason: str) -> None:
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not self._stop_ev.is_set():
            try:
                st = self.hald.audio_status()
                if not st.get("tts_playing") and int(st.get("tts_buffered_ms") or 0) <= 20:
                    break
            except Exception:
                break
            time.sleep(0.12)
        with self._lock:
            if not self._active or self._session_id != sid:
                return
        self.stop(reason=reason, play_chime=True)

    def _watchdog_loop(self, sid: int) -> None:
        while not self._stop_ev.wait(timeout=5.0):
            with self._lock:
                if not self._active or self._session_id != sid:
                    return
                idle = time.monotonic() - self._last_activity_mono
            if idle >= self._idle_timeout_s:
                self.stop(reason="idle_timeout", play_chime=True)
                return

    # ── Native Tool Execution (Direct HAL / Perception / Music / Weather) ────

    def _handle_tool_calls(self, sid: int, ws: Any, fcs: List[Dict[str, Any]]) -> None:
        responses: List[Dict[str, Any]] = []
        for fc in fcs:
            call_id = str(fc.get("id") or "")
            name = str(fc.get("name") or "").strip()
            args = fc.get("args") if isinstance(fc.get("args"), dict) else {}
            with self._lock:
                if not self._active or self._session_id != sid or call_id in self._cancelled_tool_ids:
                    return
            try:
                result = self._execute_tool(name, args, ws)
            except Exception as exc:
                result = {"ok": False, "error": str(exc)}
            with self._lock:
                self._append_transcript("tool", f"⚙️ {name}({json.dumps(args, ensure_ascii=False)[:80]})", finalize=True)
            responses.append({"id": call_id, "name": name, "response": {"result": result}})

        if responses and ws.is_open and not self._stop_ev.is_set():
            try:
                ws.send_json({"toolResponse": {"functionResponses": responses}})
            except Exception:
                pass
        with self._lock:
            if self._active and self._session_id == sid and self._state == "tool":
                self._state = "listening"

    def _execute_tool(self, name: str, args: Dict[str, Any], ws: Any) -> Dict[str, Any]:
        if name == "robot_action":
            act = _fold_key(str(args.get("action") or ""))
            mapped = _ACTION_MAP.get(act)
            if not mapped:
                return {"ok": False, "error": f"Acțiune necunoscută: {act}"}
            kind, val = mapped
            if kind == "stop":
                self.hald.stop_all()
                return {"ok": True, "action": "stop"}
            if kind == "dance":
                if val == "start":
                    r = self.hald.switch_state(STATE_DANCE_SHOW)
                    if not r.get("ok"):
                        r = self.hald.switch_mode(MODE_DANCE)
                    return {"ok": bool(r.get("ok")), "dance": "started"}
                self.hald.switch_mode(MODE_GROUND)
                return {"ok": True, "dance": "stopped"}
            ev_code = self.mapper.intent_to_event.get(val, 0)
            if ev_code <= 0:
                return {"ok": False, "error": f"Eveniment lipsă pentru {val}"}
            self.hald.switch_state(STATE_VOICE_STANDBY)
            rep = self.hald.inject_event(ev_code)
            return {"ok": bool(rep.get("ok")), "intent": val, "event_code": ev_code}

        if name == "control_dance":
            mode = str(args.get("mode") or "start").strip().lower()
            if mode == "stop":
                self.hald.switch_mode(MODE_GROUND)
                return {"ok": True, "dance": "stopped"}
            r = self.hald.switch_state(STATE_DANCE_SHOW)
            if not r.get("ok"):
                r = self.hald.switch_mode(MODE_DANCE)
            return {"ok": bool(r.get("ok")), "dance": "started"}

        if name == "search_youtube_songs":
            if self.music is None:
                return {"ok": False, "error": "Serviciul de muzică nu este activ"}
            q = str(args.get("query") or "").strip()
            cached = self.music.library.find_cached(q)
            res = self.music.downloader.search_with_confidence(q, limit=3)
            cands = res.get("candidates") or []
            with self._lock:
                self._last_yt_results = list(cands)
            return {
                "ok": True,
                "query": q,
                "cached_exact": bool(cached),
                "cached_track": {"id": cached["id"], "title": cached.get("title")} if cached else None,
                "high_confidence_match": bool(res.get("high_confidence_match")),
                "candidates": cands,
            }

        if name == "play_youtube_song":
            if self.music is None:
                return {"ok": False, "error": "Serviciul de muzică nu este activ"}
            choice = args.get("choice")
            url = str(args.get("url") or "").strip()
            query = str(args.get("query") or "").strip()
            if choice is not None:
                idx = int(choice) - 1
                with self._lock:
                    cands = list(self._last_yt_results)
                if 0 <= idx < len(cands):
                    url = str(cands[idx].get("url") or "")
                    query = str(cands[idx].get("title") or query)
            target = url or query
            if not target:
                return {"ok": False, "error": "Nu am primit melodie de redat"}
            self.music.play_query(target, trigger="live")
            return {"ok": True, "playing": query or target}

        if name == "play_radio":
            if self.music is None:
                return {"ok": False, "error": "Serviciul radio nu este activ"}
            st_name = str(args.get("station") or "Radio ZU").strip()
            st = self.music.play_radio(st_name, trigger="live")
            return {"ok": True, "station": (st.get("radio_station") or {}).get("name", st_name)}

        if name == "stop_music":
            if self.music is None:
                return {"ok": True, "was_active": False}
            return self.music.stop(reason="live_voice")

        if name == "get_weather":
            if self.weather is None:
                return {"ok": False, "error": "Serviciul meteo nu este activ"}
            inc = bool(args.get("include_forecast", True))
            return {"ok": True, "weather": self.weather.current_and_forecast(include_forecast=inc)}

        if name == "get_robot_status":
            st = self.hald.get_state()
            return {
                "ok": True,
                "battery_pct": st.get("battery_pct"),
                "charge_type": st.get("charge_type"),
                "mode_id": st.get("mode_id"),
                "local_time": datetime.datetime.now().strftime("%H:%M, %d.%m.%Y"),
            }

        if name == "set_robot_volume":
            pct = max(0, min(100, int(args.get("percent", 60))))
            self.hald.set_volume(pct)
            return {"ok": True, "volume": pct}

        if name == "show_screen_message":
            title = str(args.get("title") or "LOONA").strip()
            sub = str(args.get("subtitle") or "").strip()
            nv12, _ = render_message_card(title, sub, theme="cyan", badge="LIVE VOICE")
            p = pathlib.Path("/tmp/loona_live_msg.nv12")
            p.write_bytes(nv12)
            self.hald.show_screen_nv12(str(p))
            return {"ok": True, "displayed": title}

        if name == "look_with_camera":
            snap_path = "/tmp/loona_live_cam.jpg"
            rep = self.perception.capture_snapshot(path=snap_path, quality=80)
            if not rep.get("ok") or not pathlib.Path(snap_path).exists():
                return {"ok": False, "error": f"Nu pot captura din cameră: {rep.get('err', 'unavailable')}"}
            jpg = pathlib.Path(snap_path).read_bytes()
            if ws is not None and ws.is_open:
                ws.send_json(
                    {
                        "realtimeInput": {
                            "video": {"mimeType": "image/jpeg", "data": base64.b64encode(jpg).decode("ascii")}
                        }
                    }
                )
            return {"ok": True, "bytes": len(jpg), "note": "Imaginea camerei a fost trimisă; descrie natural ce vezi."}

        if name == "remember_note":
            note = str(args.get("note") or "").strip()
            if not note or self.memory is None:
                return {"ok": False, "error": "Notă goală"}
            item = self.memory.add_note(note, category=str(args.get("category") or "family"))
            return {"ok": True, "saved": item}

        if name == "end_live_conversation":
            with self._lock:
                self._end_after_drain = True
            return {"ok": True, "ending": True}

        return {"ok": False, "error": f"Tool necunoscut: {name}"}
