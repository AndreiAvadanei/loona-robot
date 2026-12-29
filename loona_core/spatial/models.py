"""Core data models, math helpers, and serialization for loona_spatial (Python 3.8+ stdlib)."""
from __future__ import annotations

import math
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple


def wrap_angle(rad: float) -> float:
    """Wrap angle in radians to [-pi, pi] in constant time (a non-finite input yields 0.0)."""
    if -math.pi <= rad <= math.pi:
        return rad
    if not math.isfinite(rad):
        return 0.0
    return math.remainder(rad, 2.0 * math.pi)


def angle_diff(target: float, source: float) -> float:
    """Shortest signed angular difference target - source in [-pi, pi]."""
    return wrap_angle(target - source)


def clamp(val: float, lo: float, hi: float) -> float:
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


@dataclass
class Pose2D:
    """SE(2) robot pose in meters and radians."""

    x: float = 0.0
    y: float = 0.0
    theta: float = 0.0

    def copy(self) -> "Pose2D":
        return Pose2D(self.x, self.y, self.theta)

    def distance_to(self, other: "Pose2D") -> float:
        return math.hypot(self.x - other.x, self.y - other.y)

    def is_finite(self) -> bool:
        return math.isfinite(self.x) and math.isfinite(self.y) and math.isfinite(self.theta)

    def compose(self, delta: "Pose2D") -> "Pose2D":
        """Compose SE(2): self (+) delta."""
        c = math.cos(self.theta)
        s = math.sin(self.theta)
        return Pose2D(
            x=self.x + c * delta.x - s * delta.y,
            y=self.y + s * delta.x + c * delta.y,
            theta=wrap_angle(self.theta + delta.theta),
        )

    def inverse(self) -> "Pose2D":
        c = math.cos(self.theta)
        s = math.sin(self.theta)
        return Pose2D(
            x=-(c * self.x + s * self.y),
            y=-(-s * self.x + c * self.y),
            theta=wrap_angle(-self.theta),
        )

    def relative_to(self, origin: "Pose2D") -> "Pose2D":
        """Compute delta = origin^(-1) (+) self."""
        return origin.inverse().compose(self)

    def transform_point_2d(self, lx: float, ly: float) -> Tuple[float, float]:
        c = math.cos(self.theta)
        s = math.sin(self.theta)
        return (self.x + c * lx - s * ly, self.y + s * lx + c * ly)

    def to_dict(self) -> Dict[str, float]:
        return {
            "x": round(self.x, 4),
            "y": round(self.y, 4),
            "theta": round(wrap_angle(self.theta), 4),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Pose2D":
        return cls(
            x=float(d.get("x", 0.0)),
            y=float(d.get("y", 0.0)),
            theta=wrap_angle(float(d.get("theta", 0.0))),
        )


@dataclass
class ToFFrame:
    """One 8x8 VL53L5CX Time-of-Flight depth frame (64 zones, row-major top->bottom, left->right)."""

    distances_mm: List[int]  # 64 values in mm (<=0 or >=4000 means no return)
    statuses: List[int] = field(default_factory=lambda: [5] * 64)  # valid in {5, 6, 9}
    pitch_deg: float = 22.6  # sensor pitch relative to horizon (tof.json default)
    mount_pitch_deg: float = 3.0  # effective optical-axis pitch above horizontal (3.0 sim, 9.0 real Loona)
    head_pitch_deg: float = 0.0
    waist_pitch_deg: float = 0.0
    timestamp: float = field(default_factory=time.time)
    valid: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return {
            "distances_mm": list(self.distances_mm),
            "statuses": list(self.statuses),
            "pitch_deg": round(self.pitch_deg, 2),
            "mount_pitch_deg": round(self.mount_pitch_deg, 2),
            "head_pitch_deg": round(self.head_pitch_deg, 2),
            "waist_pitch_deg": round(self.waist_pitch_deg, 2),
            "timestamp": round(self.timestamp, 3),
            "valid": bool(self.valid),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ToFFrame":
        return cls(
            distances_mm=[int(v) for v in d.get("distances_mm", [0] * 64)],
            statuses=[int(v) for v in d.get("statuses", [5] * 64)],
            pitch_deg=float(d.get("pitch_deg", 22.6)),
            mount_pitch_deg=float(d.get("mount_pitch_deg", 3.0)),
            head_pitch_deg=float(d.get("head_pitch_deg", 0.0)),
            waist_pitch_deg=float(d.get("waist_pitch_deg", 0.0)),
            timestamp=float(d.get("timestamp", 0.0)),
            valid=bool(d.get("valid", True)),
        )


@dataclass
class SensorObservation:
    """Synchronized sensor bundle delivered by any RobotBridge (Simulated or Live Loona)."""

    timestamp: float
    odom_pose: Pose2D  # cumulative wheel+IMU odometry (may drift)
    tof: ToFFrame
    visual_descriptor: List[float] = field(default_factory=list)  # L2-normalized appearance vector
    visual_quality: float = 1.0  # [0.0..1.0]: <0.25 means dark/overexposed -> sensor-only fallback
    lighting_condition: str = "good"  # "good" | "dim" | "dark" | "overexposed"
    tof_source: str = "sim"  # "sim" | "vl53l5cx_i2c" | "fastdds_udp" | "fastdds_shm" | "nav_log" | "fallback_clear"
    odom_source: str = "sim_odom"  # "sim_odom" | "calibrated_cmd" | "wheel_encoders" | "calibrated_cmd+imu" | ...
    raw_cmd_delta: Optional[Tuple[float, float]] = None  # unscaled (cmd_ds_m, cmd_dth_rad) for online self-calibration
    dominant_rgb: Tuple[int, int, int] = (140, 165, 190)
    battery: int = 100
    is_charging: bool = False
    # True only on the charging dock's contacts (a USB cable also sets ``is_charging``); None = cannot tell apart
    on_dock: Optional[bool] = None
    picked_up: bool = False
    # Something other than SLAM drove the wheels (a dance, an animation): odometry has missed that motion
    moved_unseen: bool = False
    dock_visible: bool = False
    dock_rel_xy: Optional[Tuple[float, float]] = None
    semantic_hints: List[str] = field(default_factory=list)
    camera_jpeg_b64: Optional[str] = None


@dataclass
class Keyframe:
    """Graph-SLAM node storing pose, local scan, and visual fingerprint for loop closure & relocalization."""

    kf_id: int
    session_id: str
    pose: Pose2D
    raw_odom: Pose2D
    scan_2d: List[Tuple[float, float]]  # local obstacle endpoints (x, y) in robot frame (meters)
    free_rays_2d: List[Tuple[float, float]]  # local clear ray endpoints (x, y) in robot frame (meters)
    points_3d: List[Tuple[float, float, float, int, int, int]]  # local (x, y, z, r, g, b)
    visual_descriptor: List[float] = field(default_factory=list)
    visual_quality: float = 1.0
    lighting_condition: str = "good"
    semantic_hints: List[str] = field(default_factory=list)
    timestamp: float = field(default_factory=time.time)
    # P0-4: Intermediate sub-scans anchored to this keyframe (rel_x, rel_y, rel_th, scan_2d, free_rays_2d)
    # so loop-closure rebuilds preserve dense free space & walls instead of dropping to 1 scan/keyframe!
    sub_scans: List[Tuple[Tuple[float, float, float], List[Tuple[float, float]], List[Tuple[float, float]]]] = field(
        default_factory=list
    )

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {
            "kf_id": self.kf_id,
            "session_id": self.session_id,
            "pose": self.pose.to_dict(),
            "raw_odom": self.raw_odom.to_dict(),
            "scan_2d": [[round(x, 3), round(y, 3)] for x, y in self.scan_2d],
            "free_rays_2d": [[round(x, 3), round(y, 3)] for x, y in self.free_rays_2d],
            "points_3d": [
                [round(x, 3), round(y, 3), round(z, 3), int(r), int(g), int(b)]
                for x, y, z, r, g, b in self.points_3d
            ],
            "visual_descriptor": [round(float(v), 5) for v in self.visual_descriptor],
            "visual_quality": round(float(self.visual_quality), 3),
            "lighting_condition": str(self.lighting_condition),
            "semantic_hints": list(self.semantic_hints),
            "timestamp": round(self.timestamp, 3),
        }
        if self.sub_scans:
            out["sub_scans"] = [
                [
                    [round(rel[0], 3), round(rel[1], 3), round(rel[2], 4)],
                    [[round(x, 3), round(y, 3)] for x, y in s2d],
                    [[round(x, 3), round(y, 3)] for x, y in fr2d],
                ]
                for rel, s2d, fr2d in self.sub_scans
            ]
        return out

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Keyframe":
        parsed_sub: List[Tuple[Tuple[float, float, float], List[Tuple[float, float]], List[Tuple[float, float]]]] = []
        for item in d.get("sub_scans", []) or []:
            try:
                rel = item[0]
                parsed_sub.append((
                    (float(rel[0]), float(rel[1]), float(rel[2])),
                    [(float(p[0]), float(p[1])) for p in item[1]],
                    [(float(p[0]), float(p[1])) for p in item[2]],
                ))
            except Exception:
                continue
        return cls(
            kf_id=int(d["kf_id"]),
            session_id=str(d.get("session_id", "s0")),
            pose=Pose2D.from_dict(d["pose"]),
            raw_odom=Pose2D.from_dict(d.get("raw_odom", d["pose"])),
            scan_2d=[(float(p[0]), float(p[1])) for p in d.get("scan_2d", [])],
            free_rays_2d=[(float(p[0]), float(p[1])) for p in d.get("free_rays_2d", [])],
            points_3d=[
                (float(p[0]), float(p[1]), float(p[2]), int(p[3]), int(p[4]), int(p[5]))
                for p in d.get("points_3d", [])
            ],
            visual_descriptor=[float(v) for v in d.get("visual_descriptor", [])],
            visual_quality=float(d.get("visual_quality", 1.0)),
            lighting_condition=str(d.get("lighting_condition", "good")),
            semantic_hints=[str(s) for s in d.get("semantic_hints", [])],
            timestamp=float(d.get("timestamp", 0.0)),
            sub_scans=parsed_sub,
        )


@dataclass
class PoseEdge:
    """Constraint edge between keyframe ``from_id`` and ``to_id`` in the SE(2) pose graph."""

    from_id: int
    to_id: int
    delta: Pose2D  # measured relative transform: pose_from^(-1) (+) pose_to
    info_xy: float = 40.0  # inverse variance for x, y (1/m^2)
    info_theta: float = 80.0  # inverse variance for theta (1/rad^2)
    kind: str = "odom"  # "odom" | "loop" | "reloc_anchor"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "from_id": self.from_id,
            "to_id": self.to_id,
            "delta": self.delta.to_dict(),
            "info_xy": round(self.info_xy, 3),
            "info_theta": round(self.info_theta, 3),
            "kind": self.kind,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "PoseEdge":
        return cls(
            from_id=int(d["from_id"]),
            to_id=int(d["to_id"]),
            delta=Pose2D.from_dict(d["delta"]),
            info_xy=float(d.get("info_xy", 40.0)),
            info_theta=float(d.get("info_theta", 80.0)),
            kind=str(d.get("kind", "odom")),
        )


ROOM_PALETTE: List[Tuple[str, str]] = [
    ("#38bdf8", "🛋️"),  # sky
    ("#34d399", "🍳"),  # emerald
    ("#a78bfa", "🛏️"),  # violet
    ("#fbbf24", "💻"),  # amber
    ("#fb7185", "🚪"),  # rose
    ("#2dd4bf", "🛁"),  # teal
    ("#f97316", "🪴"),  # orange
    ("#60a5fa", "📚"),  # blue
]


@dataclass
class Room:
    """A segmented and user-taggable room on the home map."""

    room_id: int
    name: str
    color: str = "#38bdf8"
    icon: str = "🏠"
    user_tagged: bool = False
    centroid: Tuple[float, float] = (0.0, 0.0)  # meters
    anchor: Tuple[float, float] = (0.0, 0.0)  # guaranteed navigable point inside room (meters)
    area_m2: float = 0.0
    bbox: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)  # min_x, min_y, max_x, max_y
    neighbors: List[int] = field(default_factory=list)
    semantic_tags: List[str] = field(default_factory=list)
    cell_count: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "room_id": self.room_id,
            "name": self.name,
            "color": self.color,
            "icon": self.icon,
            "user_tagged": self.user_tagged,
            "centroid": [round(self.centroid[0], 3), round(self.centroid[1], 3)],
            "anchor": [round(self.anchor[0], 3), round(self.anchor[1], 3)],
            "area_m2": round(self.area_m2, 2),
            "bbox": [round(v, 3) for v in self.bbox],
            "neighbors": list(self.neighbors),
            "semantic_tags": list(self.semantic_tags),
            "cell_count": self.cell_count,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Room":
        c = d.get("centroid", [0.0, 0.0])
        a = d.get("anchor", c)
        b = d.get("bbox", [0.0, 0.0, 0.0, 0.0])
        return cls(
            room_id=int(d["room_id"]),
            name=str(d["name"]),
            color=str(d.get("color", "#38bdf8")),
            icon=str(d.get("icon", "🏠")),
            user_tagged=bool(d.get("user_tagged", False)),
            centroid=(float(c[0]), float(c[1])),
            anchor=(float(a[0]), float(a[1])),
            area_m2=float(d.get("area_m2", 0.0)),
            bbox=(float(b[0]), float(b[1]), float(b[2]), float(b[3])),
            neighbors=[int(n) for n in d.get("neighbors", [])],
            semantic_tags=[str(t) for t in d.get("semantic_tags", [])],
            cell_count=int(d.get("cell_count", 0)),
        )


@dataclass
class NoGoZone:
    """User-defined forbidden rectangle or virtual wall (in world meters)."""

    zone_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    kind: str = "rect"  # "rect" | "wall"
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 0.0
    label: str = "Zonă interzisă"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "zone_id": self.zone_id,
            "kind": self.kind,
            "x1": round(self.x1, 3),
            "y1": round(self.y1, 3),
            "x2": round(self.x2, 3),
            "y2": round(self.y2, 3),
            "label": self.label,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "NoGoZone":
        return cls(
            zone_id=str(d.get("zone_id") or uuid.uuid4().hex[:8]),
            kind=str(d.get("kind", "rect")),
            x1=float(d.get("x1", 0.0)),
            y1=float(d.get("y1", 0.0)),
            x2=float(d.get("x2", 0.0)),
            y2=float(d.get("y2", 0.0)),
            label=str(d.get("label", "Zonă interzisă")),
        )


@dataclass
class RoomDivider:
    """User-drawn virtual divider segment used to split a room into two rooms."""

    divider_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    x1: float = 0.0
    y1: float = 0.0
    x2: float = 0.0
    y2: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "divider_id": self.divider_id,
            "x1": round(self.x1, 3),
            "y1": round(self.y1, 3),
            "x2": round(self.x2, 3),
            "y2": round(self.y2, 3),
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RoomDivider":
        return cls(
            divider_id=str(d.get("divider_id") or uuid.uuid4().hex[:8]),
            x1=float(d.get("x1", 0.0)),
            y1=float(d.get("y1", 0.0)),
            x2=float(d.get("x2", 0.0)),
            y2=float(d.get("y2", 0.0)),
        )


@dataclass
class Landmark:
    """Named point of interest on the map (charging dock, sofa, desk, pet bowl, etc.)."""

    landmark_id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = "Punct"
    kind: str = "poi"  # "dock" | "furniture" | "poi"
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    theta: float = 0.0
    icon: str = "📍"
    room_id: Optional[int] = None
    # Dock only: the robot stood on its contacts here, so x/y/theta is the exact pose of a docked robot
    confirmed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "landmark_id": self.landmark_id,
            "name": self.name,
            "kind": self.kind,
            "x": round(self.x, 3),
            "y": round(self.y, 3),
            "z": round(self.z, 3),
            "theta": round(wrap_angle(self.theta), 3),
            "icon": self.icon,
            "room_id": self.room_id,
            "confirmed": self.confirmed,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Landmark":
        return cls(
            landmark_id=str(d.get("landmark_id") or uuid.uuid4().hex[:8]),
            name=str(d.get("name", "Punct")),
            kind=str(d.get("kind", "poi")),
            x=float(d.get("x", 0.0)),
            y=float(d.get("y", 0.0)),
            z=float(d.get("z", 0.0)),
            theta=wrap_angle(float(d.get("theta", 0.0))),
            icon=str(d.get("icon", "📍")),
            room_id=d.get("room_id"),
            confirmed=bool(d.get("confirmed", False)),
        )


def cosine_similarity(a: List[float], b: List[float]) -> float:
    """Fast pure-Python cosine similarity for descriptor matching."""
    n = min(len(a), len(b))
    if n == 0:
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for i in range(n):
        av = a[i]
        bv = b[i]
        dot += av * bv
        na += av * av
        nb += bv * bv
    denom = math.sqrt(na * nb)
    if denom < 1e-12:
        return 0.0
    return dot / denom
