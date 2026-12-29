"""Vacuum-robot-style Automatic Room Segmentation + Interactive Split/Merge/Tagging.

Algorithm (Bormann et al., ICRA 2016 "Room Segmentation: Survey, Implementation, and Analysis"
morphological + Voronoi watershed approach, tailored for 5 cm occupancy grids):
  1. Extract traversable free cells and rasterize user-drawn ``RoomDivider`` barriers.
  2. Compute exact multi-source BFS distance transform (clearance from walls & dividers).
  3. Find the best erosion threshold (doorway narrowing ~0.35-0.50 m half-width) that splits
     rooms through doorways into clean core connected components.
  4. Grow room cores outward via multi-source wavefront Voronoi dilation until all free cells
     are assigned to a room.
  5. Preserve user-assigned room tags (name, color, icon, semantic_tags) across additive
     learning & re-segmentation by maximum cell overlap matching!
"""
from __future__ import annotations

import collections
import math
from typing import Dict, List, Optional, Set, Tuple

from .models import ROOM_PALETTE, Room, RoomDivider
from .occupancy_map import OccupancyMap2D, bresenham_2d, run_lengths


def _rasterize_dividers(
    grid: OccupancyMap2D, dividers: List[RoomDivider]
) -> Set[Tuple[int, int]]:
    """Convert user-drawn room divider line segments into barrier sets."""
    blocked: Set[Tuple[int, int]] = set()
    for div in dividers:
        g1 = grid.world_to_grid(div.x1, div.y1)
        g2 = grid.world_to_grid(div.x2, div.y2)
        dx_abs = abs(g2[0] - g1[0])
        dy_abs = abs(g2[1] - g1[1])
        for cx, cy in bresenham_2d(g1[0], g1[1], g2[0], g2[1]):
            blocked.add((cx, cy))
            # Thicken by 1 orthogonal neighbor so 4/8-connected BFS cannot leak across diagonals
            if dy_abs >= dx_abs:
                blocked.add((cx + 1, cy))
            else:
                blocked.add((cx, cy + 1))
    return blocked


def _compute_wall_clearance(
    grid: OccupancyMap2D,
    free_cells: Set[Tuple[int, int]],
    divider_cells: Set[Tuple[int, int]],
) -> Dict[Tuple[int, int], int]:
    """Multi-source BFS distance (in grid cells) from every free cell to nearest wall/unknown/divider."""
    dist: Dict[Tuple[int, int], int] = {}
    q: collections.deque = collections.deque()

    # Seed boundary free cells (adjacent to occupied, unknown, or divider)
    for cx, cy in free_cells:
        if (cx, cy) in divider_cells:
            continue
        is_border = False
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nb = (cx + dx, cy + dy)
            if nb in divider_cells or nb not in free_cells:
                is_border = True
                break
        if is_border:
            dist[(cx, cy)] = 1
            q.append((cx, cy))

    while q:
        cx, cy = q.popleft()
        nd = dist[(cx, cy)] + 1
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nb = (cx + dx, cy + dy)
            if nb in free_cells and nb not in divider_cells and nb not in dist:
                dist[nb] = nd
                q.append(nb)
    return dist


def _connected_components(cells: Set[Tuple[int, int]]) -> List[Set[Tuple[int, int]]]:
    visited: Set[Tuple[int, int]] = set()
    comps: List[Set[Tuple[int, int]]] = []
    for start in cells:
        if start in visited:
            continue
        comp: Set[Tuple[int, int]] = set()
        q = collections.deque([start])
        visited.add(start)
        while q:
            cx, cy = q.popleft()
            comp.add((cx, cy))
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nb = (cx + dx, cy + dy)
                if nb in cells and nb not in visited:
                    visited.add(nb)
                    q.append(nb)
        comps.append(comp)
    return comps


