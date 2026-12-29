"""Motion calibration (persisted per floor type) and wheel/IMU odometry fusion. Python 3.8+ stdlib only."""
from __future__ import annotations

import json
import math
import pathlib
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

from ..json_store import save_json
from .models import Pose2D, angle_diff, clamp, wrap_angle

SURFACE_PRESETS: Dict[str, Dict[str, float]] = {
    "hard_floor": {
        "linear_scale": 1.00,
        "angular_scale": 1.00,
        "speed_boost": 1.00,
        "min_move_speed": 24.0,
    },
    "carpet": {
        "linear_scale": 0.84,
        "angular_scale": 0.86,
        "speed_boost": 1.18,
        "min_move_speed": 28.0,
    },
    "custom": {
        "linear_scale": 1.00,
        "angular_scale": 1.00,
        "speed_boost": 1.00,
        "min_move_speed": 24.0,
    },
}


_CALIBRATION_LIMITS: Dict[str, Tuple[float, float]] = {
    "wheel_base_m": (0.05, 0.40),
    "linear_scale": (0.45, 1.80),
    "angular_scale": (0.45, 1.80),
    "speed_to_mps": (1.0 / 1000.0, 1.0 / 20.0),
    "turn_speed_gain": (5.0, 200.0),
    "speed_boost": (0.5, 3.0),
    "min_move_speed": (0.0, 60.0),
    "max_move_speed": (20.0, 100.0),
    "yaw_bias_radps": (-0.5, 0.5),
    "ramp_tau_s": (0.0, 1.0),
}


@dataclass
class MotionCalibration:
    """Floor- and motor-specific motion calibration parameters for physical Loona."""

    surface_preset: str = "hard_floor"
    wheel_base_m: float = 0.135
    linear_scale: float = 1.00
    angular_scale: float = 1.00
    speed_to_mps: float = 1.0 / 140.0  # KEYi 100900/100 speed unit -> m/s
    turn_speed_gain: float = 42.0      # rad/s -> KEYi speed contribution (overcomes floor friction)
    speed_boost: float = 1.00          # extra drive gain on thick carpets
    min_move_speed: float = 24.0       # motor static friction deadzone on real floor
    max_move_speed: float = 64.0       # safe indoor cruise speed cap
    yaw_bias_radps: float = 0.0        # compensates slight L/R wheel drift
    ramp_tau_s: float = 0.08           # wheel acceleration lag constant (seconds)

    def apply_preset(self, preset: str) -> None:
        key = str(preset or "hard_floor").strip().lower()
        if key not in SURFACE_PRESETS:
            key = "hard_floor"
        p = SURFACE_PRESETS[key]
        self.surface_preset = key
        self.linear_scale = p["linear_scale"]
        self.angular_scale = p["angular_scale"]
        self.speed_boost = p["speed_boost"]
        self.min_move_speed = p["min_move_speed"]

    def apply_measured_run(
        self,
        actual_distance_m: Optional[float] = None,
        commanded_distance_m: Optional[float] = None,
        actual_angle_deg: Optional[float] = None,
        commanded_angle_deg: Optional[float] = None,
    ) -> None:
        """Update linear/angular scale factors from a 1-minute real-floor calibration test."""
        if actual_distance_m and commanded_distance_m and abs(commanded_distance_m) > 0.05:
            ratio = clamp(float(actual_distance_m) / float(commanded_distance_m), 0.45, 1.80)
            self.linear_scale = clamp(self.linear_scale * ratio, 0.45, 1.80)
            self.surface_preset = "custom"
        if actual_angle_deg and commanded_angle_deg and abs(commanded_angle_deg) > 10.0:
            ratio = clamp(float(actual_angle_deg) / float(commanded_angle_deg), 0.45, 1.80)
            self.angular_scale = clamp(self.angular_scale * ratio, 0.45, 1.80)
            self.surface_preset = "custom"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "surface_preset": self.surface_preset,
            "wheel_base_m": round(self.wheel_base_m, 4),
            "linear_scale": round(self.linear_scale, 4),
            "angular_scale": round(self.angular_scale, 4),
            "speed_to_mps": round(self.speed_to_mps, 6),
            "turn_speed_gain": round(self.turn_speed_gain, 2),
            "speed_boost": round(self.speed_boost, 3),
            "min_move_speed": round(self.min_move_speed, 1),
            "max_move_speed": round(self.max_move_speed, 1),
            "yaw_bias_radps": round(self.yaw_bias_radps, 4),
            "ramp_tau_s": round(self.ramp_tau_s, 3),
        }

    def set_value(self, key: str, value: Any) -> None:
        """Set one parameter, kept within what the robot can physically have; ``ValueError`` when it is no number."""
        lo, hi = _CALIBRATION_LIMITS[key]
        try:
            val = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} is not a number") from None
        if not math.isfinite(val):
            raise ValueError(f"{key} is not a number")
        setattr(self, key, clamp(val, lo, hi))

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MotionCalibration":
        c = cls()
        if not isinstance(d, dict):
            return c
        c.surface_preset = str(d.get("surface_preset", c.surface_preset))
        for k in _CALIBRATION_LIMITS:
            if d.get(k) is not None:
                try:
                    c.set_value(k, d[k])
                except ValueError:
                    pass  # keep the default
        return c

    def save(self, path: pathlib.Path) -> None:
        save_json(path, self.to_dict())

    @classmethod
    def load(cls, path: pathlib.Path) -> "MotionCalibration":
        if path.exists():
            try:
                return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))
            except Exception:
                pass
        return cls()


