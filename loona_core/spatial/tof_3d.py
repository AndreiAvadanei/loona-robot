"""Exact VL53L5CX 8x8 Time-of-Flight 3D projection & floor/cliff/obstacle classifier.

Matches Loona's physical sensor geometry from ``solution_configs/navigation/tof.json``:
  - 8x8 resolution (64 zones), 45 deg x 45 deg FOV
  - Base mount height: 58 mm above floor (0.058 m)
  - Forward mount offset: 80 mm (``tof_radius_rotate``)
  - Default pitch: 22.6 deg (slightly downward/forward depending on head/waist tilt)
  - Valid status codes: {5, 6, 9}
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .models import ToFFrame

TOF_FOV_DEG = 45.0
CAMERA_HFOV_DEG = 77.3  # the camera beside it, across the whole picture (docking uses the same value)
TOF_BASE_HEIGHT_M = 0.058
TOF_FORWARD_OFFSET_M = 0.080
TOF_VALID_STATES = frozenset((5, 6, 9))
REAL_TOF_OBS_STATES = frozenset((5, 6))  # exclude status=9 large-sigma multipath ghosts on physical VL53L5CX
TOF_MIN_RANGE_M = 0.06
TOF_MAX_RANGE_M = 3.20
REAL_TOF_MAX_RANGE_M = 2.15  # crisp high-SNR indoor range on real VL53L5CX (kills 2.2-3.2m porcupine spikes)

# Height classification thresholds (meters above floor)
FLOOR_Z_MAX_M = 0.048
REAL_FLOOR_Z_MAX_M = 0.115   # immune to +/-3.5 deg chassis squat & waist=27..30 deg on physical Loona
CLIFF_Z_MIN_M = -0.085
LOW_OBS_Z_MAX_M = 0.36   # primary body-height obstacles (crisp walls & wide doorways)
HIGH_WALL_Z_MAX_M = 0.85 # fallback upper-wall height on real Loona (+7 deg upward mount)
MAX_VOXEL_Z_M = 1.80


# Measured flat-floor reference distances (mm) on physical Loona at waist=30 deg (P0-6)
_REAL_FLOOR_REF_MM = {5: 390, 6: 305, 7: 250}


@dataclass
class ToFProjection:
    """Classified 2D + 3D geometry extracted from a single 8x8 VL53L5CX frame (in robot frame)."""

    # False when ToF sensor dropped / stale — caller MUST NOT map or trust min_front_obstacle_m!
    valid: bool = True
    # 2D obstacle endpoints (x_fwd, y_left) for 2D occupancy mapping & scan matching
    obstacles_2d: List[Tuple[float, float]] = field(default_factory=list)
    # 2D free-space ray endpoints (either floor hits or max-range clear beams)
    free_rays_2d: List[Tuple[float, float]] = field(default_factory=list)
    # Full 3D obstacle/structure points (x, y, z, r, g, b) for 3D voxel reconstruction
    points_3d: List[Tuple[float, float, float, int, int, int]] = field(default_factory=list)
    # Safety flags
    cliff_detected: bool = False
    min_front_obstacle_m: float = TOF_MAX_RANGE_M
    min_left_m: float = TOF_MAX_RANGE_M
    min_right_m: float = TOF_MAX_RANGE_M


# Precompute normalized 8x8 ray unit angles (row 0 = top, row 7 = bottom; col 0 = left, col 7 = right)
_HALF_TAN = math.tan(math.radians(TOF_FOV_DEG * 0.5))
_CELL_UV: List[Tuple[float, float]] = []
for _r in range(8):
    # row 0 is highest (+v), row 7 is lowest (-v)
    _v = (3.5 - _r) / 4.0 * _HALF_TAN
    for _c in range(8):
        # col 0 is left (+u in ROS/robotics x-fwd, y-left), col 7 is right (-u)
        _u = (3.5 - _c) / 4.0 * _HALF_TAN
        _CELL_UV.append((_u, _v))


def height_to_rgb(z_m: float, base_rgb: Tuple[int, int, int] = (120, 175, 220)) -> Tuple[int, int, int]:
    """Blend camera color with subtle elevation tint so 3D furniture & walls pop visually."""
    t = max(0.0, min(1.0, z_m / 1.1))
    # Low = cyan/teal, mid furniture = amber/sky, tall walls = slate-blue
    tr = int(56 + t * 140)
    tg = int(190 - t * 45)
    tb = int(240 - t * 25)
    br, bg, bb = base_rgb
    return (
        max(0, min(255, int(0.45 * br + 0.55 * tr))),
        max(0, min(255, int(0.45 * bg + 0.55 * tg))),
        max(0, min(255, int(0.45 * bb + 0.55 * tb))),
    )


def project_tof_frame(
    frame: ToFFrame,
    dominant_rgb: Tuple[int, int, int] = (130, 170, 210),
    max_range_m: float = TOF_MAX_RANGE_M,
) -> ToFProjection:
    """Convert an 8x8 VL53L5CX frame into robot-frame 2D scan + 3D point cloud + cliff detection.

    Robot frame convention (standard right-handed ROS REP-103):
      +X = forward, +Y = left, +Z = up (floor at Z = 0).
    """
    out = ToFProjection()
    if not getattr(frame, "valid", True):
        out.valid = False
        out.min_front_obstacle_m = 0.0
        return out
    dists = frame.distances_mm
    states = frame.statuses
    n = min(64, len(dists))
    if n == 0:
        out.valid = False
        out.min_front_obstacle_m = 0.0
        return out

    # Effective sensor pitch: positive = tilted UP, negative = tilted DOWN.
    # SimulatedLoonaBridge uses mount_pitch_deg=3.0; real Loona VL53L5CX at waist=300 uses
    # mount_pitch_deg=7.0..7.4 (tof_pitch_motor_default 30.0 - tof_pitch_horizon_default 22.6).
    pitch_delta_deg = frame.head_pitch_deg + frame.waist_pitch_deg
    eff_pitch_rad = math.radians(frame.mount_pitch_deg + pitch_delta_deg)
    cp = math.cos(eff_pitch_rad)
    sp = math.sin(eff_pitch_rad)
    # Match KEYi tof.json cliff.thresh_waist_valid_deg_max (+5 deg): looking up disables cliff guard
    cliff_enabled = pitch_delta_deg <= 4.5

    # Track per-column closest obstacle so 2D occupancy gets clean 8-column horizontal profile
    col_best_obs: List[Optional[Tuple[float, float, float]]] = [None] * 8
    col_high_wall: List[Optional[Tuple[float, float, float]]] = [None] * 8
    col_high_wall_rows: List[int] = [0] * 8
    col_low_hits: List[List[Tuple[float, float, float]]] = [[] for _ in range(8)]
    col_row_hits: List[List[float]] = [[] for _ in range(8)]
    col_max_free: List[Optional[Tuple[float, float, float]]] = [None] * 8
    col_floor_ok: List[bool] = [False] * 8
    col_no_target_mid: List[int] = [0] * 8
    upward_mount = frame.mount_pitch_deg >= 5.0
    eff_max_range = min(max_range_m, REAL_TOF_MAX_RANGE_M) if upward_mount else max_range_m
    floor_z_max = REAL_FLOOR_Z_MAX_M if upward_mount else FLOOR_Z_MAX_M
    obs_valid_states = REAL_TOF_OBS_STATES if upward_mount else TOF_VALID_STATES
    cliff_votes = 0
    cliff_vote_cols: List[Tuple[int, int]] = []
    close_upper_cols = set()
    if n >= 40:
        # Columns where rows 0..4 already see something within 0.5 m: when a wall/furniture fills the view
        # right in front, VL53L5CX bottom zones often return 255 (no target) -> NOT a drop/stairs!
        for ii in range(40):
            st_c = states[ii] if ii < len(states) else 5
            if 0 < dists[ii] < 500 and (st_c in obs_valid_states or st_c in (9, 10)):
                close_upper_cols.add(ii % 8)

    # Precompute valid upper-wall distances (rows 2 & 3) per column on real Loona so row 4
    # grazing floor/mixed-pixel hits (e.g. r4=599mm while r3=1741mm) are rejected cleanly.
    upper_ref_m: List[List[float]] = [[] for _ in range(8)]
    if upward_mount and n >= 32:
        for rr in (2, 3):
            base = rr * 8
            for cc in range(8):
                idx_u = base + cc
                st_u = states[idx_u] if idx_u < len(states) else 5
                dm_u = dists[idx_u]
                if st_u in REAL_TOF_OBS_STATES and 60 <= dm_u <= int(eff_max_range * 1000.0):
                    upper_ref_m[cc].append(dm_u * 0.001)

    # Adaptive per-row floor baseline (rows 5..7): a flat floor OR carpet is UNIFORM across the 8 columns,
    # while a real low obstacle (shoe, chair base) is LOCAL. Thick carpet pile (~10-15 mm) or slight chassis
    # pitch shortens ALL floor zones together -> using the row median as baseline prevents the whole carpet
    # from being stamped as random walls (observed live: carpet <-> parquet alternation & phantom walls).
    row_floor_mm: Dict[int, float] = {}
    if upward_mount and n >= 64:
        for rr in (5, 6, 7):
            vals_r = []
            for cc in range(8):
                ii = rr * 8 + cc
                st_r = states[ii] if ii < len(states) else 5
                if dists[ii] > 0 and (st_r in obs_valid_states or st_r in (9, 10)):
                    vals_r.append(dists[ii])
            if len(vals_r) >= 5:
                vals_r.sort()
                row_floor_mm[rr] = float(vals_r[len(vals_r) // 2])

    for idx in range(n):
        st = states[idx] if idx < len(states) else 5
        d_mm = dists[idx]
        row = idx // 8
        col = idx % 8
        u, v = _CELL_UV[idx]

        # P1-5: ST VL53L5CX hardware (upward_mount) reports perpendicular optical-axis Z-distance
        # (verified live: flat floor r7 reads 242..255mm uniformly across cols 0..7 without +6% edge bow).
        # Simulator raycasts radial Euclidean distance along unit ray.
        if upward_mount:
            sx = 1.0
            sy = u
            sz = v
        else:
            inv_len = 1.0 / math.sqrt(1.0 + u * u + v * v)
            sx = inv_len
            sy = u * inv_len
            sz = v * inv_len

        # Rotate around Y axis by effective pitch (tilting nose up increases Z)
        rx = cp * sx - sp * sz
        ry = sy
        rz = sp * sx + cp * sz

        # VL53L5CX status=9/10 on bottom rows (>=5) is useful for floor confirmation, never for walls
        is_floor_only_state = (row >= 5 and d_mm > 0 and st in (9, 10))
        if (st not in obs_valid_states and not is_floor_only_state) or d_mm <= 0:
            if st == 255 and row in (2, 3, 4):
                col_no_target_mid[col] += 1
            # Bottom rows looking steeply down at floor with no valid return indicate a drop/stairs cliff
            if cliff_enabled and row >= 6 and rz < -0.14:
                cliff_votes += 1
                cliff_vote_cols.append((row, col))
            continue

        d_m = d_mm * 0.001
        if d_m < TOF_MIN_RANGE_M:
            continue

        if d_m >= eff_max_range:
            # Clear ray up to reliable free range (avoid long multipath blue spikes outside rooms!)
            clear_cap = min(eff_max_range * 0.86, 1.85) if upward_mount else (eff_max_range * 0.92)
            if not is_floor_only_state:
                fx = TOF_FORWARD_OFFSET_M + rx * clear_cap
                fy = ry * clear_cap
                horiz = math.hypot(fx, fy)
                prev = col_max_free[col]
                if prev is None or horiz > prev[2]:
                    col_max_free[col] = (fx, fy, horiz)
            continue

        px = TOF_FORWARD_OFFSET_M + rx * d_m
        py = ry * d_m
        pz = TOF_BASE_HEIGHT_M + rz * d_m

        # Cliff detection: bottom rows landing significantly below floor plane right in front (<0.78m)
        if cliff_enabled and row >= 6 and pz < CLIFF_Z_MIN_M and px < 0.78:
            cliff_votes += 1
            cliff_vote_cols.append((row, col))
            continue

        horiz = math.hypot(px, py)
        # P0-6: Measured floor reference table on physical Loona (rows 5..7) detects low obstacles
        # (shoes, chair bases, cables) that sit significantly closer than flat floor, while flat floor
        # stays 100% free even during +/-3 deg chassis pitch squat!
        if upward_mount and row >= 5:
            ref_mm = _REAL_FLOOR_REF_MM.get(row, 305)
            # Adjust slightly for waist tilt away from 30 deg (tilting up lengthens floor hit)
            ref_adj = ref_mm * (1.0 + max(-0.20, min(0.35, pitch_delta_deg * 0.035)))
            row_med = row_floor_mm.get(row)
            baseline = row_med if (row_med is not None and 0.60 * ref_adj <= row_med <= 1.35 * ref_adj) else ref_adj
            low_thresh = baseline - max(50.0, 0.17 * baseline)
            if (not is_floor_only_state) and d_mm < low_thresh and d_m < 0.34:
                col_low_hits[col].append((px, py, horiz))
                col_row_hits[col].append(horiz)
                continue
            if d_mm <= max(ref_adj, baseline) * 1.32 or pz <= floor_z_max:
                col_floor_ok[col] = True
                prev = col_max_free[col]
                if prev is None or horiz > prev[2]:
                    col_max_free[col] = (px, py, horiz)
            continue

        if pz <= floor_z_max:
            # Confirmed floor hit -> space up to (px, py) is free!
            col_floor_ok[col] = True
            prev = col_max_free[col]
            if prev is None or horiz > prev[2]:
                col_max_free[col] = (px, py, horiz)
            continue

        if is_floor_only_state:
            continue

        # On physical Loona, reject row 4 grazing-floor / mixed-pixel returns (>= 34 cm) unless
        # corroborated by a real vertical wall return in row 2 or 3 in col-1..col+1!
        if upward_mount and row == 4 and d_m >= 0.34:
            has_vertical_support = False
            for nc in (col - 1, col, col + 1):
                if 0 <= nc < 8:
                    for ud in upper_ref_m[nc]:
                        if abs(ud - d_m) <= 0.32:
                            has_vertical_support = True
                            break
                if has_vertical_support:
                    break
            if not has_vertical_support:
                prev = col_max_free[col]
                if prev is None or horiz > prev[2]:
                    col_max_free[col] = (px, py, horiz)
                continue

        if (not upward_mount) and pz <= MAX_VOXEL_Z_M:
            cr, cg, cb = height_to_rgb(pz, dominant_rgb)
            out.points_3d.append((px, py, pz, cr, cg, cb))

        # Tier 1: Body-height obstacles stamp crisp 2D walls & furniture without shrinking doorways
        if floor_z_max < pz <= LOW_OBS_Z_MAX_M:
            col_row_hits[col].append(horiz)
            prev_obs = col_best_obs[col]
            if prev_obs is None or horiz < prev_obs[2]:
                col_best_obs[col] = (px, py, horiz)
        elif upward_mount and LOW_OBS_Z_MAX_M < pz <= HIGH_WALL_Z_MAX_M:
            # Tier 2 (real Loona upward mount): upper-wall fallback when lower row missed (status=255)
            col_row_hits[col].append(horiz)
            col_high_wall_rows[col] += 1
            prev_hw = col_high_wall[col]
            if prev_hw is None or horiz < prev_hw[2]:
                col_high_wall[col] = (px, py, horiz)
        elif not upward_mount:
            # Horizontal mount overhang (e.g. table top > 36 cm): Loona (24 cm tall) can pass underneath
            prev = col_max_free[col]
            if prev is None or horiz > prev[2]:
                col_max_free[col] = (px, py, horiz)

    # Confirm low floor obstacles on real Loona only when >= 2 adjacent low zones agree AND the
    # column does NOT match the scale-invariant flat-floor/carpet-edge profile (r5/r6 ~1.28, r6/r7 ~1.22).
    # Crossing onto a 15-22 mm rug shifts r5, r6, r7 by the SAME h_eff/h_0 factor (keeping flat-plane
    # ratios), whereas a vertical shoe/leg either hits r5..r7 at equal depth (r5/r6 < 1.14 or r6/r7 < 1.12)
    # or sits below r5 so r5 shoots over it to the floor behind (r5/r6 > 1.44)!
    if upward_mount:
        ref5_adj = _REAL_FLOOR_REF_MM[5] * (1.0 + max(-0.20, min(0.35, pitch_delta_deg * 0.035)))
        for c in range(8):
            if not col_low_hits[c]:
                continue
            d5, s5 = (dists[40 + c], states[40 + c] if 40 + c < len(states) else 5) if n >= 64 else (0, 255)
            d6, s6 = (dists[48 + c], states[48 + c] if 48 + c < len(states) else 5) if n >= 64 else (0, 255)
            d7, s7 = (dists[56 + c], states[56 + c] if 56 + c < len(states) else 5) if n >= 64 else (0, 255)
            ok5 = d5 > 0 and (s5 in obs_valid_states or s5 in (9, 10))
            ok6 = d6 > 0 and (s6 in obs_valid_states or s6 in (9, 10))
            ok7 = d7 > 0 and (s7 in obs_valid_states or s7 in (9, 10))
            is_flat_carpet_edge = False
            # On a flat raised carpet edge (15-22 mm), row 5 ALSO drops proportionally (< 0.88 * ref5);
            # on a local 8 cm shoe, row 5 shoots over the shoe to full floor depth (>= 0.88 * ref5)!
            r5_dropped = ok5 and (d5 < 0.88 * ref5_adj)
            if r5_dropped and ok6 and ok7 and d7 >= 130:
                r56 = d5 / float(d6)
                r67 = d6 / float(d7)
                if 1.15 <= r56 <= 1.44 and 1.11 <= r67 <= 1.36:
                    is_flat_carpet_edge = True
            elif r5_dropped and ok7 and (not ok6) and d7 >= 130:
                # Row 6 frequently has status=255 quirk on real VL53L5CX -> verify r5/r7 ~1.56!
                r57 = d5 / float(d7)
                if 1.38 <= r57 <= 1.76:
                    is_flat_carpet_edge = True
            if is_flat_carpet_edge:
                col_low_hits[c] = []
                col_floor_ok[c] = True
        for c in range(8):
            if col_low_hits[c]:
                adj_cnt = sum(len(col_low_hits[nc]) for nc in (c - 1, c, c + 1) if 0 <= nc < 8)
                if adj_cnt >= 2:
                    best_low = min(col_low_hits[c], key=lambda item: item[2])
                    if col_best_obs[c] is None or best_low[2] < col_best_obs[c][2]:
                        col_best_obs[c] = best_low

    if upward_mount:
        # A real drop removes the NEAREST floor first: a column only votes if its bottom row (r7) is missing
        # too (VL53L5CX often flags r6 as status 255 while still reporting a normal ~310 mm floor distance).
        r7_cols = {cc for rr, cc in cliff_vote_cols if rr == 7}
        cliff_votes = sum(1 for rr, cc in cliff_vote_cols if cc in r7_cols and cc not in close_upper_cols)
    out.cliff_detected = cliff_enabled and (cliff_votes >= 5)

    # Combine Tier 1 + Tier 2 per column (P2-4: require >=2 vertical rows on Tier-2 overhangs unless close)
    col_final: List[Optional[Tuple[float, float, float]]] = []
    for c in range(8):
        if col_best_obs[c] is not None:
            col_final.append(col_best_obs[c])
        elif col_high_wall[c] is not None and (not upward_mount or col_high_wall_rows[c] >= 2 or len(col_row_hits[c]) >= 2):
            col_final.append(col_high_wall[c])
        else:
            col_final.append(None)

    if upward_mount:
        # P1-4: Flying-pixel + mixed-edge-pixel filter (catches BOTH spikes AND foreground/background blends!)
        filtered: List[Optional[Tuple[float, float, float]]] = list(col_final)
        for c in range(8):
            cur_o = col_final[c]
            if cur_o is None:
                continue
            # Count how many rows in this column agree within 75 mm of cur_o (real solid surface!)
            row_agree = sum(1 for hr in col_row_hits[c] if abs(hr - cur_o[2]) <= 0.085)
            if 1 <= c <= 6:
                l_o = col_final[c - 1]
                r_o = col_final[c + 1]
                if l_o is not None and r_o is not None:
                    lr_diff = abs(l_o[2] - r_o[2])
                    # Case A: sharp outlier spike flanked by agreeing neighbors
                    if lr_diff < 0.28 and abs(cur_o[2] - 0.5 * (l_o[2] + r_o[2])) > 0.45:
                        filtered[c] = None
                        continue
                    # Case B (P1-4): classic mixed pixel lying between foreground and background!
                    if (
                        lr_diff > 0.40
                        and (min(l_o[2], r_o[2]) + 0.14) < cur_o[2] < (max(l_o[2], r_o[2]) - 0.14)
                        and row_agree < 2
                    ):
                        filtered[c] = None
                        continue
            else:
                # Edge columns 0 and 7: drop unsupported single-row jump > 0.55m from sole neighbor
                nb = col_final[1] if c == 0 else col_final[6]
                if nb is not None and row_agree < 2 and abs(cur_o[2] - nb[2]) > 0.55:
                    filtered[c] = None
        col_final = filtered
        # Emit crisp 3D wall/furniture columns strictly aligned with confirmed 2D obstacle columns
        for c in range(8):
            obs_c = col_final[c]
            if obs_c is None:
                continue
            ox, oy, _oh = obs_c
            for h_z in (0.16, 0.32, 0.48):
                cr, cg, cb = height_to_rgb(h_z, dominant_rgb)
                out.points_3d.append((ox, oy, h_z, cr, cg, cb))

    for col in range(8):
        obs = col_final[col]
        if obs is not None:
            out.obstacles_2d.append((obs[0], obs[1]))
            if abs(obs[1]) <= 0.18 and obs[0] > 0.0:
                if obs[0] < out.min_front_obstacle_m:
                    out.min_front_obstacle_m = obs[0]
            elif obs[1] > 0.08:
                if obs[2] < out.min_left_m:
                    out.min_left_m = obs[2]
            elif obs[1] < -0.08:
                if obs[2] < out.min_right_m:
                    out.min_right_m = obs[2]
        else:
            fr = col_max_free[col]
            # On physical VL53L5CX facing an open room (>2.2m), ALL 3 mid rows return status=255
            # while bottom rows confirm solid floor -> carve conservative 0.95m corridor (won't erase walls!)
            if col_floor_ok[col] and col_no_target_mid[col] >= 3:
                u_col = (3.5 - col) / 4.0 * _HALF_TAN
                inv_c = 1.0 / math.sqrt(1.0 + u_col * u_col)
                clear_d = 0.95
                fx = TOF_FORWARD_OFFSET_M + clear_d * inv_c
                fy = clear_d * u_col * inv_c
                horiz_c = math.hypot(fx, fy)
                if fr is None or horiz_c > fr[2]:
                    fr = (fx, fy, horiz_c)
            if fr is not None:
                out.free_rays_2d.append((fr[0], fr[1]))

    return out