def _fill_small_enclosed_holes(
    grid: OccupancyMap2D,
    free_cells: Set[Tuple[int, int]],
    divider_cells: Set[Tuple[int, int]],
    max_hole_area_m2: float = 0.15,
) -> Set[Tuple[int, int]]:
    """Fill tiny enclosed unknown pockets (< 0.15 m^2) inside rooms before distance transform (P1-12).

    Prevents unmapped shadow spots under a chair/table from acting like fake interior walls that
    split a single room into fragments.
    """
    if len(free_cells) < 25:
        return set(free_cells)
    xs = [c[0] for c in free_cells]
    ys = [c[1] for c in free_cells]
    x0, x1 = min(xs) - 1, max(xs) + 1
    y0, y1 = min(ys) - 1, max(ys) + 1
    occ = grid.despeckled_occ_cells()
    max_cells = max(4, int(round(max_hole_area_m2 / (grid.resolution * grid.resolution))))

    # Flood exterior from bounding-box border through all non-free cells
    ext: Set[Tuple[int, int]] = set()
    q: collections.deque = collections.deque()
    for gx in range(x0, x1 + 1):
        for gy in (y0, y1):
            if (gx, gy) not in free_cells:
                ext.add((gx, gy))
                q.append((gx, gy))
    for gy in range(y0 + 1, y1):
        for gx in (x0, x1):
            if (gx, gy) not in free_cells:
                ext.add((gx, gy))
                q.append((gx, gy))
    while q:
        cx, cy = q.popleft()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nx, ny = cx + dx, cy + dy
            if x0 <= nx <= x1 and y0 <= ny <= y1:
                nb = (nx, ny)
                if nb not in ext and nb not in free_cells:
                    ext.add(nb)
                    q.append(nb)

    filled = set(free_cells)
    seen_hole: Set[Tuple[int, int]] = set()
    for gx in range(x0 + 1, x1):
        for gy in range(y0 + 1, y1):
            k = (gx, gy)
            if k in filled or k in ext or k in occ or k in divider_cells or k in seen_hole:
                continue
            comp: List[Tuple[int, int]] = []
            hq = collections.deque([k])
            seen_hole.add(k)
            touches_occ = False
            while hq:
                hx, hy = hq.popleft()
                comp.append((hx, hy))
                for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                    nb = (hx + dx, hy + dy)
                    if nb in occ or nb in divider_cells:
                        touches_occ = True
                    elif nb not in filled and nb not in ext and nb not in seen_hole:
                        seen_hole.add(nb)
                        hq.append(nb)
            if len(comp) <= max_cells and not touches_occ:
                filled.update(comp)
    return filled


def _keep_named_rooms_apart(
    groups: Dict[int, Set[Tuple[int, int]]],
    temp_label: Dict[Tuple[int, int], int],
    existing_rooms: Dict[int, Room],
    existing_cell_map: Dict[Tuple[int, int], int],
    next_label: int,
) -> Dict[int, int]:
    """Undo joins of rooms the user has named separately; returns ``{region label: old room id}`` for named rooms.

    While the map grows, an open door can make two rooms look like one region for a moment. Without this one of the
    two names would be gone for good. A joined region is divided again along the old rooms, new floor going to the
    nearest one.
    """
    old_size = collections.Counter(rid for rid in existing_cell_map.values() if rid in existing_rooms)
    owner: Dict[int, int] = {}
    where: Dict[int, List[int]] = collections.defaultdict(list)
    for rid, room in existing_rooms.items():
        if not room.user_tagged or not old_size[rid]:
            continue
        hits = collections.Counter(temp_label.get(c) for c, r in existing_cell_map.items() if r == rid)
        hits.pop(None, None)
        if hits:
            lbl, cnt = max(hits.items(), key=lambda kv: (kv[1], -kv[0]))
            if cnt >= 0.5 * old_size[rid]:
                where[lbl].append(rid)
    for lbl, rids in sorted(where.items()):
        if len(rids) == 1:
            owner[lbl] = rids[0]
            continue
        cells = groups[lbl]
        new_labels = {rid: (lbl if i == 0 else next_label + i - 1) for i, rid in enumerate(sorted(rids))}
        next_label += len(rids) - 1
        grown: Dict[Tuple[int, int], int] = {}
        q: collections.deque = collections.deque()
        for c in sorted(cells):
            rid = existing_cell_map.get(c, 0)
            if rid in new_labels:
                grown[c] = new_labels[rid]
                q.append(c)
        while q:
            cx, cy = q.popleft()
            for nb in ((cx + 1, cy), (cx - 1, cy), (cx, cy + 1), (cx, cy - 1)):
                if nb in cells and nb not in grown:
                    grown[nb] = grown[(cx, cy)]
                    q.append(nb)
        for rid, new_lbl in new_labels.items():
            groups[new_lbl] = {c for c, l in grown.items() if l == new_lbl}
            owner[new_lbl] = rid
        temp_label.update(grown)
    return owner


