"""Wavefront Frontier Detection (WFD) & Autonomous Next-Best-View Home Explorer.

Implements classic vacuum-robot autonomous exploration:
  1. Finds all frontier cells (free cells adjacent to unknown cells).
  2. Clusters adjacent frontier cells into connected frontier arcs.
  3. Scores each frontier cluster by ``information_gain / (travel_distance + turn_penalty)``
     while excluding blacklisted unreachable frontiers and No-Go zones.
  4. Plans a smooth global A* path to the best reachable frontier and coordinates 360-degree
     visual+ToF scans at arrival so 45-deg narrow-FOV sensors map rooms thoroughly!
"""
from __future__ import annotations

import collections
import math
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple, Union

from .models import NoGoZone, Pose2D, angle_diff, wrap_angle
from .occupancy_map import OccupancyMap2D, bresenham_2d
from .planner import GlobalCostmap, dijkstra_cost_field, reconstruct_path_from_tree

BlacklistLike = Union[Set[Tuple[int, int]], Dict[Tuple[int, int], Tuple[int, float]]]


def _is_bucket_blacklisted(bucket: Tuple[int, int], bl: Optional[BlacklistLike], now: float) -> bool:
    if not bl:
        return False
    if isinstance(bl, dict):
        entry = bl.get(bucket)
        if entry is None:
            return False
        return now < float(entry[1])
    return bucket in bl


def _split_large_cluster(
    comp: List[Tuple[int, int]], max_span_cells: int = 13, min_sub_cells: int = 3
) -> List[List[Tuple[int, int]]]:
    """Split large/ring frontier clusters (> 0.65 m) along their principal axis (P0-8).

    Prevents a surrounding ring frontier after a 360-deg sweep from placing its centroid
    directly on top of the robot (which previously caused instant arrival -> spin forever!).
    """
    if len(comp) < max(2 * min_sub_cells, 8):
        return [comp]
    xs = [c[0] for c in comp]
    ys = [c[1] for c in comp]
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    if max(span_x, span_y) <= max_span_cells:
        return [comp]
    mx = sum(xs) / len(comp)
    my = sum(ys) / len(comp)
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    sxy = sum((x - mx) * (y - my) for x, y in comp)
    # Principal eigenvector of 2x2 covariance
    ang = 0.5 * math.atan2(2.0 * sxy, sxx - syy)
    vx, vy = math.cos(ang), math.sin(ang)
    projs = sorted(((x - mx) * vx + (y - my) * vy, (x, y)) for x, y in comp)
    mid = len(projs) // 2
    left = [p[1] for p in projs[:mid]]
    right = [p[1] for p in projs[mid:]]
    if len(left) < min_sub_cells or len(right) < min_sub_cells:
        return [comp]
    return _split_large_cluster(left, max_span_cells, min_sub_cells) + _split_large_cluster(
        right, max_span_cells, min_sub_cells
    )


def best_unseen_heading_rad(
    grid: OccupancyMap2D,
    pose: Pose2D,
    max_range_m: float = 2.2,
    n_dirs: int = 16,
) -> Tuple[float, int]:
    """Raycast around 360 deg to find the heading revealing the most truly unseen cells (P0-8).

    Returns ``(best_heading_rad, unseen_cell_gain)`` so arrived frontiers do at most ONE
    purposeful turn toward real unknown space instead of blind left-spinning!
    """
    log_odds = grid.log_odds
    occ = grid.occ_cells
    sx, sy = grid.world_to_grid(pose.x, pose.y)
    best_th = pose.theta
    best_gain = 0
    fov_offsets = (-0.34, -0.17, 0.0, 0.17, 0.34)
    for k in range(n_dirs):
        th = wrap_angle(-math.pi + (2.0 * math.pi * k) / n_dirs)
        seen_unseen: Set[Tuple[int, int]] = set()
        for off in fov_offsets:
            ang = th + off
            ex = pose.x + max_range_m * math.cos(ang)
            ey = pose.y + max_range_m * math.sin(ang)
            gx1, gy1 = grid.world_to_grid(ex, ey)
            for cx, cy in bresenham_2d(sx, sy, gx1, gy1):
                key = (cx, cy)
                if key in occ:
                    break
                if key not in log_odds:
                    seen_unseen.add(key)
        gain = len(seen_unseen)
        if gain > best_gain:
            best_gain = gain
            best_th = th
    return best_th, best_gain


@dataclass
class FrontierCluster:
    """A connected frontier arc separating explored free space from unknown space."""

    centroid_xy: Tuple[float, float]
    size_cells: int
    score: float
    cells: List[Tuple[int, int]]

    def to_dict(self) -> Dict[str, object]:
        return {
            "x": round(self.centroid_xy[0], 3),
            "y": round(self.centroid_xy[1], 3),
            "size_cells": self.size_cells,
            "score": round(self.score, 3),
        }


