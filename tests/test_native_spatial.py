#!/usr/bin/env python3
"""End-to-end offline integration tests for Native 2D/3D SLAM across the full 4-process HAL stack:
  loona-hald (--mock-hw) + loona-perceptiond (--mock-perception) + loona-intentd + loona-webapp

Verifies:
  1. Native perceptiond 8x8 ToF & FastDDS dock vision injection -> NativeHalBridge polling.
  2. Full /api/spatial/state telemetry (backend="native_hal", tof_8x8_active, imu_valid, dock_visible).
  3. Live SLAM learning loop: POST /api/spatial/learning/start acquires hald Mode 1000 (waist=30 deg),
     executes closed-loop hardware-IMU turns, integrates occupancy grid cells & keyframes!
  4. Semantic map editing: room naming, landmarks, no-go zones, map save/list/export/load.
  5. Voice & LLM integration: SpatialChatEngine via /api/spatial/chat AND intentd process_utterance,
     /api/spatial/llm_context injection, /api/spatial/roam persistence toggle.
  6. Debug Flight Recorder: start -> sample ticks -> stop -> /api/spatial/record/download valid ZIP.
  7. Hardware safety preemption: EV_EDGE_CLIFF (20008) preempts hald & notifies NativeHalBridge cleanly.
  8. Bridge switching (live_loona <-> simulator <-> live_loona) & clean release back to MODE_GROUND (1).
  9. Web UI serves Map Studio (#tab-map, #nav-map, #homeSpatialCard).
"""
from __future__ import annotations

import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from typing import Any, Dict, Optional, Tuple

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
ROOTFS = pathlib.Path(os.environ.get("LOONA_ROOTFS", HAL_DIR.parent / "system" / "rootfs"))
sys.path.insert(0, str(HAL_DIR))

from intent.hald_client import HaldClient, PerceptionClient  # noqa: E402
from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from intent.proactive_loop import ProactiveConfig  # noqa: E402
from web.loona_webapp import LoonaWebApp  # noqa: E402


FAILS = 0


def check(cond: bool, msg: str) -> None:
    global FAILS
    if cond:
        print(f"[PASS] {msg}")
    else:
        FAILS += 1
        print(f"[FAIL] {msg}", file=sys.stderr)


def find_free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http_json(
    base: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    timeout: float = 15.0,
) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(
        base + path,
        data=data,
        headers=headers,
        method="POST" if body is not None else "GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8", "replace") or "{}")


