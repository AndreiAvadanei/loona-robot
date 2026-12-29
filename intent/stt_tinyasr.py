#!/usr/bin/env python3
"""
Local offline Romanian / Romglish Speech-to-Text provider powered by TinyASR
(any TinyASR model, ``models/*.tzf``, + Silero VAD v6) via libtinyasr_loona.so.

Pure Python 3.8 stdlib + ctypes (no numpy / torch / onnxruntime required).
Designed for Loona's classic voice command pipeline (loona-intentd), leaving
Gemini Live Voice untouched.
"""
from __future__ import annotations

try:
    import audioop  # type: ignore[import-not-found]
except ImportError:  # Python 3.13+ removed stdlib audioop; fallback uses struct
    audioop = None  # type: ignore[assignment]
import ctypes
import gzip
import io
import json
import os
import pathlib
import re
import struct
import threading
import time
import wave
from typing import Any, Callable, Dict, List, Optional, Tuple

_AUDIO_EVENT_TAG_RE = re.compile(r"\[[^\]]{1,60}\]|\([^)]{1,60}\)|\*[^*]{1,40}\*")
_MULTI_SPACE_RE = re.compile(r"\s+")
_WORD_CHAR_RE = re.compile(r"\w", re.UNICODE)

DEFAULT_LOONA_CONTEXT = (
    "Loona, Hey Loona, Hello Loona, "
    "Radio ZU, Kiss FM, Europa FM, Magic FM, Digi FM, Virgin Radio, Rock FM, TraLaLa, "
    "YouTube, Spotify, Frozen, Moana, Elsa, Super Pisicuțe, Păienjenel, Spin, Ghost-Spider, "
    "turcoaz, curcubeu, galaxie, neon, cyber, volum, luminozitate, dansează, beatbox, "
    "poveste, banc, glumă, baterie, încărcare, poză, fotografie, vremea"
)


def clean_local_transcript(text: str) -> str:
    s = _AUDIO_EVENT_TAG_RE.sub(" ", str(text or ""))
    s = _MULTI_SPACE_RE.sub(" ", s).strip()
    if not s or not _WORD_CHAR_RE.search(s):
        return ""
    return s


def _assemble_piece_json(piece_str: str) -> str:
    if not piece_str:
        return ""
    try:
        words = json.loads(piece_str)
    except Exception:
        return ""
    if not isinstance(words, list):
        return ""
    out: List[str] = []
    last_idx = len(words) - 1
    for i, w in enumerate(words):
        if not isinstance(w, dict):
            continue
        t = str(w.get("text") or "")
        if i == last_idx and t.endswith("..."):
            t = t[:-3]
        if not t:
            continue
        if w.get("join") and out:
            out[-1] = out[-1] + t
        else:
            out.append(t)
    return " ".join(out).strip()