class OdometryFuser:
    """Fuses wheel encoders, IMU yaw/gyro, MII relative odometry, and calibrated kinematics."""

    def __init__(self, calibration: Optional[MotionCalibration] = None) -> None:
        self.calib = calibration or MotionCalibration()
        self.pose = Pose2D(0.0, 0.0, 0.0)
        self.source: str = "calibrated_cmd"
        self._eff_v: float = 0.0
        self._eff_w: float = 0.0
        self._raw_eff_v: float = 0.0
        self._raw_eff_w: float = 0.0
        self.last_raw_delta: Tuple[float, float] = (0.0, 0.0)
        self._last_imu_yaw: Optional[float] = None
        self._last_rel_odom: Optional[Tuple[float, float, float]] = None
        self._imu_updates: int = 0
        self._wheel_updates: int = 0

    def reset(self, pose: Optional[Pose2D] = None) -> None:
        self.pose = pose.copy() if pose is not None else Pose2D(0.0, 0.0, 0.0)
        self._eff_v = 0.0
        self._eff_w = 0.0
        self._raw_eff_v = 0.0
        self._raw_eff_w = 0.0
        self.last_raw_delta = (0.0, 0.0)
        self._last_imu_yaw = None
        self._last_rel_odom = None

    def update(
        self,
        dt: float,
        cmd_v: float,
        cmd_w: float,
        *,
        wheel_lr_mps: Optional[Tuple[float, float]] = None,
        imu_yaw_rad: Optional[float] = None,
        imu_gyro_z_radps: Optional[float] = None,
        rel_odom: Optional[Tuple[float, float, float]] = None,
    ) -> Pose2D:
        dt = clamp(float(dt), 0.001, 0.35)

        # 1. If MII navigation directly emitted relative odometry (x, y, yaw), compute exact delta
        if rel_odom is not None:
            rx, ry, ryaw = rel_odom
            if self._last_rel_odom is not None:
                px, py, pyaw = self._last_rel_odom
                dx_w = rx - px
                dy_w = ry - py
                # Convert global-in-rel-frame delta to robot-body delta
                c = math.cos(-pyaw)
                s = math.sin(-pyaw)
                body_dx = c * dx_w - s * dy_w
                body_dy = s * dx_w + c * dy_w
                dyaw = angle_diff(ryaw, pyaw)
                if math.hypot(body_dx, body_dy) < 0.6 and abs(dyaw) < 1.2:
                    self.pose = self.pose.compose(
                        Pose2D(
                            body_dx * self.calib.linear_scale,
                            body_dy * self.calib.linear_scale,
                            dyaw * self.calib.angular_scale,
                        )
                    )
                    self._last_rel_odom = (rx, ry, ryaw)
                    self.source = "mii_rel_odom"
                    return self.pose.copy()
            self._last_rel_odom = (rx, ry, ryaw)

        # 2. Linear & angular velocity from real wheel encoders or calibrated command ramp
        if wheel_lr_mps is not None:
            vl, vr = float(wheel_lr_mps[0]), float(wheel_lr_mps[1])
            v = 0.5 * (vl + vr) * self.calib.linear_scale
            w_wheel = ((vr - vl) / max(0.05, self.calib.wheel_base_m)) * self.calib.angular_scale
            self._eff_v = v
            self._eff_w = w_wheel
            self._wheel_updates += 1
            base_src = "wheel_encoders"
        else:
            alpha = dt / max(dt, self.calib.ramp_tau_s + dt)
            self._raw_eff_v += alpha * (cmd_v - self._raw_eff_v)
            self._raw_eff_w += alpha * (cmd_w - self._raw_eff_w)
            self.last_raw_delta = (self._raw_eff_v * dt, self._raw_eff_w * dt)
            target_v = cmd_v * self.calib.linear_scale
            target_w = cmd_w * self.calib.angular_scale
            if abs(cmd_v) > 1e-3 or abs(cmd_w) > 1e-3:
                target_w += self.calib.yaw_bias_radps
            self._eff_v += alpha * (target_v - self._eff_v)
            self._eff_w += alpha * (target_w - self._eff_w)
            v = self._eff_v
            w_wheel = self._eff_w
            base_src = "calibrated_cmd"

        # 3. Fuse real IMU yaw / gyro Z when present (drastically reduces rotational slip!)
        dtheta = w_wheel * dt
        if imu_yaw_rad is not None:
            cur_yaw = wrap_angle(float(imu_yaw_rad))
            if self._last_imu_yaw is not None:
                d_imu = angle_diff(cur_yaw, self._last_imu_yaw)
                if abs(d_imu) < 1.0:
                    # Trust IMU strongly (0.85) over open-loop wheel rotation (0.15)
                    dtheta = 0.85 * d_imu + 0.15 * dtheta
                    self._imu_updates += 1
                    base_src = f"{base_src}+imu"
            self._last_imu_yaw = cur_yaw
        elif imu_gyro_z_radps is not None:
            d_gyro = float(imu_gyro_z_radps) * dt
            if abs(d_gyro) < 1.0:
                dtheta = 0.85 * d_gyro + 0.15 * dtheta
                self._imu_updates += 1
                base_src = f"{base_src}+gyro"

        self.source = base_src
        # Midpoint arc integration for accurate curved motion
        ds = v * dt
        if abs(dtheta) < 1e-4:
            delta = Pose2D(ds, 0.0, dtheta)
        else:
            half = 0.5 * dtheta
            delta = Pose2D(ds * math.cos(half), ds * math.sin(half), dtheta)
        self.pose = self.pose.compose(delta)
        return self.pose.copy()
