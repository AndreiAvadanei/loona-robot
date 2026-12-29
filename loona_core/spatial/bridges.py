"""Robot bridge contract and the 3D apartment simulator.

The bridge to the real robot is ``intent.native_spatial_bridge.NativeHalBridge``. Every bridge implements the
same ``RobotBridge`` interface:
  - ``step_physics(dt)`` / ``set_velocity(v_mps, w_radps)`` / ``stop()``
  - ``read_observation() -> SensorObservation`` (8x8 ToF + odometry + visual descriptor)
  - ``info() -> dict``

Zero third-party dependencies (pure Python 3.8+ stdlib).
"""
from __future__ import annotations

import math
import random
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from .models import Pose2D, SensorObservation, ToFFrame, clamp, wrap_angle
from .odometry import MotionCalibration, OdometryFuser
from .tof_3d import TOF_BASE_HEIGHT_M, TOF_FORWARD_OFFSET_M, TOF_FOV_DEG, TOF_MAX_RANGE_M
from .vision_desc import DARK_NEUTRAL_RGB


@dataclass
class Box3D:
    """Axis-aligned 3D obstacle box (wall or furniture) in world meters."""

    x1: float
    y1: float
    z1: float
    x2: float
    y2: float
    z2: float
    rgb: Tuple[int, int, int] = (130, 165, 200)
    label: str = "wall"


def _ray_aabb_distance(
    ox: float, oy: float, oz: float,
    dx: float, dy: float, dz: float,
    box: Box3D,
    max_t: float,
) -> Optional[float]:
    """Slab ray-AABB intersection returning closest positive t <= max_t or None."""
    tmin = 0.0
    tmax = max_t

    if abs(dx) < 1e-9:
        if ox < box.x1 or ox > box.x2:
            return None
    else:
        inv = 1.0 / dx
        t1 = (box.x1 - ox) * inv
        t2 = (box.x2 - ox) * inv
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > tmin:
            tmin = t1
        if t2 < tmax:
            tmax = t2
        if tmin > tmax:
            return None

    if abs(dy) < 1e-9:
        if oy < box.y1 or oy > box.y2:
            return None
    else:
        inv = 1.0 / dy
        t1 = (box.y1 - oy) * inv
        t2 = (box.y2 - oy) * inv
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > tmin:
            tmin = t1
        if t2 < tmax:
            tmax = t2
        if tmin > tmax:
            return None

    if abs(dz) < 1e-9:
        if oz < box.z1 or oz > box.z2:
            return None
    else:
        inv = 1.0 / dz
        t1 = (box.z1 - oz) * inv
        t2 = (box.z2 - oz) * inv
        if t1 > t2:
            t1, t2 = t2, t1
        if t1 > tmin:
            tmin = t1
        if t2 < tmax:
            tmax = t2
        if tmin > tmax:
            return None

    if tmin > 0.02:
        return tmin
    return None


