"""Exhaustive "where am I on this map?" search for the kidnapped-robot problem (Python 3.8+ stdlib).

A particle filter fed by a 45-degree, 8-column ToF sensor happily collapses onto the wrong room: many homes have
several corners that look alike in a partial scan. This module does what lidar SLAM stacks do instead. The robot
collects a (nearly) full turn of ToF frames into one virtual 360-degree scan, that scan is matched against *every*
free cell and heading of the saved map, and the answer is accepted only when it fits well **and** is clearly better
than the best different place. When two places fit equally well the caller must gather more views, never guess.

The search is a coarse pass over a smooth likelihood field followed by a fine correlative refinement of the best
distinct places. It runs in small time slices so the control loop keeps its rate on the robot's ARM cores.
"""
from __future__ import annotations

import heapq
import math
import time
from typing import Callable, Iterator, List, Optional, Sequence, Tuple

from .models import Pose2D, angle_diff, wrap_angle
from .occupancy_map import OccupancyMap2D

Point = Tuple[float, float]

MAX_RANGE_M = 3.8
COARSE_SIGMA_M = 0.13
COARSE_RADIUS_CELLS = 7
MAX_CANDIDATES = 110_000

# A cell the sensor looked through must not hold a wall, and is slightly expected to be known free floor
RAY_THROUGH_WALL = -1.0
RAY_THROUGH_FREE = 0.06
RAY_THROUGH_UNKNOWN = -0.06


class Match:
    """One distinct place that explains the scan."""

    __slots__ = ("pose", "fit", "score")

    def __init__(self, pose: Pose2D, fit: float, score: float) -> None:
        self.pose = pose
        self.fit = fit  # mean likelihood of the wall points only, 0..1
        self.score = score  # fit + see-through consistency + optional prior

    def differs_from(self, other: "Match", dist_m: float = 0.45, ang_rad: float = math.radians(22.0)) -> bool:
        return (
            self.pose.distance_to(other.pose) > dist_m
            or abs(angle_diff(self.pose.theta, other.pose.theta)) > ang_rad
        )


def _even_subset(items: Sequence[Point], count: int) -> List[Point]:
    """Pick ``count`` points spread evenly over bearing so one long wall cannot dominate the coarse score."""
    if len(items) <= count:
        return list(items)
    ordered = sorted(items, key=lambda p: math.atan2(p[1], p[0]))
    step = len(ordered) / float(count)
    return [ordered[int(i * step)] for i in range(count)]


def thin_points(points: Sequence[Point], cell_m: float = 0.05) -> List[Point]:
    """Keep one point per cell and drop far returns, so dwelling on one view does not outweigh the others."""
    seen = {}
    inv = 1.0 / cell_m
    for x, y in points:
        if x * x + y * y > MAX_RANGE_M * MAX_RANGE_M:
            continue
        seen.setdefault((int(math.floor(x * inv)), int(math.floor(y * inv))), (x, y))
    return list(seen.values())