def detect_frontiers(
    grid: OccupancyMap2D,
    robot_pose: Pose2D,
    no_go_zones: Optional[List[NoGoZone]] = None,
    min_cluster_cells: int = 4,
    blacklist: Optional[BlacklistLike] = None,
    suppressed: Optional[Set[Tuple[int, int]]] = None,
    robot_radius_m: float = 0.13,
    soft_margin_m: float = 0.35,
    costmap: Optional[GlobalCostmap] = None,
    now_ts: Optional[float] = None,
) -> List[FrontierCluster]:
    """Detect and rank exploration frontiers on the 2D log-odds occupancy grid (P0-8, P0-9)."""
    if costmap is None:
        costmap = GlobalCostmap(
            grid=grid,
            no_go_zones=no_go_zones,
            robot_radius_m=robot_radius_m,
            soft_margin_m=soft_margin_m,
        )
    now = time.time() if now_ts is None else float(now_ts)
    sup = suppressed or set()
    log_odds = grid.log_odds

    # P0-8: Strictly define frontier as confirmed FREE traversable cell adjacent to a cell
    # ABSENT from grid.log_odds (never 1-hit tentative obstacles with lo=0.42!).
    frontier_cells: Set[Tuple[int, int]] = set()
    cand_cells = costmap._traversable if costmap._traversable is not None else log_odds.keys()
    lo_get = log_odds.get
    for key in cand_cells:
        lo = lo_get(key)
        if lo is None or lo > -0.35:
            continue
        if costmap._traversable is None and not costmap.is_traversable(key[0], key[1]):
            continue
        gx, gy = key
        if (
            (gx + 1, gy) not in log_odds
            or (gx - 1, gy) not in log_odds
            or (gx, gy + 1) not in log_odds
            or (gx, gy - 1) not in log_odds
        ):
            frontier_cells.add(key)

    if not frontier_cells:
        return []

    # Step 2: Cluster adjacent frontier cells (8-connected) and split large/ring clusters <= 0.65 m
    visited: Set[Tuple[int, int]] = set()
    clusters: List[FrontierCluster] = []

    for start in frontier_cells:
        if start in visited:
            continue
        raw_comp: List[Tuple[int, int]] = []
        q = collections.deque([start])
        visited.add(start)
        while q:
            cx, cy = q.popleft()
            raw_comp.append((cx, cy))
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    if dx == 0 and dy == 0:
                        continue
                    nb = (cx + dx, cy + dy)
                    if nb in frontier_cells and nb not in visited:
                        visited.add(nb)
                        q.append(nb)

        if len(raw_comp) < min_cluster_cells:
            continue

        for comp in _split_large_cluster(raw_comp, max_span_cells=18, min_sub_cells=max(3, min_cluster_cells - 1)):
            if len(comp) < max(3, min_cluster_cells - 1):
                continue
            # P0-9: Filter individual cells against expiring blacklist & suppressed buckets (not whole cluster!)
            avail_cells = [
                c
                for c in comp
                if (c[0] // 7, c[1] // 7) not in sup
                and not _is_bucket_blacklisted((c[0] // 7, c[1] // 7), blacklist, now)
            ]
            if not avail_cells:
                continue

            mx = sum(c[0] for c in avail_cells) / len(avail_cells)
            my = sum(c[1] for c in avail_cells) / len(avail_cells)
            rep = min(avail_cells, key=lambda c: (c[0] - mx) ** 2 + (c[1] - my) ** 2)

            wx, wy = grid.grid_to_world(rep[0], rep[1])
            dist = math.hypot(wx - robot_pose.x, wy - robot_pose.y)
            bearing = math.atan2(wy - robot_pose.y, wx - robot_pose.x)
            turn_pen = 0.35 * abs(angle_diff(bearing, robot_pose.theta))

            info_gain = math.sqrt(float(len(avail_cells)))
            score = info_gain / (0.45 + dist + turn_pen)
            clusters.append(
                FrontierCluster(
                    centroid_xy=(wx, wy),
                    size_cells=len(avail_cells),
                    score=score,
                    cells=avail_cells,
                )
            )

    clusters.sort(key=lambda cl: cl.score, reverse=True)
    return clusters


def _first_departure_angle(
    came_from: Dict[Tuple[int, int], Tuple[int, int]],
    start_cell: Tuple[int, int],
    target_cell: Tuple[int, int],
    grid: OccupancyMap2D,
    robot_pose: Pose2D,
    look_steps: int = 9,
) -> float:
    """Compute the initial heading along the actual Dijkstra path (~0.45 m ahead of start).

    Prevents a frontier located just behind a wall from being mis-scored as 'straight ahead'
    when the navigable doorway detour actually leaves 150 deg behind the robot!
    """
    cur = target_cell
    chain: List[Tuple[int, int]] = [cur]
    steps = 0
    while cur in came_from and cur != start_cell and steps < 4000:
        cur = came_from[cur]
        chain.append(cur)
        steps += 1
    if len(chain) >= 2:
        # chain[-1] is start_cell; pick waypoint ~look_steps forward along the actual path
        pick_idx = max(0, len(chain) - 1 - min(look_steps, len(chain) - 1))
        gx, gy = chain[pick_idx]
        wx, wy = grid.grid_to_world(gx, gy)
        if math.hypot(wx - robot_pose.x, wy - robot_pose.y) >= 0.08:
            return math.atan2(wy - robot_pose.y, wx - robot_pose.x)
    wx, wy = grid.grid_to_world(target_cell[0], target_cell[1])
    return math.atan2(wy - robot_pose.y, wx - robot_pose.x)


def _find_outside_pocket_cell(
    costmap: GlobalCostmap,
    start_cell: Tuple[int, int],
    pocket_cells: Set[Tuple[int, int]],
    max_radius: int = 10,
) -> Optional[Tuple[int, int]]:
    """Find the nearest traversable cell OUTSIDE an isolated small inflation pocket without crossing walls.

    Solves the live rec3.zip bug where standing near a wall/chair at an intermediate radius created
    a 1-3 cell traversable island completely disconnected from 15+ real frontiers in the same room.
    """
    q: collections.deque = collections.deque([(start_cell[0], start_cell[1], 0)])
    visited: Set[Tuple[int, int]] = {start_cell}
    best: Optional[Tuple[int, int]] = None
    best_depth: Optional[int] = None
    best_score = -1e9
    hard_seeds = costmap._hard_seeds
    while q:
        cx, cy, depth = q.popleft()
        if best_depth is not None and depth > best_depth:
            break
        if depth >= max_radius:
            continue
        nd = depth + 1
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if dx == 0 and dy == 0:
                    continue
                nx, ny = cx + dx, cy + dy
                nb = (nx, ny)
                if nb in visited or nb in hard_seeds:
                    continue
                visited.add(nb)
                if nb not in pocket_cells and costmap.is_traversable(nx, ny):
                    sc = costmap._obs_dist_ch5.get(nb, costmap._soft_ch5) - 2.0 * math.hypot(
                        nx - start_cell[0], ny - start_cell[1]
                    )
                    if best_depth is None or sc > best_score:
                        best_depth = nd
                        best_score = sc
                        best = nb
                else:
                    q.append((nx, ny, nd))
    return best


def select_next_exploration_goal(
    grid: OccupancyMap2D,
    robot_pose: Pose2D,
    no_go_zones: Optional[List[NoGoZone]] = None,
    blacklist: Optional[BlacklistLike] = None,
    suppressed: Optional[Set[Tuple[int, int]]] = None,
    robot_radius_m: float = 0.13,
    soft_margin_m: float = 0.35,
    smooth_corners: bool = True,
    now_ts: Optional[float] = None,
    prefer_low_turns: bool = False,
) -> Tuple[Optional[FrontierCluster], Optional[List[Tuple[float, float]]], List[FrontierCluster]]:
    """Pick the highest-scoring reachable frontier using ONE costmap + ONE Dijkstra (P0-8, P0-9, P0-12).

    When ``prefer_low_turns=True`` (for robots with discrete hardware-IMU turns), uses vacuum-style
    perimeter/wall-following preference, realistic departure-angle turn cost, and anti-reversal
    hysteresis to maximize long straight runs and cut total turns in half.
    """
    costmap = GlobalCostmap(
        grid=grid,
        no_go_zones=no_go_zones,
        robot_radius_m=robot_radius_m,
        soft_margin_m=soft_margin_m,
    )
    frontiers = detect_frontiers(
        grid=grid,
        robot_pose=robot_pose,
        no_go_zones=no_go_zones,
        blacklist=blacklist,
        suppressed=suppressed,
        robot_radius_m=robot_radius_m,
        soft_margin_m=soft_margin_m,
        costmap=costmap,
        now_ts=now_ts,
    )
    if not frontiers:
        return None, None, []

    sg = grid.world_to_grid(robot_pose.x, robot_pose.y)
    start_cell = costmap.snap_to_traversable(sg[0], sg[1], max_radius=10)
    if start_cell is None:
        return None, None, frontiers

    # Single-pass Dijkstra gives true navigable cost to EVERY frontier cell at once!
    g_score, came_from = dijkstra_cost_field(costmap, start_cell)

    # Escape isolated tiny inflation pockets (rec3.zip fix: standing in a 2-cell island near a wall!)
    has_any_reach = any(c in g_score and c != start_cell for f in frontiers for c in f.cells)
    if (not has_any_reach) and len(g_score) < 120:
        alt_start = _find_outside_pocket_cell(costmap, start_cell, set(g_score.keys()), max_radius=10)
        if alt_start is not None:
            start_cell = alt_start
            g_score, came_from = dijkstra_cost_field(costmap, start_cell)

    best_cluster: Optional[FrontierCluster] = None
    best_target_cell: Optional[Tuple[int, int]] = None
    best_true_score = -1.0
    res = grid.resolution
    obs_dist = costmap.obs_dist

    for f in frontiers:
        # Test individual reachable cells in this frontier cluster (not just the centroid!)
        reach = [c for c in f.cells if c in g_score and c != start_cell]
        if not reach:
            continue
        # Prefer reachable cell near cluster center with lowest navigable path cost
        mx = sum(c[0] for c in reach) / len(reach)
        my = sum(c[1] for c in reach) / len(reach)
        target_cell = min(reach, key=lambda c: g_score[c] * 0.65 + math.hypot(c[0] - mx, c[1] - my))
        path_dist_m = g_score[target_cell] * res
        wx, wy = grid.grid_to_world(target_cell[0], target_cell[1])
        # Ignore frontiers sitting right underneath the robot (< 0.22 m) to prevent spin-in-place
        min_skip = 0.24 if prefer_low_turns else 0.18
        if math.hypot(wx - robot_pose.x, wy - robot_pose.y) < min_skip and len(frontiers) > 1:
            continue

        if prefer_low_turns:
            # Vacuum-style exploration: strongly reward zero-turn forward continuation (<= 22 deg ->
            # unbroken straight sweeps across rooms!), penalize > 95 deg double-turns heavily, and
            # gently prefer safe wall-perimeter bands (30..45 cm from walls) for crisp room contours.
            dep_bearing = _first_departure_angle(came_from, start_cell, target_cell, grid, robot_pose)
            signed_dth = angle_diff(dep_bearing, robot_pose.theta)
            abs_dth = abs(signed_dth)
            # Every turn > 95 deg requires TWO cmd-21 rotations + cool-down -> penalize heavily!
            turn_pen = 1.45 * abs_dth + (1.10 if abs_dth > math.radians(95.0) else 0.0)
            # Zero-turn forward-continuation bonus: keep driving straight until reaching a wall/corner!
            if abs_dth <= math.radians(22.0):
                fwd_bonus = 1.65
            elif abs_dth <= math.radians(48.0):
                fwd_bonus = 1.15
            else:
                fwd_bonus = 1.0
            # Mild perimeter preference: cells in the safe outer margin (30..45 cm from walls, never hugging lethal!)
            safe_perim_lo = costmap.lethal_cells + 2
            near_wall_frac = sum(1 for c in reach if obs_dist.get(c, 0) >= safe_perim_lo) / len(reach)
            wall_bonus = 1.0 + 0.18 * near_wall_frac
            # Gentle CCW right-wall-follow consistency bias so perimeter sweeps go monotonically around rooms
            sweep_bias = 1.08 if (-math.radians(85.0) <= signed_dth <= math.radians(22.0)) else 1.0
            eff_dist = max(0.65, path_dist_m)
            true_score = ((float(len(f.cells)) ** 0.60) * fwd_bonus * wall_bonus * sweep_bias) / (
                0.35 + eff_dist + turn_pen
            )
        else:
            bearing = math.atan2(wy - robot_pose.y, wx - robot_pose.x)
            turn_pen = 0.25 * abs(angle_diff(bearing, robot_pose.theta))
            true_score = (float(len(f.cells)) ** 0.62) / (0.45 + path_dist_m + turn_pen)

        if true_score > best_true_score:
            best_true_score = true_score
            best_cluster = FrontierCluster(
                centroid_xy=(wx, wy),
                size_cells=f.size_cells,
                score=true_score,
                cells=f.cells,
            )
            best_target_cell = target_cell

    if best_cluster is None or best_target_cell is None:
        return None, None, frontiers

    path = reconstruct_path_from_tree(
        costmap, came_from, start_cell, best_target_cell, smooth_corners=smooth_corners
    )
    if path is None or len(path) < 2:
        return None, None, frontiers
    return best_cluster, path, frontiers
