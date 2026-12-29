"""Spatial Flight Recorder: records every SLAM tick (raw 8x8 ToF, odometry, wheel speeds, commands,
turn metadata, SLAM output, events), periodic map snapshots and optional camera frames into a session
folder, and packs it as a single downloadable ZIP for exact offline replay (``tools/spatial_replay.py``).

Pure Python 3.8+ stdlib. Designed for Loona's /userdata (bounded size + duration, append-only JSONL).
"""
from __future__ import annotations

import base64
import io
import itertools
import json
import pathlib
import re
import shutil
import threading
import time
import zipfile
from typing import Any, Dict, List, Optional

RECORDER_FORMAT_VERSION = 1

# "20260101_120000_label": must start with an alphanumeric, so "." and ".." can never match.
_SESSION_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_\-]{0,79}\Z")


def _safe_label(label: str) -> str:
    s = re.sub(r"[^A-Za-z0-9_\-]+", "_", (label or "").strip())[:40].strip("_")
    return s or "run"


class SpatialRecorder:
    """Append-only, size/duration-bounded session recorder for live SLAM debugging."""

    def __init__(
        self,
        root_dir: pathlib.Path,
        max_duration_s: float = 1800.0,
        max_bytes: int = 350 * 1024 * 1024,
        max_sessions: int = 12,
        min_free_bytes: int = 250 * 1024 * 1024,
    ) -> None:
        self.root = pathlib.Path(root_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_duration_s = float(max_duration_s)
        self.max_bytes = int(max_bytes)
        self.max_sessions = int(max_sessions)
        self.min_free_bytes = int(min_free_bytes)  # the maps live on the same disk: never fill it up
        self._lock = threading.Lock()
        self.active: bool = False
        self.session_id: Optional[str] = None
        self._dir: Optional[pathlib.Path] = None
        self._ticks_fh: Optional[Any] = None
        self._events_fh: Optional[Any] = None
        self._maps_fh: Optional[Any] = None
        self._start_ts: float = 0.0
        self._ticks: int = 0
        self._frames: int = 0
        self._bytes: int = 0
        self._last_map_snap_ts: float = 0.0
        self._last_frame_ts: float = 0.0
        self._last_frame_sig: Optional[int] = None
        self._stop_reason: str = ""
        self._unflushed: int = 0

    # ---------------- Lifecycle ----------------

    def start(self, label: str = "", meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self._lock:
            if self.active:
                return {"ok": True, "already_active": True, **self._status_locked()}
            self._prune_old_sessions_locked()
            if self._disk_is_full():
                return {"ok": False, "reason": "disk_full", **self._status_locked()}
            base = time.strftime("%Y%m%d_%H%M%S") + "_" + _safe_label(label)
            for n in itertools.count(1):
                sid = base if n == 1 else f"{base}_{n}"
                try:
                    (self.root / sid).mkdir(parents=True)
                    break
                except FileExistsError:  # two recordings within the same second
                    continue
            d = self.root / sid
            (d / "frames").mkdir()
            self._dir = d
            self.session_id = sid
            self._ticks_fh = open(d / "ticks.jsonl", "w", encoding="utf-8")
            self._events_fh = open(d / "events.jsonl", "w", encoding="utf-8")
            self._maps_fh = open(d / "map_snapshots.jsonl", "w", encoding="utf-8")
            self._start_ts = time.time()
            self._ticks = 0
            self._frames = 0
            self._bytes = 0
            self._last_map_snap_ts = 0.0
            self._last_frame_ts = 0.0
            self._last_frame_sig = None
            self._stop_reason = ""
            self._unflushed = 0
            meta_out = {
                "format_version": RECORDER_FORMAT_VERSION,
                "session_id": sid,
                "label": label,
                "started_at": round(self._start_ts, 3),
                **(meta or {}),
            }
            (d / "meta.json").write_text(json.dumps(meta_out, ensure_ascii=False, indent=2), encoding="utf-8")
            self.active = True
            return {"ok": True, **self._status_locked()}

    def stop(self, reason: str = "user", final_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        with self._lock:
            return self._stop_locked(reason, final_meta)

    def _stop_locked(self, reason: str, final_meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        if not self.active:
            return {"ok": True, "active": False}
        for fh in (self._ticks_fh, self._events_fh, self._maps_fh):
            try:
                if fh is not None:
                    fh.flush()
                    fh.close()
            except Exception:
                pass
        self._ticks_fh = self._events_fh = self._maps_fh = None
        self._stop_reason = reason
        if self._dir is not None:
            try:
                mp = self._dir / "meta.json"
                m = json.loads(mp.read_text(encoding="utf-8")) if mp.exists() else {}
                m.update({
                    "stopped_at": round(time.time(), 3),
                    "duration_s": round(time.time() - self._start_ts, 2),
                    "ticks": self._ticks,
                    "frames": self._frames,
                    "stop_reason": reason,
                })
                if final_meta:
                    m["final"] = final_meta
                mp.write_text(json.dumps(m, ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception:
                pass
        st = self._status_locked()
        self.active = False
        st["active"] = False
        return {"ok": True, **st}

    # ---------------- Writers ----------------

    def _write_line(self, fh: Any, obj: Dict[str, Any]) -> None:
        line = json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"
        fh.write(line)
        self._bytes += len(line)
        self._unflushed += 1
        if self._unflushed >= 25:
            fh.flush()
            self._unflushed = 0

    def _check_limits_locked(self) -> None:
        if not self.active:
            return
        if (time.time() - self._start_ts) >= self.max_duration_s:
            self._stop_locked("max_duration")
        elif self._bytes >= self.max_bytes:
            self._stop_locked("max_bytes")
        elif self._ticks % 100 == 99 and self._disk_is_full():
            self._stop_locked("disk_full")

    def _disk_is_full(self) -> bool:
        try:
            return shutil.disk_usage(self.root).free < self.min_free_bytes
        except OSError:
            return False

    def log_tick(self, rec: Dict[str, Any]) -> None:
        if not self.active:
            return
        with self._lock:
            if not self.active or self._ticks_fh is None:
                return
            try:
                self._write_line(self._ticks_fh, rec)
                self._ticks += 1
            except Exception:
                pass
            self._check_limits_locked()

    def save_start_map(self, data: Dict[str, Any]) -> None:
        """The map as it was before the first recorded change (only when the recording continues one)."""
        with self._lock:
            if not self.active or self._dir is None:
                return
            try:
                text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
                (self._dir / "start_map.json").write_text(text, encoding="utf-8")
                self._bytes += len(text)
            except Exception:
                pass

    def log_event(self, ev: Dict[str, Any]) -> None:
        if not self.active:
            return
        with self._lock:
            if not self.active or self._events_fh is None:
                return
            try:
                self._write_line(self._events_fh, ev)
                self._events_fh.flush()
            except Exception:
                pass

    def want_map_snapshot(self, period_s: float = 4.0) -> bool:
        return self.active and (time.time() - self._last_map_snap_ts) >= period_s

    def log_map_snapshot(self, snap: Dict[str, Any]) -> None:
        if not self.active:
            return
        with self._lock:
            if not self.active or self._maps_fh is None:
                return
            self._last_map_snap_ts = time.time()
            try:
                self._write_line(self._maps_fh, snap)
                self._maps_fh.flush()
            except Exception:
                pass
            self._check_limits_locked()

    def save_frame(self, jpeg: bytes, source: str = "camera", ts: Optional[float] = None, min_period_s: float = 0.8) -> bool:
        """Store a JPEG frame (dedup by content signature, rate limited)."""
        if not self.active or not jpeg or len(jpeg) < 200:
            return False
        now = time.time() if ts is None else float(ts)
        with self._lock:
            if not self.active or self._dir is None:
                return False
            if (now - self._last_frame_ts) < min_period_s:
                return False
            sig = hash((len(jpeg), jpeg[:64], jpeg[-64:]))
            if sig == self._last_frame_sig:
                return False
            self._last_frame_sig = sig
            self._last_frame_ts = now
            fname = f"{now:.3f}_{_safe_label(source)}.jpg"
            try:
                (self._dir / "frames" / fname).write_bytes(jpeg)
                self._frames += 1
                self._bytes += len(jpeg)
            except Exception:
                return False
            self._check_limits_locked()
            return True

    def save_frame_b64(self, data_url_or_b64: str, source: str = "browser") -> bool:
        s = str(data_url_or_b64 or "")
        if "," in s and s.strip().lower().startswith("data:"):
            s = s.split(",", 1)[1]
        try:
            raw = base64.b64decode(s)
        except Exception:
            return False
        return self.save_frame(raw, source=source, min_period_s=0.3)

    # ---------------- Status / listing / packaging ----------------

    def _status_locked(self) -> Dict[str, Any]:
        return {
            "active": self.active,
            "session_id": self.session_id,
            "duration_s": round(time.time() - self._start_ts, 1) if self.active else 0.0,
            "ticks": self._ticks,
            "frames": self._frames,
            "size_mb": round(self._bytes / (1024.0 * 1024.0), 2),
            "max_duration_s": self.max_duration_s,
            "stop_reason": self._stop_reason,
        }

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return self._status_locked()

    def list_sessions(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for d in sorted(self.root.iterdir(), reverse=True) if self.root.exists() else []:
            if not d.is_dir():
                continue
            size = 0
            for p in d.rglob("*"):
                try:
                    if p.is_file():
                        size += p.stat().st_size
                except OSError:
                    pass
            meta: Dict[str, Any] = {}
            try:
                meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
            except Exception:
                pass
            out.append({
                "session_id": d.name,
                "label": meta.get("label", ""),
                "started_at": meta.get("started_at"),
                "duration_s": meta.get("duration_s"),
                "ticks": meta.get("ticks"),
                "frames": meta.get("frames"),
                "size_mb": round(size / (1024.0 * 1024.0), 2),
                "active": bool(self.active and d.name == self.session_id),
            })
        return out

    def _session_dir(self, session_id: Any) -> Optional[pathlib.Path]:
        """Resolve a session folder. Only a plain direct child of ``root`` is ever returned.

        ``""``, ``"."`` and ``".."`` would otherwise resolve to the recordings root or the state folder
        that also holds the saved maps, and ``delete()`` removes whatever this returns.
        """
        sid = session_id if isinstance(session_id, str) else ""
        if not _SESSION_ID_RE.match(sid):
            return None
        d = self.root / sid
        if d.is_symlink() or not d.is_dir():
            return None
        return d

    def session_path(self, session_id: Any) -> Optional[pathlib.Path]:
        """Folder of a finished recording, or ``None``."""
        d = self._session_dir(session_id)
        return None if d is None or (self.active and d.name == self.session_id) else d

    def build_zip(self, session_id: str) -> Optional[bytes]:
        """The whole ZIP in memory. For a download prefer ``write_zip``: a session can be 350 MB."""
        buf = io.BytesIO()
        return buf.getvalue() if self.write_zip(session_id, buf) else None

    def has_session(self, session_id: Any) -> bool:
        return self._session_dir(session_id) is not None

    def write_zip(self, session_id: str, out: Any) -> bool:
        """Pack a session straight into ``out`` (anything with ``write``; it does not have to be seekable)."""
        d = self._session_dir(session_id)
        if d is None:
            return False
        if self.active and d.name == self.session_id:
            with self._lock:
                for fh in (self._ticks_fh, self._events_fh, self._maps_fh):
                    try:
                        if fh is not None:
                            fh.flush()
                    except Exception:
                        pass
        with zipfile.ZipFile(out, "w") as zf:
            for p in sorted(d.rglob("*")):
                if not p.is_file():
                    continue
                arc = f"{d.name}/{p.relative_to(d).as_posix()}"
                comp = zipfile.ZIP_STORED if p.suffix.lower() in (".jpg", ".jpeg", ".png") else zipfile.ZIP_DEFLATED
                zf.write(p, arc, compress_type=comp)
        return True

    def delete(self, session_id: str) -> bool:
        with self._lock:
            d = self._session_dir(session_id)
            if d is None or (self.active and d.name == self.session_id):
                return False
            shutil.rmtree(d, ignore_errors=True)
            return not d.exists()

    def _prune_old_sessions_locked(self) -> None:
        dirs = sorted([d for d in self.root.iterdir() if d.is_dir()]) if self.root.exists() else []
        while len(dirs) >= self.max_sessions:
            shutil.rmtree(dirs.pop(0), ignore_errors=True)
