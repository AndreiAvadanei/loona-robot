#!/usr/bin/env python3
"""
Local offline multilingual Speech-to-Text provider powered by TinyASR
(all 39 catalog models: bundled ``ro-romgleza-v1.tzf`` + 38 official TinyASR
bundles covering 75 languages, + Silero VAD v6 + TinyLID) via ``libtinyasr_loona.so``.

Pure Python 3.8+ stdlib + ctypes (no numpy / torch / onnxruntime required).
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
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import struct
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from typing import Any, Callable, Dict, List, Optional, Tuple

_HAL_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(_HAL_ROOT) not in sys.path:
    sys.path.insert(0, str(_HAL_ROOT))

from loona_core.languages import LANGUAGE_REGISTRY, get_language, resolve_lang_code  # noqa: E402
from loona_core.locale_loader import get_locale_pack  # noqa: E402

_AUDIO_EVENT_TAG_RE = re.compile(r"\[[^\]]{1,60}\]|\([^)]{1,60}\)|\*[^*]{1,40}\*")
_MULTI_SPACE_RE = re.compile(r"\s+")
_WORD_CHAR_RE = re.compile(r"\w", re.UNICODE)

CATALOG_PATH = _HAL_ROOT / "loona_core" / "data" / "tinyasr_catalog.json"

DEFAULT_LOONA_CONTEXT = (
    "Loona, Hey Loona, Hello Loona, "
    "Radio ZU, Kiss FM, Europa FM, Magic FM, Digi FM, Virgin Radio, Rock FM, TraLaLa, "
    "YouTube, Spotify, Frozen, Moana, Elsa, Super Pisicuțe, Păienjenel, Spin, Ghost-Spider, "
    "turcoaz, curcubeu, galaxie, neon, cyber, volum, luminozitate, dansează, beatbox, "
    "poveste, banc, glumă, baterie, încărcare, poză, fotografie, vremea"
)

_CATALOG_LOCK = threading.Lock()
_CATALOG_CACHE: Optional[Dict[str, Any]] = None


def load_tinyasr_catalog(catalog_path: Optional[pathlib.Path] = None) -> Dict[str, Any]:
    """Load and cache ``loona_core/data/tinyasr_catalog.json``."""
    global _CATALOG_CACHE
    if catalog_path is None:
        with _CATALOG_LOCK:
            if _CATALOG_CACHE is not None:
                return _CATALOG_CACHE
    fp = pathlib.Path(catalog_path) if catalog_path is not None else CATALOG_PATH
    data: Dict[str, Any] = {"version": 1, "models": {}, "silero_vad": {}, "tinylid": {}}
    if fp.is_file():
        try:
            loaded = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            pass
    if catalog_path is None:
        with _CATALOG_LOCK:
            _CATALOG_CACHE = data
    return data


def _strip_model_suffix(path: pathlib.Path) -> str:
    """Return canonical stem for ``foo.tzf`` or ``foo.tzf.gz`` -> ``foo``."""
    name = path.name
    if name.endswith(".tzf.gz"):
        return name[:-7]
    if name.endswith(".tzf"):
        return name[:-4]
    if name.endswith(".bin.gz"):
        return name[:-7]
    if name.endswith(".bin"):
        return name[:-4]
    if name.endswith(".gz"):
        return path.with_suffix("").stem
    return path.stem


def _uncompressed_path(path: pathlib.Path) -> pathlib.Path:
    return path.with_suffix("") if path.suffix == ".gz" else path


def _default_search_dirs(
    hal_root: Optional[pathlib.Path] = None,
    models_dir: Optional[pathlib.Path] = None,
) -> List[pathlib.Path]:
    """Return ordered list of directories searched for TinyASR / TinyLID models."""
    if models_dir is not None:
        md = pathlib.Path(models_dir)
        sub = md / "tinyasr"
        return [md, sub] if sub != md else [md]
    root = hal_root or _HAL_ROOT
    dirs: List[pathlib.Path] = []
    for d in (
        pathlib.Path("/userdata/loona_hal/models"),
        pathlib.Path("/userdata/loona_hal/models/tinyasr"),
        root / "models",
        root / "models" / "tinyasr",
    ):
        if d not in dirs:
            dirs.append(d)
    return dirs


def _discover_lib_path(
    explicit_lib: Optional[str] = None,
    hal_root: Optional[pathlib.Path] = None,
) -> Optional[pathlib.Path]:
    root = hal_root or _HAL_ROOT
    return _resolve_existing(
        explicit_lib,
        "LOONA_TINYASR_LIB",
        [
            pathlib.Path("/userdata/loona_hal/lib/libtinyasr_loona.so"),
            pathlib.Path("/userdata/loona_hal/bin/libtinyasr_loona.so"),
            root / "build" / "aarch64" / "libtinyasr_loona.so",
            root / "build" / "libtinyasr_loona.so",
        ],
    )


def _discover_vad_path(
    explicit_vad: Optional[str] = None,
    search_dirs: Optional[List[pathlib.Path]] = None,
) -> Optional[pathlib.Path]:
    dirs = search_dirs if search_dirs is not None else _default_search_dirs()
    cands: List[pathlib.Path] = []
    for folder in dirs:
        cands.append(folder / "silero_vad.onnx")
        cands.append(folder / "silero_vad.onnx.gz")
    return _resolve_existing(explicit_vad, "LOONA_TINYASR_VAD", cands)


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


class _HTTPSOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse protocol downgrade from HTTPS to plain HTTP on redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        if not str(newurl).lower().startswith("https://"):
            raise OSError(f"Refusing non-HTTPS redirect for TinyASR download: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class TinyASRModelManager:
    """Catalog-aware on-demand downloader, SHA-256 verifier, and disk manager for TinyASR & TinyLID."""

    def __init__(
        self,
        *,
        models_dir: Optional[str] = None,
        catalog_path: Optional[pathlib.Path] = None,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
        timeout_seconds: float = 120.0,
    ) -> None:
        self._explicit_models_dir = pathlib.Path(models_dir) if models_dir else None
        self._catalog_path = catalog_path
        self._log_cb = log_cb
        self.timeout_seconds = float(timeout_seconds)
        self._lock = threading.Lock()
        # model_id -> {"downloading": bool, "progress": float, "error": str}
        self._dl_state: Dict[str, Dict[str, Any]] = {}

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb:
            self._log_cb(level, "stt.tinyasr", msg)

    def catalog(self) -> Dict[str, Any]:
        return load_tinyasr_catalog(self._catalog_path)

    def search_dirs(self) -> List[pathlib.Path]:
        return _default_search_dirs(models_dir=self._explicit_models_dir)

    def default_target_dir(self) -> pathlib.Path:
        if self._explicit_models_dir is not None:
            return self._explicit_models_dir
        robot_models = pathlib.Path("/userdata/loona_hal/models")
        if robot_models.is_dir():
            return robot_models / "tinyasr"
        return _HAL_ROOT / "models" / "tinyasr"

    def _catalog_entry(self, model_id: str) -> Dict[str, Any]:
        mid = str(model_id or "").strip()
        if not mid or "/" in mid or "\\" in mid or ".." in mid:
            raise ValueError(f"Invalid TinyASR model id: {model_id!r}")
        cat = self.catalog()
        models = cat.get("models") or {}
        if mid in models and isinstance(models[mid], dict):
            return dict(models[mid])
        if mid == "tinylid" and isinstance(cat.get("tinylid"), dict):
            entry = dict(cat["tinylid"])
            entry.setdefault("id", "tinylid")
            entry.setdefault("filename", "tinylid.bin")
            entry.setdefault("bundled", False)
            return entry
        if mid == "silero_vad" and isinstance(cat.get("silero_vad"), dict):
            entry = dict(cat["silero_vad"])
            entry.setdefault("id", "silero_vad")
            entry.setdefault("filename", "silero_vad.onnx")
            entry.setdefault("bundled", False)
            return entry
        raise ValueError(f"Unknown TinyASR model id: {model_id!r}")

    def find_installed(self, model_id: str) -> Optional[pathlib.Path]:
        entry = self._catalog_entry(model_id)
        filename = str(entry.get("filename") or f"{model_id}.tzf")
        for folder in self.search_dirs():
            p = folder / filename
            if p.is_file() and p.stat().st_size > 0:
                return p
            pgz = folder / f"{filename}.gz"
            if pgz.is_file() and pgz.stat().st_size > 0:
                return pgz
        return None

    def list_catalog_models(self, *, active_model_id: str = "") -> List[Dict[str, Any]]:
        cat = self.catalog()
        models = cat.get("models") or {}
        with self._lock:
            dl_snap = {k: dict(v) for k, v in self._dl_state.items()}

        ordered_ids = sorted(
            models.keys(),
            key=lambda mid: (0 if models[mid].get("bundled") else 1, mid),
        )
        out: List[Dict[str, Any]] = []
        for mid in ordered_ids:
            entry = models[mid]
            if not isinstance(entry, dict):
                continue
            installed_p = self.find_installed(mid)
            st = dl_snap.get(mid) or {}
            downloading = bool(st.get("downloading", False))
            progress = float(st.get("progress", 1.0 if installed_p is not None else 0.0))
            if not downloading and installed_p is not None and not st.get("error"):
                progress = 1.0
            size_bytes = int(entry.get("size") or 0)
            out.append(
                {
                    "id": mid,
                    "filename": str(entry.get("filename") or f"{mid}.tzf"),
                    "format": str(entry.get("format") or ""),
                    "languages": list(entry.get("languages") or []),
                    "size": size_bytes,
                    "size_mb": round(size_bytes / (1024.0 * 1024.0), 1),
                    "installed": installed_p is not None,
                    "path": str(installed_p) if installed_p is not None else "",
                    "bundled": bool(entry.get("bundled", False)),
                    "active": bool(active_model_id and active_model_id == mid),
                    "downloading": downloading,
                    "progress": round(progress, 4),
                    "error": str(st.get("error") or ""),
                }
            )
        return out

    def tinylid_status(self) -> Dict[str, Any]:
        cat = self.catalog()
        entry = cat.get("tinylid") if isinstance(cat.get("tinylid"), dict) else {}
        installed_p = self.find_installed("tinylid") if entry else None
        with self._lock:
            st = dict(self._dl_state.get("tinylid") or {})
        size_bytes = int(entry.get("size") or 0)
        downloading = bool(st.get("downloading", False))
        progress = float(st.get("progress", 1.0 if installed_p is not None else 0.0))
        if not downloading and installed_p is not None and not st.get("error"):
            progress = 1.0
        return {
            "id": "tinylid",
            "filename": str(entry.get("filename") or "tinylid.bin"),
            "size": size_bytes,
            "size_mb": round(size_bytes / (1024.0 * 1024.0), 1),
            "languages": int(entry.get("languages") or 78),
            "installed": installed_p is not None,
            "path": str(installed_p) if installed_p is not None else "",
            "bundled": False,
            "downloading": downloading,
            "progress": round(progress, 4),
            "error": str(st.get("error") or ""),
        }

    def models_for_languages(
        self,
        langs: List[str],
        *,
        include_bundled: bool = False,
    ) -> List[str]:
        """Resolve a deduplicated list of catalog model IDs covering ``langs``."""
        cat_models = self.catalog().get("models") or {}
        seen: set = set()
        out: List[str] = []
        for raw in langs or []:
            code = resolve_lang_code(raw, default="")
            if not code or code not in LANGUAGE_REGISTRY:
                continue
            prof = get_language(code)
            if not prof.tinyasr_models:
                continue
            # Prefer first downloadable model (or first model if include_bundled)
            chosen: Optional[str] = None
            for mid in prof.tinyasr_models:
                entry = cat_models.get(mid)
                if not isinstance(entry, dict):
                    continue
                if entry.get("bundled") and not include_bundled:
                    continue
                chosen = mid
                break
            if chosen is None and include_bundled:
                chosen = prof.tinyasr_models[0]
            if chosen and chosen not in seen:
                seen.add(chosen)
                out.append(chosen)
        return out

    def download_model(
        self,
        model_id: str,
        target_dir: Optional[str] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
        *,
        force: bool = False,
    ) -> pathlib.Path:
        """Download a catalog model (``.tzf.gz`` / ``tinylid.bin.gz`` / ``silero_vad.onnx.gz``),
        verify strict SHA-256 when specified in catalog, and atomically decompress via ``.tmp`` + ``os.replace()``.
        """
        entry = self._catalog_entry(model_id)
        mid = str(entry.get("id") or model_id)
        filename = str(entry.get("filename") or f"{mid}.tzf")
        url = str(entry.get("url") or "").strip()
        expected_sha = str(entry.get("sha256") or "").strip().lower()
        expected_size = int(entry.get("size") or 0)

        dest_dir = pathlib.Path(target_dir) if target_dir is not None else self.default_target_dir()
        dest_path = dest_dir / filename

        if not force:
            if target_dir is not None:
                if dest_path.is_file() and dest_path.stat().st_size > 0:
                    return dest_path
            else:
                existing = self.find_installed(mid)
                if existing is not None:
                    return _ensure_uncompressed(existing, self._log_cb)

        if not url:
            if entry.get("bundled"):
                existing = self.find_installed(mid)
                if existing is not None:
                    return _ensure_uncompressed(existing, self._log_cb)
                raise ValueError(f"Bundled model {mid!r} has no remote download URL")
            raise ValueError(f"Model {mid!r} has no download URL")

        with self._lock:
            cur = self._dl_state.get(mid)
            if cur and cur.get("downloading"):
                raise RuntimeError(f"Download already in progress for model {mid!r}")
            self._dl_state[mid] = {"downloading": True, "progress": 0.0, "error": ""}

        dest_dir.mkdir(parents=True, exist_ok=True)
        # Guard robot /userdata from ever running out of disk space during .gz download + decompression
        need_bytes = max(expected_size * 2 + 50 * 1024 * 1024, 120 * 1024 * 1024)
        try:
            free_bytes = shutil.disk_usage(str(dest_dir)).free
        except OSError:
            free_bytes = need_bytes
        if free_bytes < need_bytes:
            with self._lock:
                self._dl_state[mid] = {
                    "downloading": False,
                    "progress": 0.0,
                    "error": f"Insufficient disk space ({free_bytes // (1024 * 1024)} MB free, need {need_bytes // (1024 * 1024)} MB)",
                }
            raise OSError(
                f"Insufficient disk space for {mid}: {free_bytes // (1024 * 1024)} MB free, "
                f"need at least {need_bytes // (1024 * 1024)} MB"
            )
        suffix_id = f"{os.getpid()}.{threading.get_ident()}"
        is_gzip = url.lower().endswith(".gz")
        dl_tmp = dest_dir / f".{filename}.dl.{suffix_id}.tmp"
        out_tmp = dest_dir / f".{filename}.out.{suffix_id}.tmp"

        try:
            self._log("INFO", f"Downloading TinyASR asset {mid} -> {dest_path} ...")
            if url.lower().startswith("https://"):
                opener = urllib.request.build_opener(_HTTPSOnlyRedirectHandler())
            else:
                opener = urllib.request.build_opener()
            req = urllib.request.Request(url, headers={"User-Agent": "loona-hal/1.0"})

            sha = hashlib.sha256()
            downloaded = 0
            with opener.open(req, timeout=self.timeout_seconds) as resp:
                hdr_len = resp.headers.get("Content-Length")
                total = int(hdr_len) if (hdr_len and str(hdr_len).isdigit()) else expected_size
                with open(str(dl_tmp), "wb") as fout:
                    while True:
                        chunk = resp.read(131072)
                        if not chunk:
                            break
                        fout.write(chunk)
                        sha.update(chunk)
                        downloaded += len(chunk)
                        frac = min(0.95, downloaded / float(total)) if total > 0 else 0.0
                        with self._lock:
                            self._dl_state[mid]["progress"] = frac
                        if progress_cb is not None:
                            try:
                                progress_cb(downloaded, total)
                            except Exception:
                                pass

            actual_sha = sha.hexdigest().lower()
            if expected_sha and actual_sha != expected_sha:
                raise ValueError(
                    f"SHA-256 mismatch for {mid}: expected {expected_sha}, got {actual_sha}"
                )

            if is_gzip:
                with gzip.open(str(dl_tmp), "rb") as fin, open(str(out_tmp), "wb") as fout:
                    while True:
                        buf = fin.read(1024 * 1024)
                        if not buf:
                            break
                        fout.write(buf)
                os.replace(str(out_tmp), str(dest_path))
                try:
                    dl_tmp.unlink()
                except OSError:
                    pass
            else:
                os.replace(str(dl_tmp), str(dest_path))

            with self._lock:
                self._dl_state[mid] = {"downloading": False, "progress": 1.0, "error": ""}
            if progress_cb is not None:
                try:
                    final_total = expected_size or downloaded
                    progress_cb(final_total, final_total)
                except Exception:
                    pass
            self._log("INFO", f"Installed TinyASR asset {mid} ({dest_path.stat().st_size} bytes)")
            return dest_path
        except Exception as exc:
            for tmp_p in (dl_tmp, out_tmp):
                try:
                    if tmp_p.exists():
                        tmp_p.unlink()
                except OSError:
                    pass
            with self._lock:
                self._dl_state[mid] = {"downloading": False, "progress": 0.0, "error": str(exc)}
            self._log("ERROR", f"Download failed for {mid}: {exc}")
            raise

    def delete_model(self, model_id: str) -> bool:
        """Delete a downloaded non-bundled model file from disk."""
        entry = self._catalog_entry(model_id)
        mid = str(entry.get("id") or model_id)
        if entry.get("bundled"):
            raise ValueError(f"Cannot delete bundled model {mid!r}")
        with self._lock:
            cur = self._dl_state.get(mid)
            if cur and cur.get("downloading"):
                raise RuntimeError(f"Cannot delete {mid!r} while download is in progress")

        filename = str(entry.get("filename") or f"{mid}.tzf")
        removed = False
        for folder in self.search_dirs():
            for cand in (folder / filename, folder / f"{filename}.gz"):
                if cand.is_file():
                    cand.unlink()
                    removed = True
        if removed:
            with self._lock:
                self._dl_state[mid] = {"downloading": False, "progress": 0.0, "error": ""}
            self._log("INFO", f"Deleted TinyASR asset {mid}")
        return removed


class TinyLIDDetector:
    """Thread-safe spoken language detector backed by ``tinylid_*`` symbols in ``libtinyasr_loona.so``.

    Safe to construct even when ``tinylid.bin`` or ``libtinyasr_loona.so`` is absent:
    ``detect()`` cleanly returns ``("", 0.0)`` without raising.
    """

    def __init__(
        self,
        *,
        lib_path: Optional[str] = None,
        model_path: Optional[str] = None,
        vad_path: Optional[str] = None,
        models_dir: Optional[str] = None,
        threads: int = 2,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        self._explicit_lib = lib_path
        self._explicit_model = model_path
        self._explicit_vad = vad_path
        self._explicit_models_dir = pathlib.Path(models_dir) if models_dir else None
        self.threads = max(1, min(8, int(threads)))
        self._log_cb = log_cb

        self._lock = threading.Lock()
        self._lib: Optional[ctypes.CDLL] = None
        self._model: Optional[ctypes.c_void_p] = None
        self._languages: List[str] = []
        self._has_vad: bool = False
        self._resolved_model: Optional[pathlib.Path] = None
        self._last_error: str = ""

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb:
            self._log_cb(level, "lid.tinylid", msg)

    def _discover_paths(self) -> Tuple[Optional[pathlib.Path], Optional[pathlib.Path], Optional[pathlib.Path]]:
        dirs = _default_search_dirs(models_dir=self._explicit_models_dir)
        lib_p = _discover_lib_path(self._explicit_lib)
        lid_cands: List[pathlib.Path] = []
        for folder in dirs:
            lid_cands.append(folder / "tinylid.bin")
            lid_cands.append(folder / "tinylid.bin.gz")
        model_p = _resolve_existing(self._explicit_model, "LOONA_TINYLID_MODEL", lid_cands)
        vad_p = _discover_vad_path(self._explicit_vad, dirs)
        return lib_p, model_p, vad_p

    def is_available(self) -> bool:
        lib_p, model_p, _ = self._discover_paths()
        return bool(lib_p and model_p)

    def _bind_lib(self, lib_path: pathlib.Path) -> ctypes.CDLL:
        lib = ctypes.CDLL(str(lib_path))
        c_vp = ctypes.c_void_p
        c_cp = ctypes.c_char_p
        c_sz = ctypes.c_size_t
        c_u32 = ctypes.c_uint32
        c_i32 = ctypes.c_int32
        c_i64 = ctypes.c_int64
        c_fp = ctypes.POINTER(ctypes.c_float)

        lib.tinylid_load.argtypes = [c_vp, c_sz]
        lib.tinylid_load.restype = c_vp

        lib.tinylid_free.argtypes = [c_vp]
        lib.tinylid_free.restype = None

        lib.tinylid_num_languages.argtypes = [c_vp]
        lib.tinylid_num_languages.restype = c_u32

        lib.tinylid_language.argtypes = [c_vp, c_u32]
        lib.tinylid_language.restype = c_cp

        lib.tinylid_set_vad.argtypes = [c_vp, c_vp, c_sz]
        lib.tinylid_set_vad.restype = c_i32

        lib.tinylid_speech.argtypes = [c_vp, c_fp, c_sz, c_fp]
        lib.tinylid_speech.restype = c_i64

        lib.tinylid_predict.argtypes = [c_vp, c_fp, c_sz, c_u32, c_i32, c_fp]
        lib.tinylid_predict.restype = c_i32

        lib.tinylid_restrict.argtypes = [c_vp, c_fp, c_cp, c_fp]
        lib.tinylid_restrict.restype = c_i32

        if hasattr(lib, "tinylid_set_threads"):
            lib.tinylid_set_threads.argtypes = [c_vp, c_u32]
            lib.tinylid_set_threads.restype = None
        if hasattr(lib, "tinylid_predict_parallel"):
            lib.tinylid_predict_parallel.argtypes = [c_vp, c_fp, c_sz, c_u32, c_i32, c_fp]
            lib.tinylid_predict_parallel.restype = c_i32
        return lib

    def _ensure_loaded_locked(self) -> bool:
        if self._model is not None and self._lib is not None:
            return True
        lib_p, model_p, vad_p = self._discover_paths()
        if not lib_p or not model_p:
            return False
        try:
            raw_model = _ensure_uncompressed(model_p, self._log_cb)
            lib = self._bind_lib(lib_p)
            model_bytes = raw_model.read_bytes()
            if not model_bytes:
                return False
            buf = (ctypes.c_uint8 * len(model_bytes)).from_buffer_copy(model_bytes)
            m = lib.tinylid_load(ctypes.cast(buf, ctypes.c_void_p), len(model_bytes))
            if not m:
                self._last_error = f"tinylid_load returned NULL for {raw_model.name}"
                return False

            try:
                n_langs = int(lib.tinylid_num_languages(m))
                langs: List[str] = []
                for i in range(n_langs):
                    raw_l = lib.tinylid_language(m, i)
                    langs.append(raw_l.decode("utf-8", "replace") if raw_l else "")

                has_vad = False
                if vad_p is not None:
                    try:
                        raw_vad = _ensure_uncompressed(vad_p, self._log_cb)
                        vad_bytes = raw_vad.read_bytes()
                        if vad_bytes:
                            vbuf = (ctypes.c_uint8 * len(vad_bytes)).from_buffer_copy(vad_bytes)
                            if int(lib.tinylid_set_vad(m, ctypes.cast(vbuf, ctypes.c_void_p), len(vad_bytes))) == 0:
                                has_vad = True
                    except Exception:
                        has_vad = False

                if self.threads > 1 and hasattr(lib, "tinylid_set_threads"):
                    lib.tinylid_set_threads(m, self.threads)
            except Exception:
                try:
                    lib.tinylid_free(m)
                except Exception:
                    pass
                raise

            self._lib = lib
            self._model = ctypes.c_void_p(m)
            self._languages = langs
            self._has_vad = has_vad
            self._resolved_model = raw_model
            self._last_error = ""
            self._log("INFO", f"Loaded {raw_model.name} ({len(langs)} langs, vad={has_vad})")
            return True
        except Exception as exc:
            self._last_error = str(exc)
            self._log("WARN", f"TinyLID unavailable: {exc}")
            return False

    def detect(self, wav_bytes: bytes, allowed_langs: Optional[List[str]] = None) -> Tuple[str, float]:
        """Detect spoken language from WAV/PCM bytes.

        Returns ``(lang_code, confidence)`` or ``("", 0.0)`` when ``tinylid.bin`` is
        not installed, audio has no speech, or detection fails.
        """
        if not wav_bytes or len(wav_bytes) < 64:
            return "", 0.0
        pcm16, n_samples, _ = _extract_wav_pcm16_16k(wav_bytes)
        if n_samples <= 0:
            return "", 0.0
        # TinyLID uses at most the first 30 seconds of 16 kHz audio
        max_samples = 16000 * 30
        if n_samples > max_samples:
            n_samples = max_samples
            pcm16 = pcm16[: n_samples * 2]

        with self._lock:
            if not self._ensure_loaded_locked():
                return "", 0.0
            lib = self._lib
            m = self._model
            n_langs = len(self._languages)
            if lib is None or m is None or n_langs <= 0:
                return "", 0.0

            inv = 1.0 / 32768.0
            samples_i16 = struct.unpack(f"<{n_samples}h", pcm16)
            audio_arr = (ctypes.c_float * n_samples)(*(s * inv for s in samples_i16))

            in_arr = audio_arr
            in_n = n_samples
            if self._has_vad:
                speech_arr = (ctypes.c_float * n_samples)()
                n_speech = int(lib.tinylid_speech(m, audio_arr, n_samples, speech_arr))
                if n_speech == 0:
                    return "", 0.0
                if n_speech > 0:
                    in_arr = speech_arr
                    in_n = n_speech

            probs = (ctypes.c_float * n_langs)()
            if self.threads > 1 and hasattr(lib, "tinylid_predict_parallel"):
                rc = int(lib.tinylid_predict_parallel(m, in_arr, in_n, 16000, 0, probs))
            else:
                rc = int(lib.tinylid_predict(m, in_arr, in_n, 16000, 0, probs))
            if rc != 0:
                return "", 0.0

            active_probs = probs
            if allowed_langs:
                mapped: List[str] = []
                for raw_l in allowed_langs:
                    code = resolve_lang_code(raw_l, default=str(raw_l or "").strip().lower())
                    if not code:
                        continue
                    lid_code = get_language(code).tinyasr_lang_code if code in LANGUAGE_REGISTRY else code
                    if lid_code not in mapped:
                        mapped.append(lid_code)
                if mapped:
                    restricted = (ctypes.c_float * n_langs)()
                    r_rc = int(lib.tinylid_restrict(m, probs, ",".join(mapped).encode("utf-8"), restricted))
                    if r_rc == 0:
                        active_probs = restricted

            best_code = ""
            best_prob = 0.0
            for idx, code in enumerate(self._languages):
                cl = code.lower()
                if not cl or cl in ("nospeech", "other"):
                    continue
                p = float(active_probs[idx])
                if p > best_prob:
                    best_prob = p
                    best_code = code

            if not best_code:
                return "", 0.0
            norm_code = resolve_lang_code(best_code, default=best_code.split("-", 1)[0].lower())
            return norm_code, round(best_prob, 4)

    def unload(self) -> None:
        with self._lock:
            if self._lib is not None and self._model is not None:
                try:
                    self._lib.tinylid_free(self._model)
                except Exception:
                    pass
            self._model = None
            self._languages = []
            self._has_vad = False

    def close(self) -> None:
        self.unload()

    def status(self) -> Dict[str, Any]:
        lib_p, model_p, _ = self._discover_paths()
        return {
            "available": bool(lib_p and model_p),
            "loaded": self._model is not None,
            "model": self._resolved_model.name if self._resolved_model else (model_p.name if model_p else ""),
            "languages": len(self._languages),
            "has_vad": self._has_vad,
            "last_error": self._last_error,
        }


class TinyASRLocalSTT:
    """Thread-safe local offline multilingual STT backed by ``libtinyasr_loona.so``."""

    def __init__(
        self,
        *,
        lib_path: Optional[str] = None,
        model_path: Optional[str] = None,
        vad_path: Optional[str] = None,
        models_dir: Optional[str] = None,
        language: str = "ro",
        threads: int = 4,
        beam: int = 1,
        pad_ms: int = 260,
        use_context: bool = False,
        context_text: Optional[str] = None,
        context_score: float = 1.5,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
    ):
        self._explicit_lib = lib_path
        self._explicit_model = model_path
        self._explicit_vad = vad_path
        self._explicit_models_dir = pathlib.Path(models_dir) if models_dir else None
        raw_lang = str(language or "ro").strip().lower() or "ro"
        self.language = resolve_lang_code(raw_lang, default=raw_lang)
        self.threads = max(1, min(8, int(threads)))
        self.beam = max(0, min(8, int(beam)))
        self.pad_ms = max(0, min(1000, int(pad_ms)))
        self.use_context = bool(use_context)
        if context_text is not None:
            self.context_text = str(context_text)
        elif self.language == "ro":
            self.context_text = DEFAULT_LOONA_CONTEXT
        else:
            pack = get_locale_pack(self.language)
            self.context_text = pack.tinyasr_context or DEFAULT_LOONA_CONTEXT
        self.context_score = float(context_score)
        self._log_cb = log_cb

        self.manager = TinyASRModelManager(models_dir=models_dir, log_cb=log_cb)

        self._lock = threading.Lock()
        self._lib: Optional[ctypes.CDLL] = None
        self._models: Optional[ctypes.c_void_p] = None
        self._resolved_lib: Optional[pathlib.Path] = None
        self._resolved_model: Optional[pathlib.Path] = None
        self._resolved_vad: Optional[pathlib.Path] = None
        self._supported_langs: List[str] = []
        self._active_tinyasr_lang: str = (
            get_language(self.language).tinyasr_lang_code
            if self.language in LANGUAGE_REGISTRY
            else self.language
        )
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

    def _preferred_model_ids(self, lang: str) -> List[str]:
        cat_models = load_tinyasr_catalog().get("models") or {}
        resolved = resolve_lang_code(lang, default="")
        out: List[str] = []
        lang_codes = {str(lang or "").strip().lower()}
        if resolved and resolved in LANGUAGE_REGISTRY:
            prof = get_language(resolved)
            lang_codes.add(resolved)
            lang_codes.add(prof.tinyasr_lang_code)
            for mid in prof.tinyasr_models:
                if mid not in out:
                    out.append(mid)
        for mid, entry in cat_models.items():
            if not isinstance(entry, dict) or mid in out:
                continue
            mlangs = {str(x).lower() for x in (entry.get("languages") or [])}
            if mlangs & lang_codes:
                out.append(mid)
        return out

    def _discover_model_path(self, search_dirs: List[pathlib.Path]) -> Optional[pathlib.Path]:
        # 1. Explicit model path or env override always wins
        explicit_hit = _resolve_existing(self._explicit_model, "LOONA_TINYASR_MODEL", [])
        if explicit_hit is not None:
            return explicit_hit

        cat_models = load_tinyasr_catalog().get("models") or {}
        # 2. Catalog-preferred models for self.language (in preference order)
        for mid in self._preferred_model_ids(self.language):
            entry = cat_models.get(mid) if isinstance(cat_models.get(mid), dict) else {}
            fname = str(entry.get("filename") or f"{mid}.tzf")
            for folder in search_dirs:
                p = folder / fname
                if p.is_file():
                    return p
                pgz = folder / f"{fname}.gz"
                if pgz.is_file():
                    return pgz

        # 3. Legacy single-model fallback ONLY for custom/non-catalog .tzf files
        #    (so unrelated catalog bundles like ro-romgleza-v1.tzf are never mis-selected for Polish/Japanese)
        known_ids = set(cat_models.keys())
        for folder in search_dirs:
            if not folder.is_dir():
                continue
            for pattern in ("*.tzf", "*.tzf.gz"):
                for cand in sorted(folder.glob(pattern)):
                    if _strip_model_suffix(cand) not in known_ids:
                        return cand
        return None

    def _discover_paths(self) -> Tuple[Optional[pathlib.Path], Optional[pathlib.Path], Optional[pathlib.Path]]:
        here = pathlib.Path(__file__).resolve().parent
        hal_root = here.parent
        search_dirs = _default_search_dirs(hal_root=hal_root, models_dir=self._explicit_models_dir)
        lib_p = _discover_lib_path(self._explicit_lib, hal_root=hal_root)
        model_p = self._discover_model_path(search_dirs)
        vad_p = _discover_vad_path(self._explicit_vad, search_dirs)
        return lib_p, model_p, vad_p

    def _select_model_lang_code(self, langs: List[str], model_path: Optional[pathlib.Path]) -> str:
        """Pick the valid language code inside a loaded TinyASR model for ``self.language``."""
        resolved = resolve_lang_code(self.language, default="")
        prof = get_language(resolved) if (resolved and resolved in LANGUAGE_REGISTRY) else None
        tiny_code = prof.tinyasr_lang_code if prof is not None else self.language

        if not langs:
            return tiny_code

        lower_map = {str(l).lower(): str(l) for l in langs}
        for cand in (tiny_code.lower(), self.language.lower()):
            if cand in lower_map:
                return lower_map[cand]

        # Handle dialect/script subtags (e.g. "uz" -> "uz_cyrillic", "ku" -> "ku-Sorani")
        for cand in (tiny_code.lower(), self.language.lower()):
            for l in langs:
                ll = str(l).lower()
                if ll.startswith(cand + "_") or ll.startswith(cand + "-"):
                    return str(l)

        # Bilingual fine-tune compatibility (e.g. ro-romgleza-v1 supports "en" using internal "ro" code)
        stem = _strip_model_suffix(model_path) if model_path is not None else ""
        if ("ro-romgleza" in stem.lower() or stem == "ro-romgleza-v1") and self.language == "en" and "ro" in lower_map:
            return lower_map["ro"]

        cat_entry = (load_tinyasr_catalog().get("models") or {}).get(stem)
        if isinstance(cat_entry, dict) and len(langs) == 1:
            cat_langs = {str(x).lower() for x in (cat_entry.get("languages") or [])}
            if self.language.lower() in cat_langs or tiny_code.lower() in cat_langs:
                return str(langs[0])

        mname = model_path.name if model_path is not None else ""
        raise RuntimeError(f"Model {mname} does not support language '{self.language}' (has {langs})")

    def _model_name(self) -> str:
        return self._resolved_model.name if self._resolved_model else ""

    def _active_model_id(self) -> str:
        if self._resolved_model is not None:
            return _strip_model_suffix(self._resolved_model)
        _, model_p, _ = self._discover_paths()
        return _strip_model_suffix(model_p) if model_p is not None else ""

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
            self._last_error = f"no TinyASR model (*.tzf) installed for language '{self.language}'"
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

        try:
            active_lang = self._select_model_lang_code(langs, raw_model)
        except RuntimeError as exc:
            lib.tinyasr_free(m)
            self._last_error = str(exc)
            raise

        lib.tinyasr_set_threads(m, self.threads)
        self._lib = lib
        self._models = ctypes.c_void_p(m)
        self._resolved_lib = lib_p
        self._resolved_model = raw_model
        self._resolved_vad = raw_vad
        self._supported_langs = langs
        self._active_tinyasr_lang = active_lang
        self._api_version = ver
        self._load_ms = int((time.monotonic() - t0) * 1000)
        self._last_error = ""
        self._log(
            "INFO",
            f"Loaded {raw_model.name} (api=v{ver}, lang={self.language}->{active_lang}, "
            f"langs={langs}, threads={self.threads}, beam={self.beam}) in {self._load_ms}ms",
        )

    def _unload_locked(self) -> None:
        if self._lib is not None and self._models is not None:
            try:
                self._lib.tinyasr_free(self._models)
            except Exception:
                pass
        self._models = None
        self._resolved_model = None
        self._supported_langs = []

    def set_language(self, lang: str, *, auto_unload: bool = True) -> bool:
        """Switch active STT language, refreshing context text and unloading the previous
        ``.tzf`` model from RAM if the target bundle changed (keeping only ONE model in RAM).

        Returns ``True`` if a compatible local TinyASR model file is currently installed.
        """
        raw = str(lang or "ro").strip().lower() or "ro"
        new_lang = resolve_lang_code(raw, default=raw)
        with self._lock:
            self.language = new_lang
            pack = get_locale_pack(new_lang)
            if pack.tinyasr_context:
                self.context_text = pack.tinyasr_context
            elif new_lang == "ro":
                self.context_text = DEFAULT_LOONA_CONTEXT

            _, new_model_p, _ = self._discover_paths()
            new_uncomp = _uncompressed_path(new_model_p) if new_model_p is not None else None
            loaded_model = self._resolved_model

            if self._models is not None:
                same_file = (
                    new_uncomp is not None
                    and loaded_model is not None
                    and os.path.normpath(str(new_uncomp)) == os.path.normpath(str(loaded_model))
                )
                if same_file:
                    try:
                        self._active_tinyasr_lang = self._select_model_lang_code(
                            self._supported_langs, loaded_model
                        )
                    except RuntimeError:
                        if auto_unload:
                            self._unload_locked()
                            self._log("INFO", f"Unloaded TinyASR model after language switch to '{new_lang}'")
                elif auto_unload:
                    self._unload_locked()
                    self._log("INFO", f"Unloaded previous TinyASR model on switch to '{new_lang}'")
            else:
                self._active_tinyasr_lang = (
                    get_language(new_lang).tinyasr_lang_code
                    if new_lang in LANGUAGE_REGISTRY
                    else new_lang
                )

            return new_model_p is not None

    def configure(
        self,
        *,
        threads: Optional[int] = None,
        beam: Optional[int] = None,
        pad_ms: Optional[int] = None,
        use_context: Optional[bool] = None,
        context_text: Optional[str] = None,
        language: Optional[str] = None,
    ) -> None:
        if language is not None:
            self.set_language(language)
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
            was_loaded = self._models is not None
            self._unload_locked()
            if was_loaded:
                self._log("INFO", "Unloaded TinyASR model from RAM")

    def close(self) -> None:
        self.unload()

    # ── Catalog & Model Management delegates ─────────────────────────────────

    def list_catalog_models(self) -> List[Dict[str, Any]]:
        return self.manager.list_catalog_models(active_model_id=self._active_model_id())

    def download_model(
        self,
        model_id: str,
        target_dir: Optional[str] = None,
        progress_cb: Optional[Callable[[int, int], None]] = None,
    ) -> Dict[str, Any]:
        dest = self.manager.download_model(model_id, target_dir=target_dir, progress_cb=progress_cb)
        # If this newly downloaded model serves the active language (replacing a fallback), switch to it immediately
        try:
            self.set_language(self.language, auto_unload=True)
        except Exception as exc:
            self._log("WARN", f"Post-download language refresh failed: {exc}")
        size_bytes = int(dest.stat().st_size) if dest.is_file() else 0
        return {
            "ok": True,
            "model_id": str(model_id),
            "filename": dest.name,
            "path": str(dest),
            "size": size_bytes,
            "installed": dest.is_file(),
        }

    def delete_model(self, model_id: str) -> Dict[str, Any]:
        # Unload cleanly if the model being deleted is currently loaded in RAM
        entry = self.manager._catalog_entry(model_id)
        if entry.get("bundled"):
            raise ValueError(f"Cannot delete bundled model {model_id!r}")
        mid = str(entry.get("id") or model_id)
        with self._lock:
            if self._resolved_model is not None and _strip_model_suffix(self._resolved_model) == mid:
                self._unload_locked()
                self._log("INFO", f"Unloaded active model {mid} before deletion")
        deleted = self.manager.delete_model(mid)
        return {
            "ok": True,
            "model_id": mid,
            "deleted": bool(deleted),
            "installed": self.manager.find_installed(mid) is not None,
        }

    def models_status(self) -> Dict[str, Any]:
        return {
            "language": self.language,
            "active_model": self._active_model_id(),
            "models": self.list_catalog_models(),
            "tinylid": self.manager.tinylid_status(),
        }

    def status(self) -> Dict[str, Any]:
        lib_p, model_p, vad_p = self._discover_paths()
        return {
            "available": bool(lib_p and model_p and vad_p),
            "loaded": self._models is not None,
            "model": (self._resolved_model.name if self._resolved_model else (model_p.name if model_p else "")),
            "model_id": self._active_model_id(),
            "language": self.language,
            "active_tinyasr_lang": self._active_tinyasr_lang,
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
            active_code = self._active_tinyasr_lang or (
                get_language(self.language).tinyasr_lang_code
                if self.language in LANGUAGE_REGISTRY
                else self.language
            )
            f = lib.tinyasr_file_new(m, active_code.encode("utf-8"), int(self.beam))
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
            "tinyasr_lang": active_code,
            "beam": str(self.beam),
            "threads": str(self.threads),
            "infer_ms": str(infer_ms),
            "audio_ms": str(audio_ms),
            "rtf": f"{rtf:.3f}",
            "x_rt": f"{(audio_sec / infer_sec):.2f}",
            "bytes": str(len(body)),
        }
        return text, meta
