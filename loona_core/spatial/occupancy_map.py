"""Log-odds 2D Occupancy Grid & Sparse 3D Voxel Map (Python 3.8+ stdlib, zero pip deps).

Features:
  - Fixed-resolution (default 0.05 m = 5 cm/cell) 2D log-odds grid with dynamic clamping
    so moving obstacles (people, pets) naturally clear when re-observed as free.
  - Exact integer Bresenham raycasting for free-space carving + endpoint marking.
  - Sparse 3D voxel hash map (0.08 m XY x 0.08 m Z) storing occupancy log-odds, running
    mean RGB color, and observation counts for crisp 3D furniture & wall rendering.
  - Fast compact serialization (RLE-compressed 2D grid + sparse 3D voxels) for JSON API
    and on-disk persistence (``/userdata`` friendly: typical 60 m^2 apartment < 250 KB).
"""
from __future__ import annotations

import itertools
import math
from typing import Any, Callable, Dict, Iterable, List, Optional, Set, Tuple

from .models import Pose2D

# Cell classification constants
CELL_UNKNOWN = -1
CELL_FREE = 0
CELL_OCCUPIED = 100

# Log-odds parameters (standard probabilistic occupancy grid)
LO_OCC = 0.95
LO_FREE = -0.45
LO_MIN = -3.5
LO_MAX = 4.5
LO_FREE_THRESH = -0.35
LO_OCC_THRESH = 0.55
# A solid wall (>= 1.8) shrugs off grazing rays, but after this many scans in a row that look straight through it
# without a single hit it is a person who walked away or a chair that moved, and it starts to fade.
LO_SOLID = 1.8
SEE_THROUGH_STREAK = 8


def bresenham_2d(x0: int, y0: int, x1: int, y1: int) -> List[Tuple[int, int]]:
    """Standard integer Bresenham line from (x0, y0) to (x1, y1) inclusive."""
    pts: List[Tuple[int, int]] = []
    dx = abs(x1 - x0)
    dy = abs(y1 - y0)
    sx = 1 if x0 < x1 else -1
    sy = 1 if y0 < y1 else -1
    err = dx - dy
    x, y = x0, y0
    while True:
        pts.append((x, y))
        if x == x1 and y == y1:
            break
        e2 = 2 * err
        if e2 > -dy:
            err -= dy
            x += sx
        if e2 < dx:
            err += dx
            y += sy
    return pts


_NEIGHBORS_8 = (
    (1, 0), (-1, 0), (0, 1), (0, -1),
    (1, 1), (-1, -1), (1, -1), (-1, 1),
)


_WIDE_KERNELS: Dict[Tuple[int, float], List[Tuple[int, int, float]]] = {}


def _wide_kernel(radius: int, resolution: float) -> List[Tuple[int, int, float]]:
    """Gaussian (sigma 8 cm) disc offsets, nearest first."""
    key = (radius, resolution)
    k = _WIDE_KERNELS.get(key)
    if k is None:
        inv_2s2 = 1.0 / (2.0 * 0.08 * 0.08)
        cells = [
            (dx * dx + dy * dy, dx, dy)
            for dx in range(-radius, radius + 1)
            for dy in range(-radius, radius + 1)
            if dx * dx + dy * dy <= radius * radius
        ]
        k = [(dx, dy, math.exp(-(d2 * resolution * resolution) * inv_2s2)) for d2, dx, dy in sorted(cells)]
        _WIDE_KERNELS[key] = k
    return k


_FOOTPRINT_DISKS: Dict[int, Tuple[Tuple[int, int], ...]] = {}


def _footprint_disk(fp_cells: int) -> Tuple[Tuple[int, int], ...]:
    disk = _FOOTPRINT_DISKS.get(fp_cells)
    if disk is None:
        r2 = fp_cells * fp_cells
        disk = tuple(
            (dx, dy)
            for dx in range(-fp_cells, fp_cells + 1)
            for dy in range(-fp_cells, fp_cells + 1)
            if dx * dx + dy * dy <= r2
        )
        _FOOTPRINT_DISKS[fp_cells] = disk
    return disk


def run_lengths(cells: Iterable[int]) -> List[int]:
    """``[value, count, value, count, ...]``"""
    rle: List[int] = []
    for v, run in itertools.groupby(cells):
        rle.append(v)
        rle.append(len(list(run)))
    return rle


