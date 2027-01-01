"""Global Inflated Costmap, 8-Connected Weighted A* Planner & Path Smoother (pure Python 3.8+).

Respects:
  - 2D occupied walls/obstacles inflated by Loona's physical radius (~0.13 m)
  - Soft safety clearance gradient (keeps Loona centered through doorways instead of hugging walls)
  - User-defined No-Go Zones (rectangles & virtual walls)
  - Automatic goal snapping (if user clicks slightly inside furniture/wall, snaps to nearest safe cell)
  - Line-of-sight shortcutting + smooth waypoint resampling for clean vacuum-style trajectories
"""
from __future__ import annotations

import collections
import heapq
import math
from typing import Dict, List, Optional, Set, Tuple

from .models import NoGoZone, Pose2D
from .occupancy_map import CELL_FREE, CELL_OCCUPIED, LO_FREE_THRESH, LO_OCC_THRESH, OccupancyMap2D, bresenham_2d


class GlobalCostmap:
    """Inflated navigation costmap computed over the 2D occupancy grid + No-Go zones."""

    def __init__(
        self,
        grid: OccupancyMap2D,
        no_go_zones: Optional[List[NoGoZone]] = None,
        robot_radius_m: float = 0.145,
        soft_margin_m: float = 0.35,
        allow_unknown: bool = False,
    ) -> None:
        self.grid = grid
        self.allow_unknown = allow_unknown
        self.lethal_cells = max(1, int(math.ceil(robot_radius_m / grid.resolution)))
        self.soft_cells = max(self.lethal_cells + 1, int(math.ceil(soft_margin_m / grid.resolution)))
        # P1-6: 8-connected 5-7 chamfer distance (5 = 1.0 cell, 7 = 1.4 cells ~= sqrt(2))
        self._lethal_ch5 = max(5, int(math.ceil((robot_radius_m / grid.resolution) * 5.0)))
        self._soft_ch5 = max(self._lethal_ch5 + 5, int(math.ceil((soft_margin_m / grid.resolution) * 5.0)))
        self.blocked: Set[Tuple[int, int]] = set()
        self.obs_dist: Dict[Tuple[int, int], int] = {}
        self._obs_dist_ch5: Dict[Tuple[int, int], int] = {}
        self._penalty: Dict[Tuple[int, int], float] = {}
        self._traversable: Optional[Set[Tuple[int, int]]] = None
        self._hard_seeds: Set[Tuple[int, int]] = set()
        self._despeckled_occ: Set[Tuple[int, int]] = set()
        self._build(no_go_zones or [])

    def _build(self, zones: List[NoGoZone]) -> None:
        # Morphologically despeckle isolated 1-cell noise specks so stray ToF noise
        # inside open rooms never inflates into a 44 cm impenetrable barricade!
        self._despeckled_occ = self.grid.despeckled_occ_cells(min_strong_lo=1.8)
        seeds: Set[Tuple[int, int]] = set(self._despeckled_occ)
        # Rasterize no-go zones & virtual walls as hard obstacles
        for z in zones:
            if z.kind == "wall":
                g1 = self.grid.world_to_grid(z.x1, z.y1)
                g2 = self.grid.world_to_grid(z.x2, z.y2)
                for cx, cy in bresenham_2d(g1[0], g1[1], g2[0], g2[1]):
                    seeds.add((cx, cy))
            else:
                x_lo, x_hi = min(z.x1, z.x2), max(z.x1, z.x2)
                y_lo, y_hi = min(z.y1, z.y2), max(z.y1, z.y2)
                gx0, gy0 = self.grid.world_to_grid(x_lo, y_lo)
                gx1, gy1 = self.grid.world_to_grid(x_hi, y_hi)
                for gx in range(gx0, gx1 + 1):
                    for gy in range(gy0, gy1 + 1):
                        seeds.add((gx, gy))
        self._hard_seeds = seeds

        # P1-6: O(V) bucketed 8-connected 5-7 chamfer transform for isotropic circular clearance on 45-deg walls!
        max_d5 = self._soft_ch5
        lethal_d5 = self._lethal_ch5
        buckets: List[List[Tuple[int, int]]] = [[] for _ in range(max_d5 + 1)]
        dist5 = self._obs_dist_ch5
        for s in seeds:
            dist5[s] = 0
            self.obs_dist[s] = 0
            self.blocked.add(s)
            buckets[0].append(s)

        steps_8 = (
            (1, 0, 5), (-1, 0, 5), (0, 1, 5), (0, -1, 5),
            (1, 1, 7), (1, -1, 7), (-1, 1, 7), (-1, -1, 7),
        )
        for d in range(max_d5):
            layer = buckets[d]
            if not layer:
                continue
            for cx, cy in layer:
                if dist5.get((cx, cy), max_d5 + 1) < d:
                    continue
                for dx, dy, w in steps_8:
                    nd = d + w
                    if nd > max_d5:
                        continue
                    nb = (cx + dx, cy + dy)
                    prev = dist5.get(nb)
                    if prev is None or nd < prev:
                        dist5[nb] = nd
                        self.obs_dist[nb] = nd // 5
                        if nd < lethal_d5:
                            self.blocked.add(nb)
                        buckets[nd].append(nb)

        denom = float(max(1, max_d5 - lethal_d5))
        pen_lut = [
            100.0 if d5 < lethal_d5 else 3.2 * ((max_d5 - d5) / denom) ** 2
            for d5 in range(max_d5 + 1)
        ]
        self._penalty = {k: pen_lut[d5] for k, d5 in dist5.items()}
        if not self.allow_unknown:
            blocked = self.blocked
            despeckled = self._despeckled_occ
            # Exact algebraic equivalence to get_state() + _despeckled_occ for all log-odds values
            self._traversable = {
                k
                for k, lo in self.grid.log_odds.items()
                if k not in blocked and (lo <= LO_FREE_THRESH or (lo >= LO_OCC_THRESH and k not in despeckled))
            }

    def is_traversable(self, gx: int, gy: int) -> bool:
        key = (gx, gy)
        if self._traversable is not None:
            return key in self._traversable
        if key in self.blocked:
            return False
        st = self.grid.get_state(gx, gy)
        if st == CELL_FREE:
            return True
        if st == CELL_OCCUPIED:
            # Isolated low-confidence 1-cell noise specks dropped by despeckling do not block paths
            return key not in self._despeckled_occ
        return self.allow_unknown

    def cell_penalty(self, gx: int, gy: int) -> float:
        return self._penalty.get((gx, gy), 0.0)

    def snap_to_traversable(
        self, gx: int, gy: int, max_radius: int = 12
    ) -> Optional[Tuple[int, int]]:
        """Snap a blocked start/goal cell via connected BFS through non-wall space (P1-6).

        Never jumps across a wall into a neighboring room!
        """
        if self.is_traversable(gx, gy):
            return (gx, gy)
        start = (gx, gy)
        start_is_seed = start in self._hard_seeds
        # Track (cell, exited_seed) so a tap directly on a wall/chair can step out of the seed
        # into adjacent free space, but once outside seeds it NEVER crosses another wall!
        q: collections.deque = collections.deque([(gx, gy, 0, start_is_seed)])
        visited: Set[Tuple[int, int]] = {start}
        best: Optional[Tuple[int, int]] = None
        best_depth: Optional[int] = None
        best_score = -1e9

        while q:
            cx, cy, depth, in_seed = q.popleft()
            if best_depth is not None and depth > best_depth:
                break
            if depth >= max_radius:
                continue
            nd = depth + 1
            for dx, dy, _c in _NEIGHBORS_8:
                nx, ny = cx + dx, cy + dy
                nb = (nx, ny)
                if nb in visited:
                    continue
                nb_is_seed = nb in self._hard_seeds
                # Never cross into a wall/no-go seed once in non-seed space!
                if nb_is_seed and (not in_seed or nd > 3):
                    continue
                visited.add(nb)
                if self.is_traversable(nx, ny):
                    sc = self._obs_dist_ch5.get(nb, self._soft_ch5) - 2.0 * math.hypot(nx - gx, ny - gy)
                    if best_depth is None or sc > best_score:
                        best_depth = nd
                        best_score = sc
                        best = nb
                else:
                    q.append((nx, ny, nd, nb_is_seed))
        return best


