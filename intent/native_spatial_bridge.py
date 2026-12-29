"""Native Zero-Hack HAL RobotBridge for ``SpatialManager``.

Connects ``loona_core.spatial.manager.SpatialManager`` directly to our clean-room
C++ daemons over Unix Domain Sockets:
  - ``loona-hald`` (``/tmp/loona_hald.sock``): 50 Hz closed-loop velocity control with
    hardware-IMU heading hold, closed-loop hardware-IMU discrete turns, 50 Hz encoder+IMU
    odometry integration, sub-millisecond hardware safety interlock (cliff, pickup, fall,
    touch, charger, KWS, 650 ms deadman watchdog), and native IR docking handoff (Mode 40).
  - ``loona-perceptiond`` (``/tmp/loona_perceptiond.sock``): zero-collision 30 Hz VL53L5CX
    8x8 ToF frames (``get_tof``), native FastDDS ``charge`` dock pose, and non-blocking
    background camera snapshots for visual place descriptors & lighting classification.
"""
from __future__ import annotations

import collections
import math
import pathlib
import threading
import time
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple

from intent.hald_client import HaldClient, PerceptionClient
from loona_core.spatial.bridges import RobotBridge
from loona_core.spatial.odometry import MotionCalibration, OdometryFuser
from loona_core.spatial.models import Pose2D, SensorObservation, ToFFrame, angle_diff, clamp, wrap_angle
from loona_core.spatial.tof_3d import CAMERA_HFOV_DEG
from loona_core.spatial.vision_desc import DARK_NEUTRAL_RGB, VisualAnalysis, analyze_jpeg_bytes


MODE_GROUND = 1
MODE_LAN_CONTROL = 1000
MODE_LOW_BATTERY = 40
MODE_CHARGE_FG = 18000

EV_PICK_UP = 10002
EV_FALL = 10003
EV_TOUCH = 10004
EV_PAT_HEAD = 12004

CHARGE_DOCK = 2  # hald charge_type: 0 none, 1 USB cable, 2 charging dock


CAMERA_HFOV_RAD = math.radians(CAMERA_HFOV_DEG)


def objects_from_detections(dets: List[Dict[str, Any]]) -> List[Tuple[str, float, float, float]]:
    """Turn YOLO boxes (0..1 across the picture) into ``(class, confidence, bearing, width)``, left is positive."""
    half = math.tan(0.5 * CAMERA_HFOV_RAD)
    out = []
    for d in dets or []:
        cx, w = float(d.get("cx", 0.5)), float(d.get("w", 0.0) or 0.0)
        left, right = max(0.0, cx - 0.5 * w), min(1.0, cx + 0.5 * w)
        a, b = math.atan((1.0 - 2.0 * left) * half), math.atan((1.0 - 2.0 * right) * half)
        out.append((str(d.get("label") or "").strip().lower(), round(float(d.get("conf") or 0.0), 2), round(0.5 * (a + b), 4), round(a - b, 4)))
    return out


