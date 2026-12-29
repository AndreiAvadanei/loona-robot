"""Unified 2-day Retention, Size-Capped Rotating Logger & Diagnostics Collector.

Shared across Python components (``loona-intentd`` and ``loona-webapp``) and
matches the exact log format and rotation scheme of C++ ``RotatingLogger``
(``hald.log``, ``perceptiond.log``):
  - Active file: ``<log_dir>/<name>.log`` (rotates on size >= ``max_bytes`` OR
    local calendar day rollover -> ``<name>.log.YYYYMMDD_HHMMSS``).
  - Strict retention: deletes any archive older than ``max_age_seconds``
    (default 48h = 2 days) AND keeps at most ``max_backups`` archives per
    component so the robot NEVER runs out of flash/RAM space.
  - Unified log reader + filter + ZIP diagnostics exporter for Web App & CLI.
"""
from __future__ import annotations

import datetime
import io
import json
import os
import pathlib
import re
import sys
import threading
import time
import zipfile
from typing import Any, Dict, List, Optional, Tuple


DEFAULT_MAX_AGE_SECONDS = 48 * 3600  # Strictly 2 days max retention
DEFAULT_MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MiB per rotated segment
DEFAULT_MAX_BACKUPS = 5  # Max 5 rotated archives + 1 active (~12 MiB cap/component)

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3})\s+\[(DEBUG|INFO|WARN|ERROR)\s*\]\s+\[([^\]]+)\]\s*(.*)$"
)
_LEVEL_ORDER = {"DEBUG": 0, "INFO": 1, "WARN": 2, "ERROR": 3}


def default_log_dir() -> pathlib.Path:
    """Return persistent ``/userdata/loona_hal/logs`` when writable, else ``/tmp/loona_hal_logs``."""
    ud = pathlib.Path("/userdata")
    if ud.is_dir() and os.access(str(ud), os.W_OK):
        p = pathlib.Path("/userdata/loona_hal/logs")
        try:
            p.mkdir(parents=True, exist_ok=True)
            return p
        except OSError:
            pass
    p = pathlib.Path("/tmp/loona_hal_logs")
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return p


class RotatingFileLog:
    """Thread-safe size+day rotating file writer with strict 48-hour retention."""

    def __init__(
        self,
        log_dir: pathlib.Path,
        filename: str,
        *,
        max_bytes: int = DEFAULT_MAX_FILE_BYTES,
        max_backups: int = DEFAULT_MAX_BACKUPS,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
        mirror_stderr: bool = True,
    ):
        self.log_dir = pathlib.Path(log_dir)
        self.filename = str(filename)
        self.max_bytes = max(4096, int(max_bytes))
        self.max_backups = max(1, int(max_backups))
        self.max_age_seconds = max(60, int(max_age_seconds))
        self.mirror_stderr = bool(mirror_stderr)
        self._lock = threading.Lock()
        self._open_day: Optional[str] = None
        self._last_prune = 0.0
        self._rot_seq = 0
        self._path = self.log_dir / self.filename
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        self.prune_old_archives()

    @property
    def path(self) -> pathlib.Path:
        return self._path

    def _prune_locked(self, now: float) -> None:
        self._last_prune = now
        if not self.log_dir.is_dir():
            return
        prefix = self.filename + "."
        archives: List[Tuple[float, pathlib.Path]] = []
        try:
            for ent in self.log_dir.iterdir():
                if not ent.is_file() or not ent.name.startswith(prefix):
                    continue
                try:
                    st = ent.stat()
                except OSError:
                    continue
                age = now - st.st_mtime
                if age > self.max_age_seconds:
                    try:
                        ent.unlink()
                    except OSError:
                        pass
                    continue
                archives.append((st.st_mtime, ent))
        except OSError:
            return
        if len(archives) > self.max_backups:
            archives.sort(key=lambda x: (x[0], x[1].name), reverse=True)
            for _, old_p in archives[self.max_backups :]:
                try:
                    old_p.unlink()
                except OSError:
                    pass

    def prune_old_archives(self) -> None:
        with self._lock:
            self._prune_locked(time.time())

    def _rotate_locked(self, now: float) -> None:
        if self._path.exists():
            ts = datetime.datetime.fromtimestamp(now).strftime("%Y%m%d_%H%M%S")
            dst = self.log_dir / f"{self.filename}.{ts}"
            if dst.exists():
                self._rot_seq += 1
                dst = self.log_dir / f"{self.filename}.{ts}.{self._rot_seq}"
            try:
                os.replace(str(self._path), str(dst))
                os.utime(str(dst), (now, now))  # lines written before the clock was set would look decades old
            except OSError:
                pass
        self._prune_locked(now)

    def write_raw_line(self, line: str, *, also_stderr: bool = False) -> None:
        raw = line.rstrip("\r\n") + "\n"
        encoded = raw.encode("utf-8", "replace")
        now = time.time()
        day_str = datetime.datetime.fromtimestamp(now).strftime("%Y-%m-%d")
        with self._lock:
            try:
                need_rot = False
                if self._open_day is not None and self._open_day != day_str:
                    need_rot = True
                elif self._path.exists():
                    try:
                        if self._path.stat().st_size + len(encoded) > self.max_bytes:
                            need_rot = True
                    except OSError:
                        pass
                if need_rot:
                    self._rotate_locked(now)
                elif (now - self._last_prune) >= 900.0:
                    self._prune_locked(now)
                self._open_day = day_str
                with self._path.open("ab") as fh:
                    fh.write(encoded)
            except OSError:
                pass
        if also_stderr and self.mirror_stderr:
            try:
                sys.stderr.write(raw)
                sys.stderr.flush()
            except OSError:
                pass

    def log(self, level: str, tag: str, msg: str) -> None:
        lvl = level.upper().strip()
        lvl_pad = f"{lvl:<5}"[:5]
        dt = datetime.datetime.now()
        ts = dt.strftime("%Y-%m-%d %H:%M:%S.") + f"{dt.microsecond // 1000:03d}"
        clean = " ".join(str(msg or "").splitlines()).strip()
        line = f"{ts} [{lvl_pad}] [{tag}] {clean}"
        self.write_raw_line(line, also_stderr=True)

    def debug(self, tag: str, msg: str) -> None:
        self.log("DEBUG", tag, msg)

    def info(self, tag: str, msg: str) -> None:
        self.log("INFO", tag, msg)

    def warn(self, tag: str, msg: str) -> None:
        self.log("WARN", tag, msg)

    def error(self, tag: str, msg: str) -> None:
        self.log("ERROR", tag, msg)