def build_default_apartment_3d() -> Tuple[List[Box3D], Dict[str, Tuple[float, float, float, float, Tuple[int, int, int]]], Tuple[float, float]]:
    """Build a realistic 5-room 3D apartment (7.8m x 6.2m) with doorways, furniture & charging dock.

    Layout (meters):
      - Sufragerie (Living Room): x in [0.0, 3.6], y in [0.0, 3.2]
      - Hol (Hallway):            x in [3.6, 5.0], y in [0.0, 6.2]
      - Bucatarie (Kitchen):      x in [5.0, 7.8], y in [0.0, 3.0]
      - Dormitor (Bedroom):       x in [0.0, 3.6], y in [3.2, 6.2]
      - Birou (Office):           x in [5.0, 7.8], y in [3.0, 6.2]
    All doorways are 0.90 m wide so Loona (~0.24 m) passes smoothly!
    """
    t = 0.10  # wall thickness
    wh = 1.35  # rendered wall height (meters)
    wall_c = (145, 165, 195)
    boxes: List[Box3D] = [
        # Outer perimeter walls
        Box3D(0.0, -t, 0.0, 7.8, 0.0, wh, wall_c, "wall"),
        Box3D(0.0, 6.2, 0.0, 7.8, 6.2 + t, wh, wall_c, "wall"),
        Box3D(-t, 0.0, 0.0, 0.0, 6.2, wh, wall_c, "wall"),
        Box3D(7.8, 0.0, 0.0, 7.8 + t, 6.2, wh, wall_c, "wall"),

        # Wall between Sufragerie (bottom-left) & Dormitor (top-left) at y = 3.2
        Box3D(0.0, 3.15, 0.0, 3.65, 3.25, wh, wall_c, "wall"),

        # Wall between Sufragerie & Hol at x = 3.6 (doorway y in [1.15, 2.05])
        Box3D(3.55, 0.0, 0.0, 3.65, 1.15, wh, wall_c, "wall"),
        Box3D(3.55, 2.05, 0.0, 3.65, 3.25, wh, wall_c, "wall"),

        # Wall between Dormitor & Hol at x = 3.6 (doorway y in [4.25, 5.15])
        Box3D(3.55, 3.25, 0.0, 3.65, 4.25, wh, wall_c, "wall"),
        Box3D(3.55, 5.15, 0.0, 3.65, 6.20, wh, wall_c, "wall"),

        # Wall between Hol & Bucatarie at x = 5.0 (doorway y in [1.10, 2.00])
        Box3D(4.95, 0.0, 0.0, 5.05, 1.10, wh, wall_c, "wall"),
        Box3D(4.95, 2.00, 0.0, 5.05, 3.05, wh, wall_c, "wall"),

        # Wall between Bucatarie & Birou at y = 3.0
        Box3D(5.00, 2.95, 0.0, 7.80, 3.05, wh, wall_c, "wall"),

        # Wall between Hol & Birou at x = 5.0 (doorway y in [4.15, 5.05])
        Box3D(4.95, 3.05, 0.0, 5.05, 4.15, wh, wall_c, "wall"),
        Box3D(4.95, 5.05, 0.0, 5.05, 6.20, wh, wall_c, "wall"),

        # --- Realistic 3D Furniture (different heights & colors!) ---
        # Sufragerie: Sofa along left wall + Coffee Table + TV console
        Box3D(0.15, 1.10, 0.0, 0.90, 2.65, 0.78, (88, 130, 195), "canapea"),
        Box3D(1.55, 1.45, 0.0, 2.30, 2.10, 0.42, (195, 150, 100), "masuta"),
        Box3D(2.85, 0.15, 0.0, 3.40, 0.65, 0.55, (110, 120, 140), "comoda_tv"),

        # Bucatarie: Kitchen counter along right wall + Dining island
        Box3D(7.10, 0.15, 0.0, 7.72, 2.75, 0.90, (70, 190, 150), "blat_bucatarie"),
        Box3D(5.75, 0.85, 0.0, 6.45, 1.85, 0.74, (220, 175, 115), "masa_bucatarie"),

        # Dormitor: Bed + Wardrobe + Nightstand
        Box3D(0.20, 4.15, 0.0, 1.85, 5.85, 0.55, (165, 125, 225), "pat"),
        Box3D(0.20, 3.35, 0.0, 0.72, 3.85, 0.48, (180, 145, 110), "noptiera"),
        Box3D(2.75, 5.55, 0.0, 3.45, 6.10, 1.25, (135, 115, 165), "dulap"),

        # Birou: Desk + Bookshelf
        Box3D(6.85, 3.60, 0.0, 7.65, 5.30, 0.75, (235, 180, 75), "birou"),
        Box3D(5.35, 5.55, 0.0, 6.45, 6.08, 1.20, (195, 140, 85), "biblioteca"),
    ]

    room_zones = {
        "Sufragerie": (0.0, 0.0, 3.6, 3.2, (88, 165, 235)),
        "Hol": (3.6, 0.0, 5.0, 6.2, (230, 125, 155)),
        "Bucătărie": (5.0, 0.0, 7.8, 3.0, (75, 205, 155)),
        "Dormitor": (0.0, 3.2, 3.6, 6.2, (165, 130, 235)),
        "Birou": (5.0, 3.0, 7.8, 6.2, (240, 185, 80)),
    }
    dock_xy = (0.35, 0.35)
    return boxes, room_zones, dock_xy