def segment_rooms(
    grid: OccupancyMap2D,
    existing_rooms: Dict[int, Room],
    existing_cell_map: Dict[Tuple[int, int], int],
    dividers: List[RoomDivider],
    min_room_area_m2: float = 0.85,
    merged_anchor_pairs: Optional[List[Tuple[Tuple[float, float], Tuple[float, float]]]] = None,
) -> Tuple[Dict[int, Room], Dict[Tuple[int, int], int]]:
    """Automatically segment explored free space into rooms while preserving user tags & merges (P1-12).

    Returns ``(new_rooms_dict, new_room_cell_map)``.
    """
    free_cells: Set[Tuple[int, int]] = {
        k for k, lo in grid.log_odds.items() if lo <= -0.35
    }
    if len(free_cells) < 20:
        return dict(existing_rooms), dict(existing_cell_map)

    divider_cells = _rasterize_dividers(grid, dividers)
    valid_free = free_cells - divider_cells
    # P1-12: Fill enclosed unknown holes (< 0.15 m^2) so shadow pockets don't create false bottlenecks!
    clearance_free = _fill_small_enclosed_holes(grid, free_cells, divider_cells, max_hole_area_m2=0.15)
    clearance = _compute_wall_clearance(grid, clearance_free, divider_cells)
    if not clearance:
        return dict(existing_rooms), dict(existing_cell_map)

    cell_area = grid.resolution * grid.resolution
    min_core_cells = max(12, int(0.45 / cell_area))

    # Adaptive morphological doorway erosion: test thresholds around typical doorway half-width
    # (0.25 m .. 0.65 m). Use core retention + core-wider-than-neck check (P1-12) so real doorways
    # split cleanly while furniture clutter inside a single room never over-splits!
    max_clr = max(clearance.values())
    best_cores: List[Set[Tuple[int, int]]] = []
    best_score = -1.0

    # Candidate erosion radii in cells (for 5 cm grid: 5..13 cells = 25..65 cm half-width)
    min_thr = max(3, int(round(0.25 / grid.resolution)))
    max_thr = min(max_clr, int(round(0.65 / grid.resolution)))
    thresholds = list(range(min_thr, max(min_thr + 1, max_thr + 1)))

    for thr in thresholds:
        eroded = {c for c, d in clearance.items() if d >= thr and c in valid_free}
        if not eroded:
            continue
        comps = [c for c in _connected_components(eroded) if len(c) >= min_core_cells]
        if not comps:
            continue
        kept_cells = sum(len(c) for c in comps)
        covered_frac = kept_cells / max(1, len(valid_free))
        core_retention = kept_cells / max(1, len(eroded))
        n_rooms = len(comps)
        # P1-12: Require real room separation (each core genuinely wider than the eroded doorway neck
        # AND most eroded area retained in real room cores, not shattered furniture scraps!)
        if n_rooms > 1:
            if covered_frac < 0.14 or core_retention < 0.62:
                continue
            min_core_peak = min(max(clearance.get(c, 0) for c in comp) for comp in comps)
            if min_core_peak < thr + 2:
                continue
        if n_rooms <= 12:
            score = n_rooms * (0.25 + 0.55 * core_retention + 0.45 * covered_frac)
        else:
            score = 12.0 * covered_frac * 0.4
        if score > best_score:
            best_score = score
            best_cores = comps

    # Fallback: if map is still tiny (e.g. partial 1-room start), use all connected components of valid_free
    if not best_cores:
        best_cores = [
            c for c in _connected_components(valid_free) if len(c) >= max(10, int(0.25 / cell_area))
        ]
    if not best_cores:
        best_cores = [valid_free]

    # Sort cores deterministically by centroid (left-to-right, bottom-to-top)
    best_cores.sort(
        key=lambda comp: (
            round(sum(c[0] for c in comp) / len(comp), 1),
            round(sum(c[1] for c in comp) / len(comp), 1),
        )
    )

    # Multi-source wavefront Voronoi dilation from cores to assign every reachable free cell
    temp_label: Dict[Tuple[int, int], int] = {}
    q: collections.deque = collections.deque()
    for idx, comp in enumerate(best_cores, start=1):
        for cell in comp:
            temp_label[cell] = idx
            q.append(cell)

    while q:
        cx, cy = q.popleft()
        lbl = temp_label[(cx, cy)]
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            nb = (cx + dx, cy + dy)
            if nb in valid_free and nb not in temp_label:
                temp_label[nb] = lbl
                q.append(nb)

    # Assign any remaining isolated pockets (separated by dividers) as their own rooms if big enough
    next_tmp = len(best_cores) + 1
    remaining = valid_free - set(temp_label.keys())
    for comp in _connected_components(remaining):
        if len(comp) * cell_area >= min_room_area_m2 * 0.5:
            for cell in comp:
                temp_label[cell] = next_tmp
            next_tmp += 1

    # Group cells by temporary label and absorb tiny sliver regions into their largest neighbor
    groups: Dict[int, Set[Tuple[int, int]]] = collections.defaultdict(set)
    for cell, lbl in temp_label.items():
        groups[lbl].add(cell)

    min_cells = max(12, int(min_room_area_m2 / cell_area))
    for lbl in list(groups.keys()):
        if len(groups) <= 1:
            break
        cells = groups[lbl]
        if len(cells) >= min_cells:
            continue
        # Find most frequent neighbor label
        nb_counts: Dict[int, int] = collections.Counter()
        for cx, cy in cells:
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nl = temp_label.get((cx + dx, cy + dy))
                if nl is not None and nl != lbl:
                    nb_counts[nl] += 1
        if nb_counts:
            target_lbl = nb_counts.most_common(1)[0][0]
            for cell in cells:
                temp_label[cell] = target_lbl
                groups[target_lbl].add(cell)
            del groups[lbl]

    # Match temporary regions to existing rooms (preserve user tags during additive learning!)
    # Rooms named by the user come first and stay apart; the rest by overlap cell count.
    tmp_to_final: Dict[int, int] = _keep_named_rooms_apart(
        groups, temp_label, existing_rooms, existing_cell_map, max(list(groups) + [0]) + 1
    )
    used_old_ids: Set[int] = set(tmp_to_final.values())
    overlap_pairs: List[Tuple[int, int, int, int]] = []  # (is_user_tagged, overlap, tmp_lbl, old_rid)

    if existing_cell_map and existing_rooms:
        for tmp_lbl, cells in groups.items():
            old_counts: Dict[int, int] = collections.Counter()
            for cell in cells:
                old_rid = existing_cell_map.get(cell)
                if old_rid is not None and old_rid in existing_rooms:
                    old_counts[old_rid] += 1
            for old_rid, cnt in old_counts.items():
                if cnt >= max(8, int(len(cells) * 0.15)):
                    is_tagged = 1 if existing_rooms[old_rid].user_tagged else 0
                    overlap_pairs.append((is_tagged, cnt, tmp_lbl, old_rid))

    overlap_pairs.sort(reverse=True)
    for _tagged, _cnt, tmp_lbl, old_rid in overlap_pairs:
        if tmp_lbl in tmp_to_final or old_rid in used_old_ids:
            continue
        tmp_to_final[tmp_lbl] = old_rid
        used_old_ids.add(old_rid)

    # Lowest free number, so that a home with four rooms does not end up with a "Room 17"
    taken = set(existing_rooms) | used_old_ids
    next_room_id = 1
    for tmp_lbl in sorted(groups.keys()):
        if tmp_lbl not in tmp_to_final:
            while next_room_id in taken:
                next_room_id += 1
            tmp_to_final[tmp_lbl] = next_room_id
            taken.add(next_room_id)

    # Build final room_cell_map and Room metadata objects
    final_cell_map: Dict[Tuple[int, int], int] = {
        cell: tmp_to_final[lbl] for cell, lbl in temp_label.items() if lbl in tmp_to_final
    }

    # P1-12: Reapply persisted user room merges so automatic re-segmentation never re-splits them!
    if merged_anchor_pairs:
        for (ax, ay), (bx, by) in merged_anchor_pairs:
            ra = final_cell_map.get(grid.world_to_grid(ax, ay))
            rb = final_cell_map.get(grid.world_to_grid(bx, by))
            if ra is not None and rb is not None and ra != rb:
                keep_id = min(ra, rb)
                drop_id = max(ra, rb)
                if drop_id in existing_rooms and existing_rooms[drop_id].user_tagged and not (
                    keep_id in existing_rooms and existing_rooms[keep_id].user_tagged
                ):
                    keep_id, drop_id = drop_id, keep_id
                for k, v in list(final_cell_map.items()):
                    if v == drop_id:
                        final_cell_map[k] = keep_id

    return _build_rooms_from_cell_map(grid, final_cell_map, existing_rooms, clearance)