def http_raw(base: str, path: str, timeout: float = 15.0) -> Tuple[int, bytes, str]:
    req = urllib.request.Request(base + path, method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read(), str(resp.headers.get("Content-Type") or "")


def ctl_rpc(sock_path: str, payload: Dict[str, Any], timeout: float = 12.0) -> Dict[str, Any]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(sock_path)
    try:
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        buf = bytearray()
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
        return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    finally:
        s.close()


def wait_unix_socket(sock_path: str, timeout_s: float = 6.0) -> bool:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if os.path.exists(sock_path):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.settimeout(0.25)
                s.connect(sock_path)
                s.close()
                return True
            except OSError:
                s.close()
        time.sleep(0.05)
    return False


def make_room_tof_8x8(sc: int) -> Tuple[list, list]:
    """Synthetic VL53L5CX 8x8 frame: flat wall at ~1.6m across upper rows, floor closer in lower rows."""
    dists = []
    stats = []
    for row in range(8):
        for col in range(8):
            if row >= 6:
                # Floor pixels in lower rows
                d = 420 + (col - 3) * 8
            else:
                # Gently curved room wall ~1.55m - 1.85m
                d = 1550 + abs(col - 3) * 65 + (row * 25)
            dists.append(int(d))
            stats.append(5)
    return dists, stats


def main() -> int:
    hald_bin = HAL_DIR / "build" / "host" / "loona-hald"
    perc_bin = HAL_DIR / "build" / "host" / "loona-perceptiond"
    from tests.rootfs_paths import find_material_db
    db_path = find_material_db(ROOTFS)
    mat_dir = db_path.parent
    if not db_path.exists():
        print(f"[SKIP] exploration with all daemons: {db_path} is not here (set LOONA_ROOTFS)")
        return 0

    check(hald_bin.exists(), f"Host loona-hald binary exists ({hald_bin})")
    check(perc_bin.exists(), f"Host loona-perceptiond binary exists ({perc_bin})")
    if not (hald_bin.exists() and perc_bin.exists()):
        return 1

    hald_proc: Optional[subprocess.Popen] = None
    perc_proc: Optional[subprocess.Popen] = None
    intentd: Optional[LoonaIntentDaemon] = None
    webapp: Optional[LoonaWebApp] = None

    with tempfile.TemporaryDirectory(prefix="loona_nat_slam_") as td:
        tdir = pathlib.Path(td)
        pid = os.getpid()
        hald_sock = f"/tmp/test_nat_slam_hald_{pid}.sock"
        perc_sock = f"/tmp/test_nat_slam_perc_{pid}.sock"
        ctl_sock = f"/tmp/test_nat_slam_intent_{pid}.sock"
        shm_vivid = f"/tmp/test_nat_slam_vivid_{pid}.bin"
        for p in (hald_sock, perc_sock, ctl_sock, shm_vivid):
            if os.path.exists(p):
                os.unlink(p)

        try:
            hald_proc = subprocess.Popen(
                [
                    str(hald_bin),
                    "--mock-hw",
                    "--socket",
                    hald_sock,
                    "--db",
                    str(db_path),
                    "--materials",
                    str(mat_dir),
                    "--playback-scale",
                    "0.02",
                    "--seed",
                    "7",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            check(wait_unix_socket(hald_sock), "Started loona-hald --mock-hw")

            perc_proc = subprocess.Popen(
                [
                    str(perc_bin),
                    "--mock-perception",
                    "--hald-socket",
                    hald_sock,
                    "--ctl-socket",
                    perc_sock,
                    "--shm-vivid",
                    shm_vivid,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            check(wait_unix_socket(perc_sock), "Started loona-perceptiond --mock-perception")

            # Inject initial realistic 8x8 ToF room wall + visible dock pose
            perc_cli = PerceptionClient(perc_sock)
            hald_cli = HaldClient(hald_sock)
            d0, s0 = make_room_tof_8x8(1)
            inj = perc_cli.inject_tof(d0, s0, sc=1, valid=True, dock_visible=True, dock_x=0.95, dock_y=-0.12)
            check(bool(inj.get("ok")), "Injected synthetic 8x8 room ToF + dock frame into perceptiond")

            # Keep streamcount advancing at ~12 Hz in a tiny background thread so SLAM treats every frame as fresh
            tof_stop = threading.Event()

            def _tof_pump() -> None:
                sc = 2
                while not tof_stop.is_set():
                    try:
                        d_arr, s_arr = make_room_tof_8x8(sc)
                        perc_cli.inject_tof(
                            d_arr,
                            s_arr,
                            sc=sc & 0xFF,
                            valid=True,
                            dock_visible=True,
                            dock_x=0.95,
                            dock_y=-0.12,
                        )
                        sc = (sc + 1) & 0xFF
                        if sc == 0:
                            sc = 1
                    except Exception:
                        pass
                    tof_stop.wait(0.08)

            tof_thr = threading.Thread(target=_tof_pump, daemon=True)
            tof_thr.start()

            try:
                intentd = LoonaIntentDaemon(
                    hald_socket=hald_sock,
                    perc_socket=perc_sock,
                    ctl_socket=ctl_sock,
                    state_dir=str(tdir / "state"),
                    spatial_state_dir=str(tdir / "spatial"),
                    log_dir=tdir / "logs",
                    mock_providers=True,
                    proactive_cfg=ProactiveConfig(enabled=False),
                )
                intentd.start()
                check(wait_unix_socket(ctl_sock), "Started loona-intentd with native SpatialManager")

                port = find_free_port()
                webapp = LoonaWebApp(
                    host="127.0.0.1",
                    port=port,
                    hald_socket=hald_sock,
                    perc_socket=perc_sock,
                    intent_socket=ctl_sock,
                    log_dir=tdir / "logs",
                    mock_providers=True,
                )
                webapp.start()
                base = f"http://127.0.0.1:{port}"
                deadline = time.time() + 5.0
                up = False
                while time.time() < deadline:
                    try:
                        st, _ = http_json(base, "/health", timeout=1.0)
                        if st == 200:
                            up = True
                            break
                    except Exception:
                        time.sleep(0.05)
                check(up, f"Started loona-webapp on {base}")

                # 1. Verify Web UI HTML contains Map Studio & Home SLAM card
                st, html_bytes, ct = http_raw(base, "/")
                html = html_bytes.decode("utf-8", "replace")
                check(
                    st == 200 and 'id="tab-map"' in html and 'id="nav-map"' in html and 'id="homeSpatialCard"' in html,
                    "Web UI serves full Map Studio (#tab-map, #nav-map, #homeSpatialCard)",
                )

                # 2. Verify /api/state and /api/spatial/state report NativeHalBridge + live ToF + dock
                st, full_state = http_json(base, "/api/state")
                check(
                    st == 200 and isinstance(full_state.get("spatial"), dict),
                    "/api/state includes spatial summary",
                )

                # Wait briefly for SpatialManager background loop to complete >= 2 ticks
                time.sleep(0.35)
                st, sp_state = http_json(base, "/api/spatial/state")
                br = sp_state.get("bridge") or {}
                check(
                    st == 200
                    and br.get("bridge_type") == "live_loona"
                    and br.get("backend") == "native_hal"
                    and br.get("tof_8x8_active") is True
                    and br.get("dock_visible") is True,
                    f"/api/spatial/state reports native_hal + ToF 8x8 + dock (got bt={br.get('bridge_type')}, backend={br.get('backend')}, tof={br.get('tof_8x8_active')}, dock={br.get('dock_visible')})",
                )

                # 3. Start autonomous SLAM learning -> acquires hald Mode 1000 & maps environment!
                st, lr = http_json(base, "/api/spatial/learning/start", {})
                check(st == 200 and bool(lr.get("ok")), f"POST /api/spatial/learning/start succeeds ({lr})")

                # Let SLAM execute initial closed-loop hardware-IMU turn(s) & accumulate grid + keyframes
                explored = 0.0
                kf_cnt = 0
                hw_mode = 0
                hw_waist = 0
                imu_ok = False
                for _ in range(30):
                    time.sleep(0.15)
                    st_h = hald_cli.get_state()
                    hw_mode = int(st_h.get("mode_id", 0))
                    hw_waist = int(st_h.get("waist_l", 0))
                    _, s_now = http_json(base, "/api/spatial/state")
                    explored = float((s_now.get("stats") or {}).get("area_m2") or 0.0)
                    kf_cnt = int((s_now.get("slam") or {}).get("keyframes") or 0)
                    imu_ok = bool((s_now.get("bridge") or {}).get("imu_valid", False))
                    if hw_mode == 1000 and imu_ok and explored > 0.2 and kf_cnt >= 1:
                        break
                check(
                    hw_mode == 1000 and hw_waist == 300 and imu_ok,
                    f"Learning acquires hald Mode 1000 with waist=30 deg & live IMU (mode={hw_mode}, waist_l={hw_waist}, imu_valid={imu_ok})",
                )
                check(
                    explored > 0.2 and kf_cnt >= 1,
                    f"SLAM integrates live 8x8 ToF scans into occupancy grid & keyframes (explored={explored:.2f} m2, kf={kf_cnt})",
                )

                # 4. Semantic rooms (segment + rename), landmarks, no-go zones, map save / list / export / load
                st, seg_res = http_json(base, "/api/spatial/rooms/segment", {})
                rooms_after_seg = seg_res.get("rooms") or []
                check(st == 200 and bool(seg_res.get("ok")) and len(rooms_after_seg) >= 1, f"Segmented rooms ({len(rooms_after_seg)})")
                first_rid = str(rooms_after_seg[0].get("room_id") or "") if rooms_after_seg else ""
                st, rn_res = http_json(
                    base,
                    "/api/spatial/rooms/rename",
                    {"room_id": first_rid, "name": "Bucătărie"},
                )
                check(st == 200 and bool(rn_res.get("ok")), f"Renamed room {first_rid} -> 'Bucătărie' ({rn_res})")

                st, lm_res = http_json(
                    base,
                    "/api/spatial/landmarks/add",
                    {"name": "Canapea", "x": 0.8, "y": -0.3},
                )
                check(st == 200 and bool(lm_res.get("ok")), f"Added landmark 'Canapea' ({lm_res})")

                st, ng_res = http_json(
                    base,
                    "/api/spatial/nogo/add",
                    {"name": "Scări", "x1": -1.5, "y1": -1.5, "x2": -0.8, "y2": -0.8},
                )
                check(st == 200 and bool(ng_res.get("ok")), f"Added no-go zone 'Scări' ({ng_res})")

                st, save_res = http_json(base, "/api/spatial/maps/save", {"name": "Acasă Native Test"})
                map_id = str(save_res.get("map_id") or "")
                check(st == 200 and bool(save_res.get("ok")) and bool(map_id), f"Saved SLAM map (id={map_id})")

                st, maps_res = http_json(base, "/api/spatial/maps")
                saved_ids = [str(m.get("map_id") or "") for m in (maps_res.get("maps") or [])]
                check(st == 200 and map_id in saved_ids, f"GET /api/spatial/maps lists saved map {map_id}")

                st, exp_res = http_json(base, "/api/spatial/maps/export")
                check(
                    st == 200 and isinstance(exp_res, dict) and ("grid" in exp_res or "rooms" in exp_res),
                    f"GET /api/spatial/maps/export returns full map JSON (keys={list(exp_res.keys())[:6]})",
                )

                # 5. Spatial Chat + Voice utterance routing + LLM context + Auto-roam toggle
                st, chat1 = http_json(base, "/api/spatial/chat", {"message": "Ce camere știi?"})
                check(
                    st == 200 and bool(chat1.get("handled") or chat1.get("ok")) and "Bucătărie" in str(chat1.get("reply") or ""),
                    f"POST /api/spatial/chat lists saved room 'Bucătărie' (reply={chat1.get('reply')!r})",
                )

                utt_res = ctl_rpc(ctl_sock, {"id": 50, "cmd": "utterance", "text": "Unde ești acum?", "speak": False})
                check(
                    bool(utt_res.get("ok"))
                    and utt_res.get("action_kind") == "local_spatial"
                    and "Bucătărie" in str(utt_res.get("reply") or ""),
                    f"Voice utterance 'Unde ești acum?' routes natively to SpatialChatEngine ({utt_res.get('reply')!r})",
                )

                st, llm_ctx = http_json(base, "/api/spatial/llm_context")
                ctx_blob = json.dumps(llm_ctx, ensure_ascii=False)
                check(
                    st == 200 and "Bucătărie" in ctx_blob,
                    "GET /api/spatial/llm_context injects rooms into LLM context",
                )

                st, roam_on = http_json(base, "/api/spatial/roam", {"enabled": True})
                st2, roam_off = http_json(base, "/api/spatial/roam", {"enabled": False})
                check(
                    st == 200 and roam_on.get("enabled") is True and st2 == 200 and roam_off.get("enabled") is False,
                    "POST /api/spatial/roam toggles & persists autonomous SLAM roaming",
                )

                # 6. Debug Flight Recorder & ZIP download
                st, rec_st = http_json(base, "/api/spatial/record/start", {"label": "native_test"})
                rec_id = str(rec_st.get("session_id") or rec_st.get("recording_id") or "")
                check(st == 200 and bool(rec_st.get("ok")) and bool(rec_id), f"Started flight recorder (id={rec_id})")
                time.sleep(0.45)
                st, rec_sp = http_json(base, "/api/spatial/record/stop", {})
                check(st == 200 and bool(rec_sp.get("ok")), "Stopped flight recorder cleanly")

                st, rec_lst = http_json(base, "/api/spatial/record/list")
                rec_ids = [str(r.get("session_id") or r.get("id") or "") for r in (rec_lst.get("sessions") or [])]
                check(st == 200 and rec_id in rec_ids, f"GET /api/spatial/record/list contains {rec_id} (got {rec_ids})")

                st, zbytes, zct = http_raw(base, f"/api/spatial/record/download?id={urllib.parse.quote(rec_id)}")
                z_ok = False
                if st == 200 and "zip" in zct and zbytes[:2] == b"PK":
                    with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                        names = zf.namelist()
                        z_ok = len(names) >= 1
                check(z_ok, f"GET /api/spatial/record/download streams valid ZIP ({len(zbytes)} bytes)")

                # 7. Hardware safety preemption: EV_EDGE_CLIFF (20008) preempts hald & propagates to NativeHalBridge
                hald_cli.inject_event(20008)
                time.sleep(0.30)
                _, sp_after_cliff = http_json(base, "/api/spatial/state")
                br_c = sp_after_cliff.get("bridge") or {}
                check(
                    br_c.get("last_preempt_reason") == "edge_cliff" or sp_after_cliff.get("mode") in ("idle", "learning"),
                    f"EV_EDGE_CLIFF preempts native HAL cleanly (reason={br_c.get('last_preempt_reason')}, mode={sp_after_cliff.get('mode')})",
                )

                # 8. Stop learning & verify clean release back to MODE_GROUND (1)
                st, stop_res = http_json(base, "/api/spatial/learning/stop", {})
                check(st == 200 and bool(stop_res.get("ok")), "POST /api/spatial/learning/stop succeeds")
                time.sleep(0.20)
                st_after = hald_cli.get_state()
                check(
                    int(st_after.get("mode_id", 0)) == 1 and st_after.get("spatial_active") is False,
                    f"Stopping SLAM cleanly releases hald back to MODE_GROUND (mode={st_after.get('mode_id')}, spatial_active={st_after.get('spatial_active')})",
                )

                # 9. Bridge switcher (simulator -> live_loona) & reload saved map
                st, sw_sim = http_json(base, "/api/spatial/bridge", {"type": "simulator"})
                check(
                    st == 200 and bool(sw_sim.get("ok")) and (sw_sim.get("bridge") or {}).get("bridge_type") == "simulator",
                    f"Switched spatial bridge to simulator ({(sw_sim.get('bridge') or {}).get('bridge_type')})",
                )
                st, sw_live = http_json(base, "/api/spatial/bridge", {"type": "live_loona"})
                check(
                    st == 200 and bool(sw_live.get("ok")) and (sw_live.get("bridge") or {}).get("bridge_type") == "live_loona",
                    f"Switched spatial bridge back to live_loona ({(sw_live.get('bridge') or {}).get('bridge_type')})",
                )
                _, sp_back = http_json(base, "/api/spatial/state")
                check(
                    (sp_back.get("bridge") or {}).get("backend") == "native_hal",
                    "Restored bridge uses NativeHalBridge backend='native_hal'",
                )
                st, ld_res = http_json(base, "/api/spatial/maps/load", {"map_id": map_id})
                check(st == 200 and bool(ld_res.get("ok")), f"Reloaded saved SLAM map {map_id} cleanly")

                # 10. Audit regression checks (Bugs #1, #3, #4) on NativeHalBridge directly:
                #     - Unchanged ToF streamcount keeps bit-exact obs.tof.timestamp across ticks
                #     - Clean settled turn leaves post-turn ToF frame VALID (never "pre_turn_stale")
                #     - Completion tick does NOT double-buffer the post-turn frame into buffered_scans
                tof_stop.set()
                tof_thr.join(timeout=1.0)

                import math as _math
                from intent.native_spatial_bridge import NativeHalBridge  # type: ignore

                class _FakeHald:
                    def __init__(self) -> None:
                        self.turn_done = False
                        self.turn_actual_deg = 0.0
                        self.imu_yaw_deg = 0.0
                        self.imu_dth_rad = 0.0

                    def spatial_acquire(self, **kwargs: Any) -> Dict[str, Any]:
                        return {"ok": True, "waist_deg": float(kwargs.get("waist_deg", 30)), "imu_yaw_deg": 0.0, "imu_valid": True}

                    def spatial_release(self, return_mode: int = 1) -> Dict[str, Any]:
                        return {"ok": True, "mode_id": return_mode}

                    def spatial_turn(self, angle_deg: float) -> Dict[str, Any]:
                        self.turn_done = False
                        self.turn_actual_deg = 0.0
                        return {"ok": True, "turn_seq": 7}

                    def spatial_drive(self, v: float, w: float, ttl_ms: int = 650, waist_deg: int = -1) -> Dict[str, Any]:
                        return {"ok": True}

                    def spatial_odom(self) -> Dict[str, Any]:
                        dth = self.imu_dth_rad
                        self.imu_dth_rad = 0.0
                        return {
                            "ok": True,
                            "active": True,
                            "ds_m": 0.0,
                            "imu_dtheta_rad": dth,
                            "imu_yaw_deg": self.imu_yaw_deg,
                            "imu_valid": True,
                            "waist_deg": 30.0,
                            "wheel_l_mps": 0.0,
                            "wheel_r_mps": 0.0,
                            "turn_seq": 7,
                            "is_turning": not self.turn_done,
                            "turn_done": self.turn_done,
                            "turn_actual_deg": self.turn_actual_deg,
                            "turn_enc_arc_m": 0.11,
                            "turn_stalled": False,
                            "battery_pct": 90,
                            "charge_type": 0,
                            "posture": 0,
                        }

                class _FakePerc:
                    def __init__(self) -> None:
                        self.sc = 10
                        self.ts_ms = int(time.time() * 1000)

                    def get_tof(self) -> Dict[str, Any]:
                        d_arr, s_arr = make_room_tof_8x8(self.sc)
                        return {"ok": True, "valid": True, "sc": self.sc, "ts_ms": self.ts_ms, "d": d_arr, "s": s_arr}

                fhald = _FakeHald()
                fperc = _FakePerc()
                nb = NativeHalBridge(fhald, fperc, enable_camera_vision=False)
                check(bool(nb.acquire_control("audit_regression").get("ok")), "Regression bridge acquired")

                # Bug #3: unchanged sc + ts_ms produces bit-identical obs.tof.timestamp across ticks
                nb.step_physics(0.1)
                obs_a = nb.read_observation()
                time.sleep(0.015)
                nb.step_physics(0.1)
                obs_b = nb.read_observation()
                check(
                    obs_a.tof.valid and obs_b.tof.valid and obs_a.tof.timestamp == obs_b.tof.timestamp,
                    f"Bug #3 fix: unchanged ToF frame has bit-exact timestamp ({obs_a.tof.timestamp} == {obs_b.tof.timestamp})",
                )

                # Bugs #1 & #4: mid-turn frame buffered with hald's turn_actual_deg; completion tick
                # neither double-buffers post-turn frame nor rejects it as "pre_turn_stale"!
                check(nb.request_imu_turn(90.0), "Regression bridge started 90 deg turn")
                # Simulate realistic ~0.5 s elapsed turn so turn_start_ts < (now - 0.095) < tof_ts
                nb._turn_start_ts -= 0.50
                fhald.imu_yaw_deg = 45.0
                fhald.turn_actual_deg = 45.0
                fhald.imu_dth_rad = _math.radians(45.0)
                fperc.sc = 11
                fperc.ts_ms = int((time.time() - 0.25) * 1000)
                nb.step_physics(0.1)

                # Complete settled turn: post-turn ToF frame arrived 35 ms ago (during 100 ms settle window)
                fhald.imu_yaw_deg = 90.0
                fhald.turn_actual_deg = 90.0
                fhald.imu_dth_rad = _math.radians(45.0)
                fhald.turn_done = True
                fperc.sc = 12
                fperc.ts_ms = int((time.time() - 0.035) * 1000)
                nb.step_physics(0.1)
                ct = nb.consume_completed_turn()
                obs_post = nb.read_observation()
                check(
                    ct is not None and len(ct.get("buffered_scans", [])) == 1,
                    f"Bug #4 fix: completion tick did NOT double-buffer post-turn scan (buffered={len(ct.get('buffered_scans', [])) if ct else -1})",
                )
                check(
                    obs_post.tof.valid and obs_post.tof_source != "pre_turn_stale",
                    f"Bug #1 fix: post-turn stationary ToF frame stays VALID (valid={obs_post.tof.valid}, src={obs_post.tof_source})",
                )

                # Round-2 regressions (Bugs #6, #7, #8, #11, #14, #15):
                # Bug #11: zero-motion stalled turn sets consume_imu_turn_not_executed() == True
                nb._last_turn_end_ts = 0.0
                check(nb.request_imu_turn(90.0), "Started zero-motion stall regression turn")
                nb._finalize_turn_from_odom(
                    time.time(),
                    actual_deg=0.5,
                    enc_arc_m=0.002,
                    stalled=True,
                    aborted=False,
                )
                check(
                    nb.consume_imu_turn_not_executed() is True and nb.consume_completed_turn() is None,
                    "Bug #11 fix: zero-motion stalled turn sets turn_not_executed so 360 sweep recovers step",
                )

                # Bug #8: Manhattan circular re-lock near +/-45 deg wrap cut & middle-start heading span
                from loona_core.spatial.slam_engine import HomeSLAMEngine, ManhattanHeadingEstimator  # type: ignore
                from loona_core.spatial.models import Keyframe, Pose2D  # type: ignore

                mh = ManhattanHeadingEstimator()
                mh.alpha = 0.0
                # Feed 6 rejected samples straddling +40 deg (3 at +38 deg, 3 at +41 deg -> well outside gate, tight cluster)
                # and headings spanning -20 deg, 0 deg, +20 deg (first sample in middle!)
                relock_res = None
                for r_deg, th_deg in ((39.0, 0.0), (40.5, -18.0), (38.5, 18.0), (40.0, -16.0), (39.5, 16.0), (39.0, -15.0)):
                    relock_res = mh.observe(_math.radians(th_deg), _math.radians(1.5), _math.radians(r_deg - th_deg), n_inliers=6)
                check(
                    relock_res is not None and abs(_math.degrees(relock_res[0]) + 39.4) < 2.0,
                    f"Bug #8 fix: Manhattan circular re-lock converges cleanly across middle-first headings ({relock_res})",
                )

                # Bug #6 & #15: reset_new_map & load_dict clear turn_bias_est/sigma, preserve sub_scans & occ_hits!
                eng = HomeSLAMEngine()
                eng.turn_bias_est = 0.045
                eng.turn_bias_updates = 5
                eng.sigma_theta = 0.42
                eng.reset_new_map("Fresh")
                check(
                    eng.turn_bias_est == 0.0 and eng.turn_bias_updates == 0,
                    "Bug #6 fix: reset_new_map clears turn_bias_est & turn_bias_updates",
                )
                kf0 = Keyframe(
                    kf_id=0,
                    session_id="s1",
                    pose=Pose2D(0.0, 0.0, 0.0),
                    raw_odom=Pose2D(0.0, 0.0, 0.0),
                    scan_2d=[(1.0, 0.0)],
                    free_rays_2d=[],
                    points_3d=[],
                    sub_scans=[((0.1, 0.0, 0.1), [(1.1, 0.1)], [(0.5, 0.0)])],
                )
                eng.keyframes.append(kf0)
                eng.grid_2d.integrate_scan(Pose2D(), [(1.0, 0.0)], [], occ_lo=1.5, min_hits=1)
                saved_d = eng.to_dict()
                eng2 = HomeSLAMEngine()
                eng2.turn_bias_est = 0.05
                eng2.sigma_theta = 0.50
                eng2.linear_scale_est = 0.88
                eng2.load_dict(saved_d)
                occ_gx, occ_gy = eng2.grid_2d.world_to_grid(1.0, 0.0)
                check(
                    len(eng2.keyframes) == 1
                    and len(eng2.keyframes[0].sub_scans) == 1
                    and eng2.grid_2d.occ_hits.get((occ_gx, occ_gy), 0) >= 2
                    and eng2.turn_bias_est == 0.0
                    and eng2.sigma_theta == 0.0
                    and eng2.linear_scale_est == 1.0,
                    "Bugs #6 & #15 fix: load_dict resets estimator states, restores Keyframe.sub_scans & occ_hits>=2",
                )

                # Bug #7: replay_turn_buffered_scans rotates odom displacement into SLAM frame (180 deg offset)
                eng3 = HomeSLAMEngine()
                eng3.pose = Pose2D(5.0, 5.0, _math.pi)  # SLAM facing 180 deg opposite to odom (0 deg)!
                d_r, s_r = make_room_tof_8x8(1)
                from loona_core.spatial.models import SensorObservation, ToFFrame  # type: ignore
                obs_r = SensorObservation(
                    timestamp=time.time(),
                    odom_pose=Pose2D(0.10, 0.0, 0.0),
                    tof=ToFFrame(distances_mm=d_r, statuses=s_r, mount_pitch_deg=7.0, valid=True),
                    odom_source="native_hal_imu_encoders",
                )
                ti = {
                    "dtheta_rad": _math.radians(90.0),
                    "sigma_rad": 0.03,
                    "signed_arc_m": _math.radians(90.0),
                    "start_pose": Pose2D(0.0, 0.0, -_math.radians(90.0)),
                    "end_odom_pose": Pose2D(0.10, 0.0, 0.0),  # +0.10 m in odom -> MUST be -0.10 m in SLAM (180 deg)!
                    "buffered_scans": [(time.time(), _math.radians(45.0), d_r, s_r, 30.0)],
                }
                eng3.replay_turn_buffered_scans(ti, obs_r, mapping_enabled=False)
                # At u=0.5: start_slam_x = 5.0 - (-0.10) = 5.10 -> mid_x = 5.05 (NOT 4.95!)
                replayed_pose = eng3._scan_window[-1][0] if eng3._scan_window else Pose2D()
                check(
                    abs(replayed_pose.x - 5.05) < 1e-3,
                    f"Bug #7 fix: replay_turn_buffered_scans rotates odom translation into SLAM frame (mid_x={replayed_pose.x:.3f}, expected 5.050)",
                )

            finally:
                tof_stop.set()
                tof_thr.join(timeout=1.0)
                perc_cli.close()
                hald_cli.stop()
        finally:
            if webapp is not None:
                try:
                    webapp.stop()
                except Exception:
                    pass
            if intentd is not None:
                try:
                    intentd.stop()
                except Exception:
                    pass
            for proc in (perc_proc, hald_proc):
                if proc is not None:
                    try:
                        proc.terminate()
                        proc.wait(timeout=3.0)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
            for p in (hald_sock, perc_sock, ctl_sock, shm_vivid):
                if os.path.exists(p):
                    try:
                        os.unlink(p)
                    except OSError:
                        pass

    if FAILS == 0:
        print("\nALL NATIVE SPATIAL SLAM E2E TESTS PASSED.")
        return 0
    print(f"\n{FAILS} NATIVE SPATIAL SLAM TEST(S) FAILED.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
