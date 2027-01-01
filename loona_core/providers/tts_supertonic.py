"""Local on-device Supertonic 3 TTS backend (pure Python 3.8+ stdlib).

Drives the native C++ ONNX Runtime daemon ``supertonic_worker --serve`` over
line-delimited JSON (stdin/stdout) with zero pip dependencies on the robot:
  - Keeps the 4 Supertonic 3 ONNX sessions warm in memory while active (~270 MB RSS).
  - Returns crisp Lanczos-resampled 16 kHz 16-bit signed LE mono PCM inline
    (base64 over pipe — zero eMMC flash writes).
  - Immediately frees RAM via ``unload()`` when switching back to Cloud TTS.
  - Supports silent benchmarking (no speaker output) and live runtime tuning
    of voice (F1..F5, M1..M5), denoising steps, speed, and CPU threads.
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import platform
import select
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from ..config import PROJECT_DIR, ROBOT_HOME
from ..languages import SUPERTONIC_LANGUAGES, resolve_lang_code
from ..text_norm import clean_tts_text

SUPERTONIC_VOICES: List[Dict[str, str]] = [
    {"id": "F1", "label": "F1 — Feminină, caldă & clară", "label_en": "F1 — Female, warm & clear"},
    {"id": "F2", "label": "F2 — Feminină, expresivă & naturală", "label_en": "F2 — Female, expressive & natural"},
    {"id": "F3", "label": "F3 — Feminină, calmă", "label_en": "F3 — Female, calm"},
    {"id": "F4", "label": "F4 — Feminină, energică", "label_en": "F4 — Female, energetic"},
    {"id": "F5", "label": "F5 — Feminină, radiofonică", "label_en": "F5 — Female, broadcast"},
    {"id": "M1", "label": "M1 — Masculină, naturală", "label_en": "M1 — Male, natural"},
    {"id": "M2", "label": "M2 — Masculină, gravă", "label_en": "M2 — Male, deep"},
    {"id": "M3", "label": "M3 — Masculină, calmă", "label_en": "M3 — Male, calm"},
    {"id": "M4", "label": "M4 — Masculină, dinamică", "label_en": "M4 — Male, dynamic"},
    {"id": "M5", "label": "M5 — Masculină, povestitor", "label_en": "M5 — Male, storyteller"},
]

VALID_SUPERTONIC_VOICES = {v["id"] for v in SUPERTONIC_VOICES}


def normalize_supertonic_lang(lang: Optional[str], *, default: str = "ro") -> str:
    """Resolve a Supertonic 3 language tag, falling back cleanly to ``en`` when unsupported."""
    raw = str(lang or "").strip().lower()
    if not raw:
        return default if (default in SUPERTONIC_LANGUAGES or default == "na") else "en"
    if raw == "na":
        return "na"
    code = resolve_lang_code(raw, default="")
    if code in SUPERTONIC_LANGUAGES:
        return code
    return "en"

DEFAULT_ROBOT_WORKER_BIN = str(ROBOT_HOME / "bin" / "supertonic_worker")
DEFAULT_ROBOT_MODEL_DIR = str(ROBOT_HOME / "models" / "supertonic3_q8")


def _discover_default_paths() -> Tuple[str, str]:
    """Locate supertonic_worker binary and model directory on robot or dev workstation."""
    if os.path.isfile(DEFAULT_ROBOT_WORKER_BIN) and os.path.isdir(DEFAULT_ROBOT_MODEL_DIR):
        return DEFAULT_ROBOT_WORKER_BIN, DEFAULT_ROBOT_MODEL_DIR

    build = PROJECT_DIR / "build"
    worker_candidates = [
        build / f"{platform.system().lower()}_{platform.machine().lower()}" / "supertonic_worker",
        build / "host" / "supertonic_worker",
        build / "aarch64" / "supertonic_worker",
    ]
    model_candidates = [
        PROJECT_DIR / "models" / "supertonic3_q8",
        pathlib.Path.home() / ".cache" / "supertonic3",
    ]
    w_bin = next((str(p) for p in worker_candidates if p.is_file()), DEFAULT_ROBOT_WORKER_BIN)
    m_dir = next((str(p) for p in model_candidates if (p / "onnx" / "vocoder.onnx").is_file()), DEFAULT_ROBOT_MODEL_DIR)
    return w_bin, m_dir


# Backward-compatible alias (now delegates to universal clean_tts_text)
_clean_ro_text = clean_tts_text


class SupertonicWorkerClient:
    """Thread-safe manager for the persistent ``supertonic_worker --serve`` subprocess."""

    def __init__(self, cfg: Dict[str, Any]):
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._stdout_buf: bytearray = bytearray()
        self._loaded_threads: int = 0
        self._loaded_model_dir: str = ""
        self._load_ms: float = 0.0
        self._rss_mb: float = 0.0
        self._last_metrics: Dict[str, Any] = {}
        self._last_error: str = ""
        self._last_used_ts: float = 0.0
        self._synth_count: int = 0

        default_bin, default_model = _discover_default_paths()
        self.worker_bin: str = str(cfg.get("supertonic_worker_bin") or "").strip() or default_bin
        self.model_dir: str = str(cfg.get("supertonic_model_dir") or "").strip() or default_model
        self.voice: str = str(cfg.get("supertonic_voice") or "F1").strip().upper()
        if self.voice not in VALID_SUPERTONIC_VOICES:
            self.voice = "F1"
        self.steps: int = max(1, min(16, int(cfg.get("supertonic_steps", 4) or 4)))
        self.speed: float = max(0.7, min(1.5, float(cfg.get("supertonic_speed", 1.05) or 1.05)))
        self.threads: int = max(1, min(8, int(cfg.get("supertonic_threads", 4) or 4)))
        self.lang: str = normalize_supertonic_lang(cfg.get("supertonic_lang"), default="ro")
        self.timeout_seconds: float = float(cfg.get("supertonic_timeout_seconds", 45.0) or 45.0)
        self.load_timeout_seconds: float = float(cfg.get("supertonic_load_timeout_seconds", 30.0) or 30.0)

    def available_voices(self) -> List[Dict[str, str]]:
        styles_dir = pathlib.Path(self.model_dir) / "voice_styles"
        if not styles_dir.is_dir():
            return list(SUPERTONIC_VOICES[:2])
        present = {p.stem.upper() for p in styles_dir.glob("*.json")}
        out = [v for v in SUPERTONIC_VOICES if v["id"] in present]
        return out or list(SUPERTONIC_VOICES[:2])

    def is_installed(self) -> Tuple[bool, str]:
        if not os.path.isfile(self.worker_bin):
            return False, f"worker binary missing: {self.worker_bin}"
        if not os.access(self.worker_bin, os.X_OK):
            return False, f"worker binary not executable: {self.worker_bin}"
        voc = os.path.join(self.model_dir, "onnx", "vocoder.onnx")
        if not os.path.isfile(voc):
            return False, f"model files missing in: {self.model_dir}"
        return True, "ok"

    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def update_options(
        self,
        *,
        voice: Optional[str] = None,
        steps: Optional[int] = None,
        speed: Optional[float] = None,
        threads: Optional[int] = None,
        lang: Optional[str] = None,
        model_dir: Optional[str] = None,
        worker_bin: Optional[str] = None,
    ) -> None:
        restart_needed = False
        with self._lock:
            if voice is not None:
                v = str(voice).strip().upper()
                if v in VALID_SUPERTONIC_VOICES:
                    self.voice = v
            if steps is not None:
                self.steps = max(1, min(16, int(steps)))
            if speed is not None:
                self.speed = max(0.7, min(1.5, float(speed)))
            if lang is not None and str(lang).strip():
                self.lang = normalize_supertonic_lang(lang, default=self.lang)
            if threads is not None:
                nt = max(1, min(8, int(threads)))
                if nt != self.threads:
                    self.threads = nt
                    restart_needed = True
            if model_dir is not None and str(model_dir).strip() and str(model_dir).strip() != self.model_dir:
                self.model_dir = str(model_dir).strip()
                restart_needed = True
            if worker_bin is not None and str(worker_bin).strip() and str(worker_bin).strip() != self.worker_bin:
                self.worker_bin = str(worker_bin).strip()
                restart_needed = True
            if restart_needed and self.is_running():
                self._stop_locked()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            installed, reason = self.is_installed()
            running = self.is_running()
            return {
                "installed": installed,
                "install_status": reason,
                "running": running,
                "pid": self._proc.pid if running and self._proc else None,
                "worker_bin": self.worker_bin,
                "model_dir": self.model_dir,
                "voice": self.voice,
                "steps": self.steps,
                "speed": self.speed,
                "threads": self.threads,
                "lang": self.lang,
                "supported_languages": sorted(SUPERTONIC_LANGUAGES),
                "load_ms": round(self._load_ms, 1),
                "rss_mb": round(self._rss_mb, 1) if running else 0.0,
                "synth_count": self._synth_count,
                "last_metrics": dict(self._last_metrics),
                "last_error": self._last_error,
                "voices": self.available_voices(),
            }

    def _read_line_timeout(self, timeout_s: float) -> str:
        assert self._proc is not None and self._proc.stdout is not None
        fd = self._proc.stdout.fileno()
        deadline = time.monotonic() + max(0.1, float(timeout_s))
        while True:
            nl = self._stdout_buf.find(b"\n")
            if nl != -1:
                line = bytes(self._stdout_buf[:nl])
                del self._stdout_buf[: nl + 1]
                return line.decode("utf-8", "replace").strip()
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"supertonic_worker timed out after {timeout_s:.1f}s")
            rlist, _, _ = select.select([fd], [], [], rem)
            if not rlist:
                raise TimeoutError(f"supertonic_worker timed out after {timeout_s:.1f}s")
            chunk = os.read(fd, 65536)
            if not chunk:
                err_tail = ""
                if self._proc.stderr is not None:
                    try:
                        err_tail = self._proc.stderr.read(512).decode("utf-8", "replace").strip()
                    except Exception:
                        pass
                raise RuntimeError(f"supertonic_worker exited unexpectedly (rc={self._proc.poll()}): {err_tail}")
            self._stdout_buf.extend(chunk)

    def _ensure_started_locked(self) -> None:
        if self.is_running() and self._loaded_threads == self.threads and self._loaded_model_dir == self.model_dir:
            return
        self._stop_locked()
        ok, reason = self.is_installed()
        if not ok:
            self._last_error = reason
            raise RuntimeError(f"Supertonic 3 nu este instalat: {reason}")

        styles_dir = pathlib.Path(self.model_dir) / "voice_styles"
        eff_voice = self.voice
        if styles_dir.is_dir() and not (styles_dir / f"{eff_voice}.json").is_file():
            avail = self.available_voices()
            eff_voice = avail[0]["id"] if avail else "F1"

        cmd = [
            self.worker_bin,
            "--model-dir",
            self.model_dir,
            "--voice",
            eff_voice,
            "--lang",
            self.lang,
            "--steps",
            str(self.steps),
            "--speed",
            f"{self.speed:.2f}",
            "--threads",
            str(self.threads),
            "--serve",
        ]
        env = os.environ.copy()
        lib_dir = pathlib.Path(self.worker_bin).resolve().parent.parent / "lib"  # libonnxruntime.so
        if lib_dir.is_dir():
            prev = env.get("LD_LIBRARY_PATH", "")
            env["LD_LIBRARY_PATH"] = f"{lib_dir}:{prev}" if prev else str(lib_dir)

        self._proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            env=env,
        )
        try:
            oom_p = pathlib.Path(f"/proc/{self._proc.pid}/oom_score_adj")
            if oom_p.exists():
                oom_p.write_text("600\n", encoding="ascii")
        except OSError:
            pass
        try:
            ready_line = self._read_line_timeout(self.load_timeout_seconds)
            obj = json.loads(ready_line)
            if not obj.get("ready"):
                raise RuntimeError(f"supertonic_worker handshake failed: {ready_line[:200]}")
            self._load_ms = float(obj.get("load_ms") or 0.0)
            self._rss_mb = float(obj.get("rss_mb") or 0.0)
            self._loaded_threads = self.threads
            self._loaded_model_dir = self.model_dir
            self._last_error = ""
            self._last_used_ts = time.monotonic()
        except Exception as exc:
            self._last_error = str(exc)
            self._stop_locked()
            raise

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._stdout_buf.clear()
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(b'{"cmd":"quit"}\n')
                proc.stdin.flush()
                proc.wait(timeout=2.0)
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
        self._rss_mb = 0.0

    def preload(self) -> Dict[str, Any]:
        with self._lock:
            self._ensure_started_locked()
        return self.status()

    def unload(self) -> Dict[str, Any]:
        with self._lock:
            self._stop_locked()
        return self.status()

    def close(self) -> None:
        self.unload()

    def synthesize(
        self,
        text: str,
        *,
        voice: Optional[str] = None,
        lang: Optional[str] = None,
        steps: Optional[int] = None,
        speed: Optional[float] = None,
        seed: Optional[int] = None,
    ) -> Tuple[bytes, Dict[str, Any]]:
        """Synthesize text to raw 16 kHz 16-bit signed LE mono PCM bytes."""
        clean = clean_tts_text(text)
        if not clean:
            return b"\x00" * 3200, {"backend": "supertonic", "chars": "0", "bytes": "3200"}

        with self._lock:
            eff_voice = (str(voice).strip().upper() if voice else self.voice)
            if eff_voice not in VALID_SUPERTONIC_VOICES:
                eff_voice = self.voice
            eff_lang = normalize_supertonic_lang(lang, default=self.lang) if lang else normalize_supertonic_lang(self.lang)
            eff_steps = max(1, min(16, int(steps))) if steps is not None else self.steps
            eff_speed = max(0.7, min(1.5, float(speed))) if speed is not None else self.speed

            req: Dict[str, Any] = {
                "text": clean,
                "voice": eff_voice,
                "lang": eff_lang,
                "steps": eff_steps,
                "speed": round(eff_speed, 3),
            }
            if seed is not None:
                req["seed"] = int(seed)
            payload = (json.dumps(req, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

            last_exc: Optional[Exception] = None
            for attempt in range(2):
                try:
                    self._ensure_started_locked()
                    assert self._proc is not None and self._proc.stdin is not None
                    self._proc.stdin.write(payload)
                    self._proc.stdin.flush()
                    resp_line = self._read_line_timeout(self.timeout_seconds)
                    obj = json.loads(resp_line)
                    if not obj.get("ok"):
                        raise RuntimeError(str(obj.get("error") or "supertonic synthesis failed"))
                    pcm = base64.b64decode(obj.get("pcm16_b64") or "")
                    if len(pcm) % 2 == 1:
                        pcm += b"\x00"
                    self._rss_mb = float(obj.get("rss_mb") or self._rss_mb)
                    self._last_used_ts = time.monotonic()
                    self._synth_count += 1
                    self._last_error = ""
                    metrics = {
                        "backend": "supertonic",
                        "model": "supertonic-3-q8",
                        "voice": eff_voice,
                        "lang": eff_lang,
                        "steps": eff_steps,
                        "speed": eff_speed,
                        "threads": self.threads,
                        "total_ms": round(float(obj.get("total_ms") or 0.0), 1),
                        "dp_ms": round(float(obj.get("dp_ms") or 0.0), 1),
                        "enc_ms": round(float(obj.get("enc_ms") or 0.0), 1),
                        "flow_ms": round(float(obj.get("flow_ms") or 0.0), 1),
                        "voc_ms": round(float(obj.get("voc_ms") or 0.0), 1),
                        "audio_s": round(float(obj.get("audio_s") or 0.0), 2),
                        "rtf": round(float(obj.get("rtf") or 0.0), 2),
                        "rss_mb": round(self._rss_mb, 1),
                        "chars": str(len(clean)),
                        "bytes": str(len(pcm)),
                    }
                    self._last_metrics = metrics
                    return pcm, metrics
                except Exception as exc:
                    last_exc = exc
                    self._last_error = str(exc)
                    self._stop_locked()
                    if attempt == 0:
                        continue
            assert last_exc is not None
            raise last_exc