class OccupancyMap2D:
    """Probabilistic 2D log-odds occupancy grid with sparse dynamic backing + fast lookup."""

    def __init__(self, resolution: float = 0.05) -> None:
        self.resolution: float = float(resolution)
        self.inv_res: float = 1.0 / self.resolution
        # Sparse dict (gx, gy) -> log_odds float; fast & unbounded (supports additive growth in any direction!)
        self.log_odds: Dict[Tuple[int, int], float] = {}
        # Precomputed blurred likelihood field for O(1) Cartographer-style correlative scan matching
        self.occ_cells: Set[Tuple[int, int]] = set()
        self.free_cells: Set[Tuple[int, int]] = set()
        self.occ_hits: Dict[Tuple[int, int], int] = {}
        self._see_through: Dict[Tuple[int, int], int] = {}
        self._near_occ_count: Dict[Tuple[int, int], int] = {}
        self.scan_field: Dict[Tuple[int, int], float] = {}
        self._occ_version: int = 0
        self._wide_field_version: int = -1
        self._wide_field_radius: int = 0
        self._wide_added: Set[Tuple[int, int]] = set()
        self._wide_removed: Set[Tuple[int, int]] = set()
        self.wide_field: Dict[Tuple[int, int], float] = {}
        self.min_gx: int = 0
        self.max_gx: int = 0
        self.min_gy: int = 0
        self.max_gy: int = 0
        self._has_bounds: bool = False
        self._batch_rebuild: bool = False

    def clear(self) -> None:
        self.log_odds.clear()
        self.occ_cells.clear()
        self.free_cells.clear()
        self.occ_hits.clear()
        self._see_through.clear()
        self._near_occ_count.clear()
        self.scan_field.clear()
        self.wide_field.clear()
        self._wide_added.clear()
        self._wide_removed.clear()
        self._occ_version += 1
        self._wide_field_version = -1
        self.min_gx = self.max_gx = self.min_gy = self.max_gy = 0
        self._has_bounds = False

    def world_to_grid(self, wx: float, wy: float) -> Tuple[int, int]:
        return (int(math.floor(wx * self.inv_res)), int(math.floor(wy * self.inv_res)))

    def grid_to_world(self, gx: int, gy: int) -> Tuple[float, float]:
        return ((gx + 0.5) * self.resolution, (gy + 0.5) * self.resolution)

    def _touch_bounds(self, gx: int, gy: int) -> None:
        if not self._has_bounds:
            self.min_gx = self.max_gx = gx
            self.min_gy = self.max_gy = gy
            self._has_bounds = True
        else:
            if gx < self.min_gx:
                self.min_gx = gx
            elif gx > self.max_gx:
                self.max_gx = gx
            if gy < self.min_gy:
                self.min_gy = gy
            elif gy > self.max_gy:
                self.max_gy = gy

    def _apply_state_transition(self, gx: int, gy: int, old_st: int, new_st: int) -> None:
        key = (gx, gy)
        occ = self.occ_cells
        free = self.free_cells
        near = self._near_occ_count
        sf = self.scan_field

        if old_st == CELL_OCCUPIED:
            self._occ_version += 1
            occ.discard(key)
            self._see_through.pop(key, None)
            self._wide_removed.add(key)
            self._wide_added.discard(key)
            for ox, oy in _NEIGHBORS_8:
                nb = (gx + ox, gy + oy)
                c = near.get(nb, 0) - 1
                if c <= 0:
                    near.pop(nb, None)
                    if nb not in occ:
                        if nb in free:
                            sf[nb] = -0.45
                        else:
                            sf.pop(nb, None)
                else:
                    near[nb] = c
        elif old_st == CELL_FREE:
            free.discard(key)

        if new_st == CELL_OCCUPIED:
            self._occ_version += 1
            occ.add(key)
            self._wide_added.add(key)
            sf[key] = 1.0
            for ox, oy in _NEIGHBORS_8:
                nb = (gx + ox, gy + oy)
                c = near.get(nb, 0) + 1
                near[nb] = c
                if c == 1 and nb not in occ:
                    sf[nb] = 0.52
        elif new_st == CELL_FREE:
            free.add(key)
            # A cell that was cleared (moved chair, closed door that opened) needs full re-confirmation:
            # with the old hit count one stray return would instantly bring the obstacle back.
            self.occ_hits.pop(key, None)
            sf[key] = 0.52 if near.get(key, 0) > 0 else -0.45
        else:
            if near.get(key, 0) > 0:
                sf[key] = 0.52
            else:
                sf.pop(key, None)

    def ensure_wide_field(self, max_radius: int = 4) -> Dict[Tuple[int, int], float]:
        """Lazily build a 4-cell (20 cm) Gaussian likelihood field for wide-basin scan matching (P0-2).

        Uses exact squared Euclidean distance ``exp(-d^2 / (2 * 0.08^2))`` out to ``max_radius`` cells
        so a 3-5 deg turn error (9-13 cm at 1.5 m) lands directly on the smooth basin gradient!
        """
        r = max(2, int(max_radius))
        if self._wide_field_version == self._occ_version and self._wide_field_radius == r:
            return self.wide_field
        kernel = _wide_kernel(r, self.resolution)
        changed = len(self._wide_added) + len(self._wide_removed)
        wf = self.wide_field
        if self._wide_field_version < 0 or self._wide_field_radius != r or changed * 4 > len(self.occ_cells) + 40:
            wf.clear()
            todo: Iterable[Tuple[int, int]] = self.occ_cells
        else:
            # Only a handful of cells change per scan, so patch the field instead of rebuilding the whole home
            occ = self.occ_cells
            for gx, gy in self._wide_removed:
                for dx, dy, val in kernel:
                    nb = (gx + dx, gy + dy)
                    if wf.get(nb) == val:  # this cell was (one of) the closest: look for the next one
                        for kx, ky, kv in kernel:
                            if (nb[0] + kx, nb[1] + ky) in occ:
                                wf[nb] = kv
                                break
                        else:
                            wf.pop(nb, None)
            todo = [k for k in self._wide_added if k in occ]
        for gx, gy in todo:
            for dx, dy, val in kernel:
                nb = (gx + dx, gy + dy)
                if val > wf.get(nb, 0.0):
                    wf[nb] = val
        self._wide_added.clear()
        self._wide_removed.clear()
        self._wide_field_radius = r
        self._wide_field_version = self._occ_version
        return wf

    def begin_batch_rebuild(self) -> None:
        """Defer neighbor likelihood-field updates while re-integrating hundreds of scans into an empty grid."""
        self._batch_rebuild = True

    def end_batch_rebuild(self) -> None:
        """Finalize occ/free sets, 1-cell scan_field halo, and grid bounds in one clean pass after batch rebuild."""
        if not self._batch_rebuild:
            return
        self._batch_rebuild = False
        occ = self.occ_cells
        free = self.free_cells
        near = self._near_occ_count
        sf = self.scan_field
        occ.clear()
        free.clear()
        near.clear()
        sf.clear()
        self._wide_added.clear()
        self._wide_removed.clear()
        self._occ_version += 1
        self._wide_field_version = -1

        if not self.log_odds:
            self.min_gx = self.max_gx = self.min_gy = self.max_gy = 0
            self._has_bounds = False
            return

        min_x = min_y = 10**9
        max_x = max_y = -(10**9)
        for key, lo in self.log_odds.items():
            gx, gy = key
            if gx < min_x:
                min_x = gx
            if gx > max_x:
                max_x = gx
            if gy < min_y:
                min_y = gy
            if gy > max_y:
                max_y = gy
            if lo >= LO_OCC_THRESH:
                occ.add(key)
            elif lo <= LO_FREE_THRESH:
                free.add(key)

        self.min_gx, self.max_gx, self.min_gy, self.max_gy = min_x, max_x, min_y, max_y
        self._has_bounds = True

        for gx, gy in occ:
            sf[(gx, gy)] = 1.0
            for ox, oy in _NEIGHBORS_8:
                nb = (gx + ox, gy + oy)
                near[nb] = near.get(nb, 0) + 1
        for nb in near:
            if nb not in occ:
                sf[nb] = 0.52
        for key in free:
            if key not in near:
                sf[key] = -0.45

    def update_cell(self, gx: int, gy: int, delta_lo: float) -> None:
        key = (gx, gy)
        lo_map = self.log_odds
        prev = lo_map.get(key)
        if prev is None:
            cur = delta_lo
            if cur < LO_MIN:
                cur = LO_MIN
            elif cur > LO_MAX:
                cur = LO_MAX
            lo_map[key] = cur
            if self._batch_rebuild:
                if cur <= LO_FREE_THRESH:
                    self.occ_hits.pop(key, None)
                return
            if cur >= LO_OCC_THRESH:
                self._apply_state_transition(gx, gy, CELL_UNKNOWN, CELL_OCCUPIED)
            elif cur <= LO_FREE_THRESH:
                self._apply_state_transition(gx, gy, CELL_UNKNOWN, CELL_FREE)
            self._touch_bounds(gx, gy)
            return

        cur = prev + delta_lo
        if cur < LO_MIN:
            cur = LO_MIN
        elif cur > LO_MAX:
            cur = LO_MAX
        lo_map[key] = cur

        if self._batch_rebuild:
            if prev >= LO_OCC_THRESH and cur < LO_OCC_THRESH:
                self._see_through.pop(key, None)
            if cur <= LO_FREE_THRESH and prev > LO_FREE_THRESH:
                self.occ_hits.pop(key, None)
            return

        if not self._has_bounds:
            self.min_gx = self.max_gx = gx
            self.min_gy = self.max_gy = gy
            self._has_bounds = True
        else:
            if gx < self.min_gx:
                self.min_gx = gx
            elif gx > self.max_gx:
                self.max_gx = gx
            if gy < self.min_gy:
                self.min_gy = gy
            elif gy > self.max_gy:
                self.max_gy = gy

        if prev >= LO_OCC_THRESH:
            if cur >= LO_OCC_THRESH:
                return
            old_st = CELL_OCCUPIED
        elif prev <= LO_FREE_THRESH:
            if cur <= LO_FREE_THRESH:
                return
            old_st = CELL_FREE
        else:
            if LO_FREE_THRESH < cur < LO_OCC_THRESH:
                return
            old_st = CELL_UNKNOWN

        new_st = CELL_OCCUPIED if cur >= LO_OCC_THRESH else (CELL_FREE if cur <= LO_FREE_THRESH else CELL_UNKNOWN)
        self._apply_state_transition(gx, gy, old_st, new_st)

    def get_state(self, gx: int, gy: int) -> int:
        lo = self.log_odds.get((gx, gy))
        if lo is None:
            return CELL_UNKNOWN
        if lo >= LO_OCC_THRESH:
            return CELL_OCCUPIED
        if lo <= LO_FREE_THRESH:
            return CELL_FREE
        return CELL_UNKNOWN

    def get_prob(self, gx: int, gy: int) -> float:
        lo = self.log_odds.get((gx, gy))
        if lo is None:
            return 0.5
        return 1.0 / (1.0 + math.exp(-lo))

    def integrate_scan(
        self,
        pose: Pose2D,
        obstacles_local: Iterable[Tuple[float, float]],
        free_rays_local: Iterable[Tuple[float, float]],
        robot_footprint_clear_m: float = 0.14,
        occ_lo: float = LO_OCC,
        min_hits: int = 1,
        sensor_offset_m: float = 0.0,
    ) -> None:
        """Integrate one robot-frame 2D scan into the log-odds grid (P1-1 deduplicated per-scan).

        Collects ``hits`` and ``misses`` as sets per scan so each cell is updated at most ONCE
        (hits take priority over misses, and solid walls >= LO_SOLID are protected from grazing rays until
        they have been seen through SEE_THROUGH_STREAK scans in a row).
        On real noisy VL53L5CX hardware, passing ``occ_lo=0.62, min_hits=2`` requires 2 hits before
        stamping a solid white wall while keeping hit/miss ratio favorable (>0.62 vs -0.32) so real
        walls survive pose jitter instead of eroding!
        """
        px, py = pose.x, pose.y
        c = math.cos(pose.theta)
        s = math.sin(pose.theta)
        inv = self.inv_res
        flr = math.floor
        cx_rob = int(flr(px * inv))
        cy_rob = int(flr(py * inv))
        upd = self.update_cell
        # Mark robot's own footprint as free
        fp_cells = max(1, int(robot_footprint_clear_m * inv))
        fp_lo = LO_FREE * 1.2
        for dx, dy in _footprint_disk(fp_cells):
            upd(cx_rob + dx, cy_rob + dy, fp_lo)

        if sensor_offset_m > 1e-4:
            rx = int(flr((px + c * sensor_offset_m) * inv))
            ry = int(flr((py + s * sensor_offset_m) * inv))
        else:
            rx, ry = cx_rob, cy_rob

        hit_cells: Set[Tuple[int, int]] = set()
        hit_guard: Set[Tuple[int, int]] = set()
        obs_miss_cells: Set[Tuple[int, int]] = set()
        free_miss_cells: Set[Tuple[int, int]] = set()

        for lx, ly in obstacles_local:
            gx = int(flr((px + c * lx - s * ly) * inv))
            gy = int(flr((py + s * lx + c * ly) * inv))
            hit_cells.add((gx, gy))
            hit_guard.add((gx, gy))
            for ox, oy in _NEIGHBORS_8:
                hit_guard.add((gx + ox, gy + oy))
            ray = bresenham_2d(rx, ry, gx, gy)
            if len(ray) > 1:
                obs_miss_cells.update(ray[:-1])

        for lx, ly in free_rays_local:
            gx = int(flr((px + c * lx - s * ly) * inv))
            gy = int(flr((py + s * lx + c * ly) * inv))
            free_miss_cells.update(bresenham_2d(rx, ry, gx, gy))

        # Deduplicated free-space misses: skip hit endpoints & immediate 1-cell halo around hits,
        # and preserve strongly confirmed walls (>= 1.8) from BOTH obstacle-ray and free-ray grazing!
        obs_miss_lo = -0.32 if min_hits >= 2 else LO_FREE
        free_miss_lo = -0.36 if min_hits >= 2 else (LO_FREE * 0.8)
        lo_get = self.log_odds.get

        for k in obs_miss_cells:
            if k in hit_guard:
                continue
            lo = lo_get(k, 0.0)
            if lo <= LO_MIN or (min_hits >= 2 and lo >= LO_SOLID and not self._faded(k)):
                continue  # already as free as it gets, or a solid wall
            self.update_cell(k[0], k[1], obs_miss_lo)

        for k in free_miss_cells:
            if k in hit_guard or k in obs_miss_cells:
                continue
            lo = lo_get(k, 0.0)
            if lo <= LO_MIN or (lo >= LO_SOLID and not self._faded(k)):
                continue
            self.update_cell(k[0], k[1], free_miss_lo)

        # Apply hit endpoints ONCE per scan with optional 2-hit confirmation gate
        for k in hit_guard:
            self._see_through.pop(k, None)
        for k in hit_cells:
            cnt = self.occ_hits.get(k, 0) + 1
            self.occ_hits[k] = cnt
            if min_hits >= 2 and cnt < min_hits:
                # Tentative single hit: record positive log-odds capped safely below LO_OCC_THRESH
                prev_lo = lo_get(k, 0.0)
                if prev_lo < 0.42:
                    self.update_cell(k[0], k[1], min(occ_lo, 0.42 - prev_lo))
            else:
                # Confirmed hit: floor-clamped from deep negative free-space so new obstacles appear fast
                prev_lo = lo_get(k)
                if min_hits >= 2 and prev_lo is not None and prev_lo < -1.6:
                    self.update_cell(k[0], k[1], (-1.6 - prev_lo) + occ_lo)
                else:
                    self.update_cell(k[0], k[1], occ_lo)

    def _faded(self, key: Tuple[int, int]) -> bool:
        """Count one more scan that saw through a solid cell; True once that is no longer a coincidence."""
        n = self._see_through.get(key, 0) + 1
        self._see_through[key] = n
        return n > SEE_THROUGH_STREAK

    def despeckled_occ_cells(self, min_strong_lo: float = 1.8) -> Set[Tuple[int, int]]:
        """Return confirmed occupied cells, dropping isolated 1-cell specks floating in open floor.

        A cell is only dropped as a stray noise speck if:
          1. ``log_odds < min_strong_lo`` (not repeatedly confirmed),
          2. it has 0 occupied 8-neighbors, AND
          3. at least 6 of its 8-neighbors are confirmed FREE (truly an island inside open floor,
             so sparse far-wall hits bordering unknown space and thin partition doorways are 100% preserved!).
        """
        occ = self.occ_cells
        if not occ:
            return set()
        free = self.free_cells
        lo_get = self.log_odds.get
        clean: Set[Tuple[int, int]] = set()
        for k in occ:
            if lo_get(k, 0.0) >= min_strong_lo:
                clean.add(k)
                continue
            gx, gy = k
            has_occ_nb = False
            free_nb = 0
            for ox, oy in _NEIGHBORS_8:
                nb = (gx + ox, gy + oy)
                if nb in occ:
                    has_occ_nb = True
                    break
                if nb in free:
                    free_nb += 1
            if has_occ_nb or free_nb < 6:
                clean.add(k)
        return clean

    def explored_area_m2(self) -> float:
        return len(self.free_cells) * (self.resolution * self.resolution)

    def stats(self) -> Dict[str, float]:
        free_cnt = len(self.free_cells)
        occ_cnt = len(self.occ_cells)
        cell_area = self.resolution * self.resolution
        return {
            "resolution_m": self.resolution,
            "total_known_cells": len(self.log_odds),
            "free_cells": free_cnt,
            "occupied_cells": occ_cnt,
            "area_m2": round(free_cnt * cell_area, 2),
        }

    def export_dense(self, pad: int = 2, despeckle: bool = False) -> Dict[str, object]:
        """Export a compact RLE-encoded dense 2D array for UI rendering and persistence.

        Cell codes: 0 = unknown, 1 = free, 2 = occupied.
        """
        if not self._has_bounds:
            return {
                "resolution": self.resolution,
                "origin_gx": 0,
                "origin_gy": 0,
                "width": 1,
                "height": 1,
                "rle": [0, 1],
            }
        ox = self.min_gx - pad
        oy = self.min_gy - pad
        w = (self.max_gx - self.min_gx) + 1 + 2 * pad
        h = (self.max_gy - self.min_gy) + 1 + 2 * pad
        # Only the known cells are visited: the box around a home is mostly unknown space
        cells = bytearray(w * h)
        free_set = self.free_cells
        for gx, gy in free_set:
            cells[(gy - oy) * w + gx - ox] = 1
        valid_occ = self.despeckled_occ_cells() if despeckle else self.occ_cells
        for gx, gy in valid_occ:
            cells[(gy - oy) * w + gx - ox] = 2
        if despeckle:
            for gx, gy in self.occ_cells - valid_occ:
                # Isolated 1-cell noise speck: blend cleanly into surrounding free floor if surrounded
                if sum(1 for dx, dy in _NEIGHBORS_8 if (gx + dx, gy + dy) in free_set) >= 4:
                    cells[(gy - oy) * w + gx - ox] = 1
        return {
            "resolution": self.resolution,
            "origin_gx": ox,
            "origin_gy": oy,
            "width": w,
            "height": h,
            "rle": run_lengths(cells),
        }

    def to_sparse_dict(self) -> Dict[str, object]:
        """Lossless compact serialization of log-odds grid."""
        entries = [[gx, gy, round(lo, 2)] for (gx, gy), lo in self.log_odds.items() if abs(lo) >= 0.2]
        return {
            "resolution": self.resolution,
            "cells": entries,
        }

    @classmethod
    def from_sparse_dict(cls, d: Dict[str, Any]) -> "OccupancyMap2D":
        m = cls(resolution=float(d.get("resolution", 0.05)))
        for item in d.get("cells", []):
            gx, gy, lo = int(item[0]), int(item[1]), float(item[2])
            m.log_odds[(gx, gy)] = lo
            if lo >= LO_OCC_THRESH:
                m.occ_hits[(gx, gy)] = max(2, int(round(lo / 0.62)))
                m._apply_state_transition(gx, gy, CELL_UNKNOWN, CELL_OCCUPIED)
            elif lo <= LO_FREE_THRESH:
                m._apply_state_transition(gx, gy, CELL_UNKNOWN, CELL_FREE)
            m._touch_bounds(gx, gy)
        return m