def _extract_wav_pcm16_16k(audio_bytes: bytes) -> Tuple[bytes, int, float]:
    """Decode WAV bytes to 16 kHz mono signed 16-bit LE PCM.

    Returns (pcm16_bytes, n_samples, duration_sec).
    """
    if not audio_bytes:
        return b"", 0, 0.0
    if audio_bytes[:4] == b"RIFF":
        with wave.open(io.BytesIO(audio_bytes), "rb") as wf:
            nch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
    else:
        # Fallback: treat raw buffer as 16 kHz mono int16 PCM
        nch, sw, sr = 1, 2, 16000
        raw = audio_bytes

    if not raw or sr <= 0:
        return b"", 0, 0.0

    if sw != 2:
        if audioop is not None:
            raw = audioop.lin2lin(raw, sw, 2)
        elif sw == 1:
            raw = struct.pack(f"<{len(raw)}h", *((b - 128) << 8 for b in raw))
        elif sw == 4:
            vals = struct.unpack(f"<{len(raw) // 4}i", raw)
            raw = struct.pack(f"<{len(vals)}h", *(v >> 16 for v in vals))
        sw = 2
    if nch == 2:
        if audioop is not None:
            raw = audioop.tomono(raw, 2, 0.5, 0.5)
        else:
            vals = struct.unpack(f"<{len(raw) // 2}h", raw)
            raw = struct.pack(f"<{len(vals) // 2}h", *((vals[i] + vals[i + 1]) >> 1 for i in range(0, len(vals) - 1, 2)))
    elif nch > 2:
        stride = 2 * nch
        raw = b"".join(raw[i : i + 2] for i in range(0, len(raw) - (len(raw) % stride), stride))
    if sr != 16000:
        if audioop is not None:
            raw, _ = audioop.ratecv(raw, 2, 1, sr, 16000, None)
        else:
            vals = struct.unpack(f"<{len(raw) // 2}h", raw)
            if vals:
                out_n = max(1, int(round(len(vals) * 16000.0 / float(sr))))
                ratio = (len(vals) - 1) / float(max(1, out_n - 1)) if out_n > 1 else 0.0
                out_vals: List[int] = []
                n_in = len(vals)
                for i in range(out_n):
                    pos = i * ratio
                    idx = int(pos)
                    frac = pos - idx
                    a = vals[idx]
                    b = vals[idx + 1] if idx + 1 < n_in else a
                    out_vals.append(max(-32768, min(32767, int(a + (b - a) * frac))))
                raw = struct.pack(f"<{len(out_vals)}h", *out_vals)

    n_samples = len(raw) // 2
    if n_samples * 2 != len(raw):
        raw = raw[: n_samples * 2]
    dur = n_samples / 16000.0
    return raw, n_samples, dur


def _ensure_uncompressed(path: pathlib.Path, log_cb: Optional[Callable[[str, str, str], None]] = None) -> pathlib.Path:
    """Ensure an uncompressed file exists for tinyasr_load_file (streams from disk with low RAM).

    If `path` ends with `.gz`, decompresses next to it without `.gz`.
    If `path` doesn't exist but `path + '.gz'` exists, decompresses it atomically once.
    """
    if path.suffix == ".gz":
        dst = path.with_suffix("")
        src_gz = path
    else:
        dst = path
        src_gz = pathlib.Path(str(path) + ".gz")

    if dst.is_file() and dst.stat().st_size > 0:
        return dst
    if not src_gz.is_file():
        raise FileNotFoundError(f"TinyASR asset missing: {dst} (and {src_gz})")

    if log_cb:
        log_cb("INFO", "stt.tinyasr", f"Decompressing {src_gz.name} -> {dst.name} (one-time)...")
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    with gzip.open(str(src_gz), "rb") as fin, open(str(tmp), "wb") as fout:
        while True:
            chunk = fin.read(1024 * 1024)
            if not chunk:
                break
            fout.write(chunk)
    os.replace(str(tmp), str(dst))
    return dst


def _resolve_existing(explicit: Optional[str], env_key: str, candidates: List[pathlib.Path]) -> Optional[pathlib.Path]:
    for raw in (explicit, os.environ.get(env_key)):
        if raw:
            p = pathlib.Path(raw)
            if p.is_file():
                return p
            gz = pathlib.Path(str(p) + ".gz")
            if gz.is_file():
                return gz
    for c in candidates:
        if c.is_file():
            return c
        gz = pathlib.Path(str(c) + ".gz")
        if gz.is_file():
            return gz
    return None