_NEIGHBORS_8: Tuple[Tuple[int, int, float], ...] = (
    (1, 0, 1.0),
    (-1, 0, 1.0),
    (0, 1, 1.0),
    (0, -1, 1.0),
    (1, 1, 1.41421356),
    (1, -1, 1.41421356),
    (-1, 1, 1.41421356),
    (-1, -1, 1.41421356),
)


def _octile(ax: int, ay: int, bx: int, by: int) -> float:
    dx = abs(ax - bx)
    dy = abs(ay - by)
    return (dx + dy) + (1.41421356 - 2.0) * min(dx, dy)


def _line_is_clear(
    costmap: GlobalCostmap,
    a: Tuple[int, int],
    b: Tuple[int, int],
    min_clear_cells: int = 0,
) -> bool:
    for cx, cy in bresenham_2d(a[0], a[1], b[0], b[1]):
        if not costmap.is_traversable(cx, cy):
            return False
        if min_clear_cells > 0:
            d = costmap.obs_dist.get((cx, cy))
            if d is not None and d < min_clear_cells:
                return False
    return True


def _shortcut_and_resample(
    costmap: GlobalCostmap,
    grid_path: List[Tuple[int, int]],
    spacing_m: float = 0.22,
    smooth_corners: bool = True,
) -> List[Tuple[float, float]]:
    """Clearance-preserving line-of-sight string-pulling + optional corner smoothing & resampling.

    When ``smooth_corners=False`` (P0-10 for robots with exact hardware-IMU turns), skips Chaikin
    splitting and 0.22 m dense resampling, returning crisp straight-line vertices so the robot
    turns ONCE per corner and drives continuously straight without stop-turn-stop stuttering!
    """
    if not grid_path:
        return []
    # Never pull shortcuts tight around doorways/corners: require extra wall clearance on chords!
    safe_clear = costmap.lethal_cells + (1 if not smooth_corners else 2)
    anchors: List[Tuple[int, int]] = [grid_path[0]]
    i = 0
    n = len(grid_path)
    while i < n - 1:
        furthest = i + 1
        # Scan backward from end for longest safe-clearance chord
        for j in range(n - 1, i + 1, -1):
            if _line_is_clear(costmap, grid_path[i], grid_path[j], min_clear_cells=safe_clear):
                furthest = j
                break
        anchors.append(grid_path[furthest])
        i = furthest

    world_pts = [costmap.grid.grid_to_world(gx, gy) for gx, gy in anchors]
    if len(world_pts) <= 1:
        return [(round(p[0], 3), round(p[1], 3)) for p in world_pts]

    if not smooth_corners:
        # Merge near-collinear consecutive vertices (< 14 deg bend or < 0.16 m stub) strictly preserving
        # safe_clear (lethal_cells + 1) so shortcuts NEVER clip corners or chair legs!
        cur_pts = list(world_pts)
        for _ in range(3):
            if len(cur_pts) <= 2:
                break
            pruned: List[Tuple[float, float]] = [cur_pts[0]]
            changed = False
            for k in range(1, len(cur_pts) - 1):
                ax, ay = pruned[-1]
                bx, by = cur_pts[k]
                cx, cy = cur_pts[k + 1]
                d1 = math.hypot(bx - ax, by - ay)
                d2 = math.hypot(cx - bx, cy - by)
                can_skip = False
                if d1 < 0.16 and _line_is_clear(
                    costmap,
                    costmap.grid.world_to_grid(ax, ay),
                    costmap.grid.world_to_grid(cx, cy),
                    min_clear_cells=safe_clear,
                ):
                    can_skip = True
                elif d1 > 1e-4 and d2 > 1e-4:
                    cos_ang = ((bx - ax) * (cx - bx) + (by - ay) * (cy - by)) / (d1 * d2)
                    if cos_ang > 0.97 and _line_is_clear(
                        costmap,
                        costmap.grid.world_to_grid(ax, ay),
                        costmap.grid.world_to_grid(cx, cy),
                        min_clear_cells=safe_clear,
                    ):
                        can_skip = True
                if can_skip:
                    changed = True
                    continue
                pruned.append((bx, by))
            pruned.append(cur_pts[-1])
            cur_pts = pruned
            if not changed:
                break
        return [(round(x, 3), round(y, 3)) for x, y in cur_pts]

    # Corner rounding (Chaikin 1-pass on interior corners if still collision-free)
    if len(world_pts) >= 3:
        smoothed: List[Tuple[float, float]] = [world_pts[0]]
        for k in range(1, len(world_pts) - 1):
            p0 = world_pts[k - 1]
            p1 = world_pts[k]
            p2 = world_pts[k + 1]
            q1 = (0.25 * p0[0] + 0.75 * p1[0], 0.25 * p0[1] + 0.75 * p1[1])
            q2 = (0.75 * p1[0] + 0.25 * p2[0], 0.75 * p1[1] + 0.25 * p2[1])
            g1 = costmap.grid.world_to_grid(q1[0], q1[1])
            g2 = costmap.grid.world_to_grid(q2[0], q2[1])
            if (
                costmap.is_traversable(g1[0], g1[1])
                and costmap.is_traversable(g2[0], g2[1])
                and _line_is_clear(costmap, g1, g2)
            ):
                smoothed.append(q1)
                smoothed.append(q2)
            else:
                smoothed.append(p1)
        smoothed.append(world_pts[-1])
        world_pts = smoothed

    # Uniform spacing resampling
    out: List[Tuple[float, float]] = [world_pts[0]]
    for k in range(len(world_pts) - 1):
        ax, ay = world_pts[k]
        bx, by = world_pts[k + 1]
        seg = math.hypot(bx - ax, by - ay)
        if seg < 1e-4:
            continue
        steps = max(1, int(math.ceil(seg / spacing_m)))
        for s in range(1, steps + 1):
            t = s / steps
            out.append((round(ax + t * (bx - ax), 3), round(ay + t * (by - ay), 3)))
    return out