# Precompute 8x8 ray offsets (matching tof_3d.py exactly!)
_HALF_TAN = math.tan(math.radians(TOF_FOV_DEG * 0.5))
_SIM_UV: List[Tuple[float, float]] = [
    ((3.5 - c) / 4.0 * _HALF_TAN, (3.5 - r) / 4.0 * _HALF_TAN)
    for r in range(8)
    for c in range(8)
]


class RobotBridge:
    """Abstract robot interface implemented by Simulator and Live Loona Bridge."""

    bridge_type: str = "base"

    def set_velocity(self, v_mps: float, w_radps: float) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        self.set_velocity(0.0, 0.0)

    def acquire_control(self, reason: str = "spatial") -> Dict[str, Any]:
        """Acquire exclusive motion control over the robot (e.g. preempt MII_app)."""
        return {"ok": True, "bridge_type": self.bridge_type, "mode_verified": True}

    def release_control(self, return_autonomous: bool = False) -> Dict[str, Any]:
        """Brake wheels and optionally hand control back to MII_app autonomous mode."""
        self.stop()
        return {"ok": True, "bridge_type": self.bridge_type, "released": bool(return_autonomous)}

    def handoff_to_native_dock(self) -> Dict[str, Any]:
        """Release LAN remote control on final dock approach and trigger native IR docking."""
        self.stop()
        return {"ok": False, "supported": False, "bridge_type": self.bridge_type}

    @property
    def has_imu_turns(self) -> bool:
        """True when bridge supports closed-loop hardware-IMU discrete turns (mode 3000 :9679)."""
        return False

    @property
    def is_turning(self) -> bool:
        """True while a discrete hardware-IMU turn is actively rotating (suppress blurry mapping)."""
        return False

    @property
    def imu_turn_settling(self) -> bool:
        """True during the 2-tick stationary capture window immediately after an IMU turn finishes."""
        return False

    def request_imu_turn(self, angle_deg_ccw: float) -> bool:
        """Start a discrete hardware-IMU turn (+CCW left, -CW right) if supported."""
        return False

    def consume_imu_turn_stalled(self) -> bool:
        """Return and clear whether the last completed IMU turn was physically blocked/stalled."""
        return False

    @property
    def last_turn_end_ts(self) -> float:
        """Wall-clock timestamp of the most recently completed discrete IMU turn."""
        return 0.0

    def consume_imu_turn_not_executed(self) -> bool:
        """Return and clear whether the last requested IMU turn was never executed by the hardware."""
        return False

    def consume_completed_turn(self) -> Optional[Dict[str, Any]]:
        """Return and clear metadata + mid-turn ToF buffer for the last completed IMU turn."""
        return None

    def watch_objects(self, interval_s: float) -> None:
        """How often to look for furniture in the camera picture; 0 switches it off."""

    def consume_object_sightings(self) -> List[Tuple[Pose2D, List[Tuple[str, float, float, float]]]]:
        """Furniture recognised since the last call: ``(odometry pose of the picture, [(class, confidence, bearing, width)])``."""
        return []

    def record_confirmed_turn_track(self, sign: float, arc_m: float, true_dth_rad: float) -> None:
        """Update learned per-direction effective track width from a ToF-confirmed rotation."""
        pass

    def consume_interrupt(self) -> str:
        """Return and clear why the robot's own safety layer took the wheels away ("touch", "edge_cliff", ...)."""
        return ""

    def close(self) -> None:
        pass

    def step_physics(self, dt: float) -> None:
        pass

    def read_observation(self) -> SensorObservation:
        raise NotImplementedError

    def info(self) -> Dict[str, Any]:
        return {"bridge_type": self.bridge_type}


