"""Native Parrot / Papagal Mode for ``loona-hald`` (100% Local, Ultra-Fast, Zero Cloud).

Holds Loona quietly in stationary ``stay`` mode (stopping stock animations,
puppy SFX, motor movements, and random game transitions while keeping animated
eyes and wake-word listening alive), captures speech via ``loona-hald``'s
``mic_stream`` 16 kHz mono S16_LE PCM channel with a speech-band adaptive VAD,
transforms the voice into a crisp, funny, squeaky high-pitched children's voice
at C speed (~15 ms via ``audioop``, with pure-Python fallback), and plays it
back calibrated for ``loona-hald``'s speaker boost with strict echo prevention.
"""
from __future__ import annotations

import array
import base64
import collections
import json
import math
import operator
import pathlib
import socket
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from intent.hald_client import HaldClient
from intent.native_live_voice import build_chime_pcm16, resample_pcm16_mono
from loona_core.json_store import save_json

try:
    import audioop as _audioop  # type: ignore  # C-speed on Python 3.8..3.12 (including Loona!)
except ImportError:
    _audioop = None


# Kid-friendly funny high-pitched voice presets (clean varispeed pitch + formant shift,
# just like Talking Tom / Talking Parrot toys — zero WSOLA metallic artifacts & ~15 ms on ARM!)
PARROT_STYLES: List[Dict[str, Any]] = [
    {
        "id": "squeaky",
        "label": "Squeaky, high-pitched",
        "pitch": 1.50,       # +7.0 semitones — classic crisp squeaky kids' voice, super clear
        "chirp": False,
    },
    {
        "id": "helium",
        "label": "Helium, super high",
        "pitch": 1.72,       # +9.4 semitones — hilarious extra-high helium balloon voice
        "chirp": False,
    },
    {
        "id": "cartoon",
        "label": "Cartoon, playful",
        "pitch": 1.35,       # +5.2 semitones — cute playful cartoon pet voice
        "chirp": False,
    },
    {
        "id": "parrot",
        "label": "Cheeky parrot",
        "pitch": 1.55,       # +7.6 semitones + tiny cheerful parrot chirp accent
        "chirp": True,
    },
]

_STYLE_BY_ID: Dict[str, Dict[str, Any]] = {s["id"]: s for s in PARROT_STYLES}
VALID_PARROT_STYLES = tuple(s["id"] for s in PARROT_STYLES)


def _pcm_rms(chunk: bytes) -> int:
    if not chunk or len(chunk) < 2:
        return 0
    if len(chunk) & 1:
        chunk = chunk[:-1]
    if _audioop is not None:
        return int(_audioop.rms(chunk, 2))
    a = array.array("h")
    a.frombytes(chunk)
    if not a:
        return 0
    slist = a.tolist()
    return int(math.sqrt(sum(map(operator.mul, slist, slist)) / float(len(slist))))


def _pcm_max(chunk: bytes) -> int:
    if not chunk or len(chunk) < 2:
        return 0
    if len(chunk) & 1:
        chunk = chunk[:-1]
    if _audioop is not None:
        return int(_audioop.max(chunk, 2))
    a = array.array("h")
    a.frombytes(chunk)
    return max((abs(x) for x in a), default=0)


def _pcm_mul(chunk: bytes, factor: float) -> bytes:
    if not chunk or len(chunk) < 2:
        return b""
    if len(chunk) & 1:
        chunk = chunk[:-1]
    if abs(factor - 1.0) < 0.005:
        return chunk
    if _audioop is not None:
        return _audioop.mul(chunk, 2, float(factor))
    a = array.array("h")
    a.frombytes(chunk)
    out = array.array("h", [0]) * len(a)
    for i, x in enumerate(a):
        v = int(round(x * factor))
        out[i] = -32768 if v < -32768 else (32767 if v > 32767 else v)
    return out.tobytes()


def _pcm_remove_dc_and_highpass(pcm16: bytes, sr: int) -> bytes:
    """Remove DC offset and <180 Hz rumble/thumps/motor hum (C-speed via ``audioop`` on Loona)."""
    if not pcm16 or len(pcm16) < 4:
        return b""
    if len(pcm16) & 1:
        pcm16 = pcm16[:-1]
    if _audioop is not None:
        dc = _audioop.avg(pcm16, 2)
        centered = _audioop.bias(pcm16, 2, -dc) if dc else pcm16
        # Subtract <180 Hz low-passed component via fast C-speed downsample/upsample (~2 ms for 4s!)
        lo_sr = 360
        lo, _ = _audioop.ratecv(centered, 2, 1, sr, lo_sr, None)
        lo_up, _ = _audioop.ratecv(lo, 2, 1, lo_sr, sr, None)
        n = min(len(centered), len(lo_up))
        if n & 1:
            n -= 1
        if n < 4:
            return centered
        return _audioop.add(centered[:n], _audioop.mul(lo_up[:n], 2, -1.0), 2)

    # Pure-Python 1st-order 180 Hz high-pass fallback (for Python 3.13+ hosts)
    a = array.array("h")
    a.frombytes(pcm16)
    n = len(a)
    if n < 2:
        return pcm16
    mean = sum(a) / float(n)
    alpha = 1.0 / (1.0 + (2.0 * math.pi * 180.0 / float(max(8000, sr))))
    out = array.array("h", [0]) * n
    y = 0.0
    xp = float(a[0]) - mean
    for i, raw in enumerate(a):
        x = float(raw) - mean
        y = alpha * (y + x - xp)
        xp = x
        iv = int(round(y))
        out[i] = -32768 if iv < -32768 else (32767 if iv > 32767 else iv)
    return out.tobytes()


