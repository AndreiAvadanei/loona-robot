"""Where the big pieces of furniture stand, learned from camera detections, and which place they point to.

The camera finds a sofa, a bed or a fridge but not how far it is, and a box cut by the picture edge or by another
piece is off by several degrees. So objects do not steer the pose while the robot drives (walls measure that ten
times better). They answer the question walls cannot: two rooms of the same shape, or one room seen the other way
round, hold different furniture. Every detection is kept with its keyframe; its place is found by following the
bearing over the finished floor plan to the first obstacle, so it moves with the map when a loop closes.

Same idea as Zimmerman et al., "Long-term localization using semantic cues in floor plan maps" (2022): bearings only,
visibility checked on the map, movable things (chairs, people) ignored.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from .models import Pose2D, angle_diff, wrap_angle

# YOLO (COCO) classes that stay where they are. Groups are easily taken for each other from floor height.
LANDMARK_CLASSES: Dict[str, str] = {
    "couch": "couch", "bed": "bed", "refrigerator": "refrigerator", "tv": "tv", "toilet": "toilet",
    "dining table": "dining table", "oven": "oven", "sink": "sink", "potted plant": "potted plant",
}
ALIKE = {frozenset(("couch", "bed")), frozenset(("oven", "refrigerator")), frozenset(("tv", "oven")), frozenset(("sink", "toilet"))}

CAMERA_AT = Pose2D(0.08, 0.0, 0.0)  # in front of the turning centre

# (class, confidence, bearing in the robot frame, angular width)
Detection = Tuple[str, float, float, float]


class MapObject:
    __slots__ = ("label", "x", "y", "weight", "count", "stand")

    def __init__(self, label: str, x: float, y: float, weight: float, count: int, stand: Tuple[float, float]) -> None:
        self.label, self.x, self.y, self.weight, self.count = label, x, y, weight, count
        self.stand = stand  # free floor in front of it, on the side it was seen from


class ObjectMap:
    """Sightings tied to keyframes, and the objects they add up to on the current map."""

    MAX_SIGHTINGS = 900
    REACH_M = 5.0
    JOIN_M = 0.9
    SIGMA = math.radians(9.0)
    UNKNOWN = 0.15
    STAND_OFF_M = 0.45

    def __init__(self) -> None:
        self.sightings: List[Tuple[int, float, float, float, str, float, float]] = []  # kf, x, y, bearing (kf frame), class, conf, width
        self.objects: List[MapObject] = []
        self._stale = True

    def clear(self) -> None:
        self.sightings.clear()
        self.objects = []
        self._stale = True

    def touch(self) -> None:
        self._stale = True

    def add(self, kf_id: int, rel: Pose2D, dets: List[Detection]) -> None:
        """``rel`` is the pose of the camera relative to keyframe ``kf_id``."""
        for label, conf, bearing, width in dets:
            if label in LANDMARK_CLASSES:
                self.sightings.append((kf_id, rel.x, rel.y, wrap_angle(rel.theta + bearing), label, conf, width))
                self._stale = True
        if len(self.sightings) > self.MAX_SIGHTINGS:
            del self.sightings[: len(self.sightings) - self.MAX_SIGHTINGS]

    @staticmethod
    def _first_obstacle(grid: Any, x: float, y: float, a: float, reach: float) -> Optional[float]:
        c, s = math.cos(a), math.sin(a)
        occ, free, inv = grid.occ_cells, grid.free_cells, grid.inv_res
        r, unknown, step = 0.2, 0, 0.04
        while r < reach:
            k = (math.floor((x + c * r) * inv), math.floor((y + s * r) * inv))
            if k in occ or (k[0] + 1, k[1]) in occ or (k[0], k[1] + 1) in occ:
                return r
            unknown = 0 if k in free else unknown + 1
            if unknown > 12:  # half a metre of unexplored space: what stands behind it is anybody's guess
                return None
            r += step
        return None

    def rebuild(self, poses: Dict[int, Pose2D], grid: Any) -> List[MapObject]:
        """Place all sightings on the current map and join the ones that hit the same piece."""
        if not self._stale:
            return self.objects
        groups: List[List[float]] = []  # x, y, weight, count, label index
        names: List[str] = []
        views: List[List[Tuple[float, float]]] = []
        nearest: List[Tuple[float, float, float]] = []  # closest look at it: distance, then where to stand
        for kf_id, rx, ry, b, label, conf, _w in self.sightings:
            kp = poses.get(kf_id)
            if kp is None:
                continue
            p = kp.compose(Pose2D(rx, ry, b))
            r = self._first_obstacle(grid, p.x, p.y, p.theta, self.REACH_M)
            if r is None:
                continue
            x, y = p.x + (r + 0.15) * math.cos(p.theta), p.y + (r + 0.15) * math.sin(p.theta)
            k = max(0.0, r - self.STAND_OFF_M)
            look = (r, p.x + k * math.cos(p.theta), p.y + k * math.sin(p.theta))
            best, best_d = None, self.JOIN_M
            for i, g in enumerate(groups):
                if names[i] == label:
                    d = math.hypot(g[0] / g[2] - x, g[1] / g[2] - y)
                    if d < best_d:
                        best, best_d = i, d
            if best is None:
                groups.append([x * conf, y * conf, conf, 1])
                names.append(label)
                views.append([(p.x, p.y)])
                nearest.append(look)
            else:
                g = groups[best]
                g[0] += x * conf
                g[1] += y * conf
                g[2] += conf
                nearest[best] = min(nearest[best], look)
                if all(math.hypot(p.x - u, p.y - v) > 0.15 for u, v in views[best]):
                    views[best].append((p.x, p.y))
                    g[3] += 1
        self.objects = [
            MapObject(n, g[0] / g[2], g[1] / g[2], g[2], int(g[3]), near[1:]) for n, g, near in zip(names, groups, nearest) if g[2] >= 0.9
        ]
        # One piece named two ways from different sides: keep the name it got more often
        kept: List[MapObject] = []
        for o in sorted(self.objects, key=lambda q: -q.weight):
            if all(math.hypot(o.x - q.x, o.y - q.y) > 0.6 or o.weight > 0.6 * q.weight for q in kept):
                kept.append(o)
        self.objects = kept
        self._stale = False
        return kept

    def agreement(self, seen: List[Tuple[float, float, float, str, float]], pose: Pose2D, grid: Any) -> float:
        """How much of the furniture seen from around ``pose`` stands there on the map: -UNKNOWN .. +1.

        A piece the map does not have counts little: the map may simply not know it yet.

        ``seen`` holds (x, y, bearing, class, confidence) relative to ``pose``.
        """
        total, norm = 0.0, 0.0
        for x, y, b, label, conf in seen:
            p = pose.compose(Pose2D(x, y, b))
            best = 0.0
            for o in self.objects:
                if o.label == label:
                    alike = 1.0
                elif frozenset((o.label, label)) in ALIKE:
                    alike = 0.45
                else:
                    continue
                dx, dy = o.x - p.x, o.y - p.y
                d = math.hypot(dx, dy)
                if d > self.REACH_M + 0.5:
                    continue
                half = math.atan2(0.45, max(0.5, d))  # nobody knows which part of a sofa the box was centred on
                e = max(0.0, abs(angle_diff(math.atan2(dy, dx), p.theta)) - half)
                if e > 0.6:
                    continue
                r = self._first_obstacle(grid, p.x, p.y, math.atan2(dy, dx), d)
                if r is not None and r < d - 0.9:
                    continue  # hidden behind a wall from there
                best = max(best, alike * math.exp(-0.5 * (e / self.SIGMA) ** 2))
            total += conf * (best - self.UNKNOWN * (1.0 - best))
            norm += conf
        return total / norm if norm > 0.0 else 0.0

    def to_dict(self) -> List[List[Any]]:
        return [[k, round(x, 3), round(y, 3), round(b, 3), n, round(c, 2), round(w, 2)] for k, x, y, b, n, c, w in self.sightings]

    def load(self, rows: Optional[List[List[Any]]]) -> None:
        self.clear()
        for k, x, y, b, n, c, w in (rows or [])[-self.MAX_SIGHTINGS :]:
            self.sightings.append((int(k), float(x), float(y), float(b), str(n), float(c), float(w)))