class SimulatedLoonaBridge(RobotBridge):
    """High-fidelity 3D multi-room apartment physics + VL53L5CX 8x8 ToF simulator."""

    bridge_type = "simulator"

    def __init__(
        self,
        start_pose: Optional[Pose2D] = None,
        odom_drift_xy: float = 0.015,
        odom_drift_theta: float = 0.02,
        tof_noise_mm: float = 12.0,
        seed: int = 1337,
        open_loop_odom: bool = False,
        true_linear_gain: float = 1.0,
        true_angular_gain: float = 1.0,
        calibration: Optional[MotionCalibration] = None,
    ) -> None:
        self.boxes, self.room_zones, self.dock_xy = build_default_apartment_3d()
        self.true_pose: Pose2D = start_pose.copy() if start_pose else Pose2D(0.95, 0.65, 0.0)
        self.odom_pose: Pose2D = self.true_pose.copy()
        self.open_loop_odom: bool = bool(open_loop_odom)
        self.true_linear_gain: float = float(true_linear_gain)
        self.true_angular_gain: float = float(true_angular_gain)
        self.force_stall: bool = False
        self.odom: Optional[OdometryFuser] = (
            OdometryFuser(calibration=calibration or MotionCalibration()) if self.open_loop_odom else None
        )
        if self.odom is not None:
            self.odom.reset(self.true_pose)
        self.robot_radius_m: float = 0.12
        self.v_cmd: float = 0.0
        self.w_cmd: float = 0.0
        self.odom_drift_xy = float(odom_drift_xy)
        self.odom_drift_theta = float(odom_drift_theta)
        self.tof_noise_mm = float(tof_noise_mm)
        self.battery: int = 92
        self._rng = random.Random(seed)
        self._sim_time: float = time.time()
        self._pending_pickup: bool = False
        self.lighting_mode: str = "good"  # "good" | "dim" | "dark" | "overexposed"
        self.dock_handoff_count: int = 0
        self._docked_native: bool = False

    def reset(self, start_pose: Optional[Pose2D] = None) -> None:
        self.true_pose = start_pose.copy() if start_pose else Pose2D(0.95, 0.65, 0.0)
        self.odom_pose = self.true_pose.copy()
        if self.odom is not None:
            self.odom.reset(self.true_pose)
        self.v_cmd = 0.0
        self.w_cmd = 0.0
        self._pending_pickup = False
        self._docked_native = False

    def set_lighting(self, mode: str) -> str:
        """Simulate daytime ('good'), early morning/hallway ('dim'), night ('dark'), or glare ('overexposed')."""
        m = str(mode or "good").strip().lower()
        if m not in ("good", "dim", "dark", "overexposed"):
            m = "good"
        self.lighting_mode = m
        return m

    def handoff_to_native_dock(self) -> Dict[str, Any]:
        """Simulate MII_app native IR GoToCharge pin-alignment on the final ~45 cm."""
        self.stop()
        self.dock_handoff_count += 1
        dx = self.dock_xy[0] - self.true_pose.x
        dy = self.dock_xy[1] - self.true_pose.y
        dist = math.hypot(dx, dy)
        if dist <= 0.65:
            # Native IR docking pulls Loona gently onto the charging contacts
            self.true_pose = Pose2D(self.dock_xy[0], self.dock_xy[1], self.true_pose.theta)
            self._docked_native = True
            return {"ok": True, "supported": True, "intent": "GoToCharge", "docked": True, "dist_before_m": round(dist, 3)}
        return {"ok": True, "supported": True, "intent": "GoToCharge", "docked": False, "dist_before_m": round(dist, 3)}

    def teleport_true_pose(self, pose: Pose2D, reset_odom: bool = True, signal_pickup: bool = False) -> None:
        """Simulate picking Loona up and placing her at a new location (for additive / kidnap tests)."""
        self.true_pose = pose.copy()
        if reset_odom:
            self.odom_pose = Pose2D(0.0, 0.0, 0.0)
        self.v_cmd = 0.0
        self.w_cmd = 0.0
        self._pending_pickup = signal_pickup

    def trigger_pickup(self) -> None:
        """Flag a simulated physical pickup event so SLAM automatically starts relocalization."""
        self._pending_pickup = True

    def set_velocity(self, v_mps: float, w_radps: float) -> None:
        self.v_cmd = clamp(float(v_mps), -0.45, 0.55)
        self.w_cmd = clamp(float(w_radps), -1.8, 1.8)

    def _collides(self, x: float, y: float) -> bool:
        r = self.robot_radius_m
        for b in self.boxes:
            if b.z1 > 0.34:
                continue  # high overhang Loona can drive under
            cx = clamp(x, b.x1, b.x2)
            cy = clamp(y, b.y1, b.y2)
            if (x - cx) ** 2 + (y - cy) ** 2 < r * r:
                return True
        return False

    def step_physics(self, dt: float) -> None:
        dt = clamp(float(dt), 0.01, 0.25)
        self._sim_time += dt

        if self.open_loop_odom and self.odom is not None:
            # Realistic uncalibrated-floor physics: motors ramp + slip by true_linear/angular_gain!
            self.odom_pose = self.odom.update(dt, self.v_cmd, self.w_cmd)
            raw_ds, raw_dth = self.odom.last_raw_delta
            if self.force_stall:
                ds, dth = 0.0, 0.0
            else:
                boost = clamp(self.odom.calib.speed_boost, 0.8, 1.45)
                ds = raw_ds * self.true_linear_gain * boost
                dth = raw_dth * self.true_angular_gain * boost
            mid_th = self.true_pose.theta + 0.5 * dth
            nx = self.true_pose.x + ds * math.cos(mid_th)
            ny = self.true_pose.y + ds * math.sin(mid_th)
            nth = wrap_angle(self.true_pose.theta + dth)
            if not self._collides(nx, ny):
                self.true_pose = Pose2D(nx, ny, nth)
            else:
                self.true_pose = Pose2D(self.true_pose.x, self.true_pose.y, nth)
            return

        ds = self.v_cmd * dt
        dth = self.w_cmd * dt

        # True motion with collision slide prevention
        mid_th = self.true_pose.theta + 0.5 * dth
        nx = self.true_pose.x + ds * math.cos(mid_th)
        ny = self.true_pose.y + ds * math.sin(mid_th)
        nth = wrap_angle(self.true_pose.theta + dth)

        actual_ds = ds
        if not self._collides(nx, ny):
            self.true_pose = Pose2D(nx, ny, nth)
        else:
            # Blocked by wall/furniture: only rotation succeeds
            actual_ds = 0.0
            self.true_pose = Pose2D(self.true_pose.x, self.true_pose.y, nth)

        # Simulated noisy wheel + IMU odometry (real drift!)
        slip_s = actual_ds * (1.0 + self._rng.gauss(0.0, self.odom_drift_xy))
        slip_th = dth * (1.0 + self._rng.gauss(0.0, self.odom_drift_theta)) + (
            abs(actual_ds) * self._rng.gauss(0.0, 0.025)
        )
        self.odom_pose = self.odom_pose.compose(Pose2D(slip_s, 0.0, slip_th))

    def true_room_name(self) -> str:
        x, y = self.true_pose.x, self.true_pose.y
        for name, (x1, y1, x2, y2, _rgb) in self.room_zones.items():
            if x1 <= x <= x2 and y1 <= y <= y2:
                return name
        return "Necunoscut"

    def _current_room_rgb(self) -> Tuple[int, int, int]:
        x, y = self.true_pose.x, self.true_pose.y
        for _name, (x1, y1, x2, y2, rgb) in self.room_zones.items():
            if x1 <= x <= x2 and y1 <= y <= y2:
                return rgb
        return (140, 170, 210)

    def _cast_tof_and_visual(self) -> Tuple[ToFFrame, List[float], Tuple[int, int, int], List[str]]:
        p = self.true_pose
        c = math.cos(p.theta)
        s = math.sin(p.theta)
        ox = p.x + c * TOF_FORWARD_OFFSET_M
        oy = p.y + s * TOF_FORWARD_OFFSET_M
        oz = TOF_BASE_HEIGHT_M

        eff_pitch = math.radians(3.0)
        cp = math.cos(eff_pitch)
        sp = math.sin(eff_pitch)

        dists_mm: List[int] = [4000] * 64
        statuses: List[int] = [5] * 64
        r_acc, g_acc, b_acc, c_cnt = 0, 0, 0, 0
        seen_labels: Dict[str, int] = {}

        # Build 24-dim visual appearance fingerprint:
        # 8 directional range profile bins + 8 spatial color/room signatures + 8 elevation/landmark bins
        col_ranges = [TOF_MAX_RANGE_M] * 8
        col_heights = [0.0] * 8

        for idx in range(64):
            u, v = _SIM_UV[idx]
            inv_l = 1.0 / math.sqrt(1.0 + u * u + v * v)
            sx = inv_l
            sy = u * inv_l
            sz = v * inv_l

            # Pitch rotation in robot frame
            rx = cp * sx - sp * sz
            ry = sy
            rz = sp * sx + cp * sz

            # Transform ray into world frame
            wx = c * rx - s * ry
            wy = s * rx + c * ry
            wz = rz

            best_t = TOF_MAX_RANGE_M
            hit_rgb: Optional[Tuple[int, int, int]] = None
            hit_label: Optional[str] = None

            # Floor plane intersection z = 0
            if wz < -1e-4:
                t_floor = -oz / wz
                if 0.04 < t_floor < best_t:
                    best_t = t_floor

            for box in self.boxes:
                t_hit = _ray_aabb_distance(ox, oy, oz, wx, wy, wz, box, best_t)
                if t_hit is not None and t_hit < best_t:
                    best_t = t_hit
                    hit_rgb = box.rgb
                    hit_label = box.label

            if best_t < TOF_MAX_RANGE_M - 0.01:
                noisy_mm = int(round(best_t * 1000.0 + self._rng.gauss(0.0, self.tof_noise_mm)))
                dists_mm[idx] = max(50, noisy_mm)
                col = idx % 8
                if best_t < col_ranges[col]:
                    col_ranges[col] = best_t
                hz = oz + wz * best_t
                if hz > col_heights[col]:
                    col_heights[col] = hz
                if hit_rgb is not None:
                    r_acc += hit_rgb[0]
                    g_acc += hit_rgb[1]
                    b_acc += hit_rgb[2]
                    c_cnt += 1
                if hit_label and hit_label != "wall":
                    seen_labels[hit_label] = seen_labels.get(hit_label, 0) + 1
            else:
                dists_mm[idx] = 4000

        room_rgb = self._current_room_rgb()
        if c_cnt > 0:
            dom_rgb = (
                int(0.55 * (r_acc / c_cnt) + 0.45 * room_rgb[0]),
                int(0.55 * (g_acc / c_cnt) + 0.45 * room_rgb[1]),
                int(0.55 * (b_acc / c_cnt) + 0.45 * room_rgb[2]),
            )
        else:
            dom_rgb = room_rgb

        # Construct smooth spatially-discriminative 24-dim visual descriptor (like a compact
        # SuperPoint/NetVLAD room appearance embedding that genuinely distinguishes rooms & views!)
        desc: List[float] = []
        # 8 dims: normalized depth profile across horizontal FOV
        for r_val in col_ranges:
            desc.append(r_val / TOF_MAX_RANGE_M)
        # 8 dims: elevation profile across horizontal FOV
        for h_val in col_heights:
            desc.append(min(1.0, h_val / 1.4))
        # 8 dims: smooth visual appearance harmonics tied to actual visible room + wall/decor textures
        # (simulates real camera seeing unique wallpaper/furniture/window lighting per room & heading!)
        vx = p.x + 1.1 * c
        vy = p.y + 1.1 * s
        desc.extend([
            dom_rgb[0] / 255.0,
            dom_rgb[1] / 255.0,
            dom_rgb[2] / 255.0,
            0.5 + 0.5 * math.sin(vx * 0.95 + 0.3),
            0.5 + 0.5 * math.cos(vy * 0.95 - 0.4),
            0.5 + 0.5 * math.sin((vx + vy) * 0.7),
            0.5 + 0.5 * math.cos((vx - vy) * 0.7),
            min(1.0, len(seen_labels) * 0.35 + 0.15),
        ])
        # L2-normalize
        norm = math.sqrt(sum(v * v for v in desc)) or 1.0
        desc = [v / norm for v in desc]

        hints = sorted(seen_labels.keys(), key=lambda k: seen_labels[k], reverse=True)
        tof = ToFFrame(distances_mm=dists_mm, statuses=statuses, timestamp=self._sim_time)
        return tof, desc, dom_rgb, hints

    def read_observation(self) -> SensorObservation:
        tof, desc, dom_rgb, hints = self._cast_tof_and_visual()
        # Check if charging dock is inside Loona's 45-deg forward camera FOV within 2.0 m
        dx = self.dock_xy[0] - self.true_pose.x
        dy = self.dock_xy[1] - self.true_pose.y
        dist_dock = math.hypot(dx, dy)
        c = math.cos(-self.true_pose.theta)
        s = math.sin(-self.true_pose.theta)
        rel_x = c * dx - s * dy
        rel_y = s * dx + c * dy
        dock_vis = (0.12 < rel_x < 2.0) and (abs(math.atan2(rel_y, rel_x)) < math.radians(24.0))

        picked = self._pending_pickup
        self._pending_pickup = False

        # Apply simulated ambient lighting degradation while keeping active 940 nm IR ToF 100% crisp!
        lmode = self.lighting_mode
        if lmode == "dark":
            vis_desc: List[float] = []
            vis_q = 0.06
            obs_rgb = DARK_NEUTRAL_RGB
            dock_vis = False  # RGB camera cannot see dock in pitch black; saved map + IR dock handoff handle it
        elif lmode == "overexposed":
            vis_desc = []
            vis_q = 0.14
            obs_rgb = DARK_NEUTRAL_RGB
            dock_vis = False
        elif lmode == "dim":
            # Dim early-morning / hallway light: noisy camera -> reduced visual confidence
            noisy = [max(0.0, v + self._rng.gauss(0.0, 0.055)) for v in desc]
            nrm = math.sqrt(sum(v * v for v in noisy)) or 1.0
            vis_desc = [v / nrm for v in noisy]
            vis_q = 0.38
            obs_rgb = (max(40, int(dom_rgb[0] * 0.7)), max(40, int(dom_rgb[1] * 0.7)), max(50, int(dom_rgb[2] * 0.75)))
        else:
            vis_desc = desc
            vis_q = 0.92
            obs_rgb = dom_rgb

        return SensorObservation(
            timestamp=self._sim_time,
            odom_pose=self.odom_pose.copy(),
            tof=tof,
            visual_descriptor=vis_desc,
            visual_quality=vis_q,
            lighting_condition=lmode,
            tof_source="sim_8x8",
            odom_source=self.odom.source if self.odom is not None else "sim_odom",
            raw_cmd_delta=self.odom.last_raw_delta if self.odom is not None else None,
            dominant_rgb=obs_rgb,
            battery=self.battery,
            is_charging=(dist_dock < 0.25 or self._docked_native),
            picked_up=picked,
            dock_visible=dock_vis,
            dock_rel_xy=(rel_x, rel_y) if dock_vis else None,
            semantic_hints=hints,
        )

    def info(self) -> Dict[str, Any]:
        return {
            "bridge_type": self.bridge_type,
            "true_pose": self.true_pose.to_dict(),
            "true_room": self.true_room_name(),
            "apartment_size_m": [7.8, 6.2],
            "rooms_ground_truth": list(self.room_zones.keys()),
            "dock_xy": list(self.dock_xy),
            "lighting_condition": self.lighting_mode,
            "dock_handoff_count": self.dock_handoff_count,
            "furniture_count": sum(1 for b in self.boxes if b.label != "wall"),
        }