class RotatingJsonlLog:
    """2-day retention, size-capped JSONL metrics writer."""

    def __init__(
        self,
        log_dir: pathlib.Path,
        filename: str = "intent_metrics.jsonl",
        *,
        max_bytes: int = 2 * 1024 * 1024,
        max_backups: int = 4,
        max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS,
    ):
        self._rot = RotatingFileLog(
            log_dir,
            filename,
            max_bytes=max_bytes,
            max_backups=max_backups,
            max_age_seconds=max_age_seconds,
            mirror_stderr=False,
        )

    @property
    def path(self) -> pathlib.Path:
        return self._rot.path

    def write(self, record: Dict[str, Any]) -> None:
        self._rot.write_raw_line(json.dumps(record, ensure_ascii=False), also_stderr=False)


def prune_all_logs(log_dir: pathlib.Path, max_age_seconds: int = DEFAULT_MAX_AGE_SECONDS) -> Dict[str, Any]:
    """Sweep ``log_dir`` and remove any rotated archive older than ``max_age_seconds``."""
    d = pathlib.Path(log_dir)
    removed: List[str] = []
    if not d.is_dir():
        return {"removed": removed, "total_bytes": 0, "file_count": 0}
    now = time.time()
    total = 0
    count = 0
    for ent in d.iterdir():
        if not ent.is_file():
            continue
        try:
            st = ent.stat()
        except OSError:
            continue
        # Only prune rotated archives (e.g. *.log.YYYYMMDD_* or *.jsonl.YYYYMMDD_*)
        is_archive = (".log." in ent.name) or (".jsonl." in ent.name)
        if is_archive and (now - st.st_mtime) > max_age_seconds:
            try:
                ent.unlink()
                removed.append(ent.name)
                continue
            except OSError:
                pass
        total += st.st_size
        count += 1
    return {"removed": removed, "total_bytes": total, "file_count": count}


def list_log_files(log_dir: pathlib.Path) -> List[Dict[str, Any]]:
    d = pathlib.Path(log_dir)
    if not d.is_dir():
        return []
    out: List[Dict[str, Any]] = []
    for ent in sorted(d.iterdir(), key=lambda p: p.name):
        if not ent.is_file():
            continue
        try:
            st = ent.stat()
        except OSError:
            continue
        comp = ent.name.split(".", 1)[0]
        out.append(
            {
                "name": ent.name,
                "component": comp,
                "bytes": st.st_size,
                "kb": round(st.st_size / 1024.0, 1),
                "mtime": round(st.st_mtime, 1),
                "mtime_str": datetime.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S"),
            }
        )
    return out


