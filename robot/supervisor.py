#!/usr/bin/env python3
"""Lightweight process supervisor, Unix-socket watchdog & OOM protector for loona-robot (Python 3.8 stdlib).

Runs alongside the native stack (launched by ``robot/start_stack.sh --adopt``) to provide 24/7
self-healing on Loona's 2 GB RAM Horizon X3M:
  1. Applies Linux ``/proc/<pid>/oom_score_adj`` priorities so ``loona-hald`` (-500) is protected
     while heavy optional AI workers (``supertonic_worker``, ``yolo_worker`` at +600) are
     sacrificed first under memory pressure.
  2. Monitors ``/proc/meminfo`` (``MemAvailable``): below ``--oom-soft-mb`` (default 180 MB),
     asks ``loona-intentd`` to gracefully unload idle models (``unload_idle_models``) before
     the kernel OOM-killer fires.
  3. Checks PID liveness + periodic Unix-socket / HTTP ``/health`` pings; restarts crashed or
     frozen daemons with exponential backoff (1s -> 2s -> 5s -> 10s -> 30s).
  4. Honors ``--grace-sec`` (default 65s) at boot/upgrade so ``robot/switch_version.sh``'s
     60-second rollback health check is never masked by an immediate respawn.
  5. Writes atomic status snapshots to ``/tmp/loona_supervisor.json`` for the Web Studio UI.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

HAL_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(HAL_ROOT) not in sys.path:
    sys.path.insert(0, str(HAL_ROOT))

from logging_util import RotatingFileLog  # noqa: E402
from loona_core.json_store import save_json  # noqa: E402

BACKOFF_STEPS = (1.0, 2.0, 5.0, 10.0, 30.0)

OOM_SCORES: Dict[str, int] = {
    "supervisor": -400,
    "loona-hald": -500,
    "loona-perceptiond": -100,
    "loona-webapp": 100,
    "loona-intentd": 200,
    "supertonic_worker": 600,
    "yolo_worker": 600,
}


def set_oom_score_adj(pid: int, score: int) -> bool:
    """Write Linux ``/proc/<pid>/oom_score_adj`` (best-effort no-op on macOS or non-root)."""
    if pid <= 0:
        return False
    p = pathlib.Path(f"/proc/{int(pid)}/oom_score_adj")
    try:
        if not p.exists():
            return False
        p.write_text(f"{max(-1000, min(1000, int(score)))}\n", encoding="ascii")
        return True
    except OSError:
        return False


def read_meminfo_mb(meminfo_path: pathlib.Path = pathlib.Path("/proc/meminfo")) -> Tuple[float, float]:
    """Return ``(mem_total_mb, mem_available_mb)`` or ``(0.0, 0.0)`` when unavailable."""
    try:
        raw = meminfo_path.read_text(encoding="ascii", errors="ignore")
    except OSError:
        return 0.0, 0.0
    vals: Dict[str, float] = {}
    for ln in raw.splitlines():
        parts = ln.split()
        if len(parts) >= 2 and parts[0].endswith(":"):
            try:
                vals[parts[0][:-1]] = float(parts[1]) / 1024.0
            except ValueError:
                pass
    total = vals.get("MemTotal", 0.0)
    avail = vals.get("MemAvailable", vals.get("MemFree", 0.0) + vals.get("Cached", 0.0))
    return round(total, 1), round(avail, 1)


def read_cpu_temp_c(path: pathlib.Path = pathlib.Path("/sys/class/thermal/thermal_zone0/temp")) -> Optional[float]:
    try:
        v = float(path.read_text(encoding="ascii").strip())
        return round(v / 1000.0 if v > 200.0 else v, 1)
    except (OSError, ValueError):
        return None


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        # Check for zombie on Linux
        stat_p = pathlib.Path(f"/proc/{pid}/stat")
        if stat_p.exists():
            st = stat_p.read_text(encoding="ascii", errors="ignore")
            rparen = st.rfind(")")
            if rparen != -1 and rparen + 2 < len(st) and st[rparen + 2] == "Z":
                return False
        return True
    except OSError:
        return False


def find_pid_by_name(name: str) -> int:
    """Find PID using ``pidof`` or ``/proc`` scan (BusyBox & Linux compatible)."""
    proc_dir = pathlib.Path("/proc")
    if proc_dir.is_dir():
        for entry in proc_dir.iterdir():
            if not entry.name.isdigit():
                continue
            try:
                comm = (entry / "comm").read_text(encoding="utf-8", errors="ignore").strip()
                if comm == name:
                    return int(entry.name)
                cmdline = (entry / "cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", "ignore")
                if name in cmdline and "supervisor.py" not in cmdline:
                    return int(entry.name)
            except OSError:
                continue
    return 0


def read_pidfile(path: str) -> int:
    try:
        v = int(pathlib.Path(path).read_text(encoding="ascii").strip())
        return v if v > 0 else 0
    except (OSError, ValueError):
        return 0


def unix_rpc_ping(sock_path: str, payload: Dict[str, Any], timeout: float = 2.0) -> bool:
    if not sock_path or not os.path.exists(sock_path):
        return False
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        line = s.makefile("rb").readline()
        if not line:
            return False
        obj = json.loads(line.decode("utf-8", "replace"))
        return bool(isinstance(obj, dict) and obj.get("ok", True))
    except Exception:
        return False
    finally:
        try:
            s.close()
        except OSError:
            pass


def http_health_ping(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return int(resp.status) == 200
    except Exception:
        return False


class ManagedService:
    def __init__(
        self,
        name: str,
        cmd: List[str],
        *,
        pidfile: str = "",
        oom_score: int = 0,
        env: Optional[Dict[str, str]] = None,
        health_fn: Optional[Callable[[], bool]] = None,
        optional: bool = False,
        max_rapid_failures: int = 8,
    ) -> None:
        self.name = name
        self.cmd = list(cmd)
        self.pidfile = pidfile
        self.oom_score = int(oom_score)
        self.env = env
        self.health_fn = health_fn
        self.optional = bool(optional)
        self.max_rapid_failures = int(max_rapid_failures)

        self.proc: Optional[subprocess.Popen] = None
        self.pid: int = 0
        self.started_at: float = time.monotonic()
        self.healthy: bool = False
        self.fail_streak: int = 0
        self.restarts: int = 0
        self.rapid_restarts: int = 0
        self.next_restart_at: float = 0.0
        self.last_event: str = "init"
        self.degraded: bool = False

    def adopt(self) -> None:
        p = read_pidfile(self.pidfile) if self.pidfile else 0
        if not pid_alive(p):
            p = find_pid_by_name(self.name)
        if pid_alive(p):
            self.pid = p
            self.started_at = time.monotonic()
            self.healthy = True
            self.last_event = f"adopted pid={p}"
            set_oom_score_adj(p, self.oom_score)
        else:
            self.pid = 0
            self.healthy = False
            self.last_event = "not_running_at_adopt"

    def is_alive(self) -> bool:
        if self.proc is not None:
            rc = self.proc.poll()
            if rc is not None:
                self.proc = None
                self.pid = 0
                return False
            self.pid = self.proc.pid
            return True
        if self.pid > 0 and pid_alive(self.pid):
            return True
        # Re-check pidfile / process table in case started externally
        p = read_pidfile(self.pidfile) if self.pidfile else 0
        if not pid_alive(p):
            p = find_pid_by_name(self.name)
        if pid_alive(p):
            self.pid = p
            return True
        self.pid = 0
        return False

    def kill_current(self) -> None:
        p = self.pid
        if self.proc is not None and self.proc.poll() is None:
            p = self.proc.pid
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3.0)
            except Exception:
                try:
                    self.proc.kill()
                    self.proc.wait(timeout=1.5)
                except Exception:
                    pass
            self.proc = None
        elif p > 0 and pid_alive(p):
            try:
                os.kill(p, signal.SIGTERM)
                for _ in range(15):
                    if not pid_alive(p):
                        break
                    time.sleep(0.2)
                if pid_alive(p):
                    os.kill(p, signal.SIGKILL)
            except OSError:
                pass
        self.pid = 0
        self.healthy = False

    def start(self, logger: Optional[RotatingFileLog] = None) -> bool:
        if not self.cmd:
            return False
        try:
            proc_env = os.environ.copy()
            if self.env:
                proc_env.update(self.env)
            devnull = open(os.devnull, "rb+")
            try:
                self.proc = subprocess.Popen(
                    self.cmd,
                    stdin=devnull,
                    stdout=devnull,
                    stderr=devnull,
                    env=proc_env,
                    start_new_session=True,
                )
            finally:
                devnull.close()
            self.pid = self.proc.pid
            self.started_at = time.monotonic()
            self.fail_streak = 0
            self.healthy = True
            self.degraded = False
            if self.pidfile:
                try:
                    pathlib.Path(self.pidfile).write_text(f"{self.pid}\n", encoding="ascii")
                except OSError:
                    pass
            set_oom_score_adj(self.pid, self.oom_score)
            self.last_event = f"started pid={self.pid}"
            if logger:
                logger.info("supervisor", f"Started {self.name} (pid={self.pid}, restarts={self.restarts})")
            return True
        except Exception as exc:
            self.last_event = f"start_failed: {exc}"
            if logger:
                logger.error("supervisor", f"Failed to start {self.name}: {exc}")
            return False

    def to_dict(self) -> Dict[str, Any]:
        alive = self.is_alive()
        return {
            "name": self.name,
            "pid": self.pid if alive else 0,
            "alive": alive,
            "healthy": bool(alive and self.healthy),
            "restarts": self.restarts,
            "uptime_sec": round(max(0.0, time.monotonic() - self.started_at), 1) if alive else 0.0,
            "oom_score_adj": self.oom_score,
            "degraded": self.degraded,
            "last_event": self.last_event,
        }


class StackSupervisor:
    def __init__(
        self,
        services: List[ManagedService],
        *,
        status_path: pathlib.Path = pathlib.Path("/tmp/loona_supervisor.json"),
        intent_socket: str = "/tmp/loona_intentd.sock",
        poll_sec: float = 5.0,
        grace_sec: float = 65.0,
        oom_soft_mb: float = 180.0,
        oom_relief_cooldown_sec: float = 45.0,
        max_unhealthy_strikes: int = 3,
        log_dir: Optional[pathlib.Path] = None,
        meminfo_fn: Optional[Callable[[], Tuple[float, float]]] = None,
        unload_fn: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.services = list(services)
        self.status_path = status_path
        self.intent_socket = intent_socket
        self.poll_sec = max(0.2, float(poll_sec))
        self.grace_sec = max(0.0, float(grace_sec))
        self.oom_soft_mb = float(oom_soft_mb)
        self.oom_relief_cooldown_sec = float(oom_relief_cooldown_sec)
        self.max_unhealthy_strikes = max(1, int(max_unhealthy_strikes))
        self._meminfo_fn = meminfo_fn or read_meminfo_mb
        self._unload_fn = unload_fn or self._default_unload_idle_models
        self.logger = RotatingFileLog(log_dir, "supervisor.log", mirror_stderr=False) if log_dir else None

        self._stop = False
        self._boot_ts = time.monotonic()
        self._last_oom_relief_ts = 0.0
        self.oom_relief_count = 0
        self.last_mem_total_mb = 0.0
        self.last_mem_avail_mb = 0.0

    def _default_unload_idle_models(self) -> bool:
        return unix_rpc_ping(self.intent_socket, {"id": 1, "cmd": "unload_idle_models"}, timeout=4.0)

    def stop(self) -> None:
        self._stop = True

    def reinforce_worker_oom_scores(self) -> None:
        for worker in ("supertonic_worker", "yolo_worker"):
            p = find_pid_by_name(worker)
            if p > 0:
                set_oom_score_adj(p, OOM_SCORES[worker])

    def check_memory_pressure(self, now: Optional[float] = None) -> bool:
        t = time.monotonic() if now is None else now
        total_mb, avail_mb = self._meminfo_fn()
        self.last_mem_total_mb = total_mb
        self.last_mem_avail_mb = avail_mb
        if total_mb <= 0.0 or avail_mb <= 0.0:
            return False
        if avail_mb < self.oom_soft_mb and (t - self._last_oom_relief_ts) >= self.oom_relief_cooldown_sec:
            self._last_oom_relief_ts = t
            ok = False
            try:
                ok = bool(self._unload_fn())
            except Exception:
                ok = False
            self.oom_relief_count += 1
            if self.logger:
                self.logger.warn(
                    "supervisor.oom",
                    f"Low RAM ({avail_mb:.0f}/{total_mb:.0f} MB < {self.oom_soft_mb:.0f} MB): "
                    f"triggered unload_idle_models ok={ok} (count={self.oom_relief_count})",
                )
            return True
        return False

    def step_once(self, now: Optional[float] = None) -> Dict[str, Any]:
        t = time.monotonic() if now is None else now
        in_grace = (t - self._boot_ts) < self.grace_sec

        self.reinforce_worker_oom_scores()
        self.check_memory_pressure(now=t)

        for svc in self.services:
            alive = svc.is_alive()
            if alive:
                set_oom_score_adj(svc.pid, svc.oom_score)
                # Reset rapid restart counter once healthy for 60s
                if (t - svc.started_at) >= 60.0 and svc.healthy:
                    svc.rapid_restarts = 0
                if svc.health_fn is not None and (t - svc.started_at) >= 12.0:
                    ok = False
                    try:
                        ok = bool(svc.health_fn())
                    except Exception:
                        ok = False
                    if ok:
                        svc.healthy = True
                        svc.fail_streak = 0
                    else:
                        svc.fail_streak += 1
                        svc.healthy = False
                        svc.last_event = f"healthcheck_failed ({svc.fail_streak}/{self.max_unhealthy_strikes})"
                        if not in_grace and svc.fail_streak >= self.max_unhealthy_strikes:
                            if self.logger:
                                self.logger.warn("supervisor", f"{svc.name} hung ({svc.fail_streak} failed checks); restarting")
                            svc.kill_current()
                            alive = False

            if not alive:
                svc.healthy = False
                if in_grace:
                    continue
                if svc.optional and svc.rapid_restarts >= svc.max_rapid_failures:
                    if not svc.degraded:
                        svc.degraded = True
                        svc.last_event = "paused_after_repeated_failures"
                        if self.logger:
                            self.logger.warn("supervisor", f"{svc.name} paused after {svc.rapid_restarts} rapid exits (hardware missing?)")
                    continue
                if t >= svc.next_restart_at:
                    svc.restarts += 1
                    svc.rapid_restarts += 1
                    delay = BACKOFF_STEPS[min(svc.rapid_restarts - 1, len(BACKOFF_STEPS) - 1)]
                    if not svc.optional and svc.rapid_restarts >= svc.max_rapid_failures:
                        delay = 60.0
                    svc.next_restart_at = t + delay
                    svc.start(self.logger)

        snap = self.snapshot()
        try:
            save_json(self.status_path, snap)
        except OSError:
            pass
        return snap

    def snapshot(self) -> Dict[str, Any]:
        return {
            "ok": True,
            "ts": round(time.time(), 2),
            "supervisor_pid": os.getpid(),
            "uptime_sec": round(max(0.0, time.monotonic() - self._boot_ts), 1),
            "in_grace": (time.monotonic() - self._boot_ts) < self.grace_sec,
            "mem_total_mb": self.last_mem_total_mb,
            "mem_avail_mb": self.last_mem_avail_mb,
            "mem_available_mb": self.last_mem_avail_mb,
            "oom_soft_mb": self.oom_soft_mb,
            "oom_relief_count": self.oom_relief_count,
            "oom_unloads": self.oom_relief_count,
            "cpu_temp_c": read_cpu_temp_c(),
            "services": [s.to_dict() for s in self.services],
        }

    def run_forever(self) -> int:
        set_oom_score_adj(os.getpid(), OOM_SCORES["supervisor"])
        for svc in self.services:
            svc.adopt()
        if self.logger:
            self.logger.info(
                "supervisor",
                f"Started supervising {len(self.services)} services (grace={self.grace_sec:.0f}s, oom_soft={self.oom_soft_mb:.0f}MB)",
            )
        while not self._stop:
            self.step_once()
            deadline = time.monotonic() + self.poll_sec
            while not self._stop and time.monotonic() < deadline:
                time.sleep(min(0.5, max(0.05, deadline - time.monotonic())))
        if self.logger:
            self.logger.info("supervisor", "Stopped cleanly")
        return 0


_MII_DIR_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)\.MII$")


def detect_mii_lib_dir(mii_root: pathlib.Path = pathlib.Path("/app/MII")) -> str:
    best_ver = (-1, -1, -1)
    best_dir: Optional[pathlib.Path] = None
    if mii_root.is_dir():
        for d in mii_root.iterdir():
            m = _MII_DIR_RE.match(d.name)
            if m and (d / "lib").is_dir():
                ver = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
                if ver > best_ver:
                    best_ver = ver
                    best_dir = d / "lib"
    return str(best_dir) if best_dir is not None else "/app/MII/1.5.22.MII/lib"


def build_robot_services(
    hal_base: pathlib.Path,
    log_dir: pathlib.Path,
    *,
    web_port: int = 8095,
    web_https_port: int = 8443,
    enable_webapp: bool = True,
    sys_power: bool = True,
    deep_sleep: bool = True,
    hald_extra: str = "",
    intent_extra: str = "",
) -> List[ManagedService]:
    ld_path = f"{detect_mii_lib_dir()}:/lib/hbmedia:/lib/hbbpu:/lib/sensorlib:/etc/vio:/etc/cam:/lib:/usr/lib"
    cpp_env = {"LD_LIBRARY_PATH": ld_path}
    py_env = {"PYTHONPATH": str(hal_base / "app"), "LOONA_HOME": str(hal_base)}

    hald_cmd = [str(hal_base / "bin" / "loona-hald"), "--log-dir", str(log_dir)]
    if sys_power:
        hald_cmd.append("--enable-sys-power")
    if deep_sleep:
        hald_cmd.append("--enable-deep-sleep")
    if hald_extra.strip():
        hald_cmd.extend(shlex.split(hald_extra))

    perc_cmd = [str(hal_base / "bin" / "loona-perceptiond"), "--log-dir", str(log_dir)]
    intent_cmd = [sys.executable, str(hal_base / "app" / "intent" / "loona_intentd.py"), "--log-dir", str(log_dir)]
    if intent_extra.strip():
        intent_cmd.extend(shlex.split(intent_extra))

    svcs: List[ManagedService] = [
        ManagedService(
            "loona-hald",
            hald_cmd,
            oom_score=OOM_SCORES["loona-hald"],
            env=cpp_env,
            health_fn=lambda: unix_rpc_ping("/tmp/loona_hald.sock", {"id": 1, "cmd": "ping"}, timeout=2.0),
            optional=False,
        ),
        ManagedService(
            "loona-perceptiond",
            perc_cmd,
            oom_score=OOM_SCORES["loona-perceptiond"],
            env=cpp_env,
            health_fn=lambda: unix_rpc_ping("/tmp/loona_perceptiond.sock", {"id": 1, "cmd": "status"}, timeout=2.0),
            optional=True,  # won't storm-loop in hardware-less containers
            max_rapid_failures=4,
        ),
        ManagedService(
            "loona-intentd",
            intent_cmd,
            pidfile="/tmp/loona_intentd.pid",
            oom_score=OOM_SCORES["loona-intentd"],
            env=py_env,
            health_fn=lambda: unix_rpc_ping("/tmp/loona_intentd.sock", {"id": 1, "cmd": "ping"}, timeout=3.0),
            optional=False,
        ),
    ]
    if enable_webapp:
        web_cmd = [
            sys.executable,
            str(hal_base / "app" / "web" / "loona_webapp.py"),
            "--port",
            str(web_port),
            "--https-port",
            str(web_https_port),
            "--log-dir",
            str(log_dir),
        ]
        svcs.append(
            ManagedService(
                "loona-webapp",
                web_cmd,
                pidfile="/tmp/loona_webapp.pid",
                oom_score=OOM_SCORES["loona-webapp"],
                env=py_env,
                health_fn=lambda: http_health_ping(f"http://127.0.0.1:{web_port}/health", timeout=2.0),
                optional=False,
            )
        )
    return svcs


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="loona-robot process watchdog, supervisor & OOM protector")
    ap.add_argument("--hal-base", default=os.environ.get("LOONA_HOME", "/userdata/loona_hal"))
    ap.add_argument("--log-dir", default="")
    ap.add_argument("--status-path", default="/tmp/loona_supervisor.json")
    ap.add_argument("--web-port", type=int, default=8095)
    ap.add_argument("--https-port", type=int, default=8443)
    ap.add_argument("--no-webapp", action="store_true")
    ap.add_argument("--no-sys-power", action="store_true")
    ap.add_argument("--no-deep-sleep", action="store_true")
    ap.add_argument("--hald-extra", default="")
    ap.add_argument("--intent-extra", default="")
    ap.add_argument("--poll-sec", type=float, default=5.0)
    ap.add_argument("--grace-sec", type=float, default=65.0)
    ap.add_argument("--oom-soft-mb", type=float, default=180.0)
    args = ap.parse_args(argv)

    hal_base = pathlib.Path(args.hal_base)
    log_dir = pathlib.Path(args.log_dir) if args.log_dir else (hal_base / "logs")
    log_dir.mkdir(parents=True, exist_ok=True)

    svcs = build_robot_services(
        hal_base,
        log_dir,
        web_port=args.web_port,
        web_https_port=args.https_port,
        enable_webapp=not args.no_webapp,
        sys_power=not args.no_sys_power,
        deep_sleep=not args.no_deep_sleep,
        hald_extra=args.hald_extra,
        intent_extra=args.intent_extra,
    )
    sup = StackSupervisor(
        svcs,
        status_path=pathlib.Path(args.status_path),
        poll_sec=args.poll_sec,
        grace_sec=args.grace_sec,
        oom_soft_mb=args.oom_soft_mb,
        log_dir=log_dir,
    )

    def _on_sig(_s: int, _f: Any) -> None:
        sup.stop()

    signal.signal(signal.SIGTERM, _on_sig)
    signal.signal(signal.SIGINT, _on_sig)
    return sup.run_forever()


if __name__ == "__main__":
    sys.exit(main())