class NativeHalBridge(RobotBridge):
    """100% native HAL + perceptiond bridge implementing the full ``RobotBridge`` contract."""

    bridge_type = "live_loona"

    # Metres really driven per metre the wheels report: they slip. Estimated from walls in four mapping runs; what is
    # left (every floor slips differently) the map learns while driving.
    WHEEL_TRAVEL = 0.86

    def __init__(
        self,
        hald: HaldClient,
        perception: PerceptionClient,
        *,
        calibration: Optional[MotionCalibration] = None,
        preempt_cb: Optional[Callable[[str], None]] = None,
        waist_deg: int = 30,
        enable_camera_vision: bool = True,
        detect_cb: Optional[Callable[[str], List[Dict[str, Any]]]] = None,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
    ) -> None:
        self._hald = hald
        self._perc = perception
        self._preempt_cb = preempt_cb
        self._spatial_waist_deg = max(10, min(90, int(waist_deg)))
        self._enable_camera_vision = bool(enable_camera_vision)
        self._log_cb = log_cb
        # Finds furniture in a JPEG file (YOLO, about half a second on the robot); called from the camera thread
        self._detect_cb = detect_cb
        self._objects_every_s: float = 0.0
        self._objects_last: float = 0.0
        self._sightings: Deque[Tuple[float, Pose2D, List[Tuple[str, float, float, float]]]] = collections.deque(maxlen=8)

        self.odom = OdometryFuser(calibration=calibration or MotionCalibration())
        self.odom.source = "native_hal_imu_encoders"
        self.odom_pose: Pose2D = Pose2D()
        self.v_cmd: float = 0.0
        self.w_cmd: float = 0.0

        self._connected: bool = False
        self._acquired: bool = False
        # The robot is still in LAN_CONTROL mode because of us (also after hald took the wheels away)
        self._holds_mode: bool = False
        # Set when hald took the wheels away: only an explicit acquire_control() may take them back
        self._preempted: bool = False
        self._interrupt: str = ""
        self._foreign_moves: Optional[int] = None
        self._moved_unseen: bool = False
        self._takeover_count: int = 0
        self._dock_handoff_count: int = 0
        self._last_error: str = ""
        self._last_preempt_reason: str = ""
        self._last_mode: int = MODE_GROUND
        self._last_mode_label: str = "Native HAL"

        # Telemetry caches updated every tick
        self._last_battery: int = 84
        self._last_charge_type: int = 0
        self._last_posture: int = 0
        self._last_waist_deg: float = float(self._spatial_waist_deg)
        self._last_imu_yaw_deg: float = 0.0
        self._imu_valid: bool = False
        self._last_wheel_lr: Optional[Tuple[float, float]] = None
        self._was_moving: bool = False
        self._last_drive_sent: float = 0.0
        self._last_drive_sig: Optional[Tuple[float, float]] = None
        self._pending_picked_up: bool = False
        self._pickup_streak: int = 0
        self._pose_history: Deque[Tuple[float, Pose2D]] = collections.deque(maxlen=40)

        # Zero-collision 30 Hz VL53L5CX ToF & FastDDS dock cache
        self._tof_dists: List[int] = [0] * 64
        self._tof_statuses: List[int] = [0] * 64
        self._tof_valid: bool = False
        self._tof_sc: int = -1
        self._tof_ts: float = 0.0
        self._tof_frames_rx: int = 0
        self._last_tof_source: str = "none"
        self._dock_visible: bool = False
        self._dock_rel_xy: Optional[Tuple[float, float]] = None

        # Closed-loop hardware-IMU discrete turn state (driven at 50 Hz inside loona-hald!)
        self._imu_turn_active: bool = False
        self._turn_seq: int = 0
        self._turn_target_rad: float = 0.0
        self._turn_start_pose: Pose2D = Pose2D()
        self._turn_start_yaw_deg: float = 0.0
        self._turn_start_ts: float = 0.0
        self._turn_settle_ticks: int = 0
        self._turn_last_stalled: bool = False
        self._turn_not_executed: bool = False
        self._turns_completed: int = 0
        self._turns_stalled: int = 0
        self._last_turn_end_ts: float = 0.0
        self._last_turn_motion_end_ts: float = 0.0
        self._turn_buffered_scans: List[Tuple[float, float, List[int], List[int], float]] = []
        self._last_buffered_tof_sc: int = -1
        self._completed_turn_info: Optional[Dict[str, Any]] = None

        # Lock serializing shared turn/acquired/telemetry state between SpatialManager 10 Hz thread
        # and HaldClient background event subscriber thread (never held across IPC or _preempt_cb!).
        self._state_lock = threading.RLock()

        # Non-blocking background camera visual descriptor worker (never stalls 10 Hz SLAM loop!)
        self._vis_lock = threading.Lock()
        self._last_visual: VisualAnalysis = VisualAnalysis(
            descriptor=[], visual_quality=0.0, lighting_condition="dark", dominant_rgb=DARK_NEUTRAL_RGB
        )
        self._vis_last_poll: float = 0.0
        self._vis_busy: bool = False
        self._last_idle_poll_ts: float = 0.0
        self._closed: bool = False

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(level, "native_spatial", msg)
            except Exception:
                pass

    # ---------------- RobotBridge properties & turn handshake ----------------

    @property
    def has_imu_turns(self) -> bool:
        with self._state_lock:
            return self._acquired

    @property
    def is_turning(self) -> bool:
        with self._state_lock:
            return self._imu_turn_active

    @property
    def imu_turn_settling(self) -> bool:
        with self._state_lock:
            return (not self._imu_turn_active) and (self._turn_settle_ticks > 0)

    @property
    def last_turn_end_ts(self) -> float:
        with self._state_lock:
            return self._last_turn_end_ts

    def consume_imu_turn_stalled(self) -> bool:
        with self._state_lock:
            val = self._turn_last_stalled
            self._turn_last_stalled = False
            return val

    def consume_imu_turn_not_executed(self) -> bool:
        with self._state_lock:
            val = self._turn_not_executed
            self._turn_not_executed = False
            return val

    def consume_completed_turn(self) -> Optional[Dict[str, Any]]:
        with self._state_lock:
            info = self._completed_turn_info
            self._completed_turn_info = None
            return info

    def record_confirmed_turn_track(self, sign: float, arc_m: float, true_dth_rad: float) -> None:
        # Native HAL uses real hardware IMU yaw directly; no track-width guessing needed.
        del sign, arc_m, true_dth_rad

    def consume_interrupt(self) -> str:
        with self._state_lock:
            val = self._interrupt
            self._interrupt = ""
            return val

    def _turned_deg(self) -> float:
        """Rotation since the current turn started (turns are at most 90 deg, so the short way round is right)."""
        return math.remainder(self._last_imu_yaw_deg - self._turn_start_yaw_deg, 360.0)

    def _on_wheels_taken(self, reason: str) -> None:
        """hald stopped the wheels by itself. Requires ``_state_lock``."""
        if self._acquired or not self._preempted:
            self._interrupt = reason
        self._last_preempt_reason = reason
        self._acquired = False
        self._preempted = True
        self._was_moving = False
        self._last_drive_sig = None
        self.v_cmd = 0.0
        self.w_cmd = 0.0

    def _note_foreign_moves(self, rep: Dict[str, Any]) -> bool:
        """True when hald counted wheel motion that was not ours since the last look (or hald was restarted)."""
        if "foreign_moves" not in rep:
            return False
        n = int(rep["foreign_moves"])
        moved = self._foreign_moves is not None and n != self._foreign_moves
        self._foreign_moves = n
        return moved

    # ---------------- Event notification from hald subscriber ----------------

    def on_hald_event(self, ev: Dict[str, Any]) -> None:
        ev_name = str(ev.get("event") or "")
        with self._state_lock:
            if ev_name == "spatial_preempt":
                self._on_wheels_taken(str(ev.get("reason") or "preempt"))
                if self._imu_turn_active:
                    self._finalize_turn_from_odom(
                        time.time(), actual_deg=self._turned_deg(), enc_arc_m=0.0, stalled=True, aborted=True
                    )
            elif ev_name == "mode_changed":
                self._last_mode = int(ev.get("new_mode", self._last_mode) or 0)
                self._holds_mode = self._holds_mode and self._last_mode == MODE_LAN_CONTROL
            elif ev_name == "sensor_event":
                code = int(ev.get("code", 0) or 0)
                if code in (EV_PICK_UP, EV_FALL):
                    self._pending_picked_up = True
                    if self._preempted and not self._acquired:  # lifted during the short break after a touch
                        self._interrupt = "pick_up" if code == EV_PICK_UP else "fall"
                elif code in (EV_TOUCH, EV_PAT_HEAD) and self._preempted and not self._acquired and not self._interrupt:
                    self._interrupt = "touch"  # still being petted: the break starts again

    # ---------------- Acquire / Release / Native Dock Handoff ----------------

    def acquire_control(self, reason: str = "spatial") -> Dict[str, Any]:
        with self._state_lock:
            if self._acquired:
                return {
                    "ok": True,
                    "mode": MODE_LAN_CONTROL,
                    "mode_verified": True,
                    "native_hal": True,
                    "already_active": True,
                    "takeover_count": self._takeover_count,
                }
        if self._preempt_cb is not None:
            try:
                self._preempt_cb(reason)
            except Exception:
                pass
        try:
            rep = self._hald.spatial_acquire(
                waist_deg=self._spatial_waist_deg,
                pin_cliff=True,
                pin_charge=True,
                pin_eyes=True,
            )
            if not rep.get("ok"):
                self._last_error = str(rep.get("err") or "spatial_acquire failed")
                return {"ok": False, "error": self._last_error}
            with self._state_lock:
                self._acquired = True
                self._holds_mode = True
                self._preempted = False
                self._interrupt = ""
                moved_unseen = self._note_foreign_moves(rep) or self._moved_unseen
                self._moved_unseen = False
                self._connected = True
                self._takeover_count += 1
                self._last_error = ""
                self._last_preempt_reason = ""
                self._last_mode = MODE_LAN_CONTROL
                self._last_mode_label = "Native HAL Spatial 50Hz"
                self._last_waist_deg = float(rep.get("waist_deg", self._spatial_waist_deg))
                self._last_imu_yaw_deg = float(rep.get("imu_yaw_deg", self._last_imu_yaw_deg))
                self._imu_valid = bool(rep.get("imu_valid", True))
                self._last_battery = int(rep.get("battery_pct", self._last_battery))
                self._last_charge_type = int(rep.get("charge_type", self._last_charge_type))
                self._last_drive_sig = None
                self._was_moving = False
                self._imu_turn_active = False
                self._turn_settle_ticks = 0
                takeover_cnt = self._takeover_count
                waist_now = self._last_waist_deg
            self._log("INFO", f"Acquired native HAL 50Hz spatial control (reason={reason}, waist={waist_now:.1f} deg)")
            return {
                "ok": True,
                "mode": MODE_LAN_CONTROL,
                "mode_verified": True,
                "native_hal": True,
                "takeover_count": takeover_cnt,
                "moved_unseen": moved_unseen,
            }
        except Exception as exc:
            self._last_error = str(exc)
            self._log("WARN", f"spatial_acquire failed: {exc}")
            return {"ok": False, "error": str(exc)}

    def release_control(self, return_autonomous: bool = False) -> Dict[str, Any]:
        with self._state_lock:
            # Loading a map or starting up must not change what the robot is doing: without the wheels (and without a
            # mode of ours to leave) there is nothing to give back
            if not self._acquired and not (return_autonomous and self._holds_mode):
                return {"ok": True, "released": False, "mode": self._last_mode}
            self._acquired = False
            if return_autonomous:
                self._holds_mode = False
            self._imu_turn_active = False
            self._turn_settle_ticks = 0
            self.v_cmd = 0.0
            self.w_cmd = 0.0
            self._was_moving = False
            self._last_drive_sig = None
        ret_mode = MODE_GROUND if return_autonomous else 0
        try:
            rep = self._hald.spatial_release(return_mode=ret_mode)
            with self._state_lock:
                if "mode_id" in rep:
                    self._last_mode = int(rep["mode_id"])
                self._last_mode_label = "Ground Autonomous" if return_autonomous else "Idle"
                cur_mode = self._last_mode
            return {"ok": bool(rep.get("ok", True)), "released": bool(return_autonomous), "mode": cur_mode}
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "error": str(exc)}

    def handoff_to_native_dock(self) -> Dict[str, Any]:
        """Release spatial control on final <=35 cm approach and enter native Mode 40 SelfCharging (alg 415)."""
        with self._state_lock:
            self._acquired = False
            self._holds_mode = False
            self._imu_turn_active = False
            self._turn_settle_ticks = 0
            self.v_cmd = 0.0
            self.w_cmd = 0.0
            self._was_moving = False
            self._last_drive_sig = None
        try:
            rep = self._hald.spatial_release(return_mode=MODE_LOW_BATTERY)
            with self._state_lock:
                self._dock_handoff_count += 1
                self._last_mode = int(rep.get("mode_id", MODE_LOW_BATTERY))
                self._last_mode_label = "Native SelfCharging (Mode 40)"
                cur_mode = self._last_mode
                handoff_cnt = self._dock_handoff_count
            self._log("INFO", f"Handed off final docking to native Mode 40 (alg 415 SelfCharging), ok={rep.get('ok')}")
            return {
                "ok": bool(rep.get("ok", True)),
                "supported": True,
                "intent": "GoToCharge",
                "mode": cur_mode,
                "handoff_count": handoff_cnt,
            }
        except Exception as exc:
            self._last_error = str(exc)
            return {"ok": False, "supported": True, "error": str(exc)}

    def close(self) -> None:
        self._closed = True
        if self._acquired:
            self.release_control(return_autonomous=False)

    # ---------------- Motion & Closed-Loop Hardware-IMU Turns ----------------

    def request_imu_turn(self, angle_deg_ccw: float) -> bool:
        if not self._acquired and self._preempted:
            return False
        if not self._acquired:
            res = self.acquire_control(reason="turn")
            if not res.get("ok"):
                return False
        if self._imu_turn_active:
            return True
        ang = clamp(float(angle_deg_ccw), -90.0, 90.0)
        if abs(ang) < 3.0:
            return False
        # Brief 0.12 s settle gap after previous turn so inertial ring-down completes
        if self._last_turn_end_ts > 0.0 and (time.time() - self._last_turn_end_ts) < 0.12:
            return False
        try:
            rep = self._hald.spatial_turn(ang)
            if not rep.get("ok") or int(rep.get("turn_seq", 0)) <= 0:
                return False
            with self._state_lock:
                self._turn_seq = int(rep["turn_seq"])
                self._imu_turn_active = True
                self._turn_target_rad = math.radians(ang)
                self._turn_start_pose = self.odom_pose.copy()
                self._turn_start_yaw_deg = self._last_imu_yaw_deg
                self._turn_start_ts = time.time()
                self._turn_settle_ticks = 0
                self._turn_last_stalled = False
                self._turn_not_executed = False
                self._turn_buffered_scans.clear()
                self._last_buffered_tof_sc = self._tof_sc
                self._completed_turn_info = None
                self._last_drive_sig = None
                self._was_moving = True
                self.v_cmd = 0.0
                self.w_cmd = 1.0 if ang >= 0.0 else -1.0
            return True
        except Exception as exc:
            self._last_error = str(exc)
            return False

    def set_velocity(self, v_mps: float, w_radps: float) -> None:
        self.v_cmd = clamp(float(v_mps), -0.40, 0.45)
        self.w_cmd = clamp(float(w_radps), -2.2, 2.2)
        now = time.time()

        is_zero = abs(self.v_cmd) < 1e-3 and abs(self.w_cmd) < 1e-3
        if is_zero:
            if self._imu_turn_active:
                try:
                    self._hald.spatial_drive(0.0, 0.0, ttl_ms=650)
                except Exception:
                    pass
                self._finalize_turn_from_odom(
                    now,
                    actual_deg=self._turned_deg(),
                    enc_arc_m=0.0,
                    stalled=False,
                    aborted=True,
                )
                self._was_moving = False
                self._last_drive_sig = None
            elif self._acquired and (self._was_moving or self._last_drive_sig is not None):
                try:
                    self._hald.spatial_drive(0.0, 0.0, ttl_ms=650)
                except Exception:
                    pass
                self._was_moving = False
                self._last_drive_sig = None
            return

        if not self._acquired and self._preempted:
            # hald has just stopped the wheels (an edge, a hand on the head): never take them back on our own
            self.v_cmd = self.w_cmd = 0.0
            return
        if not self._acquired:
            res = self.acquire_control(reason="drive")
            if not res.get("ok"):
                return

        if self._imu_turn_active:
            return

        # Pure in-place spin request (e.g. guided joystick left/right) -> crisp 25 deg hardware-IMU step
        if abs(self.v_cmd) < 0.025 and abs(self.w_cmd) >= 0.20:
            if (now - self._last_drive_sent) < 0.14:
                return
            self._last_drive_sent = now
            self._last_drive_sig = None
            step_deg = 25.0 if self.w_cmd > 0.0 else -25.0
            self.request_imu_turn(step_deg)
            return

        # Keep 650 ms deadman watchdog refreshed at least every 220 ms or on velocity change
        sig = (round(self.v_cmd, 3), round(self.w_cmd, 3))
        if sig == self._last_drive_sig and (now - self._last_drive_sent) < 0.22:
            return
        self._last_drive_sent = now
        self._last_drive_sig = sig
        try:
            self._hald.spatial_drive(self.v_cmd, self.w_cmd, ttl_ms=650)
            self._was_moving = True
            self._last_error = ""
        except Exception as exc:
            self._last_error = str(exc)

    def stop(self) -> None:
        self.set_velocity(0.0, 0.0)

    # ---------------- Turn Finalization & Pose Interpolation ----------------

    def _finalize_turn_from_odom(
        self,
        now: float,
        *,
        actual_deg: float,
        enc_arc_m: float,
        stalled: bool,
        aborted: bool,
    ) -> None:
        with self._state_lock:
            if not self._imu_turn_active:
                return
            actual_rad = math.radians(actual_deg)
            target_rad = self._turn_target_rad
            sign_t = 1.0 if target_rad >= 0.0 else -1.0

            # Check if hardware never moved at all
            if stalled and abs(actual_rad) < math.radians(3.0) and abs(enc_arc_m) < 0.02 and not aborted:
                self._turn_last_stalled = True
                self._turn_not_executed = True
                self._turns_stalled += 1
                self._completed_turn_info = None
            else:
                is_partial = aborted or stalled or (abs(actual_rad) < 0.72 * abs(target_rad))
                sigma_rad = max(0.020, (0.045 if is_partial else 0.022) * abs(actual_rad) + 0.012)
                self._turn_last_stalled = bool(stalled)
                if stalled:
                    self._turns_stalled += 1
                else:
                    self._turns_completed += 1
                self._completed_turn_info = {
                    "dtheta_rad": actual_rad,
                    "target_rad": target_rad,
                    "sigma_rad": sigma_rad,
                    "partial": bool(is_partial),
                    "aborted": bool(aborted),
                    "sign": sign_t,
                    "arc_m": abs(enc_arc_m),
                    # signed_arc_m stores exact hardware-IMU actual_rad, matching prog_rad stored in buffered_scans
                    # so slam_engine.replay_turn_buffered_scans places every mid-turn ToF scan at exact IMU heading!
                    "signed_arc_m": actual_rad,
                    "start_pose": self._turn_start_pose.copy(),
                    "end_odom_pose": self.odom_pose.copy(),
                    "end_ts": now,
                    "buffered_scans": list(self._turn_buffered_scans),
                }

            self._imu_turn_active = False
            self._turn_settle_ticks = 1
            self._last_turn_end_ts = now
            # SpatialMotionController holds wheels stopped for kTurnSettleMs (100 ms) BEFORE asserting
            # turn_done=true, so a fresh ToF frame captured during that settle window is already stationary
            # and MUST NOT be rejected as "pre_turn_stale" on the completed_turn SLAM tick!
            if (not aborted) and (not stalled):
                self._last_turn_motion_end_ts = max(self._turn_start_ts, now - 0.095)
            else:
                self._last_turn_motion_end_ts = now
            self._turn_buffered_scans.clear()
            self.w_cmd = 0.0

    def _interpolate_pose_at(self, ts: float) -> Pose2D:
        if not self._pose_history or ts <= 0.0:
            return self.odom_pose.copy()
        hist = self._pose_history
        if ts <= hist[0][0]:
            return hist[0][1].copy()
        if ts >= hist[-1][0]:
            return hist[-1][1].copy()
        for i in range(len(hist) - 1, 0, -1):
            t0, p0 = hist[i - 1]
            t1, p1 = hist[i]
            if t0 <= ts <= t1:
                span = t1 - t0
                if span <= 1e-5:
                    return p1.copy()
                u = (ts - t0) / span
                dth = wrap_angle(p1.theta - p0.theta)
                return Pose2D(
                    x=p0.x + u * (p1.x - p0.x),
                    y=p0.y + u * (p1.y - p0.y),
                    theta=wrap_angle(p0.theta + u * dth),
                )
        return self.odom_pose.copy()

    # ---------------- Background Camera Visual Descriptor ----------------

    def _maybe_poll_visual_async(self, now: float) -> None:
        if not self._enable_camera_vision or self._closed or not self._acquired:
            return
        if (now - self._vis_last_poll) < 1.8 or self._vis_busy:
            return
        want_objects = self._detect_cb is not None and 0.0 < self._objects_every_s <= now - self._objects_last + 0.05
        if want_objects and self._is_rotating() and now - self._vis_last_poll < 5.0:
            return  # a picture taken in a turn is blurred and its heading unknown: wait for the pause that follows
        self._vis_last_poll = now
        self._vis_busy = True

        def _worker() -> None:
            try:
                snap_path = "/tmp/loona_spatial_vis.jpg"
                before = self.odom_pose.copy()
                rep = self._perc.capture_snapshot(path=snap_path, quality=68)
                after = self.odom_pose.copy()
                still = not self._is_rotating() and abs(angle_diff(after.theta, before.theta)) < math.radians(3.0)
                if rep.get("ok"):
                    p = pathlib.Path(str(rep.get("path") or snap_path))
                    if p.exists():
                        raw = p.read_bytes()
                        if len(raw) >= 128:
                            va = analyze_jpeg_bytes(raw)
                            with self._vis_lock:
                                self._last_visual = va
                            if want_objects and still:
                                self._objects_last = now
                                self._look_for_objects(str(p), before, after)
            except Exception:
                pass
            finally:
                self._vis_busy = False

        threading.Thread(target=_worker, name="spatial-vis-snap", daemon=True).start()

    def _is_rotating(self) -> bool:
        return self._imu_turn_active or self.imu_turn_settling or abs(self.w_cmd) > 0.15

    def _look_for_objects(self, path: str, before: Pose2D, after: Pose2D) -> None:
        found = objects_from_detections(self._detect_cb(path) if self._detect_cb is not None else [])
        if found:
            at = Pose2D(0.5 * (before.x + after.x), 0.5 * (before.y + after.y), after.theta)
            with self._vis_lock:
                self._sightings.append((time.time(), at, found))

    def watch_objects(self, interval_s: float) -> None:
        self._objects_every_s = max(0.0, float(interval_s))

    def consume_object_sightings(self) -> List[Tuple[Pose2D, List[Tuple[str, float, float, float]]]]:
        with self._vis_lock:
            fresh = [(p, d) for ts, p, d in self._sightings if time.time() - ts < 6.0]
            self._sightings.clear()
        return fresh

    # ---------------- 10 Hz SLAM Tick: HAL 50 Hz Odom + 30 Hz ToF ----------------

    def step_physics(self, dt: float) -> None:
        del dt
        now = time.time()
        # When idle (not actively mapping/navigating), poll HAL & ToF gently at ~2 Hz instead of 10 Hz
        if (not self._acquired) and (not self._imu_turn_active) and (now - self._last_idle_poll_ts) < 0.45:
            return
        self._last_idle_poll_ts = now

        # 1. Atomically drain 50 Hz hardware encoder + IMU odometry from loona-hald
        odom: Dict[str, Any] = {}
        try:
            odom = self._hald.spatial_odom()
            if odom.get("ok"):
                self._connected = True
                self._last_error = ""
        except Exception as exc:
            self._connected = False
            self._last_error = f"hald_odom: {exc}"
            if self._imu_turn_active:
                self._finalize_turn_from_odom(
                    now,
                    actual_deg=self._turned_deg(),
                    enc_arc_m=0.0,
                    stalled=True,
                    aborted=True,
                )

        if odom.get("ok"):
            hal_active = bool(odom.get("active", False))
            pre_reason = str(odom.get("preempt_reason") or "")
            with self._state_lock:
                if self._note_foreign_moves(odom):
                    self._moved_unseen = True
            if self._acquired and not hal_active:
                with self._state_lock:
                    self._on_wheels_taken(pre_reason or "hald_restarted")
                if self._imu_turn_active:
                    self._finalize_turn_from_odom(
                        now,
                        actual_deg=float(odom.get("turn_actual_deg", 0.0)),
                        enc_arc_m=float(odom.get("turn_enc_arc_m", 0.0)),
                        stalled=True,
                        aborted=True,
                    )

            self._last_battery = int(odom.get("battery_pct", self._last_battery))
            self._last_charge_type = int(odom.get("charge_type", self._last_charge_type))
            self._last_posture = int(odom.get("posture", self._last_posture))
            self._last_waist_deg = float(odom.get("waist_deg", self._last_waist_deg))
            self._last_imu_yaw_deg = float(odom.get("imu_yaw_deg", self._last_imu_yaw_deg))
            self._imu_valid = bool(odom.get("imu_valid", self._imu_valid))
            wl = float(odom.get("wheel_l_mps", 0.0))
            wr = float(odom.get("wheel_r_mps", 0.0))
            self._last_wheel_lr = (wl, wr)

            if self._last_posture in (1, 2, 3):
                self._pickup_streak += 1
                if self._pickup_streak >= 2:
                    self._pending_picked_up = True
            else:
                self._pickup_streak = 0

            ds = float(odom.get("ds_m", 0.0)) * self.WHEEL_TRAVEL * self.odom.calib.linear_scale
            dth = float(odom.get("imu_dtheta_rad", 0.0))
            if abs(dth) < 1e-4:
                delta = Pose2D(ds, 0.0, dth)
            else:
                # Exact SE(2) constant-curvature circular-arc exponential map:
                # chord = ds * sinc(dth / 2) = ds * sin(dth / 2) / (dth / 2)
                half = 0.5 * dth
                chord = ds * (math.sin(half) / half)
                delta = Pose2D(chord * math.cos(half), chord * math.sin(half), dth)
            self.odom_pose = self.odom_pose.compose(delta)
            self.odom.pose = self.odom_pose.copy()
            self.odom.last_raw_delta = (ds, dth)
            self.odom.source = "native_hal_imu_encoders"
            self._pose_history.append((now, self.odom_pose.copy()))

            if not self._imu_turn_active and self._turn_settle_ticks > 0:
                self._turn_settle_ticks -= 1

        # 2. Poll zero-collision 30 Hz VL53L5CX 8x8 ToF & FastDDS dock from loona-perceptiond
        try:
            tr = self._perc.get_tof()
            if tr.get("ok"):
                dists = tr.get("d") if "d" in tr else tr.get("distances_mm")
                stats = tr.get("s") if "s" in tr else tr.get("statuses")
                valid = bool(tr.get("valid", False))
                sc = int(tr.get("sc", -1))
                ts_ms = int(tr.get("ts_ms", 0) or 0)
                if "age_ms" in tr:
                    age_ms = max(0, int(tr.get("age_ms", 0)))
                else:
                    age_ms = max(0, int(now * 1000.0) - ts_ms) if ts_ms > 1_000_000_000_000 else 0
                if isinstance(dists, list) and len(dists) == 64 and isinstance(stats, list) and len(stats) == 64:
                    self._tof_dists = [int(x) for x in dists]
                    self._tof_statuses = [int(x) for x in stats]
                    self._tof_valid = valid and age_ms <= 600
                    sc_changed = (sc != self._tof_sc)
                    if sc_changed:
                        self._tof_sc = sc
                        self._tof_frames_rx += 1
                    # Keep _tof_ts bit-exact across ticks while streamcount is unchanged so SLAM's
                    # duplicate-frame deduplication (obs.tof.timestamp != _last_mapped_tof_ts) works!
                    if ts_ms > 1_000_000_000_000:
                        self._tof_ts = ts_ms * 0.001
                    elif sc_changed or self._tof_ts <= 0.0:
                        self._tof_ts = now - max(0.0, min(0.5, age_ms * 0.001))
                    self._last_tof_source = str(tr.get("source") or ("native_perceptiond_tof" if self._tof_valid else "tof_stale"))
                else:
                    self._tof_valid = False
                    self._last_tof_source = "tof_unavailable"

                d_vis = bool(tr.get("dock_visible", False))
                if "dock_x" in tr or "dock_y" in tr:
                    dx = float(tr.get("dock_x", 0.0))
                    dy = float(tr.get("dock_y", 0.0))
                    d_dist = math.hypot(dx, dy)
                    self._dock_visible = d_vis and 0.05 < d_dist < 4.5
                    self._dock_rel_xy = (dx, dy) if self._dock_visible else None
                else:
                    d_dist = float(tr.get("dock_dist_m", 0.0))
                    d_ang = math.radians(float(tr.get("dock_angle_deg", 0.0)))
                    self._dock_visible = d_vis and 0.05 < d_dist < 4.5
                    self._dock_rel_xy = (d_dist * math.cos(d_ang), d_dist * math.sin(d_ang)) if self._dock_visible else None
        except Exception as exc:
            self._tof_valid = False
            self._last_tof_source = "perceptiond_err"
            if not self._last_error:
                self._last_error = f"perceptiond_tof: {exc}"

        # 3-5. Update turn buffering & finalization under _state_lock (prevents race with on_hald_event!)
        with self._state_lock:
            turn_finished_now = False
            if self._imu_turn_active and odom.get("ok"):
                hal_seq = int(odom.get("turn_seq", 0))
                hal_done = bool(odom.get("turn_done", False))
                elapsed = now - self._turn_start_ts
                turn_finished_now = (hal_seq == self._turn_seq and hal_done) or (elapsed >= 4.0)

            # Buffer fresh mid-turn ToF scans indexed by hald's exact hardware-IMU rotation progress
            # (skip buffering on the completion tick so the stationary post-turn frame is not double-stamped!)
            if (
                self._imu_turn_active
                and (not turn_finished_now)
                and self._tof_valid
                and self._tof_sc != self._last_buffered_tof_sc
                and len(self._turn_buffered_scans) < 28
            ):
                self._last_buffered_tof_sc = self._tof_sc
                turn_prog_deg = float(odom.get("turn_actual_deg", self._turned_deg()))
                # The frame is older than this odometry reading: at 100 deg/s even 50 ms put it 5 degrees off
                since = angle_diff(self.odom_pose.theta, self._interpolate_pose_at(self._tof_ts).theta)
                prog_rad = math.radians(turn_prog_deg) - since
                self._turn_buffered_scans.append((
                    self._tof_ts,
                    prog_rad,
                    list(self._tof_dists),
                    list(self._tof_statuses),
                    float(self._last_waist_deg),
                ))

            # Finalize closed-loop hardware-IMU turn when loona-hald reports turn_done
            if turn_finished_now:
                elapsed = now - self._turn_start_ts
                self._finalize_turn_from_odom(
                    now,
                    actual_deg=float(odom.get("turn_actual_deg", self._turned_deg())),
                    enc_arc_m=float(odom.get("turn_enc_arc_m", 0.0)),
                    stalled=bool(odom.get("turn_stalled", False)) or (elapsed >= 4.0),
                    aborted=False,
                )

        # 5. Opportunistic background camera visual descriptor (never blocks tick!)
        self._maybe_poll_visual_async(now)

    def read_observation(self) -> SensorObservation:
        now = time.time()
        with self._state_lock:
            pitch_rel = clamp((self._last_waist_deg - 30.0) * 0.50, -18.0, 22.0)
            tof_valid = self._tof_valid
            tof_src = self._last_tof_source

            # Reject ToF frames captured before the last turn finished rotating
            if tof_valid and self._acquired and not self._imu_valid:
                # Without the gyro the heading is stale until the IMU answers again: do not draw walls with it
                tof_valid = False
                tof_src = "imu_lost"

            if tof_valid and self._last_turn_motion_end_ts > 0.0 and self._tof_ts > 0.0 and self._tof_ts < self._last_turn_motion_end_ts:
                tof_valid = False
                tof_src = "pre_turn_stale"

            tof = ToFFrame(
                distances_mm=list(self._tof_dists),
                statuses=list(self._tof_statuses),
                mount_pitch_deg=7.0,
                head_pitch_deg=pitch_rel,
                waist_pitch_deg=0.0,
                timestamp=self._tof_ts if tof_valid else now,
                valid=tof_valid,
            )

            obs_pose = self.odom_pose.copy()
            post_turn_stationary = self._last_turn_end_ts > 0.0 and (now - self._last_turn_end_ts) < 0.25
            if tof.valid and self._tof_ts > 0.0 and (now - self._tof_ts) <= 0.45 and (not self._imu_turn_active) and (not post_turn_stationary):
                obs_pose = self._interpolate_pose_at(self._tof_ts - 0.025)

            picked = self._pending_picked_up
            self._pending_picked_up = False
            moved_unseen = self._moved_unseen
            self._moved_unseen = False
            on_dock = self._last_charge_type == CHARGE_DOCK
            odom_src = self.odom.source
            raw_delta = self.odom.last_raw_delta
            battery = self._last_battery
            is_charging = (self._last_charge_type > 0) or (self._last_mode == MODE_CHARGE_FG)
            dock_vis = self._dock_visible
            dock_xy = self._dock_rel_xy

        with self._vis_lock:
            va = self._last_visual

        return SensorObservation(
            timestamp=now,
            odom_pose=obs_pose,
            tof=tof,
            visual_descriptor=list(va.descriptor),
            visual_quality=float(va.visual_quality),
            lighting_condition=str(va.lighting_condition),
            tof_source=tof_src,
            odom_source=odom_src,
            raw_cmd_delta=raw_delta,
            dominant_rgb=va.dominant_rgb,
            battery=battery,
            is_charging=is_charging,
            on_dock=on_dock,
            picked_up=picked,
            moved_unseen=moved_unseen,
            dock_visible=dock_vis,
            dock_rel_xy=dock_xy,
        )

    def info(self) -> Dict[str, Any]:
        with self._vis_lock:
            va = self._last_visual
        with self._state_lock:
            chg_label = {0: "", 1: "usb", 2: "dock"}.get(self._last_charge_type, "")
            return {
                "bridge_type": self.bridge_type,
                "backend": "native_hal",
                "connected": self._connected,
                "control_entered": self._acquired,
                "native_hal": True,
                "has_imu_turns": self._acquired,
                "is_turning": self._imu_turn_active,
                "imu_valid": self._imu_valid,
                "imu_yaw_deg": round(self._last_imu_yaw_deg, 1),
                "imu_turns_completed": self._turns_completed,
                "imu_turns_stalled": self._turns_stalled,
                "wheel_lr_mps": [round(self._last_wheel_lr[0], 3), round(self._last_wheel_lr[1], 3)] if self._last_wheel_lr else None,
                "takeover_active": self._acquired,
                "control_mode_verified": self._acquired,
                "mii_mode": self._last_mode,
                "robot_mode": self._last_mode_label,
                "takeover_count": self._takeover_count,
                "reacquire_count": 0,
                "dock_handoff_count": self._dock_handoff_count,
                "battery": self._last_battery,
                "tof_source": self._last_tof_source,
                "tof_8x8_active": self._tof_valid,
                "frames_8x8_rx": self._tof_frames_rx,
                "dock_visible": self._dock_visible,
                "odom_source": self.odom.source,
                "waist_deg": round(self._last_waist_deg, 1),
                "lighting_condition": va.lighting_condition,
                "visual_quality": round(va.visual_quality, 3),
                "sensor_only_mode": va.visual_quality < 0.25,
                "is_charging": self._last_charge_type > 0,
                "charge_type": chg_label,
                "calibration": self.odom.calib.to_dict(),
                "last_preempt_reason": self._last_preempt_reason,
                "last_error": self._last_error,
            }