class GlobalScanMatcher:
    """Time-sliced global search. ``advance`` until ``done``, then read ``matches`` (best first)."""

    def __init__(
        self,
        grid: OccupancyMap2D,
        wall_points: Sequence[Point],
        ray_ends: Sequence[Point],
        prior: Optional[Callable[[Pose2D], float]] = None,
        coarse_points: int = 34,
        fine_points: int = 130,
        keep_modes: int = 10,
    ) -> None:
        self.grid = grid
        self.matches: List[Match] = []
        self.done = False
        self._prior = prior
        self._keep_modes = keep_modes
        walls = thin_points(wall_points)
        self._fine = _even_subset(walls, fine_points)
        self._coarse = _even_subset(walls, coarse_points)
        # Two samples per ray, always short of the wall it hit (or of the no-return range)
        through: List[Point] = []
        for x, y in list(walls) + thin_points(ray_ends, 0.10):
            r = math.hypot(x, y)
            if r < 0.5:
                continue
            for f in (0.45, 0.80):
                if r * (1.0 - f) >= 0.18:
                    through.append((x * f, y * f))
        through = thin_points(through, 0.08)
        self._fine_through = _even_subset(through, 90)
        self._coarse_through = _even_subset(through, 16)
        if len(self._coarse) < 10 or len(grid.occ_cells) < 12 or len(grid.free_cells) < 40:
            self.done = True
            self._gen: Optional[Iterator[None]] = None
        else:
            self._gen = self._search()

    def advance(self, budget_s: float = 0.03) -> bool:
        """Work for about ``budget_s`` seconds; returns True once the search has finished."""
        if self.done or self._gen is None:
            return True
        t_end = time.perf_counter() + budget_s
        try:
            while True:
                next(self._gen)
                if time.perf_counter() >= t_end:
                    return False
        except StopIteration:
            self.done = True
            return True

    # ---- internals ----

    def _build_fields(self) -> Iterator[None]:
        """Flat arrays padded by the sensor range, so candidate + offset can never leave the array."""
        g = self.grid
        pad = int(math.ceil(MAX_RANGE_M * g.inv_res)) + 2
        xs = [k[0] for k in g.occ_cells] + [k[0] for k in g.free_cells]
        ys = [k[1] for k in g.occ_cells] + [k[1] for k in g.free_cells]
        self._ox, self._oy = min(xs) - pad, min(ys) - pad
        self._w = w = max(xs) + pad + 1 - self._ox
        h = max(ys) + pad + 1 - self._oy
        self._size = size = w * h
        near = [0.0] * size
        yield
        r = COARSE_RADIUS_CELLS
        inv_2s2 = g.resolution * g.resolution / (2.0 * COARSE_SIGMA_M * COARSE_SIGMA_M)
        kernel = [
            (dy * w + dx, math.exp(-(dx * dx + dy * dy) * inv_2s2))
            for dx in range(-r, r + 1)
            for dy in range(-r, r + 1)
            if dx * dx + dy * dy <= r * r
        ]
        for n, (gx, gy) in enumerate(g.occ_cells):
            b = (gy - self._oy) * w + gx - self._ox
            for off, v in kernel:
                if v > near[b + off]:
                    near[b + off] = v
            if n % 64 == 63:
                yield
        seen_through = [RAY_THROUGH_UNKNOWN] * size
        for gx, gy in g.free_cells:
            seen_through[(gy - self._oy) * w + gx - self._ox] = RAY_THROUGH_FREE
        for gx, gy in g.occ_cells:
            seen_through[(gy - self._oy) * w + gx - self._ox] = RAY_THROUGH_WALL
        yield
        # One list, two layers: index i is the wall likelihood, index i + size the see-through value
        self._field = near + seen_through

    def _positions(self) -> Tuple[List[int], int]:
        """Free cells on a lattice whose stride keeps the total number of candidates bounded."""
        g = self.grid
        occ = g.occ_cells
        headings = 72
        stride = 2
        while len(g.free_cells) / float(stride * stride) * headings > MAX_CANDIDATES and stride < 6:
            stride += 1
        out = []
        for gx, gy in g.free_cells:
            if gx % stride or gy % stride:
                continue
            if any((gx + dx, gy + dy) in occ for dx in (-1, 0, 1) for dy in (-1, 0, 1)):
                continue
            out.append((gy - self._oy) * self._w + gx - self._ox)
        return out, headings

    def _search(self) -> Iterator[None]:
        for _ in self._build_fields():
            yield
        field = self._field
        size, w = self._size, self._w
        inv = self.grid.inv_res
        rnd = round
        bases, headings = self._positions()
        best: List[Tuple[float, int, int]] = []
        keep = 260
        floor_score = -1e9
        ray_w = len(self._coarse) * 0.5 / max(1, len(self._coarse_through))
        for ih in range(headings):
            th = 2.0 * math.pi * ih / headings
            c, s = math.cos(th) * inv, math.sin(th) * inv
            offs = [rnd(s * x + c * y) * w + rnd(c * x - s * y) for x, y in self._coarse]
            rays = [rnd(s * x + c * y) * w + rnd(c * x - s * y) + size for x, y in self._coarse_through]
            for n, b in enumerate(bases):
                v = sum([field[b + o] for o in offs])
                if v > floor_score:  # the see-through term is almost never positive enough to rescue a bad fit
                    v += ray_w * sum([field[b + o] for o in rays])
                    if v > floor_score:
                        if len(best) < keep:
                            heapq.heappush(best, (v, b, ih))
                        else:
                            heapq.heapreplace(best, (v, b, ih))
                            floor_score = best[0][0]
                if n % 512 == 511:
                    yield
            yield

        ranked = sorted(best, reverse=True)
        res = self.grid.resolution
        modes: List[Pose2D] = []
        for _v, b, ih in ranked:
            gy, gx = divmod(b, w)
            p = Pose2D(
                (gx + self._ox + 0.5) * res, (gy + self._oy + 0.5) * res, wrap_angle(2.0 * math.pi * ih / headings)
            )
            if all(p.distance_to(q) > 0.32 or abs(angle_diff(p.theta, q.theta)) > math.radians(16.0) for q in modes):
                modes.append(p)
                if len(modes) >= self._keep_modes:
                    break
        found: List[Match] = []
        for p in modes:
            for _ in self._refine(p, found):
                yield
        found.sort(key=lambda m: m.score, reverse=True)
        distinct: List[Match] = []
        for m in found:
            if all(m.differs_from(d) for d in distinct):
                distinct.append(m)
        self.matches = distinct

    def _evaluate(self, x: float, y: float, th: float) -> Tuple[float, float]:
        g = self.grid
        inv = g.inv_res
        fl = math.floor
        c, s = math.cos(th) * inv, math.sin(th) * inv
        px, py = x * inv, y * inv
        wf = g.ensure_wide_field(4).get
        fit = 0.0
        for lx, ly in self._fine:
            fit += wf((fl(px + c * lx - s * ly), fl(py + s * lx + c * ly)), 0.0)
        fit /= len(self._fine)
        occ, free = g.occ_cells, g.free_cells
        ray = 0.0
        for lx, ly in self._fine_through:
            k = (fl(px + c * lx - s * ly), fl(py + s * lx + c * ly))
            if k in occ:
                ray += RAY_THROUGH_WALL
            elif k in free:
                ray += RAY_THROUGH_FREE
            else:
                ray += RAY_THROUGH_UNKNOWN
        return fit, fit + 0.8 * ray / max(1, len(self._fine_through))

    def _refine(self, start: Pose2D, out: List[Match]) -> Iterator[None]:
        """Coordinate pattern search from 10 cm / 4 deg down to about 1 cm / 0.4 deg."""
        x, y, th = start.x, start.y, start.theta
        fit, score = self._evaluate(x, y, th)
        dxy, dth = 0.10, math.radians(4.0)
        while dxy > 0.009:
            moved = False
            for ax, ay, at in (
                (dxy, 0.0, 0.0), (-dxy, 0.0, 0.0), (0.0, dxy, 0.0), (0.0, -dxy, 0.0), (0.0, 0.0, dth), (0.0, 0.0, -dth),
                (dxy, 0.0, dth), (dxy, 0.0, -dth), (-dxy, 0.0, dth), (-dxy, 0.0, -dth),
                (0.0, dxy, dth), (0.0, dxy, -dth), (0.0, -dxy, dth), (0.0, -dxy, -dth),
            ):
                f2, s2 = self._evaluate(x + ax, y + ay, th + at)
                if s2 > score + 1e-6:
                    x, y, th, fit, score = x + ax, y + ay, th + at, f2, s2
                    moved = True
            yield
            if not moved:
                dxy *= 0.5
                dth *= 0.5
        pose = Pose2D(x, y, wrap_angle(th))
        if self.grid.world_to_grid(x, y) in self.grid.occ_cells:
            return
        out.append(Match(pose, fit, score + (self._prior(pose) if self._prior is not None else 0.0)))