def _frame_speech_zcr_hz(pcm_chunk: bytes, sr: int) -> float:
    """Fast zero-crossing rate (Hz) on decimated samples to reject sub-120 Hz thumps/bumps."""
    if not pcm_chunk or len(pcm_chunk) < 32:
        return 0.0
    if len(pcm_chunk) & 1:
        pcm_chunk = pcm_chunk[:-1]
    a = array.array("h")
    a.frombytes(pcm_chunk)
    n = len(a)
    if n < 16:
        return 0.0
    mean = sum(a) / float(n)
    crossings = 0
    prev = a[0] - mean
    for i in range(1, n):
        cur = a[i] - mean
        if prev < 0.0 <= cur:
            crossings += 1
        prev = cur
    return (crossings * float(sr)) / float(n)


def _trim_and_soft_gate(
    pcm16: bytes,
    sr: int,
    *,
    trim: bool = True,
    pad_lead_ms: int = 45,
    pad_tail_ms: int = 65,
) -> bytes:
    """Trim dead air at start/end and softly attenuate quiet background noise between words."""
    frame_samples = max(160, sr // 50)  # 20 ms
    frame_bytes = frame_samples * 2
    n_bytes = len(pcm16)
    if n_bytes < frame_bytes * 2:
        return pcm16

    frames: List[bytes] = []
    frms: List[int] = []
    peak_r = 0
    for off in range(0, n_bytes, frame_bytes):
        seg = pcm16[off : off + frame_bytes]
        if len(seg) < 4:
            continue
        r = _pcm_rms(seg)
        frames.append(seg)
        frms.append(r)
        if r > peak_r:
            peak_r = r

    if not frames or peak_r < 120:
        return b"" if trim else pcm16

    # Estimate ambient floor from quietest 20% of frames BEFORE trimming
    sorted_r = sorted(frms)
    floor_r = sorted_r[max(0, len(sorted_r) // 5)]

    start_i = 0
    end_i = len(frames)
    if trim:
        trim_thr = max(180, int(peak_r * 0.16), int(floor_r * 2.2))
        first_i = next((i for i, r in enumerate(frms) if r >= trim_thr), 0)
        last_i = next((i for i in range(len(frms) - 1, -1, -1) if frms[i] >= trim_thr), len(frms) - 1)
        if last_i < first_i:
            return b""
        lead_f = max(1, int(round(pad_lead_ms / 20.0)))
        tail_f = max(1, int(round(pad_tail_ms / 20.0)))
        start_i = max(0, first_i - lead_f)
        end_i = min(len(frames), last_i + 1 + tail_f)

    # Soft noise gate on quiet frames between words (suppresses room fan/hiss without pumping)
    gate_thr = max(150, int(floor_r * 2.3))
    gate_lo = max(50, int(gate_thr * 0.35))
    out = bytearray()
    smooth_g = 1.0
    for i in range(start_i, end_i):
        r = frms[i]
        if r >= gate_thr:
            tgt_g = 1.0
        elif r <= gate_lo:
            tgt_g = 0.14
        else:
            t = (r - gate_lo) / float(max(1, gate_thr - gate_lo))
            tgt_g = 0.14 + 0.86 * t
        # Fast attack (open immediately on speech), gentle release (smooth decay into silence)
        smooth_g = tgt_g if tgt_g > smooth_g else (smooth_g * 0.45 + tgt_g * 0.55)
        out.extend(_pcm_mul(frames[i], smooth_g))
    return bytes(out)


def _apply_edge_fades(pcm16: bytes, sr: int, *, fade_in_ms: int = 12, fade_out_ms: int = 24) -> bytes:
    """Apply short linear fade-in/fade-out ONLY at clip edges (zero per-sample cost on the body!)."""
    if not pcm16 or len(pcm16) < 8:
        return pcm16
    if len(pcm16) & 1:
        pcm16 = pcm16[:-1]
    n_samples = len(pcm16) // 2
    fi = max(1, min(n_samples // 5, int(sr * fade_in_ms / 1000)))
    fo = max(1, min(n_samples // 4, int(sr * fade_out_ms / 1000)))

    head = array.array("h")
    head.frombytes(pcm16[: fi * 2])
    for i in range(len(head)):
        head[i] = int(head[i] * (i / float(fi)))

    tail = array.array("h")
    tail.frombytes(pcm16[(n_samples - fo) * 2 :])
    for i in range(len(tail)):
        tail[i] = int(tail[i] * ((fo - 1 - i) / float(fo)))

    return head.tobytes() + pcm16[fi * 2 : (n_samples - fo) * 2] + tail.tobytes()


def build_parrot_chirp_pcm16(sample_rate: int = 16000, *, rising: bool = True) -> bytes:
    """Short cheerful bird/parrot chirp chime (clear and lively for children)."""
    if rising:
        tones = [(932.33, 0.045), (1244.51, 0.045), (1661.22, 0.070)]
    else:
        tones = [(1244.51, 0.045), (932.33, 0.050), (698.46, 0.075)]
    return build_chime_pcm16(tones, sample_rate=sample_rate, amplitude=3800)


def _apply_frame_agc_limit(pcm16: bytes, sr: int, *, gain: float, peak_ceil: float) -> bytes:
    """Fast C-speed 10 ms frame lookahead peak limiter: keeps vowels loud without clipping spikes."""
    if not pcm16 or len(pcm16) < 4:
        return b""
    peak_raw = _pcm_max(pcm16)
    if peak_raw * gain <= peak_ceil:
        return _pcm_mul(pcm16, gain)

    fb = max(80, sr // 100) * 2  # 10 ms frames
    out = bytearray()
    cur_g = float(gain)
    for off in range(0, len(pcm16), fb):
        seg = pcm16[off : off + fb]
        if len(seg) < 2:
            continue
        pk = _pcm_max(seg)
        tgt_g = min(gain, peak_ceil / float(pk)) if (pk > 0 and pk * gain > peak_ceil) else gain
        # Instant attack on loud transient frames, smooth release back to target loudness
        cur_g = tgt_g if tgt_g < cur_g else (cur_g * 0.62 + tgt_g * 0.38)
        out.extend(_pcm_mul(seg, cur_g))
    return bytes(out)


def transform_squeaky_voice(
    pcm16: bytes,
    *,
    sample_rate: int = 16000,
    style: str = "squeaky",
    pitch_override: Optional[float] = None,
    trim: bool = True,
    audio_boost: float = 1.6,
) -> bytes:
    """Transform 16-bit mono S16_LE PCM into a crisp, loud, funny squeaky high-pitched voice.

    Uses C-speed ``audioop`` DSP (~15-20 ms for 4 s on Cortex-A53) with pure-Python fallback:
      1. DC removal & 180 Hz high-pass filter (eliminates desk/motor rumble)
      2. Silence trim + soft inter-word noise gate (keeps background fan/hiss quiet)
      3. Clean varispeed pitch + formant upshift (zero WSOLA metallic artifacts!)
      4. Active-speech broadcast auto-gain + 10 ms frame peak limiter calibrated for
         ``loona-hald``'s speaker boost so the voice is loud, punchy, and distortion-free.
    """
    if not pcm16 or len(pcm16) < 4:
        return b""
    if len(pcm16) & 1:
        pcm16 = pcm16[:-1]
    sr = max(8000, min(48000, int(sample_rate)))
    if len(pcm16) < 160:
        return b""

    preset = _STYLE_BY_ID.get(str(style or "squeaky").strip().lower(), _STYLE_BY_ID["squeaky"])
    pitch = float(pitch_override) if pitch_override is not None else float(preset["pitch"])
    pitch = max(1.15, min(2.20, pitch))

    # 1. Remove DC & low-frequency rumble (<180 Hz)
    hp_pcm = _pcm_remove_dc_and_highpass(pcm16, sr)
    if not hp_pcm:
        return b""

    # 2. Trim dead air + softly attenuate quiet noise floor between words
    gated = _trim_and_soft_gate(hp_pcm, sr, trim=trim)
    if not gated or len(gated) < 160:
        return b""

    # 3. Clean pitch + formant upshift via varispeed resample (zero splice artifacts!)
    src_eff_rate = max(sr + 500, int(round(sr * pitch)))
    shifted, _ = resample_pcm16_mono(gated, src_eff_rate, sr, None)
    if not shifted or len(shifted) < 80:
        return b""

    # 4. Broadcast-style active-speech loudness + 10 ms peak limiter (never throttled by 1 sharp spike!).
    #    Matches ElevenLabs / Supertonic loudness on Loona's speaker (~4800 active RMS, 21500 peak ceiling at 1.6x).
    boost_scale = min(1.2, 1.6 / max(1.0, min(2.5, float(audio_boost or 1.6))))
    target_rms = 4800.0 * boost_scale
    peak_ceil = 21500.0 * boost_scale

    frame_bytes = max(160, sr // 50) * 2
    o_frms = [_pcm_rms(shifted[i : i + frame_bytes]) for i in range(0, len(shifted), frame_bytes)]
    o_frms = [r for r in o_frms if r > 0]
    if not o_frms:
        return b""
    o_frms.sort()
    act_rms = float(o_frms[int(len(o_frms) * 0.65)])
    gain = min(8.5, max(0.5, target_rms / act_rms)) if act_rms >= 35.0 else 1.0
    leveled = _apply_frame_agc_limit(shifted, sr, gain=gain, peak_ceil=peak_ceil)

    # 5. Click-free edge fades
    out_pcm = _apply_edge_fades(leveled, sr)
    if not out_pcm:
        return b""

    # Optional playful bird chirp lead-in for "parrot" preset
    if preset.get("chirp"):
        accent = build_chime_pcm16([(1396.91, 0.030), (1864.66, 0.038)], sample_rate=sr, amplitude=3400)
        gap = b"\x00" * (int(sr * 0.025) * 2)
        out_pcm = accent + gap + out_pcm
    return out_pcm


class NativeParrotService:
    """Continuous 100%-local Parrot / Papagal Mode service integrated with ``loona-hald``."""

    def __init__(
        self,
        *,
        cfg: Any,
        hald: HaldClient,
        mock_mode: bool = False,
        on_start_preempt: Optional[Callable[[str], None]] = None,
        stop_phrase_checker: Optional[Callable[[bytes, int], bool]] = None,
        on_voice_stop: Optional[Callable[[], None]] = None,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
        idle_timeout_s: float = 180.0,
        rms_thresh: int = 650,
        silence_ms: int = 520,
        min_speech_ms: int = 260,
        max_utterance_ms: int = 6000,
        echo_tail_ms: int = 480,
    ):
        self.cfg = cfg
        self.hald = hald
        self.mock_mode = bool(mock_mode)
        self._on_start_preempt = on_start_preempt
        self._stop_phrase_checker = stop_phrase_checker
        self._on_voice_stop = on_voice_stop
        self._log_cb = log_cb

        self._lock = threading.RLock()
        self._active = False
        self._starting = False
        self._state = "idle"  # idle | listening | processing | speaking
        self._session_id = 0
        self._started_at = 0.0
        self._last_activity_mono = 0.0
        self._repeats = 0
        self._user_speaking = False
        self._mic_rms_norm = 0.0
        self._last_repeat_duration_s = 0.0
        self._last_transform_ms = 0
        self._last_error = ""
        self._had_stay_before = False
        self._held_stay = False
        self._audio_boost = 1.6
        self._stop_check_busy = False

        self._stop_ev = threading.Event()
        self._mic_sock: Optional[socket.socket] = None
        self._threads: List[threading.Thread] = []

        # Persisted user-tunable voice style & parameters
        self._prefs_path = pathlib.Path(cfg.state_dir) / "parrot_prefs.json"
        saved = self._load_prefs()
        st_saved = str(saved.get("style") or "squeaky").strip().lower()
        self._style = st_saved if st_saved in _STYLE_BY_ID else "squeaky"
        self._pitch_override: Optional[float] = (
            float(saved["pitch"]) if isinstance(saved.get("pitch"), (int, float)) else None
        )
        self._idle_timeout_s = max(15.0, float(idle_timeout_s))
        self._rms_thresh = max(80, int(rms_thresh))
        self._silence_ms = max(250, min(2000, int(silence_ms)))
        self._min_speech_ms = max(100, min(1500, int(min_speech_ms)))
        self._max_utterance_ms = max(1500, min(12000, int(max_utterance_ms)))
        self._echo_tail_ms = max(0, int(echo_tail_ms))

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(level, "parrot", msg)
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
                data: Dict[str, Any] = {"style": self._style}
                if self._pitch_override is not None:
                    data["pitch"] = round(self._pitch_override, 2)
            save_json(self._prefs_path, data)
        except Exception:
            pass

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def is_starting_or_active(self) -> bool:
        with self._lock:
            return self._active or self._starting

    @property
    def style(self) -> str:
        with self._lock:
            return self._style

    @property
    def pitch_override(self) -> Optional[float]:
        with self._lock:
            return self._pitch_override

    def status(self) -> Dict[str, Any]:
        with self._lock:
            elapsed = round(time.time() - self._started_at, 1) if self._active and self._started_at else 0.0
            preset = _STYLE_BY_ID.get(self._style, _STYLE_BY_ID["squeaky"])
            eff_pitch = self._pitch_override if self._pitch_override is not None else float(preset["pitch"])
            return {
                "active": self._active,
                "state": self._state,
                "style": self._style,
                "pitch": round(eff_pitch, 2),
                "elapsed_sec": elapsed,
                "repeats": self._repeats,
                "user_speaking": self._user_speaking,
                "mic_rms": round(self._mic_rms_norm, 3),
                "last_repeat_duration_s": round(self._last_repeat_duration_s, 2),
                "last_transform_ms": self._last_transform_ms,
                "last_error": self._last_error,
                "styles": [{"id": s["id"], "label": s["label"], "pitch": s["pitch"]} for s in PARROT_STYLES],
            }

    def update_config(
        self,
        *,
        style: Optional[str] = None,
        pitch: Optional[float] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if style is not None:
                s = str(style).strip().lower()
                if s in _STYLE_BY_ID:
                    self._style = s
                    if pitch is None:
                        self._pitch_override = None
            if pitch is not None:
                if float(pitch) <= 0.0:
                    self._pitch_override = None
                else:
                    self._pitch_override = max(1.15, min(2.20, float(pitch)))
        self._save_prefs()
        return self.status()

    # ── Lifecycle ────────────────────────────────────────────────────────────

    def start(
        self,
        *,
        style: Optional[str] = None,
        pitch: Optional[float] = None,
        play_chime: bool = True,
        intro_pcm: Optional[bytes] = None,
    ) -> Dict[str, Any]:
        if style is not None or pitch is not None:
            self.update_config(style=style, pitch=pitch)

        with self._lock:
            if self._active:
                return {"ok": True, "already_active": True, "parrot": self.status()}
            self._starting = True

        if self._on_start_preempt is not None:
            try:
                self._on_start_preempt("parrot_start")
            except Exception as exc:
                self._log("WARN", f"Preempt callback failed: {exc}")

        # Query current stay & audio_boost so we calibrate output loudness and restore cleanly on stop
        had_stay = False
        held_stay = False
        boost = 1.6
        try:
            st_hal = self.hald.get_state()
            had_stay = bool(st_hal.get("stay", False))
        except Exception:
            pass
        try:
            boost = float(self.hald.get_audio_boost())
        except Exception:
            boost = 1.6

        # Hold Loona quietly in stationary LAN_CONTROL via stay(True):
        # stops stock .mp4 animations, puppy SFX, motor whir, wandering, & game jumps (e.g. Gameball),
        # while keeping VividEyes alive on screen AND TH1520 wake-word ("Hey Loona") active!
        try:
            self.hald.stop_audio()
            stay_rep = self.hald.stay(True)
            held_stay = bool(stay_rep.get("ok"))
            if not self.mock_mode and held_stay:
                time.sleep(0.14)  # brief settle for any stopping animation/wheel tail
        except Exception as exc:
            self._log("WARN", f"hald.stay(True) skipped: {exc}")

        # Open dedicated 40 ms JACK mic stream BEFORE marking active so failures report cleanly
        try:
            msock, ack, rem_buf = self.hald.open_mic_stream(timeout=3.0)
        except Exception as exc:
            if held_stay and not had_stay:
                try:
                    self.hald.stay(False)
                except Exception:
                    pass
            with self._lock:
                self._starting = False
                self._last_error = f"mic_stream failed: {exc}"
            self._log("ERROR", f"open_mic_stream failed: {exc}")
            raise RuntimeError(f"Nu am putut porni microfonul pentru modul papagal: {exc}") from exc

        if not ack.get("ok"):
            try:
                msock.close()
            except OSError:
                pass
            if held_stay and not had_stay:
                try:
                    self.hald.stay(False)
                except Exception:
                    pass
            err = str(ack.get("err") or "mic_stream_refused")
            with self._lock:
                self._starting = False
                self._last_error = err
            raise RuntimeError(f"Microfon indisponibil: {err}")

        sr = int(ack.get("sample_rate") or 16000)

        with self._lock:
            self._session_id += 1
            sid = self._session_id
            self._starting = False
            self._active = True
            self._state = "listening"
            self._started_at = time.time()
            self._last_activity_mono = time.monotonic()
            self._repeats = 0
            self._user_speaking = False
            self._mic_rms_norm = 0.0
            self._last_error = ""
            self._had_stay_before = had_stay
            self._held_stay = held_stay
            self._audio_boost = boost
            self._mic_sock = msock
            self._stop_ev.clear()

        # Cheerful activation sound (optional squeaky voice intro or rising parrot chirp)
        played_intro = False
        if intro_pcm:
            played_intro = self._play_and_wait(intro_pcm, sr)
        elif play_chime:
            try:
                chirp = build_parrot_chirp_pcm16(sample_rate=sr, rising=True)
                played_intro = self._play_and_wait(chirp, sr)
            except Exception:
                pass
        if played_intro:
            rem_buf = b""
            self._drain_socket_nonblocking(msock)

        # Silent LED-only visual cue (NEVER move ear/head servos while mic is listening!)
        self._react_leds("listen_ready")

        t_loop = threading.Thread(
            target=self._parrot_loop,
            args=(sid, msock, sr, rem_buf),
            name=f"native-parrot-loop-{sid}",
            daemon=True,
        )
        t_watch = threading.Thread(
            target=self._watchdog_loop,
            args=(sid,),
            name=f"native-parrot-watch-{sid}",
            daemon=True,
        )
        self._threads = [t_loop, t_watch]
        for t in self._threads:
            t.start()

        self._log("INFO", f"Started Parrot Mode style={self._style} sr={sr} stay_hold={held_stay} boost={boost:.2f}x")
        return {"ok": True, "parrot": self.status()}

    def stop(self, *, reason: str = "manual", play_chime: bool = True) -> Dict[str, Any]:
        with self._lock:
            was_active = self._active
            self._active = False
            self._state = "idle"
            self._user_speaking = False
            self._mic_rms_norm = 0.0
            self._stop_ev.set()
            msock = self._mic_sock
            self._mic_sock = None
            threads = list(self._threads)
            self._threads = []
            release_stay = self._held_stay and not self._had_stay_before
            self._held_stay = False

        self.hald.wake_waiters()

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

        if was_active:
            try:
                self.hald.stop_audio()
                if play_chime and not self.mock_mode:
                    chirp = build_parrot_chirp_pcm16(sample_rate=16000, rising=False)
                    self.hald.play_audio_pcm(chirp, sample_rate=16000, clear=True)
            except Exception:
                pass
            # Release our quiet stay-hold unless emergency stop / preemption explicitly keeps/overrides mode
            keep_mode = (
                reason in ("webapp_stop", "cancel", "daemon_stop")
                or reason.startswith(("preempt_mode_", "spatial:"))
            )
            if release_stay and not keep_mode:
                try:
                    self.hald.stay(False)
                except Exception:
                    pass

        cur = threading.current_thread()
        for t in threads:
            if t is not cur and t.is_alive():
                t.join(timeout=1.5)

        if was_active:
            self._log("INFO", f"Stopped Parrot Mode (reason={reason}, repeats={self._repeats})")
        return {"ok": True, "was_active": was_active, "reason": reason, "parrot": self.status()}

    # ── Silent LED Feedback & Audio Playback ─────────────────────────────────

    def _react_leds(self, phase: str) -> None:
        if self.mock_mode:
            return
        try:
            if phase == "listen_ready":
                self.hald.set_leds(65, 65)
            elif phase == "heard":
                self.hald.set_leds(100, 30)
            elif phase == "speak":
                self.hald.set_leds(100, 100)
        except Exception:
            pass

    def _play_and_wait(self, pcm: bytes, sample_rate: int) -> bool:
        if not pcm or self._stop_ev.is_set():
            return False
        try:
            rep = self.hald.play_audio_pcm(pcm, sample_rate=sample_rate, clear=True, cancel_ev=self._stop_ev)
        except Exception as exc:
            self._log("WARN", f"play_audio_pcm failed: {exc}")
            return False
        if not rep.get("ok"):
            return False
        seq = int(rep.get("seq", 0))
        est_sec = max(1.2, (len(pcm) / float(max(1, sample_rate) * 2)) + 2.5)
        if seq > 0:
            done_ev = self.hald.wait_for_event_seq("audio_done", seq, timeout=est_sec, cancel_ev=self._stop_ev)
            if done_ev is None and self._stop_ev.is_set():
                try:
                    self.hald.stop_audio()
                except Exception:
                    pass
                return False
        return True

    # ── Core Listen -> Transform -> Squeaky Repeat Loop ──────────────────────

    def _parrot_loop(self, sid: int, msock: socket.socket, sr: int, rem_buf: bytes) -> None:
        buf = bytearray(rem_buf)
        preroll: Deque[bytes] = collections.deque(maxlen=6)  # 240 ms preroll @ 40 ms/frame
        utt_pcm = bytearray()
        noise_floor = 0.0
        noise_frames = 0
        speech_consec = 0
        speech_started = False
        voiced_ms = 0
        silence_run_ms = 0
        total_utt_ms = 0
        utt_peak_rms = 0
        echo_guard_until = time.monotonic() + (self._echo_tail_ms / 1000.0)

        def _reset_vad() -> None:
            nonlocal speech_consec, speech_started, voiced_ms, silence_run_ms, total_utt_ms, utt_peak_rms
            preroll.clear()
            utt_pcm.clear()
            speech_consec = 0
            speech_started = False
            voiced_ms = 0
            silence_run_ms = 0
            total_utt_ms = 0
            utt_peak_rms = 0
            with self._lock:
                self._user_speaking = False

        try:
            msock.settimeout(0.25)
            while not self._stop_ev.is_set():
                with self._lock:
                    if not self._active or self._session_id != sid:
                        break
                try:
                    chunk = msock.recv(16384)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                buf.extend(chunk)
                while not self._stop_ev.is_set():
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
                    frame_sr = int(ev.get("sample_rate") or sr)
                    raw_rms = int(ev.get("rms") or 0)
                    tts_buf_ms = int(ev.get("tts_buffered_ms") or 0)
                    now = time.monotonic()

                    # Strict echo guard: never record Loona's own squeaky playback or its reverb tail
                    if tts_buf_ms > 0:
                        echo_guard_until = max(echo_guard_until, now + (self._echo_tail_ms / 1000.0))
                        if speech_started or utt_pcm:
                            _reset_vad()
                        with self._lock:
                            self._mic_rms_norm = 0.0
                        continue
                    if now < echo_guard_until:
                        if speech_started or utt_pcm:
                            _reset_vad()
                        with self._lock:
                            self._mic_rms_norm = 0.0
                        continue

                    try:
                        pcm_chunk = base64.b64decode(pcm_b64)
                    except Exception:
                        continue
                    if not pcm_chunk:
                        continue

                    frame_ms = max(10, int((len(pcm_chunk) // 2) * 1000 / max(8000, frame_sr)))
                    with self._lock:
                        self._mic_rms_norm = min(1.0, raw_rms / 8000.0)

                    # Adaptive ambient noise floor strictly from non-speech frames
                    if not speech_started:
                        loud_cap = max(self._rms_thresh * 2, 1400)
                        if noise_frames < 10 and raw_rms < loud_cap:
                            noise_floor = (noise_floor * noise_frames + float(raw_rms)) / float(noise_frames + 1)
                            noise_frames += 1
                        elif noise_frames > 0 and raw_rms < int(noise_floor * 2.0) + 180:
                            noise_floor = noise_floor * 0.92 + float(raw_rms) * 0.08

                    # Dual-threshold hysteresis + speech-band ZCR filter to ignore room thumps & distant murmur
                    start_thresh = max(
                        self._rms_thresh,
                        (int(noise_floor * 3.0) + 180) if noise_frames > 0 else self._rms_thresh,
                    )
                    cont_thresh = max(int(start_thresh * 0.72), min(self._rms_thresh, 420))

                    if not speech_started:
                        preroll.append(pcm_chunk)
                        is_voice_start = False
                        if raw_rms >= start_thresh:
                            # Reject low-frequency table knocks/thumps/rumbles (<120 Hz)
                            zcr_hz = _frame_speech_zcr_hz(pcm_chunk, frame_sr)
                            is_voice_start = 115.0 <= zcr_hz <= 5200.0
                        if is_voice_start:
                            speech_consec += 1
                            if raw_rms > utt_peak_rms:
                                utt_peak_rms = raw_rms
                            if speech_consec >= 3:
                                speech_started = True
                                utt_pcm.clear()
                                for pf in preroll:
                                    utt_pcm.extend(pf)
                                preroll.clear()
                                voiced_ms = frame_ms * speech_consec
                                silence_run_ms = 0
                                total_utt_ms = int((len(utt_pcm) // 2) * 1000 / max(8000, frame_sr))
                                with self._lock:
                                    self._user_speaking = True
                                    self._last_activity_mono = now
                                self._react_leds("heard")
                        else:
                            speech_consec = 0
                            utt_peak_rms = 0
                        continue

                    # Accumulating active speech utterance
                    utt_pcm.extend(pcm_chunk)
                    total_utt_ms += frame_ms
                    if raw_rms > utt_peak_rms:
                        utt_peak_rms = raw_rms
                    if raw_rms >= cont_thresh:
                        voiced_ms += frame_ms
                        silence_run_ms = 0
                        with self._lock:
                            self._last_activity_mono = now
                    else:
                        silence_run_ms += frame_ms

                    utterance_done = (silence_run_ms >= self._silence_ms) or (total_utt_ms >= self._max_utterance_ms)
                    if not utterance_done:
                        continue

                    min_peak_req = max(self._rms_thresh + 180, int(start_thresh * 1.2))
                    if voiced_ms < self._min_speech_ms or utt_peak_rms < min_peak_req:
                        _reset_vad()
                        self._react_leds("listen_ready")
                        continue

                    raw_clip = bytes(utt_pcm)
                    _reset_vad()
                    self._process_and_repeat(sid, raw_clip, frame_sr)

                    # Drain stale socket frames captured during our own playback + wait room reverb tail
                    echo_guard_until = time.monotonic() + (self._echo_tail_ms / 1000.0)
                    buf.clear()
                    self._drain_socket_nonblocking(msock)
        except OSError:
            pass
        except Exception as exc:
            with self._lock:
                if self._active and self._session_id == sid:
                    self._last_error = str(exc)
            self._log("ERROR", f"Parrot loop error: {exc}")
        finally:
            try:
                msock.sendall(b'{"id":2,"cmd":"stop_mic_stream"}\n')
            except OSError:
                pass
            try:
                msock.close()
            except OSError:
                pass
            with self._lock:
                still_mine = self._active and self._session_id == sid and not self._stop_ev.is_set()
            if still_mine:
                threading.Thread(
                    target=self.stop,
                    kwargs={"reason": "mic_closed", "play_chime": False},
                    daemon=True,
                ).start()

    @staticmethod
    def _drain_socket_nonblocking(msock: socket.socket) -> None:
        prev_tmo = msock.gettimeout()
        try:
            msock.setblocking(False)
            for _ in range(32):
                try:
                    data = msock.recv(65536)
                    if not data:
                        break
                except (BlockingIOError, OSError):
                    break
        except OSError:
            pass
        finally:
            try:
                msock.settimeout(prev_tmo)
            except OSError:
                pass

    def _process_and_repeat(self, sid: int, raw_pcm: bytes, sr: int) -> None:
        if self._stop_ev.is_set():
            return
        with self._lock:
            if not self._active or self._session_id != sid:
                return
            self._state = "processing"
            style = self._style
            pitch_ov = self._pitch_override
            boost = self._audio_boost

        t0 = time.monotonic()
        try:
            funny_pcm = transform_squeaky_voice(
                raw_pcm,
                sample_rate=sr,
                style=style,
                pitch_override=pitch_ov,
                trim=True,
                audio_boost=boost,
            )
        except Exception as exc:
            self._log("ERROR", f"Squeaky voice DSP failed: {exc}")
            with self._lock:
                if self._active and self._session_id == sid:
                    self._state = "listening"
                    self._last_error = str(exc)
            self._react_leds("listen_ready")
            return
        dsp_ms = int((time.monotonic() - t0) * 1000)

        if not funny_pcm or self._stop_ev.is_set():
            with self._lock:
                if self._active and self._session_id == sid:
                    self._state = "listening"
            self._react_leds("listen_ready")
            return

        dur_s = len(funny_pcm) / float(max(1, sr) * 2)
        with self._lock:
            if not self._active or self._session_id != sid:
                return
            self._state = "speaking"
            self._last_transform_ms = dsp_ms
            self._last_repeat_duration_s = dur_s
            self._last_activity_mono = time.monotonic()

        self._react_leds("speak")

        # Run hands-free direct voice-stop check IN PARALLEL with playback (0 ms added latency!)
        raw_dur_s = len(raw_pcm) / float(max(1, sr) * 2)
        if self._stop_phrase_checker is not None and 0.25 <= raw_dur_s <= 3.6:
            launch_chk = False
            with self._lock:
                if not self._stop_check_busy:
                    self._stop_check_busy = True
                    launch_chk = True
            if launch_chk:
                threading.Thread(
                    target=self._run_async_stop_check,
                    args=(sid, raw_pcm, sr),
                    name=f"native-parrot-stopchk-{sid}",
                    daemon=True,
                ).start()

        played = self._play_and_wait(funny_pcm, sr)
        if played:
            with self._lock:
                if self._session_id == sid:
                    self._repeats += 1
                    self._last_activity_mono = time.monotonic()
            self._log("INFO", f"Repeated clip style={style} dsp={dsp_ms}ms out={dur_s:.2f}s repeats={self._repeats}")

        with self._lock:
            if self._active and self._session_id == sid:
                self._state = "listening"
        self._react_leds("listen_ready")

    def _run_async_stop_check(self, sid: int, raw_pcm: bytes, sr: int) -> None:
        try:
            checker = self._stop_phrase_checker
            if checker is None:
                return
            matched = bool(checker(raw_pcm, sr))
            if not matched:
                return
            with self._lock:
                if not self._active or self._session_id != sid:
                    return
            self._log("INFO", "Direct voice stop command detected during Parrot Mode")
            self.stop(reason="voice_stop", play_chime=False)
            cb = self._on_voice_stop
            if cb is not None:
                try:
                    cb()
                except Exception as exc:
                    self._log("WARN", f"on_voice_stop callback failed: {exc}")
        except Exception as exc:
            self._log("WARN", f"Async stop check error: {exc}")
        finally:
            with self._lock:
                self._stop_check_busy = False

    def _watchdog_loop(self, sid: int) -> None:
        while not self._stop_ev.wait(timeout=3.0):
            with self._lock:
                if not self._active or self._session_id != sid:
                    return
                idle = time.monotonic() - self._last_activity_mono
            if idle >= self._idle_timeout_s:
                self.stop(reason="idle_timeout", play_chime=True)
                return