def _build_rooms_from_cell_map(
    grid: OccupancyMap2D,
    final_cell_map: Dict[Tuple[int, int], int],
    existing_rooms: Dict[int, Room],
    clearance: Dict[Tuple[int, int], int],
) -> Tuple[Dict[int, Room], Dict[Tuple[int, int], int]]:
    """Construct fresh ``Room`` metadata objects & adjacency from a cell->room_id map."""
    cell_area = grid.resolution * grid.resolution
    final_groups: Dict[int, Set[Tuple[int, int]]] = collections.defaultdict(set)
    for cell, rid in final_cell_map.items():
        final_groups[rid].add(cell)

    adj: Dict[int, Set[int]] = collections.defaultdict(set)
    for (cx, cy), rid in final_cell_map.items():
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1), (2, 0), (-2, 0), (0, 2), (0, -2)):
            nrid = final_cell_map.get((cx + dx, cy + dy))
            if nrid is not None and nrid != rid:
                adj[rid].add(nrid)
                adj[nrid].add(rid)

    final_rooms: Dict[int, Room] = {}
    for rid, cells in sorted(final_groups.items()):
        old = existing_rooms.get(rid)
        palette_color, palette_icon = ROOM_PALETTE[(rid - 1) % len(ROOM_PALETTE)]

        xs = [grid.grid_to_world(gx, gy)[0] for gx, gy in cells]
        ys = [grid.grid_to_world(gx, gy)[1] for gx, gy in cells]
        cx_w = sum(xs) / len(xs)
        cy_w = sum(ys) / len(ys)

        best_anchor_cell = max(
            cells,
            key=lambda c: (
                clearance.get(c, 0) * 1.4
                - math.hypot(grid.grid_to_world(c[0], c[1])[0] - cx_w, grid.grid_to_world(c[0], c[1])[1] - cy_w)
            ),
        )
        anchor_w = grid.grid_to_world(best_anchor_cell[0], best_anchor_cell[1])

        room = Room(
            room_id=rid,
            name=old.name if old else f"Camera {rid}",
            color=old.color if old else palette_color,
            icon=old.icon if old else palette_icon,
            user_tagged=old.user_tagged if old else False,
            centroid=(cx_w, cy_w),
            anchor=anchor_w,
            area_m2=len(cells) * cell_area,
            bbox=(min(xs), min(ys), max(xs), max(ys)),
            neighbors=sorted(adj.get(rid, set())),
            semantic_tags=list(old.semantic_tags) if old else [],
            cell_count=len(cells),
        )
        final_rooms[rid] = room

    return final_rooms, final_cell_map