def _tail_lines(path: pathlib.Path, max_lines: int = 800, max_read_bytes: int = 384 * 1024) -> List[str]:
    try:
        sz = path.stat().st_size
        with path.open("rb") as fh:
            if sz > max_read_bytes:
                fh.seek(sz - max_read_bytes)
                fh.readline()  # discard partial first line
            data = fh.read()
        lines = data.decode("utf-8", "replace").splitlines()
        return lines[-max_lines:]
    except OSError:
        return []


def query_logs(
    log_dir: pathlib.Path,
    *,
    component: str = "all",
    min_level: str = "DEBUG",
    search: str = "",
    limit: int = 200,
    include_archives: bool = False,
) -> Dict[str, Any]:
    """Query unified structured logs across ``hald``, ``perceptiond``, ``intentd``, ``webapp``."""
    d = pathlib.Path(log_dir)
    limit = max(1, min(1500, int(limit)))
    comp_filter = str(component or "all").strip().lower()
    min_lvl_num = _LEVEL_ORDER.get(str(min_level or "DEBUG").upper().strip(), 0)
    search_low = str(search or "").strip().lower()

    known_files = {
        "hald": "hald.log",
        "perceptiond": "perceptiond.log",
        "intentd": "intentd.log",
        "webapp": "webapp.log",
    }
    if comp_filter in ("", "all"):
        target_comps = list(known_files)
    else:
        target_comps = [comp_filter] if comp_filter in known_files else []

    entries: List[Dict[str, Any]] = []
    counts = {"DEBUG": 0, "INFO": 0, "WARN": 0, "ERROR": 0}

    for comp in target_comps:
        base_name = known_files[comp]
        files: List[pathlib.Path] = []
        if include_archives and d.is_dir():
            arch = sorted(
                [p for p in d.iterdir() if p.is_file() and p.name.startswith(base_name + ".")],
                key=lambda p: p.name,
            )
            files.extend(arch[-6:])
        active = d / base_name
        if active.is_file():
            files.append(active)

        for fp in files:
            for raw in _tail_lines(fp, max_lines=max(limit * 2, 400)):
                m = _LINE_RE.match(raw)
                if m:
                    ts_s, lvl_s, tag_s, msg_s = m.group(1), m.group(2), m.group(3), _ANSI_RE.sub("", m.group(4))
                else:
                    ts_s, lvl_s, tag_s, msg_s = "", "INFO", comp, _ANSI_RE.sub("", raw)
                counts[lvl_s] = counts.get(lvl_s, 0) + 1
                if _LEVEL_ORDER.get(lvl_s, 1) < min_lvl_num:
                    continue
                if search_low and (search_low not in raw.lower()):
                    continue
                entries.append(
                    {
                        "ts": ts_s,
                        "level": lvl_s,
                        "component": comp,
                        "tag": tag_s,
                        "msg": msg_s,
                    }
                )

    entries.sort(key=lambda e: e.get("ts") or "")
    files_info = list_log_files(d)
    total_bytes = sum(int(f["bytes"]) for f in files_info)
    return {
        "ok": True,
        "log_dir": str(d),
        "retention_hours": 48,
        "total_kb": round(total_bytes / 1024.0, 1),
        "files": files_info,
        "counts": counts,
        "entries": entries[-limit:],
    }


def build_diagnostics_zip(
    log_dir: pathlib.Path,
    live_snapshots: Optional[Dict[str, Any]] = None,
    max_total_bytes: int = 12 * 1024 * 1024,
) -> bytes:
    """Pack all retained <=2-day logs + live daemon snapshots into an in-memory ZIP bundle."""
    buf = io.BytesIO()
    d = pathlib.Path(log_dir)
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        meta = {
            "generated_at": datetime.datetime.now().isoformat(),
            "log_dir": str(d),
            "retention_hours": 48,
            "snapshots": live_snapshots or {},
        }
        zf.writestr("diagnostics_snapshot.json", json.dumps(meta, ensure_ascii=False, indent=2))
        if d.is_dir():
            written = 0
            # Include newest files first up to max_total_bytes
            files = sorted([p for p in d.iterdir() if p.is_file()], key=lambda p: p.stat().st_mtime, reverse=True)
            for fp in files:
                try:
                    sz = fp.stat().st_size
                    if written + sz > max_total_bytes:
                        continue
                    zf.writestr(f"logs/{fp.name}", fp.read_bytes())
                    written += sz
                except OSError:
                    continue
    return buf.getvalue()
