"""Second opinion on the pose while the robot drives around on a finished map.

The wall filter is precise as long as it recognises the walls. After a bad turn it can take a known wall, seen at a wrong
angle, for a new one, and from then on confirm its own mistake. On a finished map there is an independent witness: the
drawn floor plan. Every second or so the last few views are laid over it. When they no longer fit, the neighbourhood is
searched for a place where they clearly do.
"""
from __future__ import annotations

import collections
import math
from typing import Any, Deque, List, Optional, Tuple

from .models import Pose2D, angle_diff, wrap_angle

Point = Tuple[float, float]


class PoseGuard:
    FITS = 0.55  # share of the seen wall points that lie on drawn walls (soft): the pose is fine
    DOUBT = 0.42  # below it, look around
    ACCEPT = 0.62
    GAIN = 0.20  # the new place must explain the views this much better than the current one
    LEAD = 0.07  # and be this much better than any other place
    EVERY = 8  # ticks
    REACH_M = 0.75
    REACH_RAD = math.radians(32.0)

    def __init__(self) -> None:
        self._views: Deque[Tuple[Pose2D, List[Point]]] = collections.deque(maxlen=14)
        self._tick = 0
        self._doubts = 0
        self.corrections = 0
        self.fit = 1.0

    def clear(self) -> None:
        self._views.clear()
        self._doubts = 0

    def add(self, odom: Pose2D, scan: List[Point]) -> None:
        """One frame and the raw odometry pose it was taken from."""
        if len(scan) < 4:
            return
        if self._views:
            last = self._views[-1][0]
            if last.distance_to(odom) < 0.12 and abs(angle_diff(last.theta, odom.theta)) < math.radians(10.0):
                return
        self._views.append((odom.copy(), list(scan)))

    def _outline(self, odom: Pose2D) -> List[Point]:
        """The recent views as one scan around the robot; far or old ones carry too much odometry drift."""
        inv = odom.inverse()
        cells = {}
        turned = 0.0
        prev = odom.theta
        for pose, scan in reversed(self._views):
            turned += abs(angle_diff(prev, pose.theta))
            prev = pose.theta
            if pose.distance_to(odom) > 1.0 or turned > math.radians(400.0):
                break
            rel = inv.compose(pose)
            c, s = math.cos(rel.theta), math.sin(rel.theta)
            for x, y in scan:
                p = (rel.x + c * x - s * y, rel.y + s * x + c * y)
                cells.setdefault((int(p[0] * 12.5), int(p[1] * 12.5)), p)
        pts = list(cells.values())
        return pts[:: max(1, len(pts) // 60)]

    @staticmethod
    def _is_corner(pts: List[Point]) -> bool:
        """One flat wall fits anywhere along itself; only a corner or two walls pin the pose down."""
        n = float(len(pts))
        mx, my = sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
        sxx = sum((p[0] - mx) ** 2 for p in pts) / n
        syy = sum((p[1] - my) ** 2 for p in pts) / n
        sxy = sum((p[0] - mx) * (p[1] - my) for p in pts) / n
        return 0.5 * (sxx + syy - math.sqrt((sxx - syy) ** 2 + 4.0 * sxy * sxy)) >= 0.05

    @staticmethod
    def _score(field: Any, inv: float, pts: List[Point], x: float, y: float, th: float) -> float:
        c, s, gx, gy, fl = math.cos(th) * inv, math.sin(th) * inv, x * inv, y * inv, math.floor
        return sum(field((fl(gx + c * a - s * b), fl(gy + s * a + c * b)), 0.0) for a, b in pts) / len(pts)

    def check(self, grid: Any, pose: Pose2D, odom: Pose2D) -> Optional[Pose2D]:
        """Call on every tick at which the robot does not turn; returns a better pose when there clearly is one."""
        self._tick += 1
        if self._tick % self.EVERY or len(self._views) < 4:
            return None
        pts = self._outline(odom)
        if len(pts) < 18 or not self._is_corner(pts):
            return None
        field, inv = grid.ensure_wide_field(4).get, grid.inv_res
        here = self.fit = self._score(field, inv, pts, pose.x, pose.y, pose.theta)
        if here >= self.DOUBT:
            if here >= self.FITS:
                self._doubts = 0
            return None
        self._doubts += 1
        if self._doubts < 2:
            return None
        found: List[Tuple[float, float, float, float]] = []
        coarse = pts[::2]
        step, turn = 0.15, math.radians(4.0)
        nt, nx = int(self.REACH_RAD / turn), int(self.REACH_M / step)
        for it in range(-nt, nt + 1):
            th = pose.theta + it * turn
            for ix in range(-nx, nx + 1):
                for iy in range(-nx, nx + 1):
                    if ix * ix + iy * iy <= nx * nx:
                        x, y = pose.x + ix * step, pose.y + iy * step
                        found.append((self._score(field, inv, coarse, x, y, th), x, y, th))
        found.sort(reverse=True)
        places: List[Tuple[float, float, float, float]] = []
        for v, x, y, th in found[:120]:
            if any(math.hypot(x - q[1], y - q[2]) < 0.32 and abs(angle_diff(th, q[3])) < math.radians(9.0) for q in places):
                continue
            places.append(self._refine(field, inv, pts, x, y, th))
            if len(places) >= 6:
                break
        places.sort(reverse=True)
        best = places[0]
        rivals = [q[0] for q in places[1:] if math.hypot(best[1] - q[1], best[2] - q[2]) > 0.2 or abs(angle_diff(best[3], q[3])) > math.radians(6.0)]
        if best[0] < self.ACCEPT or best[0] < here + self.GAIN or (rivals and best[0] < rivals[0] + self.LEAD):
            return None
        self.corrections += 1
        self._doubts = 0
        self.fit = best[0]
        return Pose2D(best[1], best[2], wrap_angle(best[3]))

    def _refine(self, field: Any, inv: float, pts: List[Point], x: float, y: float, th: float) -> Tuple[float, float, float, float]:
        v = self._score(field, inv, pts, x, y, th)
        d, a = 0.08, math.radians(2.0)
        while d > 0.012:
            moved = False
            for dx, dy, dt in ((d, 0, 0), (-d, 0, 0), (0, d, 0), (0, -d, 0), (0, 0, a), (0, 0, -a)):
                w = self._score(field, inv, pts, x + dx, y + dy, th + dt)
                if w > v + 1e-6:
                    v, x, y, th, moved = w, x + dx, y + dy, th + dt, True
            if not moved:
                d, a = 0.5 * d, 0.5 * a
        return v, x, y, th