def split_room_by_line(
    grid: OccupancyMap2D,
    existing_rooms: Dict[int, Room],
    existing_cell_map: Dict[Tuple[int, int], int],
    divider: RoomDivider,
    all_dividers: List[RoomDivider],
    min_part_area_m2: float = 0.35,
) -> Tuple[Dict[int, Room], Dict[Tuple[int, int], int]]:
    """Surgically split any existing room(s) bisected by ``divider`` without altering
    unrelated rooms or previous manual merges. Falls back to full ``segment_rooms`` if
    no rooms exist yet or the line does not disconnect an existing room.
    """
    if not existing_rooms or not existing_cell_map:
        return segment_rooms(grid, existing_rooms, existing_cell_map, all_dividers)

    cut_cells = _rasterize_dividers(grid, [divider])
    room_groups: Dict[int, Set[Tuple[int, int]]] = collections.defaultdict(set)
    for cell, rid in existing_cell_map.items():
        if rid in existing_rooms:
            room_groups[rid].add(cell)

    cell_area = grid.resolution * grid.resolution
    min_part_cells = max(10, int(min_part_area_m2 / cell_area))
    next_room_id = max(list(existing_rooms.keys()) + [0]) + 1

    new_cell_map: Dict[Tuple[int, int], int] = {}
    did_split = False

    for rid, cells in sorted(room_groups.items()):
        if not (cells & cut_cells):
            for c in cells:
                new_cell_map[c] = rid
            continue

        remaining = cells - cut_cells
        comps = _connected_components(remaining)
        big_comps = [c for c in comps if len(c) >= min_part_cells]
        small_comps = [c for c in comps if len(c) < min_part_cells]

        if len(big_comps) < 2:
            # Cut didn't disconnect this room into >= 2 valid parts; preserve as-is
            for c in cells:
                new_cell_map[c] = rid
            continue

        did_split = True
        # Largest part keeps the original room_id & user tags; smaller part(s) get new IDs
        big_comps.sort(key=lambda comp: (-len(comp), min(comp)))
        part_ids: List[int] = [rid]
        for _ in range(1, len(big_comps)):
            part_ids.append(next_room_id)
            next_room_id += 1

        part_centroids: List[Tuple[float, float]] = []
        for pid, comp in zip(part_ids, big_comps):
            for c in comp:
                new_cell_map[c] = pid
            part_centroids.append(
                (sum(c[0] for c in comp) / len(comp), sum(c[1] for c in comp) / len(comp))
            )

        # Attach tiny slivers along the cut boundary to nearest big part
        for scomp in small_comps:
            sx = sum(c[0] for c in scomp) / len(scomp)
            sy = sum(c[1] for c in scomp) / len(scomp)
            best_idx = min(
                range(len(part_ids)),
                key=lambda i: (part_centroids[i][0] - sx) ** 2 + (part_centroids[i][1] - sy) ** 2,
            )
            for c in scomp:
                new_cell_map[c] = part_ids[best_idx]

    if not did_split:
        return segment_rooms(grid, existing_rooms, existing_cell_map, all_dividers)

    free_cells = {k for k, lo in grid.log_odds.items() if lo <= -0.35}
    divider_cells = _rasterize_dividers(grid, all_dividers)
    clearance = _compute_wall_clearance(grid, free_cells, divider_cells)
    return _build_rooms_from_cell_map(grid, new_cell_map, existing_rooms, clearance)


