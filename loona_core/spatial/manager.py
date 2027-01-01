"""SpatialManager — Thread-Safe Orchestrator for Learning, Additive Mapping, Tagging & Navigation.

Connects:
  - ``HomeSLAMEngine`` (2D log-odds + 3D voxels + SE(2) pose graph + MCL relocalizer)
  - ``room_segmenter`` (auto room segmentation, tag preservation, split, merge)
  - ``planner`` (inflated global costmap + weighted A* + smooth path)
  - ``explorer`` (wavefront frontier detection + 360-deg visual/ToF sweeps)
  - ``SpatialChatEngine`` (Romanian + English natural room commands)
  - ``RobotBridge`` (the native HAL bridge, or SimulatedLoonaBridge)
"""
from __future__ import annotations

import collections
import json
import math
import os
import pathlib
import subprocess
import sys
import threading
import time
from typing import Any, Deque, Dict, List, Optional, Set, Tuple

from .bridges import RobotBridge, SimulatedLoonaBridge
from .explorer import FrontierCluster, best_unseen_heading_rad, select_next_exploration_goal
from .odometry import MotionCalibration
from .recorder import SpatialRecorder
from .models import (
    Landmark,
    NoGoZone,
    Pose2D,
    RoomDivider,
    SensorObservation,
    angle_diff,
    clamp,
)
from .planner import plan_global_path
from .room_segmenter import export_room_grid_rle, merge_rooms, segment_rooms, split_room_by_line
from .slam_engine import HomeSLAMEngine
from .spatial_chat import SpatialChatEngine
from .tof_odometry import OnlineKinematicCalibrator, Spin360Calibrator