def dijkstra_cost_field(
    costmap: GlobalCostmap,
    start_cell: Tuple[int, int],
    max_expansions: Optional[int] = None,
) -> Tuple[Dict[Tuple[int, int], float], Dict[Tuple[int, int], Tuple[int, int]]]:
    """Single-pass 8-connected Dijkstra from ``start_cell`` across one costmap (P0-12).

    Gives exact navigable cost & parent pointers to EVERY frontier in one search instead of
    building 9 costmaps and running 8 separate A* queries!
    """
    open_heap: List[Tuple[float, Tuple[int, int]]] = [(0.0, start_cell)]
    g_score: Dict[Tuple[int, int], float] = {start_cell: 0.0}
    came_from: Dict[Tuple[int, int], Tuple[int, int]] = {}
    closed: Set[Tuple[int, int]] = set()
    expansions = 0
    if max_expansions is None:
        max_expansions = 30000 + 2 * len(costmap.grid.free_cells)

    trav = costmap._traversable
    pen_get = costmap._penalty.get
    g_get = g_score.get
    heappop = heapq.heappop
    heappush = heapq.heappush
    diag_step = 1.41421356

    if trav is not None:
        while open_heap and expansions < max_expansions:
            g_cur, cur = heappop(open_heap)
            if cur in closed:
                continue
            closed.add(cur)
            expansions += 1
            cx, cy = cur

            n_e = (cx + 1, cy)
            n_w = (cx - 1, cy)
            n_n = (cx, cy + 1)
            n_s = (cx, cy - 1)
            t_e = n_e in trav
            t_w = n_w in trav
            t_n = n_n in trav
            t_s = n_s in trav

            if t_e and n_e not in closed:
                tg = g_cur + 1.0 + pen_get(n_e, 0.0)
                if tg < g_get(n_e, 1e18):
                    g_score[n_e] = tg
                    came_from[n_e] = cur
                    heappush(open_heap, (tg, n_e))
            if t_w and n_w not in closed:
                tg = g_cur + 1.0 + pen_get(n_w, 0.0)
                if tg < g_get(n_w, 1e18):
                    g_score[n_w] = tg
                    came_from[n_w] = cur
                    heappush(open_heap, (tg, n_w))
            if t_n and n_n not in closed:
                tg = g_cur + 1.0 + pen_get(n_n, 0.0)
                if tg < g_get(n_n, 1e18):
                    g_score[n_n] = tg
                    came_from[n_n] = cur
                    heappush(open_heap, (tg, n_n))
            if t_s and n_s not in closed:
                tg = g_cur + 1.0 + pen_get(n_s, 0.0)
                if tg < g_get(n_s, 1e18):
                    g_score[n_s] = tg
                    came_from[n_s] = cur
                    heappush(open_heap, (tg, n_s))

            if t_e:
                if t_n:
                    nb = (cx + 1, cy + 1)
                    if nb not in closed and nb in trav:
                        tg = g_cur + diag_step + pen_get(nb, 0.0)
                        if tg < g_get(nb, 1e18):
                            g_score[nb] = tg
                            came_from[nb] = cur
                            heappush(open_heap, (tg, nb))
                if t_s:
                    nb = (cx + 1, cy - 1)
                    if nb not in closed and nb in trav:
                        tg = g_cur + diag_step + pen_get(nb, 0.0)
                        if tg < g_get(nb, 1e18):
                            g_score[nb] = tg
                            came_from[nb] = cur
                            heappush(open_heap, (tg, nb))
            if t_w:
                if t_n:
                    nb = (cx - 1, cy + 1)
                    if nb not in closed and nb in trav:
                        tg = g_cur + diag_step + pen_get(nb, 0.0)
                        if tg < g_get(nb, 1e18):
                            g_score[nb] = tg
                            came_from[nb] = cur
                            heappush(open_heap, (tg, nb))
                if t_s:
                    nb = (cx - 1, cy - 1)
                    if nb not in closed and nb in trav:
                        tg = g_cur + diag_step + pen_get(nb, 0.0)
                        if tg < g_get(nb, 1e18):
                            g_score[nb] = tg
                            came_from[nb] = cur
                            heappush(open_heap, (tg, nb))
        return g_score, came_from

    while open_heap and expansions < max_expansions:
        g_cur, cur = heapq.heappop(open_heap)
        if cur in closed:
            continue
        closed.add(cur)
        expansions += 1
        cx, cy = cur
        for dx, dy, step_cost in _NEIGHBORS_8:
            nx, ny = cx + dx, cy + dy
            nb = (nx, ny)
            if nb in closed or not costmap.is_traversable(nx, ny):
                continue
            if dx != 0 and dy != 0:
                if not costmap.is_traversable(cx + dx, cy) or not costmap.is_traversable(cx, cy + dy):
                    continue
            tentative_g = g_cur + step_cost + costmap.cell_penalty(nx, ny)
            if tentative_g < g_score.get(nb, 1e18):
                g_score[nb] = tentative_g
                came_from[nb] = cur
                heapq.heappush(open_heap, (tentative_g, nb))
    return g_score, came_from