class TinyASRLocalSTT:
    """Thread-safe local offline STT backed by libtinyasr_loona.so and the model in models/*.tzf."""

    def __init__(
        self,
        *,
        lib_path: Optional[str] = None,
        model_path: Optional[str] = None,
        vad_path: Optional[str] = None,
        language: str = "ro",
        threads: int = 4,
        beam: int = 1,
        pad_ms: int = 260,
        use_context: bool = False,
        context_text: str = DEFAULT_LOONA_CONTEXT,
        context_score: float = 1.5,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
    ):
        self._explicit_lib = lib_path
        self._explicit_model = model_path
        self._explicit_vad = vad_path
        self.language = str(language or "ro").strip().lower() or "ro"
        self.threads = max(1, min(8, int(threads)))
        self.beam = max(0, min(8, int(beam)))
        self.pad_ms = max(0, min(1000, int(pad_ms)))
        self.use_context = bool(use_context)
        self.context_text = str(context_text or "")
        self.context_score = float(context_score)
        self._log_cb = log_cb

        self._lock = threading.Lock()
        self._lib: Optional[ctypes.CDLL] = None
        self._models: Optional[ctypes.c_void_p] = None
        self._resolved_lib: Optional[pathlib.Path] = None
        self._resolved_model: Optional[pathlib.Path] = None
        self._resolved_vad: Optional[pathlib.Path] = None
        self._supported_langs: List[str] = []
        self._api_version: int = 0
        self._load_ms: int = 0
        self._last_error: str = ""
        self._last_infer_ms: int = 0
        self._last_audio_ms: int = 0
        self._last_rtf: float = 0.0
        self._calls: int = 0

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb:
            self._log_cb(level, "stt.tinyasr", msg)

    def _discover_paths(self) -> Tuple[Optional[pathlib.Path], Optional[pathlib.Path], Optional[pathlib.Path]]:
        here = pathlib.Path(__file__).resolve().parent
        hal_root = here.parent
        lib_p = _resolve_existing(
            self._explicit_lib,
            "LOONA_TINYASR_LIB",
            [
                pathlib.Path("/userdata/loona_hal/lib/libtinyasr_loona.so"),
                pathlib.Path("/userdata/loona_hal/bin/libtinyasr_loona.so"),
                hal_root / "build" / "aarch64" / "libtinyasr_loona.so",
                hal_root / "build" / "libtinyasr_loona.so",
            ],
        )
        model_p = _resolve_existing(
            self._explicit_model,
            "LOONA_TINYASR_MODEL",
            [
                p
                for folder in (pathlib.Path("/userdata/loona_hal/models"), hal_root / "models")
                for pattern in ("*.tzf", "*.tzf.gz")
                for p in sorted(folder.glob(pattern))
            ],
        )
        vad_p = _resolve_existing(
            self._explicit_vad,
            "LOONA_TINYASR_VAD",
            [
                pathlib.Path("/userdata/loona_hal/models/silero_vad.onnx"),
                pathlib.Path("/userdata/loona_hal/models/silero_vad.onnx.gz"),
                hal_root / "models" / "silero_vad.onnx",
                hal_root / "models" / "silero_vad.onnx.gz",
            ],
        )
        return lib_p, model_p, vad_p

    def _model_name(self) -> str:
        return self._resolved_model.name if self._resolved_model else ""

    def is_available(self) -> bool:
        lib_p, model_p, vad_p = self._discover_paths()
        return bool(lib_p and model_p and vad_p)

    def _bind_lib(self, lib_path: pathlib.Path) -> ctypes.CDLL:
        lib = ctypes.CDLL(str(lib_path))
        c_vp = ctypes.c_void_p
        c_cp = ctypes.c_char_p
        c_sz = ctypes.c_size_t
        c_u32 = ctypes.c_uint32

        lib.tinyasr_version.argtypes = []
        lib.tinyasr_version.restype = c_u32

        lib.tinyasr_load_file.argtypes = [c_cp, c_cp, c_cp, c_sz]
        lib.tinyasr_load_file.restype = c_vp

        lib.tinyasr_free.argtypes = [c_vp]
        lib.tinyasr_free.restype = None

        lib.tinyasr_set_threads.argtypes = [c_vp, c_u32]
        lib.tinyasr_set_threads.restype = None

        lib.tinyasr_lang_count.argtypes = [c_vp]
        lib.tinyasr_lang_count.restype = c_u32

        lib.tinyasr_lang.argtypes = [c_vp, c_u32]
        lib.tinyasr_lang.restype = c_cp

        lib.tinyasr_file_new.argtypes = [c_vp, c_cp, c_u32]
        lib.tinyasr_file_new.restype = c_vp

        lib.tinyasr_file_set_context.argtypes = [c_vp, c_cp, c_cp, c_cp, ctypes.c_float]
        lib.tinyasr_file_set_context.restype = None

        lib.tinyasr_file_push_pcm16.argtypes = [c_vp, ctypes.c_void_p, c_sz, c_sz, c_sz]
        lib.tinyasr_file_push_pcm16.restype = None

        lib.tinyasr_file_finish.argtypes = [c_vp]
        lib.tinyasr_file_finish.restype = None

        lib.tinyasr_file_next.argtypes = [c_vp]
        lib.tinyasr_file_next.restype = c_cp

        lib.tinyasr_file_free.argtypes = [c_vp]
        lib.tinyasr_file_free.restype = None

        return lib

    def ensure_loaded(self) -> None:
        with self._lock:
            self._ensure_loaded_locked()

    def _ensure_loaded_locked(self) -> None:
        if self._models is not None and self._lib is not None:
            return

        lib_p, model_p, vad_p = self._discover_paths()
        if not lib_p:
            self._last_error = "libtinyasr_loona.so not found"
            raise FileNotFoundError(self._last_error)
        if not model_p:
            self._last_error = "no TinyASR model (*.tzf) in models/"
            raise FileNotFoundError(self._last_error)
        if not vad_p:
            self._last_error = "silero_vad.onnx(.gz) not found"
            raise FileNotFoundError(self._last_error)

        t0 = time.monotonic()
        raw_model = _ensure_uncompressed(model_p, self._log_cb)
        raw_vad = _ensure_uncompressed(vad_p, self._log_cb)

        lib = self._bind_lib(lib_p)
        ver = int(lib.tinyasr_version())
        err_buf = ctypes.create_string_buffer(256)
        m = lib.tinyasr_load_file(
            str(raw_model).encode("utf-8"),
            str(raw_vad).encode("utf-8"),
            err_buf,
            len(err_buf),
        )
        if not m:
            reason = err_buf.value.decode("utf-8", "replace") or "unknown load error"
            self._last_error = f"tinyasr_load_file failed: {reason}"
            raise RuntimeError(self._last_error)

        langs: List[str] = []
        nlang = int(lib.tinyasr_lang_count(m))
        for i in range(nlang):
            raw_l = lib.tinyasr_lang(m, i)
            if raw_l:
                langs.append(raw_l.decode("utf-8", "replace"))

        if langs and self.language not in langs:
            lib.tinyasr_free(m)
            self._last_error = f"Model {raw_model.name} does not support language '{self.language}' (has {langs})"
            raise RuntimeError(self._last_error)

        lib.tinyasr_set_threads(m, self.threads)
        self._lib = lib
        self._models = ctypes.c_void_p(m)
        self._resolved_lib = lib_p
        self._resolved_model = raw_model
        self._resolved_vad = raw_vad
        self._supported_langs = langs
        self._api_version = ver
        self._load_ms = int((time.monotonic() - t0) * 1000)
        self._last_error = ""
        self._log(
            "INFO",
            f"Loaded {raw_model.name} (api=v{ver}, langs={langs}, threads={self.threads}, beam={self.beam}) in {self._load_ms}ms",
        )

    def configure(
        self,
        *,
        threads: Optional[int] = None,
        beam: Optional[int] = None,
        pad_ms: Optional[int] = None,
        use_context: Optional[bool] = None,
        context_text: Optional[str] = None,
    ) -> None:
        with self._lock:
            if threads is not None:
                nt = max(1, min(8, int(threads)))
                if nt != self.threads:
                    self.threads = nt
                    if self._lib is not None and self._models is not None:
                        self._lib.tinyasr_set_threads(self._models, self.threads)
            if beam is not None:
                self.beam = max(0, min(8, int(beam)))
            if pad_ms is not None:
                self.pad_ms = max(0, min(1000, int(pad_ms)))
            if use_context is not None:
                self.use_context = bool(use_context)
            if context_text is not None:
                self.context_text = str(context_text)

    def unload(self) -> None:
        with self._lock:
            if self._lib is not None and self._models is not None:
                try:
                    self._lib.tinyasr_free(self._models)
                except Exception:
                    pass
            self._models = None
            self._log("INFO", "Unloaded TinyASR model from RAM")

    def close(self) -> None:
        self.unload()

    def status(self) -> Dict[str, Any]:
        lib_p, model_p, vad_p = self._discover_paths()
        return {
            "available": bool(lib_p and model_p and vad_p),
            "loaded": self._models is not None,
            "model": (self._resolved_model.name if self._resolved_model else (model_p.name if model_p else "")),
            "language": self.language,
            "supported_langs": list(self._supported_langs),
            "api_version": self._api_version,
            "threads": self.threads,
            "beam": self.beam,
            "pad_ms": self.pad_ms,
            "use_context": self.use_context,
            "load_ms": self._load_ms,
            "calls": self._calls,
            "last_infer_ms": self._last_infer_ms,
            "last_audio_ms": self._last_audio_ms,
            "last_rtf": round(self._last_rtf, 3),
            "last_error": self._last_error,
        }

    def transcribe(self, content_type: str, body: bytes) -> Tuple[str, Dict[str, str]]:
        del content_type
        if not body or len(body) < 64:
            return "", {"backend": "tinyasr_local", "model": self._model_name(), "bytes": str(len(body or b""))}

        pcm16, n_samples, audio_sec = _extract_wav_pcm16_16k(body)
        if n_samples <= 0:
            return "", {"backend": "tinyasr_local", "model": self._model_name(), "bytes": str(len(body))}

        pad_samples = int(16000 * self.pad_ms / 1000)

        with self._lock:
            self._ensure_loaded_locked()
            lib = self._lib
            m = self._models
            assert lib is not None and m is not None

            t0 = time.monotonic()
            f = lib.tinyasr_file_new(m, self.language.encode("utf-8"), int(self.beam))
            if not f:
                raise RuntimeError("tinyasr_file_new returned NULL")
            f_ptr = ctypes.c_void_p(f)
            pieces: List[str] = []
            try:
                if self.use_context and self.context_text.strip():
                    lib.tinyasr_file_set_context(
                        f_ptr,
                        None,
                        self.context_text.encode("utf-8"),
                        None,
                        ctypes.c_float(self.context_score),
                    )
                lib.tinyasr_file_push_pcm16(f_ptr, pcm16, n_samples, pad_samples, pad_samples)
                while True:
                    p_raw = lib.tinyasr_file_next(f_ptr)
                    if not p_raw:
                        break
                    seg = _assemble_piece_json(p_raw.decode("utf-8", "replace"))
                    if seg:
                        pieces.append(seg)
                lib.tinyasr_file_finish(f_ptr)
                while True:
                    p_raw = lib.tinyasr_file_next(f_ptr)
                    if not p_raw:
                        break
                    seg = _assemble_piece_json(p_raw.decode("utf-8", "replace"))
                    if seg:
                        pieces.append(seg)
            finally:
                lib.tinyasr_file_free(f_ptr)

            infer_sec = max(1e-6, time.monotonic() - t0)
            infer_ms = int(infer_sec * 1000)
            audio_ms = int(audio_sec * 1000)
            rtf = infer_sec / max(0.05, audio_sec)
            self._last_infer_ms = infer_ms
            self._last_audio_ms = audio_ms
            self._last_rtf = rtf
            self._calls += 1

        text = clean_local_transcript(" ".join(pieces))
        meta = {
            "backend": "tinyasr_local",
            "model": self._model_name(),
            "lang": self.language,
            "beam": str(self.beam),
            "threads": str(self.threads),
            "infer_ms": str(infer_ms),
            "audio_ms": str(audio_ms),
            "rtf": f"{rtf:.3f}",
            "x_rt": f"{(audio_sec / infer_sec):.2f}",
            "bytes": str(len(body)),
        }
        return text, meta