class SpatialManager:
    """High-level controller running the real-time SLAM, exploration & navigation loop."""

    def __init__(
        self,
        state_dir: Optional[pathlib.Path] = None,
        bridge: Optional[RobotBridge] = None,
        tick_hz: float = 10.0,
        auto_load_latest: bool = False,
        live_bridge_factory: Any = None,
    ) -> None:
        self.state_dir = pathlib.Path(state_dir or (pathlib.Path(__file__).resolve().parent / "state"))
        self.maps_dir = self.state_dir / "maps"
        self.maps_dir.mkdir(parents=True, exist_ok=True)
        self._calib_path = self.state_dir / "motion_calib.json"
        self.calibration = MotionCalibration.load(self._calib_path)
        self._live_bridge_factory = live_bridge_factory

        self.slam = HomeSLAMEngine(map_name="Casa Mea", resolution=0.05)
        self.slam.before_rebuild = self._brake_for_heavy_work
        self._options_path = self.state_dir / "slam_options.json"
        self.slam_options: Dict[str, Any] = {"algorithm": "walls", "objects": False}
        self._objects_placed: float = 0.0
        self._last_is_turning: bool = False
        # Replays one recording with both algorithms, in a process of its own: (recording, process)
        self._comparison: Optional[Tuple[str, Any]] = None
        self._load_slam_options()
        if bridge is not None:
            self.bridge: RobotBridge = bridge
        elif live_bridge_factory is not None:
            self.bridge = live_bridge_factory(self.calibration)
        else:
            self.bridge = SimulatedLoonaBridge()
        self.spin360 = Spin360Calibrator()
        self.auto_calib: Optional[OnlineKinematicCalibrator] = None
        self._bind_auto_calibrator()
        self.chat = SpatialChatEngine(self)

        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._wake_evt = threading.Event()  # ends the idle nap at once when a command arrives
        self._stop_requested = threading.Event()  # P0-12: lock-free emergency stop signal
        self._thread: Optional[threading.Thread] = None
        self.tick_hz = float(tick_hz)
        self.sim_speed: float = 1.0

        # Active high-level mode:
        # "idle" | "learning_auto" | "learning_guided" | "relocalizing" | "navigating" | "patrolling"
        self.mode: str = "idle"
        self._post_reloc_mode: str = "idle"
        self._mapping_active: bool = False

        # Navigation / exploration runtime state
        self.active_path: List[Tuple[float, float]] = []
        self._path_idx: int = 0
        self.nav_goal_label: str = ""
        self.patrol_queue: List[int] = []
        self._frontiers: List[FrontierCluster] = []
        # P0-9: Expiring blacklist {bucket: (fail_count, retry_after_ts)}
        self._frontier_blacklist: Dict[Tuple[int, int], Tuple[int, float]] = {}
        # P0-8: Frontier visit retirement {bucket: (visits, last_size_cells)} + suppressed buckets
        self._frontier_visits: Dict[Tuple[int, int], Tuple[int, int]] = {}
        self._suppressed_frontiers: Set[Tuple[int, int]] = set()
        self._active_frontier_bucket: Optional[Tuple[int, int]] = None
        self._active_frontier_initial_size: int = 0
        self._explore_empty_passes: int = 0
        self._frontier_stuck_ticks: int = 0
        self._sweep_remaining_rad: float = 0.0
        self._sweep_is_initial_360: bool = False
        self._targeted_look_heading: Optional[float] = None
        self._last_look_ts: float = -100.0
        self._sweep_ticks: int = 0
        self._sweep_max_ticks: int = 200
        self._stall_ticks: int = 0
        self._cliff_streak: int = 0
        self._cliff_events_on_route: int = 0
        self._invalid_tof_ticks: int = 0
        self._turn_in_place_mode: bool = False
        self._last_pose_progress: Pose2D = Pose2D()
        self._progress_ts: float = time.time()
        self._stuck_ticks: int = 0
        self._no_trans_checks: int = 0
        self._wp_stall_ticks: int = 0
        # P0-7: Distance-driven escape maneuver state (runs at TOP of explorer & follower!)
        self._escape_ticks: int = 0
        self._escape_start_pose: Pose2D = Pose2D()
        self._escape_start_ts: float = 0.0
        self._escape_dist_target_m: float = 0.12
        self._escape_turn_dir: float = 1.0
        self._escape_turn_deg: float = 45.0
        self._escape_turning_phase: bool = False
        self._last_cliff_turn_dir: float = -1.0
        self._last_cliff_escape_ts: float = -100.0
        self._nav_replans: int = 0
        self._nav_is_dock: bool = False
        self._was_charging: bool = False
        self._ticks: int = 0
        self._last_auto_seg_kfs: int = 0
        self._room_edit_epoch: int = 0
        self._bg_seg_busy: bool = False
        self._bg_seg_pending: bool = False
        # P1-11: Relocalization spin-limit tracking
        self._reloc_accum_rad: float = 0.0
        self._reloc_attempts: int = 0
        self._reloc_failed_seen: int = 0
        self._reloc_phase: str = "look"  # "look" (spin) -> "aim" (turn to open floor) -> "move" -> "look"
        self._reloc_phase_ticks: int = 0
        self._reloc_aim: float = 0.0
        self._reloc_from: Pose2D = Pose2D()
        # False after a map was loaded or the robot was carried: the pose is then only a memory, not a measurement
        self._pose_trusted: bool = True
        # Destination to drive to as soon as the robot has found itself on the map
        self._pending_goal: Optional[Dict[str, Any]] = None
        # The robot's safety layer interrupted the activity, which goes on by itself in a moment
        self._paused: Optional[Dict[str, Any]] = None
        self._edge_stops: List[float] = []
        # Asked before resuming: False while the robot is busy with something else (a conversation, music)
        self.resume_guard: Optional[Any] = None
        # The map in memory holds something that is not on disk yet
        self._map_dirty: bool = False
        self._saved_kf_count: int = 0
        self._last_error_msg: str = ""
        self._error_streak: int = 0
        # P0-12: Cached saved-map metadata list (invalidated on save/load)
        self._saved_maps_cache: Optional[List[Dict[str, Any]]] = None
        # Flight recorder (raw ToF + odometry + SLAM outputs + events) for exact offline replay
        self.recorder = SpatialRecorder(self.state_dir / "recordings")
        self._rec_with_mapping = False  # started together with mapping, so it ends together with it
        self._rec_saw_mapping = False
        self._rec_idle_since = 0.0
        self._rec_ops: List[Dict[str, Any]] = []  # what changed the map outside the ticks, for the offline replay
        self._rec_ops_before: List[Dict[str, Any]] = []
        self._rec_tick_used = False
        self._rec_wants_start_map = False
        self._last_rec_picture: Optional[List[float]] = None
        self._last_completed_turn: Optional[Dict[str, Any]] = None
        self._last_mapping_now: bool = False
        self._last_rec_tof_ts: float = -1.0
        self._last_sweep_step_rad: float = 0.0

        # Manual joystick command (used in guided learning or idle driving)
        self._manual_v: float = 0.0
        self._manual_w: float = 0.0
        self._manual_until: float = 0.0

        # Live sensor telemetry cache for UI HUD
        self._last_obs: Optional[SensorObservation] = None
        self.events: Deque[Dict[str, Any]] = collections.deque(maxlen=60)
        self.chat_history: Deque[Dict[str, Any]] = collections.deque(maxlen=80)

        # Prime initial observation so HUD immediately has valid sensor state
        self._prime_initial_observation()
        if auto_load_latest:
            self._auto_load_latest_map()

    def _auto_load_latest_map(self) -> None:
        for item in self.list_saved_maps():
            try:
                self.load_map(item["map_id"])
                return
            except Exception as exc:  # a damaged file must not stop the robot from using the next one
                self._emit_event(
                    "error",
                    f"Harta «{item['map_name']}» nu poate fi citită: {exc}",
                    f"The map «{item['map_name']}» cannot be read: {exc}",
                )

    def switch_bridge(self, bridge_type: str) -> Dict[str, Any]:
        if bridge_type == "live_loona" and self._live_bridge_factory is None:
            return {"ok": False, "error": "no robot bridge available", "bridge": self.bridge.info()}
        with self._lock:
            self.stop_all()
            try:
                self.bridge.close()
            except Exception:
                pass
            if bridge_type == "live_loona":
                self.bridge = self._live_bridge_factory(self.calibration)
            else:
                self.bridge = SimulatedLoonaBridge()
            self._bind_auto_calibrator()
            self._prime_initial_observation()
            self._emit_event("bridge", f"Sursă robot comutată pe {self.bridge.bridge_type}.", f"Robot source switched to {self.bridge.bridge_type}.")
            return {"ok": True, "bridge": self.bridge.info()}

    # ---------------- Which mapping algorithm to use (chosen in the app) ----------------

    def _load_slam_options(self) -> None:
        try:
            saved = json.loads(self._options_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
        if isinstance(saved, dict):
            if saved.get("algorithm") in ("walls", "classic"):
                self.slam_options["algorithm"] = saved["algorithm"]
            if isinstance(saved.get("objects"), bool):
                self.slam_options["objects"] = saved["objects"]
        self._apply_slam_options()

    def _apply_slam_options(self) -> None:
        self.slam.new_map_walls = self.slam_options["algorithm"] == "walls"
        self.slam.use_objects = bool(self.slam_options["objects"])
        if not self.slam.keyframes:
            self.slam.wall_mode = self.slam.new_map_walls

    def get_slam_options(self) -> Dict[str, Any]:
        with self._lock:
            return {
                **self.slam_options,
                # A map is always followed with the algorithm it was drawn with, so this one can differ
                "map_algorithm": self.slam.algorithm if self.slam.keyframes else None,
            }

    def set_slam_options(self, algorithm: Any = None, objects: Any = None) -> Dict[str, Any]:
        with self._lock:
            if algorithm is not None and algorithm not in ("walls", "classic"):
                return {"ok": False, "reason": "bad_request"}
            if objects is not None and not isinstance(objects, bool):
                return {"ok": False, "reason": "bad_request"}
            if algorithm is not None:
                self.slam_options["algorithm"] = algorithm
            if objects is not None:
                self.slam_options["objects"] = objects
            self._apply_slam_options()
            tmp = self._options_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.slam_options), encoding="utf-8")
            os.replace(tmp, self._options_path)
            return {"ok": True, "options": self.get_slam_options()}

    def _bind_auto_calibrator(self) -> None:
        odom_obj = getattr(self.bridge, "odom", None)
        if odom_obj is not None and getattr(odom_obj, "calib", None) is not None:
            self.calibration = odom_obj.calib
            self.auto_calib = OnlineKinematicCalibrator(self.calibration)
        else:
            self.auto_calib = None

    def get_calibration(self) -> Dict[str, Any]:
        with self._lock:
            return self.calibration.to_dict()

    def update_calibration(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            if payload.get("surface_preset"):
                self.calibration.apply_preset(str(payload["surface_preset"]))
            for k in ("linear_scale", "angular_scale", "speed_boost", "min_move_speed", "max_move_speed", "yaw_bias_radps", "wheel_base_m"):
                if payload.get(k) is not None:
                    self.calibration.set_value(k, payload[k])
                    if k in ("linear_scale", "angular_scale"):
                        self.calibration.surface_preset = str(payload.get("surface_preset") or "custom")
            self.calibration.apply_measured_run(
                actual_distance_m=payload.get("actual_distance_m"),
                commanded_distance_m=payload.get("commanded_distance_m"),
                actual_angle_deg=payload.get("actual_angle_deg"),
                commanded_angle_deg=payload.get("commanded_angle_deg"),
            )
            self.calibration.save(self._calib_path)
            if getattr(self.bridge, "odom", None) is not None:
                self.bridge.odom.calib = self.calibration
            self._emit_event(
                "calibration",
                f"Calibrare mișcare actualizată ({self.calibration.surface_preset}).",
                f"Motion calibration updated ({self.calibration.surface_preset}).",
            )
            return {"ok": True, "calibration": self.calibration.to_dict()}

    def _emit_event(self, kind: str, message: str, message_en: str = "", extra: Optional[Dict[str, Any]] = None) -> None:
        ev = {"ts": round(time.time(), 2), "kind": kind, "message": message, "message_en": message_en or message}
        if extra:
            ev["extra"] = extra
        self.events.append(ev)
        try:
            self.recorder.log_event(ev)
        except Exception:
            pass

    # ---------------- Flight Recorder (debug REC + download + offline replay) ----------------

    def start_recording(self, label: str = "", with_mapping: bool = False) -> Dict[str, Any]:
        with self._lock:
            meta = {
                "map_name": self.slam.map_name,
                "mode": self.mode,
                "bridge": self.bridge.info(),
                "calibration": self.calibration.to_dict(),
                "slam_params": {
                    "resolution": self.slam.grid_2d.resolution,
                    "kf_dist_thresh_m": self.slam.kf_dist_thresh_m,
                    "kf_angle_thresh_rad": self.slam.kf_angle_thresh_rad,
                },
                "slam_options": {**self.slam_options, "map_algorithm": self.slam.algorithm if self.slam.keyframes else None},
                "tick_hz": self.tick_hz,
            }
            res = self.recorder.start(label=label, meta=meta)
            if res.get("ok") and not res.get("already_active"):
                self._last_rec_tof_ts = -1.0
                self._last_rec_picture = None
                self._rec_ops, self._rec_ops_before = [], []
                self._rec_wants_start_map = True
                self._rec_with_mapping, self._rec_saw_mapping = with_mapping, False
                self._rec_idle_since = time.monotonic()
                self._emit_event(
                    "record", f"Înregistrare debug pornită ({res.get('session_id')}).", f"Debug recording started ({res.get('session_id')})."
                )
                self._record_map_snapshot()
            return res

    def _slam_op(self, name: str, **kwargs: Any) -> Any:
        """Change the map outside the regular ticks, and note it down: a replay without it would drift away."""
        if self.recorder.active:
            if name == "reset_new_map":
                self._rec_wants_start_map = False
            self._record_start_map()
            args = {k: v.to_dict() if isinstance(v, Pose2D) else v for k, v in kwargs.items()}
            self._rec_ops.append({"op": name, **args})
        return getattr(self.slam, name)(**kwargs)

    def _record_start_map(self) -> None:
        """A recording that continues an existing map needs that map to be replayed."""
        if self._rec_wants_start_map:
            self._rec_wants_start_map = False
            if self.slam.keyframes:
                self._brake_for_heavy_work()
                self.recorder.save_start_map(self.slam.to_dict())

    def _end_recording_with_mapping(self) -> None:
        """Half an hour of standing still after the map is finished would only fill the disk."""
        if self.mode != "idle" or self._paused:
            self._rec_saw_mapping = True
            self._rec_idle_since = time.monotonic()
        elif time.monotonic() - self._rec_idle_since > (4.0 if self._rec_saw_mapping else 30.0):
            self.stop_recording()

    def stop_recording(self) -> Dict[str, Any]:
        with self._lock:
            if not self.recorder.active:
                return {"ok": True, "active": False}
            self._record_map_snapshot()
            final = {
                "pose": self.slam.pose.to_dict(),
                "keyframes": len(self.slam.keyframes),
                "loop_closures": self.slam.loop_closures,
                "area_m2": round(self.slam.grid_2d.explored_area_m2(), 2),
                "bridge": self.bridge.info(),
            }
            self._emit_event("record", "Înregistrare debug oprită.", "Debug recording stopped.")
            try:
                import json as _json
                (self.recorder.root / str(self.recorder.session_id) / "final_map.json").write_text(
                    _json.dumps(self.slam.to_dict(), ensure_ascii=False, separators=(",", ":")),
                    encoding="utf-8",
                )
            except Exception:
                pass
            return self.recorder.stop(reason="user", final_meta=final)

    def list_recordings(self) -> List[Dict[str, Any]]:
        return self.recorder.list_sessions()

    def recording_zip(self, session_id: str) -> Optional[bytes]:
        return self.recorder.build_zip(session_id)

    def delete_recording(self, session_id: str) -> bool:
        return self.recorder.delete(session_id)

    def compare_recording(self, session_id: str, start: bool = False) -> Dict[str, Any]:
        """Draw one recorded drive with both algorithms. The first call starts it, later calls ask how far it is.

        It runs as a low-priority process of its own: inside this one it would hold up the 10 Hz control loop.
        """
        with self._lock:
            folder = self.recorder.session_path(session_id)
            if folder is None:
                return {"ok": False, "reason": "recording_not_found"}
            running = self._comparison is not None and self._comparison[1].poll() is None
            if running:
                same = self._comparison is not None and self._comparison[0] == session_id
                return {"ok": True, "status": "running"} if same else {"ok": False, "reason": "compare_busy"}
            result = folder / "comparison.json"
            if result.exists():
                try:
                    return {"ok": True, "status": "done", **json.loads(result.read_text(encoding="utf-8"))}
                except ValueError:
                    result.unlink()
            if self._comparison is not None and self._comparison[0] == session_id and not start:
                self._comparison = None
                return {"ok": False, "reason": "compare_failed"}
            if self.mode != "idle" or self.recorder.active:
                return {"ok": False, "reason": "compare_busy"}
            code_dir = str(pathlib.Path(__file__).resolve().parents[2])
            self._comparison = (session_id, subprocess.Popen(
                [sys.executable, "-m", "loona_core.spatial.replay", str(folder), "--compare"],
                cwd=code_dir, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                preexec_fn=lambda: os.nice(15),
            ))
            return {"ok": True, "status": "running"}

    def recording_frame(self, image_b64: str, source: str = "browser") -> bool:
        return self.recorder.save_frame_b64(image_b64, source=source)

    def _record_map_snapshot(self) -> None:
        try:
            is_live = self.bridge.bridge_type == "live_loona"
            self.recorder.log_map_snapshot({
                "t": round(time.time(), 3),
                "mode": self.mode,
                "pose": [round(self.slam.pose.x, 4), round(self.slam.pose.y, 4), round(self.slam.pose.theta, 5)],
                "grid": self.slam.grid_2d.export_dense(pad=2, despeckle=is_live),
                "traj": [[x, y] for x, y in self.slam.trajectory[-80:]],
                "path": [[round(x, 3), round(y, 3)] for x, y in self.active_path],
                "frontiers": [f.to_dict() for f in self._frontiers[:12]],
                "kf": len(self.slam.keyframes),
                "loops": self.slam.loop_closures,
            })
        except Exception:
            pass

    def _record_tick(self, slam_res: Dict[str, Any], tick_dur: float) -> None:
        obs = self._last_obs
        if obs is None:
            return
        tof = obs.tof
        tof_rec: Dict[str, Any] = {"ts": tof.timestamp, "v": bool(tof.valid), "src": obs.tof_source}
        if tof.timestamp != self._last_rec_tof_ts:
            self._last_rec_tof_ts = tof.timestamp
            tof_rec.update({
                "d": list(tof.distances_mm),
                "s": list(tof.statuses),
                "hp": tof.head_pitch_deg,
                "mp": tof.mount_pitch_deg,
                "wp": tof.waist_pitch_deg,
            })
        else:
            tof_rec["same"] = 1
        b = self.bridge
        wlr = getattr(b, "_last_wheel_lr", None)
        ct = self._last_completed_turn
        ct_rec = None
        if ct is not None:
            ct_rec = {}
            for k, v in ct.items():
                if isinstance(v, Pose2D):
                    ct_rec[k] = [v.x, v.y, v.theta]
                elif k == "buffered_scans":
                    ct_rec[k] = [[e[0], e[1], list(e[2]), list(e[3]), e[4]] for e in v]
                else:
                    ct_rec[k] = v
        p = self.slam.pose
        rec = {
            "t": obs.timestamp,
            "k": self._ticks,
            "dur": round(tick_dur, 4),
            "mode": self.mode,
            "map": bool(self._last_mapping_now),
            "tof": tof_rec,
            "odom": [obs.odom_pose.x, obs.odom_pose.y, obs.odom_pose.theta],  # exact: scan matching feels the 5th decimal
            "osrc": obs.odom_source,
            "rd": [round(float(x), 5) for x in obs.raw_cmd_delta] if obs.raw_cmd_delta else None,
            "wlr": [round(wlr[0], 4), round(wlr[1], 4)] if wlr else None,
            "cmd": [round(getattr(b, "v_cmd", 0.0), 3), round(getattr(b, "w_cmd", 0.0), 3)],
            "turn": self._last_is_turning,  # as the map was told; the controller may have started the next turn since
            "settle": bool(b.imu_turn_settling),
            "ct": ct_rec,
            "slam": {
                "pose": [round(p.x, 5), round(p.y, 5), round(p.theta, 6)],
                "conf": slam_res.get("confidence"),
                "mf": slam_res.get("min_front_m"),
                "ml": slam_res.get("min_left_m"),
                "mr": slam_res.get("min_right_m"),
                "st": bool(slam_res.get("stalled")),
                "lc": bool(slam_res.get("loop_closed")),
                "vt": slam_res.get("valid_tof", True),
                "cl": bool(slam_res.get("cliff")),
                "corr": slam_res.get("corr"),
                "tdth": slam_res.get("turn_true_dth"),
                "tref": slam_res.get("turn_refined"),
                "nobs": len(self.slam.last_projection.obstacles_2d) if self.slam.last_projection else 0,
            },
            "sig": [round(self.slam.sigma_theta, 5), round(self.slam.sigma_xy, 4)],
            "nav": {
                "pi": self._path_idx,
                "pl": len(self.active_path),
                "goal": [round(self.active_path[-1][0], 3), round(self.active_path[-1][1], 3)] if self.active_path else None,
                "esc": self._escape_ticks,
                "look": round(self._targeted_look_heading, 4) if self._targeted_look_heading is not None else None,
                "sweep": round(self._sweep_remaining_rad, 4),
                "stall": self._stall_ticks,
            },
            "pu": bool(obs.picked_up),
            "bat": obs.battery,
            "light": obs.lighting_condition,
            "vq": obs.visual_quality,
        }
        if not self._rec_tick_used:
            rec["unused"] = 1  # stopped or lifted: the map never saw this observation
        if obs.visual_descriptor != self._last_rec_picture:
            self._last_rec_picture = list(obs.visual_descriptor)
            rec["vd"] = self._last_rec_picture
        if self._rec_ops_before:
            rec["ops_before"], self._rec_ops_before = self._rec_ops_before, []
        if self._rec_ops:
            rec["ops"], self._rec_ops = self._rec_ops, []
        self.recorder.log_tick(rec)
        if self.recorder.want_map_snapshot(4.0):
            self._record_map_snapshot()

    def _prime_initial_observation(self) -> None:
        with self._lock:
            obs = self.bridge.read_observation()
            self._last_obs = obs
            self.slam.step(obs, mapping_enabled=False)

    # ---------------- Lifecycle ----------------

    def start_background_loop(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._loop, name="loona-spatial-loop", daemon=True)
        self._thread.start()

    def _brake_for_heavy_work(self) -> None:
        """The control loop is about to be busy for a while: do not roll on without looking."""
        if self.bridge.bridge_type == "live_loona" and not self.bridge.is_turning:
            self.bridge.stop()

    def stop_background_loop(self) -> None:
        self._stop_evt.set()
        self._wake_evt.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
        with self._lock:
            self._save_if_unsaved()
            self.bridge.stop()
            self.bridge.close()

    def _loop(self) -> None:
        period = 1.0 / max(1.0, self.tick_hz)
        while not self._stop_evt.is_set():
            t0 = time.time()
            # Power-saving idle sleep: near-0% CPU on Loona ARM64 when not actively mapping/moving!
            is_idle_quiet = (
                self.mode == "idle"
                and not self._mapping_active
                and not self.slam.relocalizer.active
                and self._sweep_remaining_rad <= 0.0
                and t0 >= self._manual_until
            )
            if is_idle_quiet:
                self._wake_evt.clear()
                try:
                    self._idle_tick()
                except Exception:
                    pass
                if self.mode == "idle" and time.time() >= self._manual_until:
                    self._wake_evt.wait(0.45)
                continue
            try:
                substeps = max(1, min(6, int(round(self.sim_speed)))) if self.bridge.bridge_type == "simulator" else 1
                for _ in range(substeps):
                    self.step_once(dt=period)
                self._error_streak = 0
            except Exception as exc:
                self._on_loop_error(exc)
            # Even when a tick took too long, let waiting requests (stop, state for the app) have the lock for a moment
            self._stop_evt.wait(max(0.004, period - (time.time() - t0)))

    def _on_loop_error(self, exc: Exception) -> None:
        """A failed tick must never leave the wheels turning, nor flood the event list ten times a second."""
        try:
            self.bridge.stop()
        except Exception:
            pass
        self._error_streak += 1
        msg = f"{type(exc).__name__}: {exc}"
        if self._error_streak == 1 or msg != self._last_error_msg:
            self._last_error_msg = msg
            self._emit_event("error", f"Eroare internă: {msg}", f"Internal error: {msg}")
        if self._error_streak >= 30:
            self._error_streak = 0
            with self._lock:
                self._go_idle()
            self._emit_event(
                "error", "Prea multe erori la rând. M-am oprit.", "Too many errors in a row. I stopped."
            )

    def _idle_tick(self) -> None:
        """While nothing is running, still notice the two things that change where the robot is."""
        with self._lock:
            if self.mode != "idle":
                return  # something started while this waited for the lock: an interruption noted now belongs to it
            if self.recorder.active and self._rec_with_mapping:
                self._end_recording_with_mapping()
            self.bridge.step_physics(0.4)
            obs = self.bridge.read_observation()
            self._last_obs = obs
            self.slam.refresh_live_projection(obs)
            if obs.picked_up or obs.moved_unseen or self.bridge.consume_interrupt() in self._LIFTED:
                self._distrust_pose()
            self._watch_charging(obs)

    def _distrust_pose(self) -> None:
        if self.slam.keyframes:
            self._pose_trusted = False
            self.slam.localization_confidence = min(self.slam.localization_confidence, 0.3)

    def _watch_charging(self, obs: SensorObservation) -> None:
        """The charging contacts are the one place with a known pose: learn it once, then use it to fix the pose."""
        on_dock = obs.is_charging if obs.on_dock is None else bool(obs.on_dock)
        if on_dock and not self._was_charging and self.slam.keyframes and not self._mapping_active:
            what = self._slam_op("dock_contact", pose_trusted=self._pose_trusted)
            if what == "anchored":
                self._pose_trusted = True
                self._emit_event("docked", "Sunt pe stația de încărcare, știu exact unde mă aflu.", "I'm on the charging dock, so I know exactly where I am.")
            elif what == "learned":
                self._map_dirty = True
                self._emit_event("docked", "Stația de încărcare a fost confirmată pe hartă.", "The charging dock is now confirmed on the map.")
        elif on_dock and not self._was_charging and self.slam.keyframes:
            self.slam._upsert_dock_landmark(self.slam.pose.x, self.slam.pose.y, self.slam.pose.theta, docked=True)
            self._emit_event("docked", "Stația de încărcare a fost confirmată pe hartă.", "The charging dock is now confirmed on the map.")
        if self.slam.keyframes or not on_dock:  # a robot that starts on its dock learns it with the first keyframe
            self._was_charging = on_dock

    # ---------------- Bridge Switching ----------------

    # ---------------- Learning / Additive / Relocalization Controls ----------------

    def _robot_radius_m(self) -> float:
        """Consistent physical planning radius across initial plans, replans & exploration (P1-6)."""
        return 0.20 if self.bridge.bridge_type == "live_loona" else 0.13

    def _soft_margin_m(self) -> float:
        """Consistent soft clearance margin across initial plans, replans & exploration (P1-6)."""
        return 0.45 if self.bridge.bridge_type == "live_loona" else 0.35

    def _corridor_clear_in_grid(
        self, pose: Pose2D, half_width_m: float = 0.16, length_m: float = 0.45
    ) -> Tuple[bool, float, float]:
        """Check swept 0.32 m x 0.45 m corridor ahead in 2D grid for side/corner obstacles (P0-11).

        Returns ``(corridor_clear, left_min_m, right_min_m)`` so turn-away direction works even for
        walls outside the narrow 45-deg ToF FOV!
        """
        occ = self.slam.grid_2d.despeckled_occ_cells()
        if not occ:
            return True, 3.0, 3.0
        c = math.cos(pose.theta)
        s = math.sin(pose.theta)
        grid = self.slam.grid_2d
        left_min = 3.0
        right_min = 3.0
        clear = True
        # Sample corridor grid points at 5 cm spacing along x in [0.14..length_m], y in [-0.36..0.36]
        for ix in range(3, int(round(length_m / 0.05)) + 1):
            lx = ix * 0.05
            for iy in range(-7, 8):
                ly = iy * 0.05
                wx = pose.x + c * lx - s * ly
                wy = pose.y + s * lx + c * ly
                if grid.world_to_grid(wx, wy) in occ:
                    d = math.hypot(lx, ly)
                    if abs(ly) <= half_width_m:
                        clear = False
                    if ly > 0.04 and d < left_min:
                        left_min = d
                    elif ly < -0.04 and d < right_min:
                        right_min = d
        return clear, left_min, right_min

    def _start_escape(self, turn_dir: float, dist_m: float = 0.12, turn_deg: float = 45.0) -> None:
        """Arm a distance-driven back-off + turn-away escape maneuver (P0-7)."""
        self._escape_ticks = 15  # max safety ticks (~1.5 s)
        self._escape_start_pose = self.slam.pose.copy()
        self._escape_start_ts = time.time()
        self._escape_dist_target_m = float(dist_m)
        self._escape_turn_dir = 1.0 if turn_dir >= 0.0 else -1.0
        self._escape_turn_deg = float(turn_deg)
        self._escape_turning_phase = False

    def _run_escape_maneuver(self) -> bool:
        """Execute active back-off + turn-away escape BEFORE frontier selection or path pursuit (P0-7).

        Returns True while escape is still running (caller should return immediately).
        """
        if self._escape_ticks <= 0 and not self._escape_turning_phase:
            return False
        if self.bridge.has_imu_turns:
            if self.bridge.is_turning or self.bridge.imu_turn_settling:
                return True
            if self._escape_turning_phase:
                self._escape_turning_phase = False
                self._escape_ticks = 0
                return False
            moved = self.slam.pose.distance_to(self._escape_start_pose)
            elapsed = time.time() - self._escape_start_ts
            self._escape_ticks = max(0, self._escape_ticks - 1)
            if moved < self._escape_dist_target_m and elapsed < 2.5 and self._escape_ticks > 0:
                self.bridge.set_velocity(-0.16, 0.0)
                return True
            self.bridge.stop()
            self._escape_ticks = 0
            # Always turn in the chosen away direction after backing off so side-clipped corners & chair legs clear!
            if self.bridge.request_imu_turn(self._escape_turn_deg * self._escape_turn_dir):
                self._escape_turning_phase = True
                return True
            return False

        self._escape_ticks -= 1
        self.bridge.set_velocity(-0.16, 0.75 * self._escape_turn_dir)
        if self._escape_ticks <= 0:
            self.bridge.stop()
        return True

    def _blacklist_bucket(self, bucket: Tuple[int, int]) -> None:
        """Record a transient failure with exponential expiry backoff (25s * 2^n, P0-9)."""
        now = time.time()
        prev = self._frontier_blacklist.get(bucket)
        fails = (prev[0] + 1) if prev is not None else 1
        backoff_s = 25.0 * (2 ** min(4, fails - 1))
        self._frontier_blacklist[bucket] = (fails, now + backoff_s)

    def _count_unknown_near_bucket(self, bucket: Tuple[int, int]) -> int:
        """Count truly unseen cells bordering free space around a 7x7 frontier bucket (P0-8, P1-7)."""
        bx, by = bucket[0] * 7, bucket[1] * 7
        lo = self.slam.grid_2d.log_odds
        cnt = 0
        for gx in range(bx - 3, bx + 10):
            for gy in range(by - 3, by + 10):
                if lo.get((gx, gy), 0.0) <= -0.35:
                    if (
                        (gx + 1, gy) not in lo
                        or (gx - 1, gy) not in lo
                        or (gx, gy + 1) not in lo
                        or (gx, gy - 1) not in lo
                    ):
                        cnt += 1
        return cnt

    def _active_path_still_clear(self) -> bool:
        """Verify remaining active path does not cross newly discovered obstacles (P1-7)."""
        if not self.active_path or self._path_idx >= len(self.active_path):
            return True
        occ = self.slam.grid_2d.despeckled_occ_cells()
        if not occ:
            return True
        grid = self.slam.grid_2d
        from .occupancy_map import bresenham_2d as _bres
        pts = list(self.active_path[self._path_idx :])
        if len(pts) < 2:
            # Check single remaining waypoint cell itself
            gx, gy = grid.world_to_grid(pts[0][0], pts[0][1])
            return (gx, gy) not in occ
        # Only flag genuinely blocked path cells (exact cell on sim, 1-cell radius on live hardware)
        clear_r = 1 if self.bridge.bridge_type == "live_loona" else 0
        for k in range(len(pts) - 1):
            g0 = grid.world_to_grid(pts[k][0], pts[k][1])
            g1 = grid.world_to_grid(pts[k + 1][0], pts[k + 1][1])
            for cx, cy in _bres(g0[0], g0[1], g1[0], g1[1]):
                if clear_r == 0:
                    if (cx, cy) in occ:
                        return False
                else:
                    for dx in range(-clear_r, clear_r + 1):
                        for dy in range(-clear_r, clear_r + 1):
                            if dx * dx + dy * dy <= clear_r * clear_r and (cx + dx, cy + dy) in occ:
                                return False
        return True

    def _go_idle(self, return_autonomous: bool = False) -> None:
        """Stop the wheels and forget everything about the current activity (the map stays)."""
        try:
            self.bridge.stop()
        except Exception:
            pass
        self.mode = "idle"
        self._mapping_active = False
        self._clear_route()
        self.patrol_queue = []
        self._pending_goal = None
        self._paused = None
        self._sweep_remaining_rad = 0.0
        self._sweep_is_initial_360 = False
        self._targeted_look_heading = None
        self._escape_ticks = 0
        self._escape_turning_phase = False
        self.spin360.stop()
        self._stall_ticks = 0
        self._cliff_streak = 0
        self._invalid_tof_ticks = 0
        self._manual_v = 0.0
        self._manual_w = 0.0
        self._manual_until = 0.0
        if self.slam.relocalizer.active:
            # Left active it would start the next tick's relocalization again, so "stop" would not stop
            self.slam.relocalizer.active = False
            self._distrust_pose()
        self.bridge.release_control(return_autonomous=return_autonomous)

    def _clear_route(self) -> None:
        self.active_path = []
        self._path_idx = 0
        self.nav_goal_label = ""
        self._nav_is_dock = False

    def _take_control(self, reason: str) -> Optional[Dict[str, Any]]:
        """Ask for the wheels. Returns ``None`` when granted, else the error answer for the caller (robot left idle)."""
        try:
            res = self.bridge.acquire_control(reason=reason)
        except Exception as exc:
            res = {"ok": False, "error": str(exc)}
        if res.get("ok"):
            self._paused = None
            if res.get("moved_unseen"):
                self._distrust_pose()
            self.bridge.consume_interrupt()  # whatever stopped the robot before belongs to the previous activity
            self._wake_evt.set()
            return None
        err = str(res.get("error") or "")
        self._go_idle()
        ro, en = self._why_no_wheels(err)
        self._emit_event("control", ro, en)
        return {"ok": False, "reason": "control_refused", "error": ro, "error_en": en, "detail": err, "mode": self.mode}

    @staticmethod
    def _why_no_wheels(err: str) -> Tuple[str, str]:
        if "charging" in err:
            return (
                "Sunt la încărcat. Ia-mă de pe stație sau scoate cablul, apoi încearcă din nou.",
                "I'm charging. Take me off the dock or unplug the cable, then try again.",
            )
        if "posture" in err:
            return "Pune-mă pe podea, în poziție normală, apoi încearcă din nou.", "Put me on the floor the right way up, then try again."
        return (
            f"Nu pot porni roțile acum: {err or 'robotul refuză controlul'}.",
            f"I can't use the wheels right now: {err or 'the robot refuses control'}.",
        )

    # ---------------- Interruptions by the robot's own safety layer ----------------

    # Interruptions after which the activity simply goes on, and how long to wait first (seconds)
    _PAUSE_S = {"touch": 6.0, "pat_head": 6.0, "edge_cliff": 0.8}
    _LIFTED = ("pick_up", "fall", "posture_1", "posture_2", "posture_3")
    _MAX_EDGE_STOPS = 3  # within 40 s

    def wake(self) -> None:
        """End the idle nap at once: something happened that the next tick should look at."""
        self._wake_evt.set()

    def interrupted(self, reason: str) -> None:
        """Tell the manager from outside that the robot was interrupted (for example somebody called its name)."""
        with self._lock:
            self._on_interrupted(str(reason or "preempt"))
        self._wake_evt.set()

    def _on_interrupted(self, reason: str) -> None:
        """The wheels were taken away in the middle of something (they are already stopped).

        Being petted or meeting an edge must not throw away a mapping run of ten minutes: those only pause it.
        """
        now = time.time()
        if reason in self._LIFTED:
            self._distrust_pose()
        if self.mode == "idle":
            return
        if reason == "edge_cliff":
            self._edge_stops = [t for t in self._edge_stops if now - t < 40.0] + [now]
            self._stamp_edge_ahead()
        if reason in self._PAUSE_S and len(self._edge_stops) <= self._MAX_EDGE_STOPS:
            fresh = self._paused is None
            self._paused = {"reason": reason, "until": now + self._PAUSE_S[reason], "give_up": now + 60.0}
            if fresh and reason == "edge_cliff":
                self._emit_event("pause", "Am văzut o margine. Dau înapoi și ocolesc.", "I saw an edge. Backing up and going around it.")
            elif fresh:
                self._emit_event("pause", "Pauză scurtă, m-ai atins. Continui imediat.", "Short break, you touched me. I'll go on in a moment.")
            return
        self._stop_interrupted(reason)

    def _stop_interrupted(self, reason: str) -> None:
        was_mapping = self._mapping_active
        at_dock = reason == "base_charge" and self._nav_is_dock
        # Charging, sleeping and mode changes are already handled by the robot; otherwise give it its behaviors back
        self._go_idle(return_autonomous=reason not in ("stop_cmd", "mode_changed", "base_charge", "line_charge", "power_key", "manual_drive"))
        self._edge_stops = []
        saved = was_mapping and self._save_if_unsaved()
        if at_dock:
            self._emit_event("docked", "Am ajuns pe stație și mă încarc.", "I'm on the dock and charging.")
            return
        if reason in ("stop_cmd", "mode_changed"):
            return
        ro, en = {
            "edge_cliff": ("Văd mereu o margine aici, așa că m-am oprit.", "I keep seeing an edge here, so I stopped."),
            "kws_wakeup": ("M-am oprit pentru că m-ai strigat.", "I stopped because you called me."),
            "low_battery": ("Bateria e descărcată, așa că m-am oprit.", "My battery is low, so I stopped."),
            "manual_drive": ("Ai luat joystick-ul, așa că m-am oprit din cartografiat.", "You took the joystick, so I stopped what I was doing on the map."),
            "moved": ("Între timp robotul a făcut altceva, așa că m-am oprit.", "The robot got busy with something else, so I stopped."),
            "line_charge": ("Mi-ai pus cablul de încărcare, așa că m-am oprit.", "You plugged in the charging cable, so I stopped."),
            "base_charge": ("Sunt pe stația de încărcare, așa că m-am oprit.", "I'm on the charging dock, so I stopped."),
            "power_key": ("Ai apăsat butonul de pornire, așa că m-am oprit.", "You pressed the power button, so I stopped."),
        }.get(reason, ("Am fost ridicată sau răsturnată, așa că m-am oprit.", "I was picked up or tipped over, so I stopped.")
              if reason in self._LIFTED else ("Robotul a oprit roțile, așa că m-am oprit.", "The robot stopped the wheels, so I stopped."))
        if saved:
            ro += " Harta e salvată, poți continua oricând."
            en += " The map is saved, you can continue any time."
        self._emit_event("interrupted", ro, en, extra={"reason": reason})

    def _stamp_edge_ahead(self) -> None:
        """Remember a drop right in front of the robot as something to stay away from."""
        pts = [(0.32, y) for y in (-0.18, -0.10, 0.0, 0.10, 0.18)]
        self.slam.grid_2d.integrate_scan(self.slam.pose, pts, [], occ_lo=2.0, min_hits=1)

    def _step_paused(self, obs: SensorObservation) -> None:
        """Wait, then take the wheels back and go on where the activity was interrupted."""
        p = self._paused
        now = time.time()
        if p is None:
            return
        if obs.moved_unseen:  # the robot went somewhere by itself meanwhile
            self._distrust_pose()
            self._stop_interrupted("moved")
            return
        if now < p["until"]:
            return
        busy = False
        if self.resume_guard is not None:
            try:
                busy = not self.resume_guard()
            except Exception:
                busy = False
        if not busy:
            try:
                res = self.bridge.acquire_control(reason="resume")
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
            if res.get("ok"):
                self._paused = None
                self._resume_after_pause(p["reason"])
                return
        if now >= p["give_up"]:
            self._stop_interrupted("moved")
        else:
            p["until"] = now + 2.0

    def _resume_after_pause(self, reason: str) -> None:
        self._progress_ts = time.time()
        self._last_pose_progress = self.slam.pose.copy()
        self._stall_ticks = self._cliff_streak = self._wp_stall_ticks = 0
        if self._last_sweep_step_rad > 0.0:  # the turn that was cut short is made again
            self._sweep_remaining_rad += self._last_sweep_step_rad
            self._last_sweep_step_rad = 0.0
        if reason == "edge_cliff" and self.mode in ("learning_auto", "navigating", "patrolling"):
            now = time.time()
            _clr, gl, gr = self._corridor_clear_in_grid(self.slam.pose)
            if abs(gl - gr) > 0.08:
                turn_dir = -1.0 if gl < gr else 1.0
            elif (now - self._last_cliff_escape_ts) < 15.0:
                turn_dir = -self._last_cliff_turn_dir
            else:
                turn_dir = 1.0
            self._last_cliff_turn_dir = turn_dir
            self._last_cliff_escape_ts = now
            self._start_escape(turn_dir, dist_m=0.18, turn_deg=55.0)
            # Command reverse velocity immediately on the resume tick so the robot moves off the edge at once
            # instead of sitting at v=0 waiting for the next tick while alg 101 re-fires EDGE_CLIFF!
            if self.bridge.has_imu_turns:
                self.bridge.set_velocity(-0.16, 0.0)
            else:
                self.bridge.set_velocity(-0.16, 0.75 * turn_dir)
            if self.mode == "learning_auto":
                self.active_path = []  # choose the next place again, now knowing about the edge
            else:
                self._replan_current_route()

    def _begin_relocalizing(self, then_mode: str) -> None:
        self.mode = "relocalizing"
        self._post_reloc_mode = then_mode
        self._clear_route()
        self._sweep_remaining_rad = 0.0
        self._reloc_accum_rad = 0.0
        self._reloc_attempts = 0
        self._reloc_failed_seen = 0
        self._reloc_phase = "look"
        self._reloc_phase_ticks = 0
        self._pose_trusted = False

    def start_learning(
        self,
        auto_explore: bool = True,
        additive: bool = False,
        map_name: Optional[str] = None,
        pose_hint: Optional[Pose2D] = None,
        trusted_pose: bool = False,
    ) -> Dict[str, Any]:
        """Start fresh learning or partial/additive learning on top of the current map."""
        with self._lock:
            self._stop_requested.clear()
            refused = self._take_control("learning")
            if refused is not None:
                return refused
            self._frontier_blacklist.clear()
            self._frontier_visits.clear()
            self._suppressed_frontiers.clear()
            self._active_frontier_bucket = None
            self._active_frontier_initial_size = 0
            self._explore_empty_passes = 0
            self._targeted_look_heading = None
            self._last_look_ts = -100.0
            self._escape_ticks = 0
            self._escape_turning_phase = False
            self._cliff_streak = 0
            self._invalid_tof_ticks = 0
            self._clear_route()
            self.patrol_queue = []
            self._pending_goal = None
            self._progress_ts = time.time()
            self._last_pose_progress = self.slam.pose.copy()

            if not additive:
                self._save_if_unsaved()
                self._room_edit_epoch += 1
                self._slam_op("reset_new_map", map_name=(map_name or "").strip() or self.slam.map_name)
                self._saved_kf_count = 0
                self._pose_trusted = True
                self._was_charging = False
                if isinstance(self.bridge, SimulatedLoonaBridge):
                    self.bridge.reset()
                self._last_auto_seg_kfs = 0
                # Auto mode starts with a 360-deg room scan; Guided mode hands joystick control immediately!
                self._sweep_remaining_rad = (2.0 * math.pi + (0.05 if self.bridge.has_imu_turns else 0.35)) if auto_explore else 0.0
                self._sweep_is_initial_360 = bool(auto_explore)
                self._sweep_ticks = 0
                self._sweep_max_ticks = 220 if self.bridge.has_imu_turns else (210 if self.auto_calib is not None else 110)
                if auto_explore and self.auto_calib is not None and not self.bridge.has_imu_turns:
                    init_pts = self.slam.last_projection.obstacles_2d if self.slam.last_projection else []
                    self.spin360.start(init_pts)
                else:
                    self.spin360.stop()
                self.mode = "learning_auto" if auto_explore else "learning_guided"
                self._mapping_active = True
                self._emit_event(
                    "learning",
                    f"Învățare nouă pornită ({'autonomă' if auto_explore else 'ghidată'}).",
                    f"New mapping started ({'autonomous' if auto_explore else 'guided'}).",
                )
                return {"ok": True, "mode": self.mode, "additive": False, "relocalizing": False}

            # Additive / partial mode: keep existing map, rooms, dividers, no-go zones!
            if map_name and map_name.strip():
                self.slam.map_name = map_name.strip()
            obs = self.bridge.read_observation()
            self._last_obs = obs
            # "I haven't moved it" only counts while we know it too: after a lift or a freshly loaded map look around first
            trusted_pose = trusted_pose and (self._pose_trusted or pose_hint is not None)
            eff_hint = pose_hint if pose_hint is not None else (self.slam.pose.copy() if trusted_pose else None)
            res = self._slam_op(
                "begin_additive_session",
                pose_hint=eff_hint,
                visual_descriptor=obs.visual_descriptor,
                trusted_pose=trusted_pose,
                visual_quality=obs.visual_quality,
            )
            self._mapping_active = True
            self._sweep_is_initial_360 = False
            target_mode = "learning_auto" if auto_explore else "learning_guided"
            if res.get("relocalizing"):
                self._begin_relocalizing(then_mode=target_mode)
                if res.get("sensor_only"):
                    self._emit_event(
                        "relocalize",
                        "E întuneric: îmi caut locul pe hartă doar cu senzorul de distanță.",
                        "It's dark: I'm finding my place on the map with the distance sensor only.",
                    )
                else:
                    self._emit_event(
                        "relocalize", "Îmi caut locul pe harta salvată, apoi continui explorarea.",
                        "Finding my place on the saved map, then I'll keep exploring.",
                    )
            else:
                self._pose_trusted = True
                self.mode = target_mode
                self._sweep_ticks = 0
                self._sweep_max_ticks = 160 if self.auto_calib is not None else 90
                self._sweep_remaining_rad = (math.pi if self.bridge.has_imu_turns else math.pi * 1.5) if auto_explore else 0.0
                self._emit_event(
                    "learning",
                    f"Continui harta ({'autonom' if auto_explore else 'ghidat'}, sesiunea {res['session_id']}).",
                    f"Extending the map ({'autonomous' if auto_explore else 'guided'}, session {res['session_id']}).",
                )
            return {"ok": True, "mode": self.mode, "additive": True, **res}

    def relocalize(self, pose_hint: Optional[Pose2D] = None) -> Dict[str, Any]:
        with self._lock:
            self._stop_requested.clear()
            if not self.slam.keyframes:
                return {"ok": False, "relocalizing": False, "reason": "empty_map"}
            then_mode = self.mode if self.mode in ("learning_auto", "learning_guided") else "idle"
            refused = self._take_control("relocalize")
            if refused is not None:
                return refused
            self.patrol_queue = []
            self._pending_goal = None
            return self._start_relocalizing(then_mode, pose_hint)

    def _start_relocalizing(self, then_mode: str, pose_hint: Optional[Pose2D] = None) -> Dict[str, Any]:
        obs = self.bridge.read_observation()
        self._last_obs = obs
        res = self._slam_op(
            "trigger_relocalization",
            pose_hint=pose_hint, visual_descriptor=obs.visual_descriptor, visual_quality=obs.visual_quality
        )
        if res.get("relocalizing"):
            self._begin_relocalizing(then_mode)
            if res.get("sensor_only"):
                self._emit_event(
                    "relocalize", "Mă rotesc ca să-mi găsesc locul pe hartă (e întuneric, folosesc senzorul de distanță).",
                    "Turning around to find my place on the map (it's dark, using the distance sensor).",
                )
            else:
                self._emit_event(
                    "relocalize", "Mă rotesc ca să-mi găsesc locul pe hartă.", "Turning around to find my place on the map."
                )
        return {"ok": bool(res.get("relocalizing")), **res}

    def _step_relocalization(self, slam_res: Dict[str, Any]) -> None:
        """Look all the way round; if that place was ambiguous, drive to open floor nearby and look again."""
        rl = self.slam.relocalizer
        if slam_res.get("converged"):
            self.bridge.stop()
            self._pose_trusted = True
            self.mode = self._post_reloc_mode
            self._reloc_phase = "look"
            self._reloc_accum_rad = 0.0
            self._reloc_attempts = 0
            pct = int(self.slam.localization_confidence * 100)
            self._emit_event("relocalize", f"Știu unde sunt (siguranță {pct}%).", f"I know where I am ({pct}% sure).")
            goal, self._pending_goal = self._pending_goal, None
            if goal is not None:
                queue = list(goal.get("queue") or [])
                res = self._go_to(goal["x"], goal["y"], goal["label"], goal["dock"])
                if res.get("ok") and self.mode == "navigating" and goal.get("patrol"):
                    self.mode = "patrolling"
                    self.patrol_queue = queue
                elif not res.get("ok") and self.mode != "idle":
                    self._finish_blocked()
            if self.mode == "idle":
                self.bridge.release_control(return_autonomous=False)
            return

        self._reloc_phase_ticks += 1
        self._reloc_accum_rad += abs(float(slam_res.get("fused_dth", 0.0)))
        turning = self.bridge.is_turning or self.bridge.imu_turn_settling
        if rl.failed_searches > self._reloc_failed_seen:
            self._reloc_failed_seen = rl.failed_searches
            self._relocalization_attempt_failed()
            return
        if rl.searching:
            if not turning:
                self.bridge.stop()
            return

        if self._reloc_phase == "aim":
            err = angle_diff(self._reloc_aim, rl.local_pose.theta)
            if turning:
                return
            if abs(err) < math.radians(12.0) or self._reloc_phase_ticks > 80:
                self.bridge.stop()
                self._reloc_phase, self._reloc_phase_ticks = "move", 0
                self._reloc_from = rl.local_pose
            elif self.bridge.has_imu_turns:
                self.bridge.request_imu_turn(clamp(math.degrees(err), -90.0, 90.0))
            else:
                self.bridge.set_velocity(0.0, 0.85 if err > 0 else -0.85)
            return
        if self._reloc_phase == "move":
            done = rl.local_pose.distance_to(self._reloc_from) >= 0.55 or self._reloc_phase_ticks > 45
            unsafe = (
                float(slam_res.get("min_front_m", 0.0)) < 0.45 or slam_res.get("cliff_confirmed") or self._stall_ticks >= 3
            )
            if done or unsafe:
                self.bridge.stop()
                self._reloc_phase, self._reloc_phase_ticks = "look", 0
                self._reloc_accum_rad = 0.0
            else:
                self.bridge.set_velocity(0.18, 0.0)
            return
        # Looking around: normally a search starts after one turn, the limits only catch a blocked or blind robot
        if self._reloc_accum_rad >= math.radians(400.0) or self._reloc_phase_ticks > 300:
            self._relocalization_attempt_failed()
        elif self.bridge.has_imu_turns:
            if not turning:
                self.bridge.request_imu_turn(45.0)
        else:
            self.bridge.set_velocity(0.0, 0.85)

    def _relocalization_attempt_failed(self) -> None:
        self.bridge.stop()
        self._reloc_attempts += 1
        self._reloc_accum_rad = 0.0
        self._reloc_phase_ticks = 0
        if self._reloc_attempts >= 3:
            self._go_idle()
            self._distrust_pose()
            self._emit_event(
                "relocalize",
                "Nu mi-am găsit locul pe hartă. Atinge pe hartă unde sunt sau du-mă într-o cameră deja cartografiată.",
                "I couldn't find my place on the map. Tap where I am on the map, or carry me to a room I already know.",
                extra={"failed": True},
            )
            return
        aim = self.slam.relocalizer.best_open_heading()
        if aim is None:
            self._reloc_phase = "look"
        else:
            self._reloc_phase, self._reloc_aim = "aim", aim

    def stop_all(self, release_control: bool = True) -> Dict[str, Any]:
        # P0-12: Lock-free emergency stop signal BEFORE waiting on self._lock!
        self._stop_requested.set()
        try:
            self.bridge.stop()
        except Exception:
            pass
        with self._lock:
            was_mapping = self._mapping_active
            self._go_idle(return_autonomous=release_control)
            self._stop_requested.clear()
            if was_mapping:
                self._save_if_unsaved()
            return {"ok": True, "mode": self.mode}

    def set_manual_drive(self, v_mps: float, w_radps: float, duration_s: float = 0.45, record_to_map: bool = False) -> Dict[str, Any]:
        with self._lock:
            v, w = float(v_mps), float(w_radps)
            if not (math.isfinite(v) and math.isfinite(w) and math.isfinite(float(duration_s))):
                return {"ok": False, "reason": "bad_speed", "mode": self.mode}
            v_clamped = clamp(v, -0.45, 0.55)
            w_clamped = clamp(w, -1.8, 1.8)
            moving = abs(v_clamped) > 1e-3 or abs(w_clamped) > 1e-3
            # Drawing walls from a pose that is only a guess would ruin the saved map
            record = bool(record_to_map) and (self._pose_trusted or not self.slam.keyframes)
            if moving and self.mode in ("learning_auto", "navigating", "patrolling", "relocalizing"):
                # Manual joystick ALWAYS preempts autonomous exploration/navigation immediately!
                self._clear_route()
                self.patrol_queue = []
                self._pending_goal = None
                self._sweep_remaining_rad = 0.0
                self._sweep_is_initial_360 = False
                self.spin360.stop()
                if self.slam.relocalizer.active:
                    self.slam.relocalizer.active = False
                    self._distrust_pose()
                    record = False
                self.mode = "learning_guided" if record else "idle"
                self._mapping_active = record
                self._emit_event("manual", "Control manual preluat din joystick.", "Joystick took over.")
            elif record and self.mode == "idle" and moving:
                self.mode = "learning_guided"
                self._mapping_active = True
            if moving:
                refused = self._take_control("manual_drive")
                if refused is not None:
                    return refused
            self._manual_v = v_clamped
            self._manual_w = w_clamped
            self._manual_until = time.time() + clamp(float(duration_s), 0.1, 3.0)
            self._wake_evt.set()
            return {"ok": True, "mode": self.mode, "recording": self._mapping_active}

    # ---------------- Navigation & Patrol ----------------

    def _plan_to(self, xy: Tuple[float, float]) -> Optional[List[Tuple[float, float]]]:
        path = plan_global_path(
            grid=self.slam.grid_2d,
            start_pose=self.slam.pose,
            goal_xy=(float(xy[0]), float(xy[1])),
            no_go_zones=self.slam.no_go_zones,
            robot_radius_m=self._robot_radius_m(),
            soft_margin_m=self._soft_margin_m(),
            smooth_corners=not self.bridge.has_imu_turns,
        )
        return path if path and len(path) >= 2 else None

    def _follow(self, path: List[Tuple[float, float]]) -> None:
        """Start driving along ``path`` with fresh progress watchdogs."""
        self.active_path = path
        self._path_idx = 1
        self._stuck_ticks = 0
        self._no_trans_checks = 0
        self._wp_stall_ticks = 0
        self._progress_ts = time.time()
        self._last_pose_progress = self.slam.pose.copy()

    def navigate_to_xy(self, x: float, y: float, label: str = "", is_dock: bool = False) -> Dict[str, Any]:
        with self._lock:
            self._stop_requested.clear()
            res = self._go_to(x, y, label, is_dock)
            if res.get("ok"):
                self.patrol_queue = []
            return res

    def _go_to(self, x: float, y: float, label: str = "", is_dock: bool = False) -> Dict[str, Any]:
        """Drive to a point; when the robot is not sure where it is, it finds itself first and then goes there."""
        x, y = float(x), float(y)
        if not (math.isfinite(x) and math.isfinite(y)):
            return {"ok": False, "reason": "bad_goal"}
        label = label or ("Stație încărcare" if is_dock else f"({x:.2f} m, {y:.2f} m)")
        if not self.slam.grid_2d.free_cells:
            return {"ok": False, "reason": "no_map"}
        if not self._pose_trusted and self.slam.keyframes:
            refused = self._take_control("relocalize")
            if refused is not None:
                return refused
            self._mapping_active = False
            self._start_relocalizing("idle")
            self._pending_goal = {"x": x, "y": y, "label": label, "dock": bool(is_dock)}
            self.nav_goal_label = label
            return {"ok": True, "relocalizing": True, "waypoints": 0, "path": [], "label": label, "is_dock": bool(is_dock)}
        # If already right in front of the charging dock (<= 0.35 m), hand off immediately to native GoToCharge!
        if is_dock and math.hypot(x - self.slam.pose.x, y - self.slam.pose.y) <= 0.35:
            self._go_idle()
            handoff = self.bridge.handoff_to_native_dock()
            self._emit_event(
                "dock_handoff", "Sunt chiar lângă stație, trec la andocarea finală.",
                "I'm right next to the dock, starting the final docking.",
            )
            return {"ok": True, "waypoints": 0, "path": [], "label": label, "dock_handoff": handoff}

        path = self._plan_to((x, y))
        if path is None:
            return {"ok": False, "reason": "no_path", "goal": [x, y]}
        refused = self._take_control("navigate_dock" if is_dock else "navigate")
        if refused is not None:
            return refused
        if not self._pose_trusted and self.slam.keyframes:  # it moved by itself since the last look
            return self._go_to(x, y, label=label, is_dock=is_dock)
        if self._mapping_active:
            self._mapping_active = False
            self._save_if_unsaved()
        self._follow(path)
        self.nav_goal_label = label
        self._nav_is_dock = bool(is_dock)
        self._pending_goal = None
        self._sweep_remaining_rad = 0.0
        self._sweep_is_initial_360 = False
        self._targeted_look_heading = None
        self._escape_ticks = 0
        self._escape_turning_phase = False
        self._nav_replans = 0
        self._cliff_streak = 0
        self._cliff_events_on_route = 0
        self.mode = "navigating"
        self._emit_event("navigate", f"Pornesc spre {label}.", f"Heading to {label}.")
        return {"ok": True, "waypoints": len(path), "path": path, "label": label, "is_dock": self._nav_is_dock}

    def navigate_to_dock(self) -> Dict[str, Any]:
        """Navigate across the apartment to the saved Charging Dock, then hand off final IR docking to MII_app."""
        with self._lock:
            dock = next((lm for lm in self.slam.landmarks if lm.kind == "dock"), None)
            if dock is not None:
                return self.navigate_to_xy(dock.x, dock.y, label=dock.name, is_dock=True)
            # If no dock is mapped yet, directly ask native MII_app to search & dock locally
            self._go_idle()
            handoff = self.bridge.handoff_to_native_dock()
            if handoff.get("ok"):
                self._emit_event(
                    "dock_handoff", "Stația nu e pe hartă, o caut prin preajmă.", "The dock isn't on the map, looking for it nearby."
                )
                return {"ok": True, "waypoints": 0, "dock_handoff": handoff}
            return {"ok": False, "reason": "no_dock_landmark"}

    def navigate_to_room(self, room_id: int) -> Dict[str, Any]:
        with self._lock:
            room = self.slam.rooms.get(int(room_id))
            if room is None:
                return {"ok": False, "reason": "room_not_found"}
            return self.navigate_to_xy(room.anchor[0], room.anchor[1], label=room.name)

    def furniture(self, label: str) -> List[Dict[str, Any]]:
        """Every known piece of one kind (a YOLO class), nearest first, with free floor to stand on in front of it."""
        with self._lock:
            if not self.slam.use_objects:
                return []
            self.slam.place_objects()
            me, out = self.slam.pose, []
            for o in self.slam.objects.objects:
                if o.label == label:
                    room = self.slam.rooms.get(self.slam.room_cell_map.get(self.slam.grid_2d.world_to_grid(*o.stand), -1))
                    out.append({
                        "label": label, "x": o.stand[0], "y": o.stand[1], "distance_m": math.hypot(o.x - me.x, o.y - me.y),
                        "room_id": room.room_id if room else None, "room": room.name if room else "",
                    })
            return sorted(out, key=lambda f: f["distance_m"])

    def start_patrol(self, room_ids: List[int]) -> Dict[str, Any]:
        with self._lock:
            self._stop_requested.clear()
            valid = [int(rid) for rid in room_ids if int(rid) in self.slam.rooms]
            if not valid:
                return {"ok": False, "reason": "no_valid_rooms"}
            for i, rid in enumerate(valid):
                room = self.slam.rooms[rid]
                res = self._go_to(room.anchor[0], room.anchor[1], label=f"Patrulă: {room.name}")
                if res.get("ok"):
                    self.patrol_queue = valid[i + 1 :]
                    if res.get("relocalizing") and self._pending_goal is not None:
                        self._pending_goal.update(patrol=True, queue=valid[i + 1 :])
                    else:
                        self.mode = "patrolling"
                    return {
                        "ok": True, "room_ids": valid[i:], "skipped": valid[:i], "current_room": room.name,
                        "relocalizing": bool(res.get("relocalizing")),
                    }
                if res.get("reason") == "control_refused":
                    return res
            return {"ok": False, "reason": "no_reachable_patrol_room"}

    def _next_patrol_room(self, after_block: bool) -> bool:
        """Go on with the next reachable room of the patrol; False when there is none left."""
        while self.mode == "patrolling" and self.patrol_queue:
            room = self.slam.rooms.get(self.patrol_queue.pop(0))
            path = self._plan_to(room.anchor) if room is not None else None
            if room is None or path is None:
                continue
            self._follow(path)
            self._nav_replans = 0
            self._cliff_events_on_route = 0
            self.nav_goal_label = f"Patrulă: {room.name}"
            if after_block:
                self._emit_event("patrol", f"Drum blocat, trec la următoarea cameră: {room.name}.", f"The way is blocked, moving on to {room.name}.")
            else:
                self._emit_event("patrol", f"Trec la următoarea cameră: {room.name}.", f"Moving on to the next room: {room.name}.")
            return True
        return False

    def _finish_blocked(self) -> None:
        self._go_idle()
        self._emit_event("blocked", "Drumul e blocat. M-am oprit în siguranță.", "The way is blocked. I stopped safely.")

    # ---------------- Room Tagging, Split, Merge, No-Go, Landmarks ----------------

    def auto_segment_rooms(self) -> List[Dict[str, Any]]:
        with self._lock:
            self._room_edit_epoch += 1
            # P0-12: Stop wheels during synchronous manual segmentation so Loona never drives unguarded!
            if self.bridge.bridge_type == "live_loona" and self.mode in ("learning_auto", "navigating", "patrolling"):
                self.bridge.stop()
            rooms, cell_map = segment_rooms(
                grid=self.slam.grid_2d,
                existing_rooms=self.slam.rooms,
                existing_cell_map=self.slam.room_cell_map,
                dividers=self.slam.dividers,
                merged_anchor_pairs=self.slam.merged_room_anchors,
            )
            self.slam.rooms = rooms
            self.slam.room_cell_map = cell_map
            # Refresh room_id on landmarks
            for lm in self.slam.landmarks:
                gx, gy = self.slam.grid_2d.world_to_grid(lm.x, lm.y)
                lm.room_id = self.slam.room_cell_map.get((gx, gy))
            self._last_auto_seg_kfs = len(self.slam.keyframes)
            return [r.to_dict() for r in self.slam.rooms.values()]

    def _schedule_auto_segment_rooms(self) -> None:
        """Refresh UI room segmentation on a background snapshot without stalling the 10 Hz control loop."""
        with self._lock:
            self._last_auto_seg_kfs = len(self.slam.keyframes)
            if self._bg_seg_busy:
                self._bg_seg_pending = True
                return
            g = self.slam.grid_2d
            if len(g.free_cells) < 20:
                return
            from .occupancy_map import OccupancyMap2D
            from .models import Room
            snap_grid = OccupancyMap2D(resolution=g.resolution)
            snap_grid.log_odds = dict(g.log_odds)
            snap_grid.free_cells = set(g.free_cells)
            snap_grid.occ_cells = set(g.occ_cells)
            snap_rooms = {rid: Room.from_dict(r.to_dict()) for rid, r in self.slam.rooms.items()}
            snap_cell_map = dict(self.slam.room_cell_map)
            snap_dividers = list(self.slam.dividers)
            snap_merges = list(self.slam.merged_room_anchors)
            snap_map_id = self.slam.map_id
            snap_epoch = self._room_edit_epoch
            self._bg_seg_busy = True
            self._bg_seg_pending = False

        def _worker() -> None:
            re_run = False
            try:
                rooms, cell_map = segment_rooms(
                    grid=snap_grid,
                    existing_rooms=snap_rooms,
                    existing_cell_map=snap_cell_map,
                    dividers=snap_dividers,
                    merged_anchor_pairs=snap_merges,
                )
                with self._lock:
                    if self.slam.map_id == snap_map_id and self._room_edit_epoch == snap_epoch:
                        self.slam.rooms = rooms
                        self.slam.room_cell_map = cell_map
                        for lm in self.slam.landmarks:
                            gx, gy = self.slam.grid_2d.world_to_grid(lm.x, lm.y)
                            lm.room_id = cell_map.get((gx, gy))
            except Exception:
                pass
            finally:
                with self._lock:
                    self._bg_seg_busy = False
                    if self._bg_seg_pending and self.slam.map_id == snap_map_id:
                        self._bg_seg_pending = False
                        re_run = True
            if re_run:
                self._schedule_auto_segment_rooms()

        threading.Thread(target=_worker, name="spatial-room-seg", daemon=True).start()

    def rename_room(self, room_id: int, name: str, color: Optional[str] = None, icon: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            self._room_edit_epoch += 1
            rid = int(room_id)
            if rid not in self.slam.rooms:
                raise KeyError(f"Room {rid} not found")
            r = self.slam.rooms[rid]
            if name and name.strip():
                r.name = name.strip()
                r.user_tagged = True
            if color:
                r.color = str(color)
            if icon:
                r.icon = str(icon)
            self._map_dirty = True
            self._emit_event("room", f"Camera se numește acum «{r.name}».", f"The room is now called «{r.name}».")
            return r.to_dict()

    def split_room(self, x1: float, y1: float, x2: float, y2: float) -> List[Dict[str, Any]]:
        with self._lock:
            self._room_edit_epoch += 1
            div = RoomDivider(x1=float(x1), y1=float(y1), x2=float(x2), y2=float(y2))
            self.slam.dividers.append(div)
            rooms, cell_map = split_room_by_line(
                self.slam.grid_2d,
                self.slam.rooms,
                self.slam.room_cell_map,
                div,
                self.slam.dividers,
            )
            self.slam.rooms = rooms
            self.slam.room_cell_map = cell_map
            out = [r.to_dict() for r in self.slam.rooms.values()]
            self._map_dirty = True
            self._emit_event("room", f"Camera a fost împărțită ({len(out)} camere în total).", f"Room split ({len(out)} rooms in total).")
            return out

    def clear_dividers(self) -> List[Dict[str, Any]]:
        with self._lock:
            self.slam.dividers.clear()
            self._map_dirty = True
            return self.auto_segment_rooms()

    def merge_two_rooms(self, room_id_a: int, room_id_b: int, new_name: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            self._room_edit_epoch += 1
            ra = self.slam.rooms.get(int(room_id_a))
            rb = self.slam.rooms.get(int(room_id_b))
            if ra is None or rb is None or ra is rb:
                raise KeyError("two different existing rooms are needed")
            # P1-12: Persist anchor pair so periodic auto-segmentation never re-splits merged rooms!
            self.slam.merged_room_anchors.append((ra.anchor, rb.anchor))
            self._map_dirty = True
            rooms, cell_map, merged = merge_rooms(
                self.slam.grid_2d,
                self.slam.rooms,
                self.slam.room_cell_map,
                int(room_id_a),
                int(room_id_b),
                new_name=new_name,
            )
            self.slam.rooms = rooms
            self.slam.room_cell_map = cell_map
            self._emit_event("room", f"Camere unite în «{merged.name}».", f"Rooms merged into «{merged.name}».")
            return merged.to_dict()

    def add_nogo_zone(self, kind: str, x1: float, y1: float, x2: float, y2: float, label: str = "Zonă interzisă") -> Dict[str, Any]:
        with self._lock:
            pts = [float(v) for v in (x1, y1, x2, y2)]
            if not all(math.isfinite(v) and abs(v) < 500.0 for v in pts):
                raise ValueError("bad zone coordinates")
            z = NoGoZone(kind="wall" if kind == "wall" else "rect", x1=pts[0], y1=pts[1], x2=pts[2], y2=pts[3], label=label)
            self.slam.no_go_zones.append(z)
            self._map_dirty = True
            self._emit_event("nogo", f"Zonă interzisă adăugată: {label}.", f"No-go zone added: {label}.")
            self._replan_current_route()  # the zone may lie right across the route being driven
            return z.to_dict()

    def _replan_current_route(self) -> None:
        if self.mode == "learning_auto":
            self.active_path = []
        elif self.mode in ("navigating", "patrolling") and self.active_path:
            path = self._plan_to(self.active_path[-1])
            if path is not None:
                self._follow(path)
            elif not self._next_patrol_room(after_block=True):
                self._finish_blocked()

    def delete_nogo_zone(self, zone_id: str) -> bool:
        with self._lock:
            before = len(self.slam.no_go_zones)
            self.slam.no_go_zones = [z for z in self.slam.no_go_zones if z.zone_id != zone_id]
            self._map_dirty = True
            return len(self.slam.no_go_zones) < before

    def add_landmark(self, name: str, x: float, y: float, kind: str = "poi", icon: str = "📍") -> Dict[str, Any]:
        with self._lock:
            if not (math.isfinite(float(x)) and math.isfinite(float(y))):
                raise ValueError("bad landmark position")
            gx, gy = self.slam.grid_2d.world_to_grid(float(x), float(y))
            rid = self.slam.room_cell_map.get((gx, gy))
            if kind == "dock":  # there is one charging dock: placing it again moves it
                self.slam.landmarks = [lm for lm in self.slam.landmarks if lm.kind != "dock"]
            lm = Landmark(name=name.strip() or "Punct", kind=kind, x=float(x), y=float(y), icon=icon, room_id=rid)
            self.slam.landmarks.append(lm)
            self._map_dirty = True
            self._emit_event("landmark", f"Reper adăugat: {lm.name}.", f"Landmark added: {lm.name}.")
            return lm.to_dict()

    def delete_landmark(self, landmark_id: str) -> bool:
        with self._lock:
            before = len(self.slam.landmarks)
            self.slam.landmarks = [lm for lm in self.slam.landmarks if lm.landmark_id != landmark_id]
            self._map_dirty = True
            return len(self.slam.landmarks) < before

    # ---------------- Map Persistence ----------------

    def list_saved_maps(self, force_refresh: bool = False) -> List[Dict[str, Any]]:
        # P0-12: Cache saved-map metadata so UI polls never re-parse every JSON file on disk under _lock!
        if self._saved_maps_cache is not None and not force_refresh:
            return list(self._saved_maps_cache)
        out: List[Dict[str, Any]] = []
        for p in sorted(self.maps_dir.glob("*.json")):
            try:
                import json as _json
                d = _json.loads(p.read_text(encoding="utf-8"))
                out.append({
                    "file": p.name,
                    "map_id": d.get("map_id", p.stem),
                    "map_name": d.get("map_name", p.stem),
                    "rooms": len(d.get("rooms", [])),
                    "keyframes": len(d.get("keyframes", [])),
                    "updated_at": d.get("updated_at", p.stat().st_mtime),
                    "size_kb": round(p.stat().st_size / 1024.0, 1),
                })
            except Exception:
                continue
        out.sort(key=lambda it: float(it["updated_at"] or 0.0), reverse=True)
        self._saved_maps_cache = out
        return list(out)

    def save_map(self, name: Optional[str] = None) -> Dict[str, Any]:
        with self._lock:
            if name and name.strip():
                self.slam.map_name = name.strip()[:80]
            if self.slam.keyframes and not self.slam.rooms:
                self.auto_segment_rooms()
            self.slam.place_objects()
            self.slam.updated_at = time.time()
            fname = f"{self.slam.map_id}.json"
            p = self.slam.save_to_file(self.maps_dir / fname)
            self._saved_maps_cache = None
            self._map_dirty = False
            self._saved_kf_count = len(self.slam.keyframes)
            kb = p.stat().st_size // 1024
            self._emit_event("save", f"Harta «{self.slam.map_name}» a fost salvată ({kb} KB).", f"Map «{self.slam.map_name}» saved ({kb} KB).")
            return {"ok": True, "file": fname, "map_id": self.slam.map_id, "map_name": self.slam.map_name}

    def _save_if_unsaved(self) -> bool:
        """Never lose a map that is worth keeping just because something else starts (or the robot shuts down)."""
        new_kfs = len(self.slam.keyframes) != self._saved_kf_count
        if not self.slam.keyframes or not (new_kfs or self._map_dirty):
            return False
        if self.slam.grid_2d.explored_area_m2() < 2.0:
            return False
        try:
            self.save_map()
            return True
        except Exception as exc:
            self._emit_event("error", f"Harta nu a putut fi salvată: {exc}", f"The map could not be saved: {exc}")
            return False

    def load_map(self, map_id_or_file: str) -> Dict[str, Any]:
        with self._lock:
            fname = map_id_or_file if map_id_or_file.endswith(".json") else f"{map_id_or_file}.json"
            p = self.maps_dir / pathlib.Path(fname).name
            if not p.exists():
                raise FileNotFoundError(f"Map file not found: {fname}")
            import json as _json
            slam = HomeSLAMEngine.from_map(_json.loads(p.read_text(encoding="utf-8")))
            self._adopt_map(slam)
            self._map_dirty = False
            self._emit_event(
                "load",
                f"Harta «{slam.map_name}» a fost încărcată ({len(slam.rooms)} camere).",
                f"Map «{slam.map_name}» loaded ({len(slam.rooms)} rooms).",
            )
            return self.get_summary()

    def import_map(self, data: Any) -> Dict[str, Any]:
        """Replace the current map with an exported one and store it; raises ``ValueError`` and changes nothing if bad."""
        with self._lock:
            slam = HomeSLAMEngine.from_map(data)
            slam.map_id = HomeSLAMEngine().map_id  # never overwrite the saved map this file was exported from
            self._adopt_map(slam)
            self.save_map()
            return {"ok": True, "state": self.get_summary()}

    def _adopt_map(self, slam: HomeSLAMEngine) -> None:
        """Swap in an already validated map. The robot could be anywhere on it until it has looked around."""
        self._save_if_unsaved()
        self._room_edit_epoch += 1
        self.stop_all(release_control=False)
        for flag in ("corrections_enabled", "manhattan_enabled", "matcher_heading_enabled", "matcher_enabled",
                     "loop_closure_enabled", "real_hw_loop_closure", "slip_estimation_enabled", "turn_bias_enabled",
                     "before_rebuild", "new_map_walls", "use_objects"):
            setattr(slam, flag, getattr(self.slam, flag))
        self.slam = slam
        self.slam.place_objects()
        self._saved_maps_cache = None
        self._saved_kf_count = len(slam.keyframes)
        self._last_auto_seg_kfs = len(slam.keyframes)
        self._frontiers = []
        self._was_charging = False  # so a robot that is on its dock right now gets its exact pose from it
        self._pose_trusted = not slam.keyframes
        if slam.keyframes:
            slam.localization_confidence = min(slam.localization_confidence, 0.5)

    def delete_map(self, map_id: str) -> Dict[str, Any]:
        """Remove one saved map file. The map in memory stays usable, but is not written back by itself."""
        with self._lock:
            item = next((m for m in self.list_saved_maps(force_refresh=True) if m["map_id"] == map_id), None)
            if item is None:
                return {"ok": False, "reason": "map_not_found"}
            (self.maps_dir / item["file"]).unlink()
            self._saved_maps_cache = None
            if map_id == self.slam.map_id:
                self._map_dirty = False
                self._saved_kf_count = len(self.slam.keyframes)
            self._emit_event("delete", f"Harta «{item['map_name']}» a fost ștearsă.", f"Map «{item['map_name']}» deleted.")
            return {"ok": True, "map_id": map_id}

    def optimize_now(self) -> Dict[str, Any]:
        """Straighten the whole map now (pose graph + rebuild)."""
        with self._lock:
            if len(self.slam.keyframes) < 2 and not self.slam.grid_2d.free_cells:
                return {"ok": False, "reason": "no_map"}
            self.bridge.stop()
            stats = self._slam_op("optimize_and_rebuild", force_rebuild=len(self.slam.keyframes) >= 2)
            if self.slam.keyframes:
                self.auto_segment_rooms()
                self._map_dirty = True
            self._replan_current_route()
            cm = 100.0 * float(stats.get("max_correction_m", 0.0))
            self._emit_event("optimize", f"Harta a fost îndreptată (corecție maximă {cm:.0f} cm).", f"Map straightened (largest correction {cm:.0f} cm).")
            return {"ok": True, "opt": stats}

    # ---------------- Core Real-Time Step ----------------

    def step_once(self, dt: float = 0.1) -> Dict[str, Any]:
        """Advance one control tick and (when recording) log the full raw tick for offline replay."""
        t0 = time.time()
        self._last_completed_turn = None
        self._rec_tick_used = False
        res = self._step_once_impl(dt)
        if self.recorder.active:
            try:
                with self._lock:
                    self._record_tick(res, time.time() - t0)
                    if self._rec_with_mapping:
                        self._end_recording_with_mapping()
            except Exception:
                pass
        return res

    def _take_object_sightings(self, obs: SensorObservation) -> None:
        """Hand the furniture the camera recognised to the map; the picture is up to a second old by now."""
        lost = self.slam.relocalizer.active
        looking = self.slam.use_objects and (lost or self._last_mapping_now)
        self.bridge.watch_objects((1.8 if lost else 3.6) if looking else 0.0)
        for at, dets in self.bridge.consume_object_sightings():
            if looking and not self.bridge.is_turning:
                self._slam_op("observe_objects", dets=[list(d) for d in dets], rel=at.relative_to(obs.odom_pose))
                if not lost and time.monotonic() - self._objects_placed > 15.0:  # for the page; not cheap enough for every picture
                    self._objects_placed = time.monotonic()
                    self.slam.place_objects()

    def _step_once_impl(self, dt: float = 0.1) -> Dict[str, Any]:
        """Advance physics, ingest ToF+odom into SLAM, and execute active autonomous controller."""
        if self._stop_requested.is_set():
            try:
                self.bridge.stop()
            except Exception:
                pass
            return {"pose": self.slam.pose.to_dict(), "stopped": True}
        with self._lock:
            self._ticks += 1
            self.bridge.step_physics(dt)
            interrupt = self.bridge.consume_interrupt()
            if interrupt:
                self._on_interrupted(interrupt)
            completed_turn = self.bridge.consume_completed_turn()
            self._last_completed_turn = completed_turn
            # Hardware ignored the last cmd 21 (no wheel motion): give the sweep step back so the 360 deg is real
            if self.bridge.consume_imu_turn_not_executed():
                if self._last_sweep_step_rad > 0.0 and self.mode == "learning_auto":
                    self._sweep_remaining_rad += self._last_sweep_step_rad
                self._last_sweep_step_rad = 0.0
            elif completed_turn is not None:
                self._last_sweep_step_rad = 0.0
            obs = self.bridge.read_observation()
            self._last_obs = obs
            if interrupt and self.mode == "idle":
                # It has just stopped for good. Being held in the air must not start a search for its place on the map
                return {"pose": self.slam.pose.to_dict(), "interrupted": interrupt}
            # Ignore transient MII_app corner-bump / carpet-edge pickup flags during active live learning
            if self.bridge.bridge_type == "live_loona" and self.mode in ("learning_auto", "learning_guided"):
                obs.picked_up = False

            # Suppress mapping/loop-closure ONLY during backward linear escape (_escape_ticks > 0) so we never
            # trigger an 8s rebuild while backing off a cliff, while keeping mapping_now=True when the post-backup
            # escape turn finishes so all buffered mid-turn wall scans are replayed into the grid!
            escaping_reverse = self._escape_ticks > 0
            mapping_now = (
                self._mapping_active
                and self._paused is None
                and not escaping_reverse
                and not self.slam.relocalizer.active
                and not self.bridge.is_turning
            )
            self._last_mapping_now = mapping_now
            # Shared ingest path (identical in live loop & offline replay tool!)
            if self.recorder.active:
                self._record_start_map()
                self._rec_tick_used = True
                self._rec_ops_before, self._rec_ops = self._rec_ops_before + self._rec_ops, []
            self._last_is_turning = bool(self.bridge.is_turning)
            slam_res = self.slam.process_tick(
                obs,
                mapping_now=mapping_now,
                is_turning=self._last_is_turning,
                completed_turn=completed_turn,
            )
            self._take_object_sightings(obs)
            if completed_turn is not None and not completed_turn.get("partial") and slam_res.get("turn_true_dth") is not None:
                self.bridge.record_confirmed_turn_track(
                    float(completed_turn.get("sign", 1.0)),
                    float(completed_turn.get("arc_m", 0.0)),
                    float(slam_res["turn_true_dth"]),
                )

            # P0-5: If ToF sensor goes stale/invalid while moving autonomously, brake immediately!
            if not slam_res.get("valid_tof", True):
                self._invalid_tof_ticks += 1
                if self._invalid_tof_ticks >= 150 and self.mode not in ("idle", "learning_guided"):
                    was_mapping = self._mapping_active
                    self._go_idle()
                    if was_mapping:
                        self._save_if_unsaved()
                    self._emit_event(
                        "sensor", "Senzorul de distanță nu mai răspunde. Am oprit tot, din siguranță.",
                        "The distance sensor stopped responding. I stopped everything to be safe.",
                    )
                    return slam_res
                if self._invalid_tof_ticks >= 3 and self.mode in ("learning_auto", "navigating", "patrolling") and not self.bridge.is_turning:
                    self.bridge.stop()
                    self._progress_ts = time.time()  # waiting for the sensor is not "being stuck"
                    if self._invalid_tof_ticks == 15:
                        self._emit_event(
                            "sensor", "Nu văd nimic cu senzorul de distanță, aștept pe loc.",
                            "The distance sensor sees nothing, waiting here.",
                        )
                    return slam_res
                if (
                    self.mode in ("learning_auto", "navigating", "patrolling", "relocalizing")
                    and self._invalid_tof_ticks < 3
                    and self._paused is None
                    and not self.bridge.is_turning
                ):
                    # A missing reading is not a wall at 0 m: go on as before until the next one
                    return slam_res
            else:
                self._invalid_tof_ticks = 0

            # P1-10: Require 2 consecutive cliff frames on live hardware (1 on simulator)
            if slam_res.get("cliff"):
                self._cliff_streak += 1
            else:
                self._cliff_streak = 0
            req_cliff = 2 if self.bridge.bridge_type == "live_loona" else 1
            slam_res["cliff_confirmed"] = self._cliff_streak >= req_cliff

            # Online autonomous kinematic self-calibration (used in open-loop mode; Graphic Mode uses real encoders/IMU!)
            if self.auto_calib is not None and obs.raw_cmd_delta is not None and obs.odom_source == "calibrated_cmd":
                raw_ds, raw_dth = obs.raw_cmd_delta
                tof_info = slam_res.get("tof_odom") or {}
                stalled = bool(tof_info.get("stalled"))
                if tof_info.get("valid_rot") or stalled:
                    self.auto_calib.observe_rotation(
                        raw_cmd_dth=raw_dth,
                        measured_dth=float(tof_info.get("dtheta_rad", 0.0)),
                        confidence=float(tof_info.get("rot_conf", 0.0)),
                        stalled=stalled,
                    )
                if tof_info.get("valid_trans") or stalled:
                    self.auto_calib.observe_translation(
                        raw_cmd_ds=raw_ds,
                        measured_ds=float(tof_info.get("ds_m", 0.0)),
                        confidence=float(tof_info.get("trans_conf", 0.0)),
                        min_front_obs_m=float(slam_res.get("min_front_m", 2.0)),
                        stalled=stalled,
                    )
                # Closed-loop 360-deg initial spin calibration: stop at EXACT physical 360 deg!
                if self.spin360.active and self._sweep_remaining_rad > 0.0 and self.slam.last_projection is not None:
                    spin_cal = self.spin360.update(
                        self.slam.last_projection.obstacles_2d,
                        raw_cmd_dth=raw_dth,
                        est_dth=float(slam_res.get("fused_dth", 0.0)),
                    )
                    if spin_cal is not None:
                        new_ang = self.auto_calib.apply_spin360_closure(spin_cal["measured_angular_scale"])
                        self._slam_op(
                            "rescale_initial_spin_keyframes", target_total_rad=2.0 * math.pi, est_total_rad=spin_cal["est_rot_rad"]
                        )
                        self._sweep_remaining_rad = 0.0
                        self.bridge.stop()
                        self._emit_event(
                            "auto_calib",
                            f"Auto-calibrare 360° finalizată: factor rotație ×{new_ang:.2f} (boost ×{self.calibration.speed_boost:.2f}).",
                            f"360° self-calibration done: turn factor ×{new_ang:.2f} (boost ×{self.calibration.speed_boost:.2f}).",
                            extra=spin_cal,
                        )
                if self.auto_calib.should_persist():
                    try:
                        self.calibration.save(self._calib_path)
                    except Exception:
                        pass
                    self._emit_event(
                        "auto_calib",
                        f"Auto-calibrare podea: rotație ×{self.calibration.angular_scale:.2f}, deplasare ×{self.calibration.linear_scale:.2f} (boost ×{self.calibration.speed_boost:.2f}).",
                        f"Floor self-calibration: turning ×{self.calibration.angular_scale:.2f}, driving ×{self.calibration.linear_scale:.2f} (boost ×{self.calibration.speed_boost:.2f}).",
                    )

            if self.bridge.consume_imu_turn_stalled():
                self._stall_ticks += 2
            elif slam_res.get("stalled"):
                self._stall_ticks += 1
            elif not self.bridge.is_turning:
                self._stall_ticks = 0

            # The charging contacts give an exact pose: learn the dock, or use it to correct the pose
            self._watch_charging(obs)

            # If navigating to dock and already charging on contacts, finish cleanly right away!
            if self.mode == "navigating" and self._nav_is_dock and obs.is_charging:
                self._go_idle(return_autonomous=True)
                self._emit_event("docked", "Am ajuns pe stație și mă încarc.", "I'm on the dock and charging.")
                return slam_res

            if self._paused is not None:
                self._step_paused(obs)
                return slam_res

            # If a physical pickup/kidnap auto-triggered relocalization inside SLAM, enter relocalizing mode
            # so the robot actively executes its 360-degree Virtual-LiDAR sweep!
            if self.slam.relocalizer.active and self.mode != "relocalizing":
                then_mode = self.mode if self.mode in ("learning_auto", "learning_guided") else "idle"
                goal = None
                if self.mode in ("navigating", "patrolling") and self.active_path:
                    gx, gy = self.active_path[-1]
                    goal = {
                        "x": gx, "y": gy, "label": self.nav_goal_label, "dock": self._nav_is_dock,
                        "patrol": self.mode == "patrolling", "queue": list(self.patrol_queue),
                    }
                if self._take_control("kidnap_relocalize") is not None:
                    self._distrust_pose()
                    return slam_res
                self._begin_relocalizing(then_mode)
                self._pending_goal = goal  # after finding itself the robot goes on to where it was sent
                self._emit_event(
                    "relocalize", "Am fost mutată. Mă uit în jur ca să văd unde sunt.", "I was moved. Looking around to see where I am."
                )

            if slam_res.get("loop_closed"):
                # P1-9: Invalidate pre-optimization path & blacklist when map frame shifts!
                self._frontier_blacklist.clear()
                cm = 100.0 * float(self.slam.last_opt_stats.get("max_correction_m", 0.0))
                self._emit_event(
                    "loop_closure",
                    f"Am recunoscut un loc deja văzut și am îndreptat harta (până la {cm:.0f} cm).",
                    f"I recognised a place I'd seen before and straightened the map (by up to {cm:.0f} cm).",
                )
                self._schedule_auto_segment_rooms()
                self._replan_current_route()

            # Periodically refresh room segmentation while learning (preserving user tags & merges!)
            if mapping_now and (len(self.slam.keyframes) - self._last_auto_seg_kfs) >= 12:
                self._schedule_auto_segment_rooms()

            if self.mode == "relocalizing":
                self._step_relocalization(slam_res)
                return slam_res

            # Active control dispatch
            if self.mode == "learning_auto":
                self._step_autonomous_explorer(dt, slam_res)
            elif self.mode == "learning_guided":
                self._step_manual_or_sweep(dt)
            elif self.mode in ("navigating", "patrolling"):
                self._step_path_follower(dt, slam_res)
            else:
                self._step_manual_or_sweep(dt)

            return slam_res

    def _step_manual_or_sweep(self, dt: float) -> None:
        if self._sweep_remaining_rad > 0.0:
            w = 0.85 if self.bridge.bridge_type == "live_loona" else 1.15
            self.bridge.set_velocity(0.0, w)
            self._sweep_remaining_rad = max(0.0, self._sweep_remaining_rad - abs(w) * dt)
            if self._sweep_remaining_rad <= 0.0:
                self.bridge.stop()
            return
        if time.time() < self._manual_until:
            self.bridge.set_velocity(self._manual_v, self._manual_w)
        else:
            self._manual_v = 0.0
            self._manual_w = 0.0
            # P0-1: Let an in-progress guided 25-deg hardware-IMU turn finish cleanly rather than aborting it!
            if self.bridge.has_imu_turns and self.bridge.is_turning:
                return
            self.bridge.stop()

    def _step_autonomous_explorer(self, dt: float, slam_res: Dict[str, Any]) -> None:
        # P0-7: Run active escape maneuver FIRST — before sweep & frontier selection so it ALWAYS executes!
        if self._run_escape_maneuver():
            return

        # P0-8: Single purposeful turn toward best unseen heading at frontier arrival (ONE-SHOT: never re-chase
        # the target heading after a correction — that feedback loop caused endless spinning on live Loona!)
        if self._targeted_look_heading is not None:
            if self.bridge.has_imu_turns:
                if self.bridge.is_turning or self.bridge.imu_turn_settling:
                    return
                err = angle_diff(self._targeted_look_heading, self.slam.pose.theta)
                self._targeted_look_heading = None
                if abs(err) > math.radians(15.0) and self._stall_ticks < 3:
                    step_deg = clamp(math.degrees(err), -90.0, 90.0)
                    if self.bridge.request_imu_turn(step_deg):
                        return
            else:
                self._targeted_look_heading = None

        # Execute scheduled 360-degree / 240-degree ToF + visual sweep
        if self._sweep_remaining_rad > 0.0:
            self._sweep_ticks += 1
            if self.bridge.has_imu_turns:
                # Brief 0.35 s zero-drift stationary anchor before Turn 1 of a fresh 360 sweep so
                # ManhattanHeadingEstimator locks alpha at theta=0.00 deg before any turn error accumulates!
                if self._sweep_is_initial_360 and self._sweep_ticks <= 3:
                    return
                # P0-3: With continuous arc-normalized mid-turn replay, 4 x 90-deg turns give
                # ~35 overlapping views in ~6s with ZERO blind gaps!
                if self._stall_ticks >= 4 or self._sweep_ticks >= self._sweep_max_ticks:
                    self._sweep_remaining_rad = 0.0
                    self.spin360.stop()
                    self.bridge.stop()
                    if self._sweep_is_initial_360:
                        self._sweep_is_initial_360 = False
                        self._slam_op("close_initial_360_sweep")
                    return
                if self.bridge.is_turning or self.bridge.imu_turn_settling:
                    return
                step_rad = min(self._sweep_remaining_rad, math.radians(90.0))
                if step_rad < math.radians(12.0):
                    self._sweep_remaining_rad = 0.0
                    self.spin360.stop()
                    self.bridge.stop()
                    if self._sweep_is_initial_360:
                        self._sweep_is_initial_360 = False
                        self._slam_op("close_initial_360_sweep")
                    return
                if self.bridge.request_imu_turn(math.degrees(step_rad)):
                    self._last_sweep_step_rad = step_rad
                    self._sweep_remaining_rad = max(0.0, self._sweep_remaining_rad - step_rad)
                return

            w = 0.85 if self.bridge.bridge_type == "live_loona" else 1.15
            self.bridge.set_velocity(0.0, w)
            if self.auto_calib is not None and "fused_dth" in slam_res:
                actual_step = abs(float(slam_res.get("fused_dth", 0.0)))
                self._sweep_remaining_rad = max(0.0, self._sweep_remaining_rad - actual_step)
                if self._sweep_ticks >= self._sweep_max_ticks:
                    self._sweep_remaining_rad = 0.0
            else:
                self._sweep_remaining_rad = max(0.0, self._sweep_remaining_rad - abs(w) * dt)
            if self._sweep_remaining_rad <= 0.0:
                self.spin360.stop()
                self.bridge.stop()
                if self._sweep_is_initial_360:
                    self._sweep_is_initial_360 = False
                    self._slam_op("close_initial_360_sweep")
            return

        # P1-7: At ~1 Hz, revalidate active frontier path & retire already-observed targets (never mid-turn!)
        if (
            self.active_path
            and self._path_idx < len(self.active_path)
            and (self._ticks % 10 == 0)
            and not (self.bridge.is_turning or self.bridge.imu_turn_settling)
        ):
            if not self._active_path_still_clear():
                self.bridge.stop()
                self.active_path = []
            elif self._active_frontier_bucket is not None and self._active_frontier_initial_size >= 6:
                rem_unk = self._count_unknown_near_bucket(self._active_frontier_bucket)
                retire_thr = 2 if self.bridge.has_imu_turns else max(2, int(self._active_frontier_initial_size * 0.25))
                if rem_unk <= retire_thr:
                    self._suppressed_frontiers.add(self._active_frontier_bucket)
                    self.active_path = []

        # If following a frontier path, advance along it
        if self.active_path and self._path_idx < len(self.active_path):
            arrived, blocked = self._follow_active_path(dt, slam_res)
            if arrived:
                self.active_path = []
                self._explore_empty_passes = 0
                # P0-8: Track frontier visit & suppress if it shrank by < 30% so we NEVER spin forever!
                if self._active_frontier_bucket is not None:
                    bkt = self._active_frontier_bucket
                    rem_sz = self._count_unknown_near_bucket(bkt)
                    prev_visits, prev_sz = self._frontier_visits.get(bkt, (0, self._active_frontier_initial_size))
                    if prev_visits >= 1 and prev_sz > 0 and rem_sz > int(prev_sz * 0.70):
                        self._suppressed_frontiers.add(bkt)
                    elif rem_sz <= 3:
                        self._suppressed_frontiers.add(bkt)
                    self._frontier_visits[bkt] = (prev_visits + 1, rem_sz)
                best_th, gain = best_unseen_heading_rad(self.slam.grid_2d, self.slam.pose)
                if self.bridge.has_imu_turns:
                    # Seamless vacuum straight-run: if open space continues ahead and the next reachable
                    # frontier lies within +/-24 deg of current heading, chain straight into it with ZERO
                    # stop and ZERO turn! Only look-turn at walls/corners or when no forward frontier exists.
                    mf_arr = float(slam_res.get("min_front_m", 3.0))
                    chained_straight = False
                    if mf_arr >= 0.70:
                        rad = self._robot_radius_m()
                        marg = self._soft_margin_m()
                        w_next, p_next, f_next = select_next_exploration_goal(
                            grid=self.slam.grid_2d,
                            robot_pose=self.slam.pose,
                            no_go_zones=self.slam.no_go_zones,
                            blacklist=self._frontier_blacklist,
                            suppressed=self._suppressed_frontiers,
                            robot_radius_m=rad,
                            soft_margin_m=marg,
                            smooth_corners=False,
                            prefer_low_turns=True,
                        )
                        if w_next is not None and p_next is not None and len(p_next) >= 2:
                            nx_p, ny_p = p_next[1]
                            hd_next = math.atan2(ny_p - self.slam.pose.y, nx_p - self.slam.pose.x)
                            if abs(angle_diff(hd_next, self.slam.pose.theta)) <= math.radians(24.0):
                                self._frontiers = f_next
                                gx_n, gy_n = self.slam.grid_2d.world_to_grid(w_next.centroid_xy[0], w_next.centroid_xy[1])
                                self._active_frontier_bucket = (gx_n // 7, gy_n // 7)
                                self._active_frontier_initial_size = max(
                                    w_next.size_cells, self._count_unknown_near_bucket(self._active_frontier_bucket)
                                )
                                self._follow(p_next)
                                self.nav_goal_label = f"Frontieră ({w_next.centroid_xy[0]:.1f}, {w_next.centroid_xy[1]:.1f})"
                                chained_straight = True
                    if not chained_straight:
                        now_t = time.time()
                        dth_look = abs(angle_diff(best_th, self.slam.pose.theta))
                        if (
                            gain >= 20
                            and mf_arr < 1.15
                            and (now_t - self._last_look_ts) >= 6.0
                            and math.radians(24.0) < dth_look <= math.radians(95.0)
                        ):
                            self._targeted_look_heading = best_th
                            self._last_look_ts = now_t
                else:
                    if gain >= 10:
                        self._sweep_remaining_rad = math.radians(190.0)
                        self._sweep_ticks = 0
                        self._sweep_max_ticks = 120 if self.auto_calib is not None else 70
                self._frontier_stuck_ticks = 0
                return
            if blocked:
                if self._active_frontier_bucket is not None:
                    self._blacklist_bucket(self._active_frontier_bucket)
                self.active_path = []
                # P0-7: Arm real escape maneuver WITHOUT negating _escape_turn_dir!
                self._start_escape(self._escape_turn_dir, dist_m=0.12)
                self._sweep_remaining_rad = 0.0 if self.bridge.has_imu_turns else math.radians(150.0)
                self._sweep_ticks = 0
                self._sweep_max_ticks = 60 if self.bridge.has_imu_turns else (100 if self.auto_calib is not None else 60)
                return
            return

        # Pick next best reachable frontier using ONE costmap + ONE Dijkstra (P0-8, P0-9, P0-12)
        rad = self._robot_radius_m()
        marg = self._soft_margin_m()
        winner, path, frontiers = select_next_exploration_goal(
            grid=self.slam.grid_2d,
            robot_pose=self.slam.pose,
            no_go_zones=self.slam.no_go_zones,
            blacklist=self._frontier_blacklist,
            suppressed=self._suppressed_frontiers,
            robot_radius_m=rad,
            soft_margin_m=marg,
            smooth_corners=not self.bridge.has_imu_turns,
            prefer_low_turns=self.bridge.has_imu_turns,
        )
        self._frontiers = frontiers

        if winner is None or path is None:
            # P0-9 + rec3.zip fix: Never quit prematurely while frontiers still exist!
            # Pass 0: clear blacklist & retry at Loona's true physical radius (0.14 m) so tight gaps open.
            # Pass 1: if frontiers still exist (e.g. parked in a furniture corner), back out 14 cm & retry!
            if self._explore_empty_passes == 0:
                self._explore_empty_passes = 1
                self._frontier_blacklist.clear()
                retry_rad = max(0.14, rad - 0.06) if self.bridge.bridge_type == "live_loona" else rad
                winner, path, frontiers = select_next_exploration_goal(
                    grid=self.slam.grid_2d,
                    robot_pose=self.slam.pose,
                    no_go_zones=self.slam.no_go_zones,
                    blacklist=self._frontier_blacklist,
                    suppressed=self._suppressed_frontiers,
                    robot_radius_m=retry_rad,
                    soft_margin_m=max(retry_rad + 0.12, marg - 0.12),
                    smooth_corners=not self.bridge.has_imu_turns,
                    prefer_low_turns=self.bridge.has_imu_turns,
                )
                self._frontiers = frontiers
                if winner is None or path is None:
                    best_th, gain = best_unseen_heading_rad(self.slam.grid_2d, self.slam.pose)
                    if gain >= 18 and self.bridge.has_imu_turns and abs(angle_diff(best_th, self.slam.pose.theta)) > math.radians(20.0):
                        self._targeted_look_heading = best_th
                        return
                    if frontiers and self.bridge.bridge_type == "live_loona":
                        _clr, gl, gr = self._corridor_clear_in_grid(self.slam.pose)
                        self._start_escape(-1.0 if gl < gr else 1.0, dist_m=0.14)
                        return
            elif self._explore_empty_passes == 1 and frontiers and self.bridge.bridge_type == "live_loona":
                self._explore_empty_passes = 2
                retry_rad = max(0.13, rad - 0.07)
                winner, path, frontiers = select_next_exploration_goal(
                    grid=self.slam.grid_2d,
                    robot_pose=self.slam.pose,
                    no_go_zones=self.slam.no_go_zones,
                    blacklist=self._frontier_blacklist,
                    suppressed=self._suppressed_frontiers,
                    robot_radius_m=retry_rad,
                    soft_margin_m=max(retry_rad + 0.10, marg - 0.15),
                    smooth_corners=not self.bridge.has_imu_turns,
                    prefer_low_turns=self.bridge.has_imu_turns,
                )
                self._frontiers = frontiers
                if winner is None or path is None:
                    _clr, gl, gr = self._corridor_clear_in_grid(self.slam.pose)
                    self._start_escape(-1.0 if gl < gr else 1.0, dist_m=0.15)
                    return
            if winner is None or path is None:
                # Exploration confirmed complete! Stop wheels BEFORE heavy optimization & segmentation (P0-12).
                self.bridge.stop()
                self._slam_op("optimize_and_rebuild")
                self.auto_segment_rooms()
                self._go_idle()
                area, n_rooms = self.slam.grid_2d.explored_area_m2(), len(self.slam.rooms)
                self._emit_event(
                    "learning_done",
                    f"Explorare completă! {area:.1f} m² mapați, {n_rooms} camere detectate.",
                    f"Exploration complete! {area:.1f} m² mapped, {n_rooms} {'room' if n_rooms == 1 else 'rooms'} found.",
                    extra={"area_m2": round(area, 1), "rooms": n_rooms},
                )
                self._save_if_unsaved()
                return

        self._explore_empty_passes = 0
        gx, gy = self.slam.grid_2d.world_to_grid(winner.centroid_xy[0], winner.centroid_xy[1])
        self._active_frontier_bucket = (gx // 7, gy // 7)
        self._active_frontier_initial_size = max(winner.size_cells, self._count_unknown_near_bucket(self._active_frontier_bucket))
        self._follow(path)
        self.nav_goal_label = f"Frontieră ({winner.centroid_xy[0]:.1f}, {winner.centroid_xy[1]:.1f})"

    def _step_path_follower(self, dt: float, slam_res: Dict[str, Any]) -> None:
        # P1-7: 1 Hz active navigation path revalidation (preventive only — does not burn hard-block replans!)
        if self.active_path and self._path_idx < len(self.active_path) and (self._ticks % 10 == 0):
            if not self._active_path_still_clear():
                new_path = self._plan_to(self.active_path[-1])
                if new_path is not None:
                    self._follow(new_path)
                    self._emit_event("replan", "Obstacol pe drum, am ales alt traseu.", "Something is in the way, taking another route.")

        arrived, blocked = self._follow_active_path(dt, slam_res)
        if arrived:
            self.bridge.stop()
            if self._next_patrol_room(after_block=False):
                return
            label, was_dock = self.nav_goal_label, self._nav_is_dock
            self._go_idle()
            if was_dock:
                handoff = self.bridge.handoff_to_native_dock()
                if handoff.get("supported"):
                    self._emit_event(
                        "dock_handoff", "Am ajuns lângă stație, trec la andocarea finală.",
                        "I'm next to the dock, starting the final docking.", extra=handoff,
                    )
                    return
            self._emit_event("arrived", f"Am ajuns la {label or 'destinație'}!", f"I've arrived at {label or 'the destination'}!")
        elif blocked:
            # Stamp close newly-observed ToF obstacle hits using consistent sensor model (P1-1!)
            if self.slam.last_projection is not None and self.slam.last_projection.obstacles_2d:
                close_obs = [(lx, ly) for lx, ly in self.slam.last_projection.obstacles_2d if math.hypot(lx, ly) < 0.75]
                if close_obs:
                    self.slam.grid_2d.integrate_scan(
                        self.slam.pose,
                        close_obs,
                        [],
                        occ_lo=self.slam._occ_lo,
                        min_hits=self.slam._min_hits,
                        sensor_offset_m=self.slam._sensor_offset_m,
                    )
            # Try bounded dynamic replan with consistent radius & margin (P1-6!)
            if self.active_path and self._nav_replans < 4:
                self._nav_replans += 1
                new_path = self._plan_to(self.active_path[-1])
                if new_path is not None:
                    self._follow(new_path)
                    # P0-7: Arm escape WITHOUT negating _escape_turn_dir (preserve shorter cliff escape if already armed)
                    if self._escape_ticks <= 0:
                        self._start_escape(self._escape_turn_dir, dist_m=0.12)
                    self._emit_event("replan", "Am dat de un obstacol, ocolesc.", "I ran into an obstacle, going around it.")
                    return
            if not self._next_patrol_room(after_block=True):
                self._finish_blocked()

    def _follow_active_path(self, dt: float, slam_res: Dict[str, Any]) -> Tuple[bool, bool]:
        """Straight-segment & pure-pursuit path tracker with grid side guard & cliff hazard stamping.

        Returns ``(arrived, blocked)``.
        """
        if not self.active_path or self._path_idx >= len(self.active_path):
            return True, False

        pose = self.slam.pose
        is_live = self.bridge.bridge_type == "live_loona"

        # P1-10: Active escape runs BEFORE cliff re-check so cliff never burns all 4 replans in 4 ticks!
        if self._run_escape_maneuver():
            return False, False

        # P1-10: Debounced cliff safety -> stop, stamp persistent cliff hazard line 0.32 m ahead, back up!
        # (Never while rotating in place: a turn cannot drive off an edge, and aborting it mid-way corrupts heading.)
        turning_now = self.bridge.has_imu_turns and (self.bridge.is_turning or self.bridge.imu_turn_settling)
        if (not turning_now) and slam_res.get("cliff_confirmed", slam_res.get("cliff")):
            self._cliff_events_on_route += 1
            self._stamp_edge_ahead()
            self._cliff_streak = 0
            if self._cliff_events_on_route >= 2:
                # Persistent stairs/drop even after backing off -> halt safely without risking a fall!
                self.bridge.stop()
                self._escape_ticks = 0
                self._escape_turning_phase = False
                self._nav_replans = 99
                return False, True
            self._start_escape(1.0, dist_m=0.15)
            if not self.bridge.has_imu_turns:
                self._escape_ticks = 4
                self.bridge.set_velocity(-0.16, 0.75)
            else:
                self.bridge.stop()
            return False, True

        # Wait cleanly for an active hardware-IMU turn + 2-tick crisp stationary scan to finish!
        # (Checked BEFORE the watchdog so the watchdog never aborts a turn half-way — live recording showed
        # aborted 90 deg turns stopping at 47-87 deg, each one injecting a large heading error.)
        if turning_now:
            return False, False

        # P0-11: Wall-clock progress watchdog (evaluated between turns; turning time still counts as no progress)
        now = time.time()
        if pose.distance_to(self._last_pose_progress) >= 0.10:
            self._last_pose_progress = pose.copy()
            self._progress_ts = now
            self._stuck_ticks = 0
            self._no_trans_checks = 0
        elif is_live and (now - self._progress_ts) >= 7.5:
            self._progress_ts = now
            _clr, gl, gr = self._corridor_clear_in_grid(pose)
            self._escape_turn_dir = -1.0 if gl < gr else 1.0
            self.bridge.stop()
            return False, True

        # P0-10: Advance waypoint cursor by BOTH radius AND segment projection so passed waypoints
        # are never chased backwards!
        advanced = False
        while self._path_idx < len(self.active_path) - 1:
            ax, ay = self.active_path[self._path_idx - 1]
            bx, by = self.active_path[self._path_idx]
            seg_dx = bx - ax
            seg_dy = by - ay
            seg_len2 = seg_dx * seg_dx + seg_dy * seg_dy
            seg_len = math.sqrt(seg_len2)
            dist_b = math.hypot(bx - pose.x, by - pose.y)
            passed_proj = (
                seg_len > 0.05
                and ((pose.x - ax) * seg_dx + (pose.y - ay) * seg_dy) >= (seg_len2 - 0.08 * seg_len)
                and dist_b < 0.45
            )
            wp_r = 0.22 if self.bridge.has_imu_turns else 0.20
            if dist_b < wp_r or passed_proj:
                self._path_idx += 1
                advanced = True
            else:
                break
        if advanced:
            self._wp_stall_ticks = 0
        else:
            self._wp_stall_ticks += 1

        tx, ty = self.active_path[self._path_idx]
        dist = math.hypot(tx - pose.x, ty - pose.y)
        is_final = self._path_idx == len(self.active_path) - 1
        arrive_thresh = (
            0.35
            if (self._nav_is_dock and is_final)
            else (0.26 if (self.mode == "learning_auto" and self.bridge.has_imu_turns) else 0.22)
        )
        if is_final and dist < arrive_thresh:
            return True, False

        # Stall / waypoint watchdog
        if self._stall_ticks >= (4 if is_live else 9):
            self._stall_ticks = 0
            if is_live:
                self.bridge.stop()
                _clr, gl, gr = self._corridor_clear_in_grid(pose)
                self._escape_turn_dir = -1.0 if gl < gr else 1.0
                self._emit_event("stall", "M-am agățat de ceva, dau înapoi și ocolesc.", "I got caught on something, backing up and going around.")
            return False, True
        if self._wp_stall_ticks >= (55 if is_live else 60):
            return False, True
        if not is_live and self._ticks % 20 == 0:
            moved_xy = pose.distance_to(self._last_pose_progress)
            turned = abs(angle_diff(pose.theta, self._last_pose_progress.theta))
            if moved_xy < 0.05 and turned < 0.15:
                self._stuck_ticks += 1
            else:
                self._stuck_ticks = 0
            if moved_xy < 0.07:
                self._no_trans_checks += 1
            else:
                self._no_trans_checks = 0
                self._last_pose_progress = pose.copy()
            if self._stuck_ticks >= 3 or self._no_trans_checks >= 5:
                return False, True

        # Compute aim target (0.60 m lookahead along straight segment on IMU hardware — P0-10!)
        ax, ay = self.active_path[self._path_idx - 1]
        seg_dx = tx - ax
        seg_dy = ty - ay
        seg_len = math.hypot(seg_dx, seg_dy)
        cte = 0.0
        aim_x, aim_y = tx, ty
        if self.bridge.has_imu_turns and seg_len > 0.15:
            ux, uy = seg_dx / seg_len, seg_dy / seg_len
            along = (pose.x - ax) * ux + (pose.y - ay) * uy
            cte = abs((pose.x - ax) * (-uy) + (pose.y - ay) * ux)
            look_along = min(seg_len, max(0.0, along) + 0.65)
            aim_x = ax + ux * look_along
            aim_y = ay + uy * look_along

        desired_th = math.atan2(aim_y - pose.y, aim_x - pose.x)
        err_th = angle_diff(desired_th, pose.theta)

        # P0-11: Grid-based swept corridor + front ToF guard — replan IMMEDIATELY on block (NO +35/-35 ping-pong!)
        min_front = float(slam_res.get("min_front_m", 3.0))
        if is_live:
            corridor_ok, gl, gr = self._corridor_clear_in_grid(pose, half_width_m=0.16, length_m=0.42)
            turn_dir = -1.0 if gl < gr else 1.0
            if min_front < 0.34 and abs(err_th) < 0.85:
                self.bridge.stop()
                self._escape_turn_dir = turn_dir
                # Stamp obstacle & trigger immediate replan/escape instead of ping-ponging +/-35 deg!
                return False, True
            if (not corridor_ok) and min_front < 0.50 and abs(err_th) < 0.70:
                self.bridge.stop()
                self._escape_turn_dir = turn_dir
                return False, True

            if self.bridge.has_imu_turns:
                # P0-10: Turn ONCE at corners (> 22 deg), or re-aim mid-segment ONLY if cross-track > 0.11 m!
                need_turn = abs(err_th) > math.radians(22.0) or (cte > 0.11 and abs(err_th) > math.radians(12.0))
                if need_turn:
                    self.bridge.stop()
                    step_deg = clamp(math.degrees(err_th), -90.0, 90.0)
                    if abs(step_deg) >= 12.0:
                        self.bridge.request_imu_turn(step_deg)
                    return False, False
                v = 0.26 if min_front >= 0.70 else 0.18
                self.bridge.set_velocity(v, 0.0)
                return False, False

            # Fallback Mode 1000 Turn-Then-Drive
            if self._turn_in_place_mode:
                if abs(err_th) < 0.11:
                    self._turn_in_place_mode = False
            else:
                if abs(err_th) > 0.24:
                    self._turn_in_place_mode = True
            if self._turn_in_place_mode:
                v = 0.0
                w = 0.85 if err_th >= 0 else -0.85
            else:
                v = 0.22 if min_front >= 0.65 else 0.16
                w = 0.0
            self.bridge.set_velocity(v, w)
            return False, False

        if min_front < 0.22 and abs(err_th) < 0.7:
            self._stuck_ticks += 1
            # Back off slightly and turn away
            self.bridge.set_velocity(-0.08, 1.0 if err_th >= 0 else -1.0)
            if self._stuck_ticks >= 6:
                return False, True
            return False, False

        # Pure-pursuit differential-drive velocity law (calmly 0.85x gentler in dark rooms for extra ToF margin)
        is_dark = self._last_obs is not None and self._last_obs.lighting_condition == "dark"
        speed_scale = 0.85 if is_dark else 1.0
        if abs(err_th) > 0.55:
            # Rotate cleanly in place first when heading error is large
            v = 0.0
            w = clamp(1.8 * err_th, -1.45, 1.45)
        else:
            v = clamp(min(0.42, 0.16 + 0.55 * dist) * math.cos(err_th) * speed_scale, 0.08, 0.42 * speed_scale)
            if min_front < 0.45:
                v = min(v, 0.18)
            w = clamp(2.1 * err_th, -1.35, 1.35)

        self.bridge.set_velocity(v, w)
        return False, False

    # ---------------- Chat Entrypoint ----------------

    def chat_send(self, message: str, lang: str = "ro") -> Dict[str, Any]:
        with self._lock:
            res = self.chat.handle_message(message, lang=lang)
            self._remember_chat(message, res)
            return res

    def _remember_chat(self, message: str, res: Dict[str, Any]) -> None:
        now = round(time.time(), 2)
        self.chat_history.append({"ts": now, "role": "user", "text": message})
        self.chat_history.append({"ts": now, "role": "loona", "text": res["reply"], "intent": res["intent"]})

    def chat_try_handle(self, message: str, lang: str = "ro") -> Optional[Dict[str, Any]]:
        """Non-intrusive spatial intent interceptor for main Loona AI chat.

        Returns handled spatial response dict only for explicit spatial commands
        (does not hijack generic 'stop' when spatial mode is idle).
        """
        with self._lock:
            # Avoid hijacking generic 'stop/opreste' when spatial navigation isn't active
            from .spatial_chat import normalize_text
            norm = normalize_text(message)
            if self.mode == "idle" and any(w in norm.split() for w in ("stop", "opreste", "pauza", "pause", "anuleaza", "cancel")):
                if not any(k in norm for k in ("harta", "explorare", "navig", "patrul", "invat", "camera")):
                    return None
            res = self.chat.handle_message(message, lang=lang)
            if not res.get("handled"):
                return None
            self._remember_chat(message, res)
            return res

    # ---------------- Snapshots for API & 2D/3D UI ----------------

    def get_summary(self) -> Dict[str, Any]:
        with self._lock:
            cur_r = self.slam.current_room()
            obs = self._last_obs
            lighting = obs.lighting_condition if obs is not None else "good"
            vis_q = float(obs.visual_quality) if obs is not None else 1.0
            sensor_only = (vis_q < 0.25) or self.slam.relocalizer.sensor_only_mode
            return {
                "map_id": self.slam.map_id,
                "map_name": self.slam.map_name,
                "mode": self.mode,
                "mapping_active": self._mapping_active,
                "pose": self.slam.pose.to_dict(),
                "localization_confidence": round(self.slam.localization_confidence, 3),
                "relocalizing": self.slam.relocalizer.active,
                "pose_trusted": self._pose_trusted,
                "paused": (
                    {"reason": self._paused["reason"], "resume_in_s": round(max(0.0, self._paused["until"] - time.time()), 1)}
                    if self._paused is not None else None
                ),
                "unsaved": bool(
                    self.slam.keyframes and (self._map_dirty or len(self.slam.keyframes) != self._saved_kf_count)
                ),
                "lighting_condition": lighting,
                "visual_quality": round(vis_q, 3),
                "sensor_only_mode": sensor_only,
                "tof_source": obs.tof_source if obs is not None else "none",
                "current_room": cur_r.to_dict() if cur_r else None,
                "nav_goal_label": self.nav_goal_label,
                "stats": self.slam.grid_2d.stats(),
                "slam": {
                    "keyframes": len(self.slam.keyframes),
                    "edges": len(self.slam.edges),
                    "loop_closures": self.slam.loop_closures,
                    "session_id": self.slam.session_id,
                    "voxels_3d": len(self.slam.voxels_3d.voxels),
                    "last_opt": self.slam.last_opt_stats,
                },
                "rooms": [r.to_dict() for r in self.slam.rooms.values()],
                "landmarks": [lm.to_dict() for lm in self.slam.landmarks],
                "no_go_zones": [z.to_dict() for z in self.slam.no_go_zones],
                "dividers": [d.to_dict() for d in self.slam.dividers],
                "calibration": self.calibration.to_dict(),
                "auto_calibration": self.auto_calib.summary() if self.auto_calib is not None else {"auto_calibrated": False},
                "tof_odom": {
                    "valid_rot": self.slam.last_tof_odom.valid_rot,
                    "valid_trans": self.slam.last_tof_odom.valid_trans,
                    "stalled": self.slam.last_tof_odom.stalled,
                    "residual_m": self.slam.last_tof_odom.residual_m,
                },
                "bridge": self.bridge.info(),
                "sim_speed": self.sim_speed,
                "slam_options": self.get_slam_options(),
                "objects": [
                    {"label": o.label, "x": round(o.x, 2), "y": round(o.y, 2)} for o in self.slam.objects.objects
                ] if self.slam.use_objects else [],
            }

    def get_full_ui_state(self, include_3d: bool = True) -> Dict[str, Any]:
        with self._lock:
            is_live = self.bridge.bridge_type == "live_loona"
            base = self.get_summary()
            base["grid_2d"] = self.slam.grid_2d.export_dense(pad=2, despeckle=is_live)
            base["room_grid"] = export_room_grid_rle(self.slam.grid_2d, self.slam.room_cell_map, pad=2)
            base["active_path"] = [[round(x, 3), round(y, 3)] for x, y in self.active_path]
            base["trajectory"] = [[x, y] for x, y in self.slam.trajectory[-250:]]
            base["frontiers"] = [f.to_dict() for f in self._frontiers[:12]]
            if self.slam.relocalizer.active:
                base["particles"] = [
                    [round(x, 3), round(y, 3), round(th, 2)]
                    for x, y, th, _w in self.slam.relocalizer.particles[:80]
                ]
            else:
                base["particles"] = []
            if self._last_obs is not None:
                base["tof_8x8_mm"] = list(self._last_obs.tof.distances_mm)
                base["battery"] = self._last_obs.battery
            else:
                base["tof_8x8_mm"] = [4000] * 64
                base["battery"] = 100
            if self.slam.last_projection is not None:
                p = self.slam.pose
                base["live_rays_world"] = [
                    [round(wx, 3), round(wy, 3)]
                    for wx, wy in (p.transform_point_2d(lx, ly) for lx, ly in self.slam.last_projection.obstacles_2d)
                ]
            else:
                base["live_rays_world"] = []
            if include_3d:
                # P1-13: Filter 3D voxels against confirmed despeckled 2D walls so cleared rooms never keep ghost clouds!
                valid_occ = self.slam.grid_2d.despeckled_occ_cells() if is_live else None
                base["voxels_3d_points"] = self.slam.voxels_3d.export_list(
                    min_hits=2 if is_live else 1,
                    max_points=4500,
                    valid_occ_2d=valid_occ,
                    grid_res=self.slam.grid_2d.resolution,
                )
            base["events"] = list(self.events)[-15:]
            base["chat_history"] = list(self.chat_history)[-30:]
            base["saved_maps"] = self.list_saved_maps()
            base["recording"] = self.recorder.status()
            return base