def reconstruct_path_from_tree(
    costmap: GlobalCostmap,
    came_from: Dict[Tuple[int, int], Tuple[int, int]],
    start_cell: Tuple[int, int],
    goal_cell: Tuple[int, int],
    smooth_corners: bool = True,
) -> Optional[List[Tuple[float, float]]]:
    """Reconstruct and string-pull a collision-free world path from a Dijkstra parent map."""
    if goal_cell == start_cell:
        w = costmap.grid.grid_to_world(goal_cell[0], goal_cell[1])
        return [(round(w[0], 3), round(w[1], 3)), (round(w[0], 3), round(w[1], 3))]
    if goal_cell not in came_from:
        return None
    rev = [goal_cell]
    cur = goal_cell
    while cur in came_from:
        cur = came_from[cur]
        rev.append(cur)
        if len(rev) > 20000:
            return None
    if rev[-1] != start_cell:
        return None
    rev.reverse()
    return _shortcut_and_resample(costmap, rev, smooth_corners=smooth_corners)


def plan_global_path(
    grid: OccupancyMap2D,
    start_pose: Pose2D,
    goal_xy: Tuple[float, float],
    no_go_zones: Optional[List[NoGoZone]] = None,
    robot_radius_m: float = 0.13,
    soft_margin_m: float = 0.35,
    allow_unknown: bool = False,
    max_expansions: Optional[int] = None,
    smooth_corners: bool = True,
    costmap: Optional[GlobalCostmap] = None,
) -> Optional[List[Tuple[float, float]]]:
    """Compute a smooth collision-free global path from ``start_pose`` to ``goal_xy`` (meters)."""
    if costmap is None:
        costmap = GlobalCostmap(
            grid=grid,
            no_go_zones=no_go_zones,
            robot_radius_m=robot_radius_m,
            soft_margin_m=soft_margin_m,
            allow_unknown=allow_unknown,
        )
    sg = grid.world_to_grid(start_pose.x, start_pose.y)
    gg = grid.world_to_grid(goal_xy[0], goal_xy[1])

    start_cell = costmap.snap_to_traversable(sg[0], sg[1], max_radius=8)
    goal_cell = costmap.snap_to_traversable(gg[0], gg[1], max_radius=12)
    if start_cell is None or goal_cell is None:
        return None
    if start_cell == goal_cell:
        # The goal itself may lie inside a wall: only a goal that was not snapped is safe to approach exactly
        end = goal_xy if goal_cell == gg else grid.grid_to_world(goal_cell[0], goal_cell[1])
        return [(round(start_pose.x, 3), round(start_pose.y, 3)), (round(end[0], 3), round(end[1], 3))]

    open_heap: List[Tuple[float, float, Tuple[int, int]]] = []
    heapq.heappush(open_heap, (_octile(start_cell[0], start_cell[1], goal_cell[0], goal_cell[1]), 0.0, start_cell))
    came_from: Dict[Tuple[int, int], Tuple[int, int]] = {}
    g_score: Dict[Tuple[int, int], float] = {start_cell: 0.0}
    closed: Set[Tuple[int, int]] = set()
    expansions = 0
    if max_expansions is None:  # every reachable cell at most once, however large the home is
        max_expansions = 25000 + 2 * len(grid.free_cells)

    while open_heap and expansions < max_expansions:
        _f, g_cur, cur = heapq.heappop(open_heap)
        if cur in closed:
            continue
        if cur == goal_cell:
            # Reconstruct grid path
            rev = [cur]
            while cur in came_from:
                cur = came_from[cur]
                rev.append(cur)
            rev.reverse()
            return _shortcut_and_resample(costmap, rev, smooth_corners=smooth_corners)
        closed.add(cur)
        expansions += 1
        cx, cy = cur

        for dx, dy, step_cost in _NEIGHBORS_8:
            nx, ny = cx + dx, cy + dy
            nb = (nx, ny)
            if nb in closed:
                continue
            if not costmap.is_traversable(nx, ny):
                continue
            # Prevent diagonal corner-cutting through walls
            if dx != 0 and dy != 0:
                if not costmap.is_traversable(cx + dx, cy) or not costmap.is_traversable(cx, cy + dy):
                    continue
            tentative_g = g_cur + step_cost + costmap.cell_penalty(nx, ny)
            if tentative_g < g_score.get(nb, 1e18):
                g_score[nb] = tentative_g
                came_from[nb] = cur
                h = _octile(nx, ny, goal_cell[0], goal_cell[1])
                heapq.heappush(open_heap, (tentative_g + 1.05 * h, tentative_g, nb))

    return None