def merge_rooms(
    grid: OccupancyMap2D,
    rooms: Dict[int, Room],
    room_cell_map: Dict[Tuple[int, int], int],
    room_id_a: int,
    room_id_b: int,
    new_name: Optional[str] = None,
) -> Tuple[Dict[int, Room], Dict[Tuple[int, int], int], Room]:
    """Merge room B into room A and recompute geometry and adjacency."""
    if room_id_a not in rooms or room_id_b not in rooms or room_id_a == room_id_b:
        raise ValueError("invalid room IDs for merge")

    keep = rooms[room_id_a]
    drop = rooms[room_id_b]
    new_map = {
        cell: (room_id_a if rid == room_id_b else rid)
        for cell, rid in room_cell_map.items()
    }
    merged_cells = {c for c, r in new_map.items() if r == room_id_a}
    cell_area = grid.resolution * grid.resolution

    if merged_cells:
        xs = [grid.grid_to_world(gx, gy)[0] for gx, gy in merged_cells]
        ys = [grid.grid_to_world(gx, gy)[1] for gx, gy in merged_cells]
        cx_w = sum(xs) / len(xs)
        cy_w = sum(ys) / len(ys)
        clearance = _compute_wall_clearance(grid, merged_cells, set())
        anchor_cell = max(
            merged_cells,
            key=lambda c: (
                clearance.get(c, 0) * 1.4
                - math.hypot(
                    grid.grid_to_world(c[0], c[1])[0] - cx_w,
                    grid.grid_to_world(c[0], c[1])[1] - cy_w,
                )
            ),
        )
        anchor_w = grid.grid_to_world(anchor_cell[0], anchor_cell[1])
        bbox_w = (min(xs), min(ys), max(xs), max(ys))
    else:
        cx_w, cy_w = keep.centroid
        anchor_w = keep.anchor
        bbox_w = keep.bbox

    new_rooms = dict(rooms)
    del new_rooms[room_id_b]
    merged_tags = sorted(set(keep.semantic_tags + drop.semantic_tags))
    keep.name = new_name.strip() if new_name and new_name.strip() else keep.name
    keep.user_tagged = True
    keep.centroid = (cx_w, cy_w)
    keep.anchor = anchor_w
    keep.area_m2 = len(merged_cells) * cell_area
    keep.bbox = bbox_w
    keep.semantic_tags = merged_tags
    keep.cell_count = len(merged_cells)

    # Refresh neighbor lists
    for r in new_rooms.values():
        nbs = set(r.neighbors)
        if room_id_b in nbs:
            nbs.discard(room_id_b)
            if r.room_id != room_id_a:
                nbs.add(room_id_a)
        nbs.discard(r.room_id)
        r.neighbors = sorted(nbs)
    keep.neighbors = sorted(
        (set(keep.neighbors) | set(drop.neighbors)) - {room_id_a, room_id_b}
    )

    return new_rooms, new_map, keep


def export_room_grid_rle(
    grid: OccupancyMap2D,
    room_cell_map: Dict[Tuple[int, int], int],
    pad: int = 2,
) -> Dict[str, object]:
    """Export room_id per grid cell aligned with ``grid.export_dense(pad)`` (0 = no room)."""
    if not grid._has_bounds:
        return {"origin_gx": 0, "origin_gy": 0, "width": 1, "height": 1, "rle": [0, 1]}
    ox = grid.min_gx - pad
    oy = grid.min_gy - pad
    w = (grid.max_gx - grid.min_gx) + 1 + 2 * pad
    h = (grid.max_gy - grid.min_gy) + 1 + 2 * pad
    # Only the cells that belong to a room are visited, not the whole box around the home
    cells = [0] * (w * h)
    for (gx, gy), rid in room_cell_map.items():
        x, y = gx - ox, gy - oy
        if 0 <= x < w and 0 <= y < h:
            cells[y * w + x] = rid
    return {"origin_gx": ox, "origin_gy": oy, "width": w, "height": h, "rle": run_lengths(cells)}