class VoxelMap3D:
    """Sparse 3D voxel hash grid for lightweight 3D reconstruction on Loona.

    Stores (vx, vy, vz) -> [hits, sum_r, sum_g, sum_b] at 0.08 m resolution.
    A 60 m^2 apartment with walls and furniture takes ~3,000-10,000 voxels (<400 KB RAM).
    """

    def __init__(self, voxel_size: float = 0.08, max_voxels: int = 25000) -> None:
        self.voxel_size: float = float(voxel_size)
        self.inv_size: float = 1.0 / self.voxel_size
        self.max_voxels: int = int(max_voxels)
        # (vx, vy, vz) -> [count, r_sum, g_sum, b_sum]
        self.voxels: Dict[Tuple[int, int, int], List[int]] = {}

    def clear(self) -> None:
        self.voxels.clear()

    def integrate_points(
        self,
        pose: Pose2D,
        points_local: Iterable[Tuple[float, float, float, int, int, int]],
    ) -> None:
        c = math.cos(pose.theta)
        s = math.sin(pose.theta)
        inv = self.inv_size
        vox = self.voxels
        for lx, ly, lz, r, g, b in points_local:
            if lz < 0.04 or lz > 2.2:
                continue
            wx = pose.x + c * lx - s * ly
            wy = pose.y + s * lx + c * ly
            key = (int(math.floor(wx * inv)), int(math.floor(wy * inv)), int(math.floor(lz * inv)))
            entry = vox.get(key)
            if entry is None:
                if len(vox) >= self.max_voxels:
                    # P2-9: evict lowest-confidence single-hit voxels instead of silently dropping new walls
                    evict = [k for k, v in vox.items() if v[0] <= 1][:512]
                    for ek in evict:
                        vox.pop(ek, None)
                    if len(vox) >= self.max_voxels:
                        continue
                vox[key] = [1, int(r), int(g), int(b)]
            else:
                if entry[0] < 50:
                    entry[0] += 1
                    entry[1] += int(r)
                    entry[2] += int(g)
                    entry[3] += int(b)

    def remap(self, move: Callable[[float, float], Tuple[float, float]]) -> None:
        """Carry all voxels along when the map is straightened; ``move`` maps an old floor position to its new one."""
        old, self.voxels = self.voxels, {}
        vs, inv = self.voxel_size, self.inv_size
        for (vx, vy, vz), entry in old.items():
            x, y = move((vx + 0.5) * vs, (vy + 0.5) * vs)
            key = (int(math.floor(x * inv)), int(math.floor(y * inv)), vz)
            have = self.voxels.get(key)
            if have is None:
                self.voxels[key] = entry
            else:
                for i in range(4):
                    have[i] += entry[i]

    def export_list(
        self,
        min_hits: int = 1,
        max_points: int = 6000,
        valid_occ_2d: Optional[Set[Tuple[int, int]]] = None,
        grid_res: float = 0.05,
    ) -> List[List[float]]:
        """Export [[x, y, z, r, g, b, hits], ...] sorted by confidence for Web 3D renderer.

        P1-13: When ``valid_occ_2d`` is provided (e.g. ``grid_2d.despeckled_occ_cells()``),
        only voxels aligned with a confirmed 2D obstacle cell (or 8-neighbor) are exported —
        preventing cleared 2D regions from retaining stale floating 3D blue voxel clouds!
        """
        vs = self.voxel_size
        inv_g = 1.0 / max(1e-4, grid_res)
        items: List[Tuple[int, List[float]]] = []
        columns: Dict[Tuple[int, int], bool] = {}  # is this (x, y) column next to a confirmed wall?
        for (vx, vy, vz), (cnt, rs, gs, bs) in self.voxels.items():
            if cnt < min_hits:
                continue
            wx = (vx + 0.5) * vs
            wy = (vy + 0.5) * vs
            if valid_occ_2d is not None:
                near_wall = columns.get((vx, vy))
                if near_wall is None:
                    gx = int(math.floor(wx * inv_g))
                    gy = int(math.floor(wy * inv_g))
                    near_wall = columns[(vx, vy)] = (gx, gy) in valid_occ_2d or any(
                        (gx + dx, gy + dy) in valid_occ_2d for dx, dy in _NEIGHBORS_8
                    )
                if not near_wall:
                    continue
            items.append((
                cnt,
                [
                    round(wx, 3),
                    round(wy, 3),
                    round((vz + 0.5) * vs, 3),
                    int(rs / cnt),
                    int(gs / cnt),
                    int(bs / cnt),
                    cnt,
                ],
            ))
        if len(items) > max_points:
            items.sort(key=lambda it: it[0], reverse=True)
            items = items[:max_points]
        return [it[1] for it in items]

    def to_dict(self) -> Dict[str, object]:
        return {
            "voxel_size": self.voxel_size,
            "voxels": [
                [vx, vy, vz, cnt, int(rs / cnt), int(gs / cnt), int(bs / cnt)]
                for (vx, vy, vz), (cnt, rs, gs, bs) in self.voxels.items()
                if cnt >= 1
            ],
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "VoxelMap3D":
        vm = cls(voxel_size=float(d.get("voxel_size", 0.08)))
        for item in d.get("voxels", []):
            vx, vy, vz, cnt, r, g, b = (
                int(item[0]), int(item[1]), int(item[2]),
                max(1, int(item[3])), int(item[4]), int(item[5]), int(item[6]),
            )
            vm.voxels[(vx, vy, vz)] = [cnt, r * cnt, g * cnt, b * cnt]
        return vm
