"""SOTA 2D+3D Incremental Graph-SLAM, Correlative Scan Matcher & MCL Relocalizer.

Designed specifically for Loona's narrow-FOV VL53L5CX 8x8 ToF + RGB camera + wheel/IMU:
  1. **Front-End:** Rolling-window multi-frame Correlative Scan Matcher (Cartographer-style)
     with strong Gaussian odometry prior — solves 45-deg narrow-FOV wall-sliding ambiguity.
  2. **Back-End:** Keyframe Pose-Graph + Travel-Distance-Gated Visual-Geometric Loop Closure
     (wide-angle aggregated local scans!) + Levenberg-Marquardt SE(2) Gauss-Newton optimization
     + full 2D/3D map re-integration from optimized poses.
  3. **Partial / Additive Learning:** Save any partially mapped home, reload later, relocalize by
     matching a 360-degree virtual scan against the whole map (accepted only when unambiguous), and
     attach new rooms/sessions without losing existing room tags, dividers, or no-go zones.
"""
from __future__ import annotations

import collections
import json
import math
import os
import pathlib
import random
import re
import time
import uuid
from typing import Any, Callable, Deque, Dict, List, NamedTuple, Optional, Set, Tuple

from .global_localizer import GlobalScanMatcher, Match
from .object_map import CAMERA_AT, LANDMARK_CLASSES, Detection, ObjectMap
from .pose_guard import PoseGuard
from .wall_slam import WallSlam
from .models import (
    Keyframe,
    Landmark,
    NoGoZone,
    Pose2D,
    PoseEdge,
    Room,
    RoomDivider,
    SensorObservation,
    ToFFrame,
    angle_diff,
    clamp,
    wrap_angle,
)
from .occupancy_map import CELL_FREE, CELL_OCCUPIED, OccupancyMap2D, VoxelMap3D
from .pose_graph import optimize_pose_graph
from .tof_3d import ToFProjection, project_tof_frame
from .tof_odometry import ToFOdomEstimate, ToFScanOdometry
from .vision_desc import cosine_visual_similarity


def score_scan_at_pose(
    grid: OccupancyMap2D,
    pose: Pose2D,
    scan_2d: List[Tuple[float, float]],
    free_rays_2d: Optional[List[Tuple[float, float]]] = None,
    use_wide_field: bool = False,
) -> float:
    """Evaluate how well a robot-frame 2D scan aligns with the existing 2D occupancy grid.

    Uses ``grid.scan_field`` (fast 1-cell field for particle filter) or ``grid.ensure_wide_field(4)``
    (P0-2: 20 cm Gaussian basin so 3-5 deg heading errors fall smoothly into the matching peak!).
    """
    n_pts = len(scan_2d)
    if n_pts == 0:
        return 0.0
    inv_res = grid.inv_res
    px_g = pose.x * inv_res
    py_g = pose.y * inv_res
    ci = math.cos(pose.theta) * inv_res
    si = math.sin(pose.theta) * inv_res
    field = grid.ensure_wide_field(max_radius=4) if use_wide_field else grid.scan_field
    sf_get = field.get
    floor = math.floor
    score = 0.0

    for lx, ly in scan_2d:
        score += sf_get((floor(px_g + ci * lx - si * ly), floor(py_g + si * lx + ci * ly)), 0.0)

    if free_rays_2d:
        free_set = grid.free_cells
        occ_set = grid.occ_cells
        hci = ci * 0.5
        hsi = si * 0.5
        for lx, ly in _ray_subset(free_rays_2d):
            k = (floor(px_g + hci * lx - hsi * ly), floor(py_g + hsi * lx + hci * ly))
            if k in free_set:
                score += 0.10
            elif k in occ_set:
                score -= 0.35

    return score / n_pts


def correlative_scan_match(
    grid: OccupancyMap2D,
    prior_pose: Pose2D,
    scan_2d: List[Tuple[float, float]],
    free_rays_2d: Optional[List[Tuple[float, float]]] = None,
    xy_window_m: float = 0.10,
    theta_window_rad: float = 0.10,
    prior_xy_weight: float = 4.5,
    prior_theta_weight: float = 6.5,
    use_wide_field: bool = False,
) -> Tuple[Pose2D, float]:
    """2-stage Coarse-to-Fine Correlative Scan Matcher (Google Cartographer principle).

    Pre-rotates scan points once per candidate heading into grid coordinates and evaluates
    against the precomputed likelihood field (narrow ``scan_field`` or P0-2 20 cm ``wide_field``).
    Returns ``(best_pose, raw_scan_score)``.
    """
    n_pts = len(scan_2d)
    if n_pts < 4 or len(grid.log_odds) < 35:
        return prior_pose.copy(), 0.0

    inv_res = grid.inv_res
    inv_n = 1.0 / n_pts
    field = grid.ensure_wide_field(max_radius=4) if use_wide_field else grid.scan_field
    sf_get = field.get
    free_set = grid.free_cells
    occ_set = grid.occ_cells
    floor = math.floor
    free_sub = _ray_subset(free_rays_2d) or None

    prior_x = prior_pose.x
    prior_y = prior_pose.y
    prior_th = prior_pose.theta

    best_x = prior_x
    best_y = prior_y
    best_th = prior_th
    best_raw = score_scan_at_pose(grid, prior_pose, scan_2d, free_rays_2d, use_wide_field=use_wide_field)
    best_obj = best_raw

    # Stage 1: Coarse search (pre-rotate once per heading!)
    coarse_xy = max(0.03, xy_window_m / 3.0)
    coarse_th = max(0.025, theta_window_rad / 4.0)
    nx = max(1, int(round(xy_window_m / coarse_xy)))
    nt = max(1, int(round(theta_window_rad / coarse_th)))

    for it in range(-nt, nt + 1):
        dth = it * coarse_th
        th = wrap_angle(prior_th + dth)
        th_pen = prior_theta_weight * (dth * dth)
        ci = math.cos(th) * inv_res
        si = math.sin(th) * inv_res
        rot_pts = [(ci * lx - si * ly, si * lx + ci * ly) for lx, ly in scan_2d]
        rot_free = (
            [(0.5 * (ci * lx - si * ly), 0.5 * (si * lx + ci * ly)) for lx, ly in free_sub]
            if free_sub
            else None
        )
        for ix in range(-nx, nx + 1):
            dx = ix * coarse_xy
            ox = (prior_x + dx) * inv_res
            dx2_pen = prior_xy_weight * (dx * dx) + th_pen
            for iy in range(-nx, nx + 1):
                dy = iy * coarse_xy
                oy = (prior_y + dy) * inv_res
                s = 0.0
                for rx, ry in rot_pts:
                    s += sf_get((floor(ox + rx), floor(oy + ry)), 0.0)
                if rot_free:
                    for rx, ry in rot_free:
                        k = (floor(ox + rx), floor(oy + ry))
                        if k in free_set:
                            s += 0.10
                        elif k in occ_set:
                            s -= 0.35
                raw = s * inv_n
                obj = raw - dx2_pen - prior_xy_weight * (dy * dy)
                if obj > best_obj:
                    best_obj = obj
                    best_raw = raw
                    best_x = prior_x + dx
                    best_y = prior_y + dy
                    best_th = th

    # Stage 2: Fine refinement around coarse winner
    cx0, cy0, cth0 = best_x, best_y, best_th
    fine_xy = 0.015
    fine_th = 0.015
    for it in (-2, -1, 0, 1, 2):
        th = wrap_angle(cth0 + it * fine_th)
        dth_tot = angle_diff(th, prior_th)
        th_pen = prior_theta_weight * (dth_tot * dth_tot)
        ci = math.cos(th) * inv_res
        si = math.sin(th) * inv_res
        rot_pts = [(ci * lx - si * ly, si * lx + ci * ly) for lx, ly in scan_2d]
        rot_free = (
            [(0.5 * (ci * lx - si * ly), 0.5 * (si * lx + ci * ly)) for lx, ly in free_sub]
            if free_sub
            else None
        )
        for ix in (-2, -1, 0, 1, 2):
            cx = cx0 + ix * fine_xy
            dx_tot = cx - prior_x
            ox = cx * inv_res
            dx2_pen = prior_xy_weight * (dx_tot * dx_tot) + th_pen
            for iy in (-2, -1, 0, 1, 2):
                cy = cy0 + iy * fine_xy
                dy_tot = cy - prior_y
                oy = cy * inv_res
                s = 0.0
                for rx, ry in rot_pts:
                    s += sf_get((floor(ox + rx), floor(oy + ry)), 0.0)
                if rot_free:
                    for rx, ry in rot_free:
                        k = (floor(ox + rx), floor(oy + ry))
                        if k in free_set:
                            s += 0.10
                        elif k in occ_set:
                            s -= 0.35
                raw = s * inv_n
                obj = raw - dx2_pen - prior_xy_weight * (dy_tot * dy_tot)
                if obj > best_obj:
                    best_obj = obj
                    best_raw = raw
                    best_x = cx
                    best_y = cy
                    best_th = th

    if best_raw < 0.30:
        return prior_pose.copy(), best_raw
    return Pose2D(best_x, best_y, best_th), best_raw


def fit_wall_line_geom(
    pts: List[Tuple[float, float]],
    inlier_tol: float = 0.03,
    min_inliers: int = 5,
    min_span: float = 0.35,
    max_rms: float = 0.018,
) -> Optional[Tuple[float, float, int, float, float, float, float]]:
    """RANSAC + total-least-squares wall line fit on one 8-column ToF scan (robot frame).

    Returns ``(direction_angle_rad_mod_pi, rms_m, n_inliers, nx, ny, mx, my)`` where ``(nx, ny)``
    is the unit outward wall normal pointing away from the robot (``mx*nx + my*ny >= 0``) and
    ``(mx, my)`` is the inlier centroid, or ``None`` when no clean straight wall segment
    (>= 5 collinear columns spanning >= 35 cm) is visible.
    """
    cand = [(x, y) for x, y in pts if 0.25 <= math.hypot(x, y) <= 2.2]
    n = len(cand)
    if n < min_inliers:
        return None
    best_inl: List[Tuple[float, float]] = []
    for i in range(n):
        for j in range(i + 1, n):
            ax, ay = cand[i]
            bx, by = cand[j]
            dx, dy = bx - ax, by - ay
            L = math.hypot(dx, dy)
            if L < 0.15:
                continue
            nx, ny = -dy / L, dx / L
            inl = [p for p in cand if abs((p[0] - ax) * nx + (p[1] - ay) * ny) <= inlier_tol]
            if len(inl) > len(best_inl):
                best_inl = inl
    if len(best_inl) < min_inliers:
        return None
    mx = sum(p[0] for p in best_inl) / len(best_inl)
    my = sum(p[1] for p in best_inl) / len(best_inl)
    sxx = sum((p[0] - mx) ** 2 for p in best_inl)
    syy = sum((p[1] - my) ** 2 for p in best_inl)
    sxy = sum((p[0] - mx) * (p[1] - my) for p in best_inl)
    ang = 0.5 * math.atan2(2.0 * sxy, sxx - syy)
    ux, uy = math.cos(ang), math.sin(ang)
    proj = [(p[0] - mx) * ux + (p[1] - my) * uy for p in best_inl]
    if max(proj) - min(proj) < min_span:
        return None
    nx, ny = -uy, ux
    if mx * nx + my * ny < 0.0:
        nx, ny = -nx, -ny
    rms = math.sqrt(sum(((p[0] - mx) * nx + (p[1] - my) * ny) ** 2 for p in best_inl) / len(best_inl))
    if rms > max_rms:
        return None
    a = ang % math.pi
    return a, rms, len(best_inl), nx, ny, mx, my


def _wrap_quarter(a: float) -> float:
    """Wrap an angle to [-pi/4, pi/4) (Manhattan residual)."""
    q = math.pi / 2.0
    return (a + q / 2.0) % q - q / 2.0


class ManhattanHeadingEstimator:
    """Drift-free heading constraint from straight walls (Manhattan-world assumption, as used by gyro vacuums).

    Most home walls (and wardrobes, sofas, beds placed along them) follow two orthogonal directions. The
    first clean walls fix the world's dominant direction ``alpha``; afterwards every clean straight wall seen
    by >= 5 ToF columns yields a measurement ``theta_robot + wall_angle_rel = alpha (mod 90 deg)``, which is
    fused with the odometry heading through a 1-D Kalman update. Non-rectilinear homes are detected
    automatically (persistently inconsistent residuals) and the constraint switches itself off.
    """

    MEAS_SIGMA = math.radians(1.5)

    def __init__(self) -> None:
        self.alpha: Optional[float] = None
        self._init_samples: List[float] = []
        self._recent: Deque[bool] = collections.deque(maxlen=40)
        self.enabled: bool = True
        self.updates: int = 0
        self.rejected: int = 0
        self.relocks: int = 0
        self._rej_resid: List[Tuple[float, float]] = []

    def reset(self) -> None:
        self.alpha = None
        self._init_samples = []
        self._recent.clear()
        self.enabled = True
        self.updates = 0
        self.rejected = 0
        self.relocks = 0
        self._rej_resid = []

    def observe(
        self, theta: float, sigma_theta: float, wall_rel: float, n_inliers: int = 6
    ) -> Optional[Tuple[float, float]]:
        """Return ``(heading_correction_rad, new_sigma_theta)`` or ``None``."""
        if not self.enabled:
            return None
        phi_w = theta + wall_rel
        if self.alpha is None:
            # Lock alpha only on clean multi-column walls (>= 6 inliers, never a 5-pt corner step!)
            # Allow up to 10 deg initial odometry sigma so open-room starts still lock on the first clean wall!
            if sigma_theta > math.radians(10.0) or n_inliers < 6:
                return None
            self._init_samples.append(phi_w)
            if len(self._init_samples) >= 3:
                c = sum(math.cos(4.0 * a) for a in self._init_samples)
                s = sum(math.sin(4.0 * a) for a in self._init_samples)
                mean4 = math.atan2(s, c)
                spread = max(abs(_wrap_quarter(a - mean4 / 4.0)) for a in self._init_samples)
                if spread <= math.radians(2.8):
                    self.alpha = mean4 / 4.0
                else:
                    self._init_samples.pop(0)
            return None
        r = _wrap_quarter(phi_w - self.alpha)
        s2 = sigma_theta * sigma_theta
        m2 = self.MEAS_SIGMA * self.MEAS_SIGMA
        gate = min(math.radians(14.0), max(math.radians(4.0), 3.0 * math.sqrt(s2 + m2)))
        if abs(r) > gate:
            self.rejected += 1
            self._recent.append(False)
            self._rej_resid.append((r, theta))
            if len(self._rej_resid) > 8:
                self._rej_resid.pop(0)
            # Re-lock: >= 6 out-of-gate walls that AGREE on the same offset across at least 2 distinct
            # robot headings (>= 25 deg apart) prove the heading itself jumped (not a single oblique object!).
            # Use circular mean mod pi/2 so jumps near the +/-45 deg wrap cut never cancel out.
            if len(self._rej_resid) >= 6:
                rs = [x[0] for x in self._rej_resid]
                ths = [x[1] for x in self._rej_resid]
                c4 = sum(math.cos(4.0 * x) for x in rs)
                s4 = sum(math.sin(4.0 * x) for x in rs)
                mean_r = math.atan2(s4, c4) / 4.0
                ang_span = max(
                    abs(angle_diff(ti, tj))
                    for i, ti in enumerate(ths)
                    for tj in ths[i + 1 :]
                )
                if (
                    ang_span >= math.radians(25.0)
                    and max(abs(_wrap_quarter(x - mean_r)) for x in rs) <= math.radians(3.0)
                    and abs(mean_r) <= math.radians(40.0)
                ):
                    self._rej_resid = []
                    self.relocks += 1
                    self._recent.append(True)
                    return -mean_r, self.MEAS_SIGMA
            if len(self._recent) >= 30 and sum(1 for ok in self._recent if ok) < 0.35 * len(self._recent):
                self.enabled = False  # not a rectilinear home -> stop imposing the constraint
            return None
        self._rej_resid = []
        self._recent.append(True)
        k = s2 / (s2 + m2)
        self.updates += 1
        return -k * r, math.sqrt(max(1e-8, (1.0 - k) * s2))


def _ray_subset(rays: Optional[List[Tuple[float, float]]]) -> List[Tuple[float, float]]:
    """Four rays spread over the whole field of view (the first four are all on the left side)."""
    if not rays:
        return []
    n = len(rays)
    return rays if n <= 4 else [rays[i * (n - 1) // 3] for i in range(4)]


class ParticleRelocalizer:
    """Finds the robot on a saved map after it was carried away, or at the start of a new session.

    Two parts work together. A light particle filter gives a live guess (and the cloud drawn in the UI). The
    decision itself is made by ``GlobalScanMatcher``: once the robot has looked almost all the way round, the
    collected virtual 360-degree scan is matched against every free cell and heading of the map.

    One look is enough only for a clear winner. At the edge of the mapped area the true place fits badly (half of
    what the robot sees is not on the map yet) and a look-alike corner elsewhere can win, so anything less stays
    tentative until a second vantage point, or the user's tap on the map, confirms it. Whenever no answer is
    accepted ``failed_searches`` grows and the caller has to move the robot a little. A wrong pose is worse than
    "I don't know": it would drive the robot into walls and smear the map.

    Measured on 480 simulated kidnaps in 24 partly mapped homes with realistic sensor noise: 372 right, 9 wrong,
    99 undecided. The wrong ones are turned by about 180 degrees, mostly at the edge of the map, where a well explored room
    of the same shape fits better than the true place. Comparing only the explored part did not help on new homes.
    """

    # (minimum fit, largest contradiction, smallest lead over the runner-up)
    SURE = (0.78, 0.02, 0.25)
    CONFIRMED = (0.55, 0.04, 0.20)
    HINTED = (0.50, 0.10, 0.05)
    CONTRADICTION_WEIGHT = 3.0
    COVERAGE_BINS = 24
    COVERAGE_NEEDED = 22
    MAX_VIEWS = 56
    HINT_BONUS = 0.12
    VISION_BONUS = 0.10
    OBJECT_WEIGHT = 0.35
    OBJECT_RELAX = 0.15

    def __init__(self, num_particles: int = 160, seed: int = 42) -> None:
        self.num_particles = int(num_particles)
        self._rng = random.Random(seed)
        self.particles: List[Tuple[float, float, float, float]] = []  # (x, y, theta, weight)
        self.active: bool = False
        self.confidence: float = 1.0
        self.sensor_only_mode: bool = False
        self.failed_searches: int = 0
        self.candidates: List[Match] = []
        # Seconds of CPU the global search may use per control tick
        self.search_budget_s: float = 0.04
        self._updates: int = 0
        self._accum_rot_rad: float = 0.0
        self._best_pose_hint: Optional[Pose2D] = None
        # Everything the robot saw since it was put down, in a local odometry frame that starts at the origin
        self._reloc_odom: Pose2D = Pose2D()
        self._views: List[_View] = []
        # Furniture the camera recognised since then: (pose of the camera along the bearing, class, confidence)
        self._seen_objects: List[Tuple[Pose2D, str, float]] = []
        self.object_map: Optional[ObjectMap] = None
        self._covered: Set[int] = set()
        self._searcher: Optional[GlobalScanMatcher] = None
        self._search_ref: Pose2D = Pose2D()
        self._tentative: Optional[Pose2D] = None  # where the local odometry origin would be on the map

    @property
    def searching(self) -> bool:
        return self._searcher is not None

    @property
    def local_pose(self) -> Pose2D:
        """Pose in the local odometry frame that started where the robot was put down."""
        return self._reloc_odom.copy()

    def start_global(
        self,
        keyframes: List[Keyframe],
        grid: OccupancyMap2D,
        visual_descriptor: Optional[List[float]] = None,
        pose_hint: Optional[Pose2D] = None,
        visual_quality: float = 1.0,
    ) -> None:
        """Forget the current pose and start collecting views.

        ``pose_hint`` is where the user tapped on the map: it favours nearby answers but cannot override what the
        sensors see. In the dark (``visual_quality < 0.25``) the camera is ignored completely.
        """
        self.active = True
        self.confidence = 0.0
        self.failed_searches = 0
        self.candidates = []
        self._updates = 0
        self._best_pose_hint = pose_hint.copy() if pose_hint else None
        self.restart_views()
        n = self.num_particles
        use_vision = bool(visual_descriptor) and float(visual_quality) >= 0.25
        self.sensor_only_mode = not use_vision
        parts: List[Tuple[float, float, float, float]] = []
        gauss, uniform = self._rng.gauss, self._rng.uniform

        if pose_hint is not None:
            for _ in range(int(n * 0.6)):
                parts.append(
                    (pose_hint.x + gauss(0.0, 0.35), pose_hint.y + gauss(0.0, 0.35), uniform(-math.pi, math.pi), 1.0 / n)
                )
        if use_vision and keyframes:
            ranked = []
            for kf in keyframes:
                sim, eff_w = cosine_visual_similarity(
                    visual_descriptor or [], kf.visual_descriptor, visual_quality, kf.visual_quality
                )
                if eff_w > 0.0:
                    ranked.append((sim * eff_w, kf.kf_id, kf))
            ranked.sort(reverse=True)
            top = ranked[:12]
            for i in range(int(n * 0.35) if top else 0):
                kf = top[i % len(top)][2]
                parts.append(
                    (kf.pose.x + gauss(0.0, 0.3), kf.pose.y + gauss(0.0, 0.3), wrap_angle(kf.pose.theta + gauss(0.0, 0.5)), 1.0 / n)
                )
        free_cells = list(grid.free_cells)
        while len(parts) < n and free_cells:
            wx, wy = grid.grid_to_world(*self._rng.choice(free_cells))
            parts.append((wx, wy, uniform(-math.pi, math.pi), 1.0 / n))
        self.particles = parts[:n] or [(0.0, 0.0, 0.0, 1.0)]

    def restart_views(self) -> None:
        """Drop everything collected so far (the robot is still in somebody's hands)."""
        self._accum_rot_rad = 0.0
        self._reloc_odom = Pose2D()
        self._views = []
        self._seen_objects = []
        self._covered = set()
        self._searcher = None
        self._tentative = None

    def propagate(self, odom_delta: Pose2D) -> None:
        """Follow the odometry on a tick without a usable ToF frame."""
        self._accum_rot_rad += abs(odom_delta.theta)
        self._reloc_odom = self._reloc_odom.compose(odom_delta)
        if odom_delta.x or odom_delta.y or odom_delta.theta:
            moved = []
            for px, py, pth, w in self.particles:
                p = Pose2D(px, py, pth).compose(odom_delta)
                moved.append((p.x, p.y, p.theta, w))
            self.particles = moved

    def add_view(
        self,
        scan_2d: List[Tuple[float, float]],
        free_rays_2d: List[Tuple[float, float]],
        rel: Optional[Pose2D] = None,
        visual_descriptor: Optional[List[float]] = None,
        visual_quality: float = 0.0,
    ) -> None:
        """Remember one frame; ``rel`` is its pose relative to the current one (used for mid-turn frames)."""
        if not scan_2d and not free_rays_2d:
            return
        pose = self._reloc_odom.compose(rel) if rel is not None else self._reloc_odom.copy()
        bins = self.COVERAGE_BINS
        for off in (-0.26, 0.0, 0.26):
            self._covered.add(int((pose.theta + off + math.pi) / (2.0 * math.pi) * bins) % bins)
        for i in range(len(self._views) - 1, -1, -1):
            v = self._views[i]
            if v.pose.distance_to(pose) < 0.12 and abs(angle_diff(v.pose.theta, pose.theta)) < math.radians(7.0):
                if i == len(self._views) - 1:
                    return  # still looking at the same thing
                del self._views[i]  # back at an old viewpoint: the newer frame carries less odometry drift
                break
        self._views.append(_View(pose, list(scan_2d), list(free_rays_2d), visual_descriptor, float(visual_quality)))
        if len(self._views) > self.MAX_VIEWS:
            self._views.pop(0)

    def add_objects(self, dets: List[Detection], rel: Optional[Pose2D] = None) -> None:
        at = (self._reloc_odom.compose(rel) if rel is not None else self._reloc_odom).compose(CAMERA_AT)
        for label, conf, bearing, _width in dets:
            if label in LANDMARK_CLASSES:
                self._seen_objects.append((at.compose(Pose2D(0.0, 0.0, bearing)), label, conf))
        del self._seen_objects[:-40]

    def _furniture_says(self, found: List[Match], grid: OccupancyMap2D) -> Dict[int, float]:
        """Agreement (-1..1) of each candidate place with the furniture seen, scaled by how much of it was seen."""
        om = self.object_map
        if om is None or not om.objects or not self._seen_objects:
            return {}
        inv = self._search_ref.inverse()
        seen = []
        for p, label, conf in self._seen_objects:
            r = inv.compose(p)
            seen.append((r.x, r.y, r.theta, label, conf))
        amount = min(1.0, sum(q[4] for q in seen) / 2.0)
        return {id(m): amount * om.agreement(seen, m.pose, grid) for m in found}

    def best_open_heading(self) -> Optional[float]:
        """Heading in the local odometry frame with the longest clear corridor, for moving to a new vantage point."""
        near = [1e9] * 24
        for v in self._views:
            if v.pose.distance_to(self._reloc_odom) > 0.25:
                continue
            for pts, wall in ((v.scan, True), (v.rays, False)):
                for lx, ly in pts:
                    b = int((wrap_angle(v.pose.theta + math.atan2(ly, lx)) + math.pi) / (2.0 * math.pi) * 24) % 24
                    r = math.hypot(lx, ly)
                    near[b] = min(near[b], r if wall else max(r, 1.5))
        best, best_r = None, 0.7
        for b in range(24):
            r = min(near[(b + k) % 24] for k in (-1, 0, 1))
            if r < 1e8 and r > best_r:
                best, best_r = b, r
        return None if best is None else wrap_angle((best + 0.5) / 24.0 * 2.0 * math.pi - math.pi)

    def _start_search(self, grid: OccupancyMap2D, keyframes: List[Keyframe]) -> None:
        self._search_ref = self._reloc_odom.copy()
        inv = self._search_ref.inverse()
        walls: List[Tuple[float, float]] = []
        rays: List[Tuple[float, float]] = []
        for v in self._views:
            rel = inv.compose(v.pose)
            c, s = math.cos(rel.theta), math.sin(rel.theta)
            walls.extend((rel.x + c * x - s * y, rel.y + s * x + c * y) for x, y in v.scan)
            rays.extend((rel.x + c * x - s * y, rel.y + s * x + c * y) for x, y in v.rays)
        self._searcher = GlobalScanMatcher(grid, walls, rays, prior=self._make_prior(keyframes))

    def _make_prior(self, keyframes: List[Keyframe]) -> Any:
        """Small bonus from the user's tap and from what the camera saw; it can only settle near-ties."""
        hint = self._best_pose_hint
        looks: List[Tuple[Pose2D, List[Tuple[Pose2D, float]]]] = []
        inv = self._search_ref.inverse()
        views = [v for v in self._views if v.descriptor and v.quality >= 0.45]
        for v in views[:: max(1, len(views) // 6)][:6]:
            sims = []
            for kf in keyframes[:: max(1, len(keyframes) // 200)]:
                if kf.visual_descriptor:
                    sim, eff_w = cosine_visual_similarity(v.descriptor or [], kf.visual_descriptor, v.quality, kf.visual_quality)
                    if eff_w >= 0.45:
                        sims.append((kf.pose, sim))
            if sims:
                looks.append((inv.compose(v.pose), sims))

        def prior(p: Pose2D) -> float:
            bonus = 0.0
            if hint is not None:
                bonus += self.HINT_BONUS * math.exp(-((p.x - hint.x) ** 2 + (p.y - hint.y) ** 2) / 0.72)
            total, n = 0.0, 0
            for rel, sims in looks:
                q = p.compose(rel)
                near = [s for kp, s in sims if q.distance_to(kp) < 0.7 and abs(angle_diff(q.theta, kp.theta)) < 0.6]
                if near:
                    total += clamp((max(near) - 0.80) / 0.15, -0.5, 1.0)
                    n += 1
            return bonus + (self.VISION_BONUS * total / n if n else 0.0)

        return prior

    def _contradiction(self, pose: Pose2D, grid: OccupancyMap2D) -> float:
        """Share of the seen wall points that fall on floor the map knows to be open.

        Points in unexplored space do not count. In a mirrored look-alike corner about 10% of the points
        contradict the map, at the true place about 1%.
        """
        inv = self._search_ref.inverse()
        field, free = grid.ensure_wide_field(4), grid.free_cells
        against, n = 0, 0
        for v in self._views:
            p = pose.compose(inv.compose(v.pose))
            c, s = math.cos(p.theta), math.sin(p.theta)
            for x, y in v.scan:
                k = grid.world_to_grid(p.x + c * x - s * y, p.y + s * x + c * y)
                n += 1
                if k in free and k not in field:
                    against += 1
        return against / float(max(1, n))

    def _finish_search(self, grid: OccupancyMap2D) -> Optional[Tuple[Pose2D, float]]:
        """Accept the best place only if it fits and is unambiguous; otherwise ask for more views."""
        found = self._searcher.matches if self._searcher is not None else []
        self._searcher = None
        against = {}
        for m in found:
            against[id(m)] = c = self._contradiction(m.pose, grid)
            m.score -= self.CONTRADICTION_WEIGHT * c
        furniture = self._furniture_says(found, grid)
        for m in found:
            m.score += self.OBJECT_WEIGHT * furniture.get(id(m), 0.0)
        found.sort(key=lambda m: m.score, reverse=True)
        self.candidates = found[:5]
        previous, self._tentative = self._tentative, None
        if found:
            best = found[0]
            lead = best.score - found[1].score if len(found) > 1 else 0.3

            # Known furniture in the right directions makes up for a scan that reaches past the mapped area
            relax = self.OBJECT_RELAX * max(0.0, furniture.get(id(best), 0.0))

            def passes(limits: Tuple[float, float, float]) -> bool:
                return best.fit >= limits[0] - relax and against[id(best)] <= limits[1] and lead >= limits[2]

            ok = passes(self.SURE)
            if not ok and previous is not None:
                expected = previous.compose(self._search_ref)
                ok = (
                    best.pose.distance_to(expected) < 0.35
                    and abs(angle_diff(best.pose.theta, expected.theta)) < math.radians(14.0)
                    and passes(self.CONFIRMED)
                )
            if not ok and self._best_pose_hint is not None:
                ok = best.pose.distance_to(self._best_pose_hint) < 0.8 and passes(self.HINTED)
            if ok:
                moved = self._reloc_odom.relative_to(self._search_ref)
                conf = clamp(0.62 + 0.55 * (best.fit - 0.5) + 0.4 * min(0.3, lead), 0.0, 0.98)
                return best.pose.compose(moved), conf
            self._tentative = best.pose.compose(self._search_ref.inverse())
        self.failed_searches += 1
        self._covered = set()
        return None

    def update(
        self,
        odom_delta: Pose2D,
        grid: OccupancyMap2D,
        keyframes: List[Keyframe],
        scan_2d: List[Tuple[float, float]],
        free_rays_2d: List[Tuple[float, float]],
        visual_descriptor: Optional[List[float]] = None,
        visual_quality: float = 1.0,
        is_turning: bool = False,
    ) -> Tuple[Pose2D, float, bool]:
        """Process one tick. Returns ``(pose, confidence, converged)``; the pose is only a guess until converged."""
        if not self.particles:
            return Pose2D(), 0.0, False
        self._updates += 1
        self.sensor_only_mode = float(visual_quality) < 0.25
        self.propagate(odom_delta)
        if not is_turning:  # mid-turn the heading is provisional; those frames arrive later through add_view()
            self.add_view(
                scan_2d, free_rays_2d,
                visual_descriptor=visual_descriptor if not self.sensor_only_mode else None,
                visual_quality=visual_quality,
            )
            self._reweight(odom_delta, grid, scan_2d, free_rays_2d)

        if self._searcher is None and len(self._covered) >= self.COVERAGE_NEEDED:
            self._start_search(grid, keyframes)
        if self._searcher is not None and self._searcher.advance(self.search_budget_s):
            res = self._finish_search(grid)
            if res is not None:
                pose, conf = res
                self.active = False
                self.confidence = conf
                n = self.num_particles
                self.particles = [
                    (pose.x + self._rng.gauss(0.0, 0.05), pose.y + self._rng.gauss(0.0, 0.05), pose.theta, 1.0 / n)
                    for _ in range(n)
                ]
                return pose, conf, True

        # Not decided yet: report the particle mean when the cloud is compact, else its heaviest particle
        n = float(len(self.particles))
        mx = sum(p[0] for p in self.particles) / n
        my = sum(p[1] for p in self.particles) / n
        std = math.sqrt(sum((p[0] - mx) ** 2 + (p[1] - my) ** 2 for p in self.particles) / n)
        self.confidence = clamp(0.45 * math.exp(-1.5 * std), 0.0, 0.45)
        if std < 0.5:
            mc = sum(math.cos(p[2]) for p in self.particles)
            ms = sum(math.sin(p[2]) for p in self.particles)
            return Pose2D(mx, my, math.atan2(ms, mc)), self.confidence, False
        x, y, th, _w = self.particles[0]
        return Pose2D(x, y, th), self.confidence, False

    def _reweight(
        self,
        odom_delta: Pose2D,
        grid: OccupancyMap2D,
        scan_2d: List[Tuple[float, float]],
        free_rays_2d: List[Tuple[float, float]],
    ) -> None:
        """One Monte Carlo step on already moved particles: diffuse, weigh against the map, resample."""
        gauss = self._rng.gauss
        xy_noise = 0.015 + 0.08 * math.hypot(odom_delta.x, odom_delta.y)
        th_noise = 0.02 + 0.08 * abs(odom_delta.theta)
        weighted: List[Tuple[float, float, float, float]] = []
        total = 0.0
        for px, py, pth, _w in self.particles:
            p = Pose2D(px + gauss(0.0, xy_noise), py + gauss(0.0, xy_noise), wrap_angle(pth + gauss(0.0, th_noise)))
            st = grid.get_state(*grid.world_to_grid(p.x, p.y))
            if st == CELL_OCCUPIED:
                w = 1e-5
            else:
                geo = score_scan_at_pose(grid, p, scan_2d, free_rays_2d) if scan_2d else 0.0
                w = math.exp(1.6 * geo + (0.2 if st == CELL_FREE else -0.6))
            weighted.append((p.x, p.y, p.theta, w))
            total += w
        n = len(weighted)
        step = total / n
        u = self._rng.uniform(0.0, step)
        out: List[Tuple[float, float, float, float]] = []
        acc = 0.0
        for x, y, th, w in weighted:
            acc += w
            while u <= acc and len(out) < n:
                out.append((x, y, th, 1.0 / n))
                u += step
        self.particles = out or [(x, y, th, 1.0 / n) for x, y, th, _w in weighted]


class _View:
    """One ToF frame (and what the camera saw) at a pose in the relocalizer's local odometry frame."""

    __slots__ = ("pose", "scan", "rays", "descriptor", "quality")

    def __init__(
        self,
        pose: Pose2D,
        scan: List[Tuple[float, float]],
        rays: List[Tuple[float, float]],
        descriptor: Optional[List[float]],
        quality: float,
    ) -> None:
        self.pose = pose
        self.scan = scan
        self.rays = rays
        self.descriptor = descriptor
        self.quality = quality


def _mid_turn_frame(ts: float, dists: List[int], states: List[int], waist_deg: float) -> ToFFrame:
    """Rebuild the ToF frame of a buffered mid-turn scan (real robot: 7 deg mount, waist moves the head pitch)."""
    return ToFFrame(
        distances_mm=dists,
        statuses=states,
        mount_pitch_deg=7.0,
        head_pitch_deg=clamp((waist_deg - 30.0) * 0.50, -18.0, 22.0),
        timestamp=ts,
        valid=True,
    )


class LoopRule(NamedTuple):
    """How often a loop may be closed, how far it searches in heading and how much its heading is trusted."""

    min_keyframes: int
    min_travel_m: float
    theta_window_rad: float
    info_theta: float


LOOP_IDEAL = LoopRule(10, 2.2, math.radians(20.0), 180.0)
# Measured on 56 unseen simulated homes: mean final position error 0.37 -> 0.28 m, worst case 1.25 -> 0.81 m
LOOP_REAL_HW = LoopRule(6, 1.2, math.radians(8.0), 10.0)


class HomeSLAMEngine:
    """Complete 2D+3D Incremental Graph-SLAM + Additive Session + Map Store."""

    TURN_BLUR = math.radians(1.2)

    def __init__(self, map_name: str = "Casa Mea", resolution: float = 0.05) -> None:
        self.map_id: str = uuid.uuid4().hex[:10]
        self.map_name: str = map_name
        self.created_at: float = time.time()
        self.updated_at: float = self.created_at

        self.grid_2d = OccupancyMap2D(resolution=resolution)
        self.voxels_3d = VoxelMap3D(voxel_size=0.08)

        # Graph-SLAM state
        self.keyframes: List[Keyframe] = []
        self.edges: List[PoseEdge] = []
        self._next_kf_id: int = 0
        self.session_id: str = "s1"
        self.session_count: int = 1
        self._last_kf_id: Optional[int] = None
        self._last_loop_kf_id: int = -100
        self._last_loop_travel: float = 0.0

        # Current pose, cumulative path distance, & rolling scan window
        self.pose: Pose2D = Pose2D(0.0, 0.0, 0.0)
        self._last_odom: Optional[Pose2D] = None
        self._last_obs_ts: float = 0.0
        self.localization_confidence: float = 1.0
        self.trajectory: List[Tuple[float, float]] = [(0.0, 0.0)]
        self._kf_travel_dist: Dict[int, float] = {}
        self._total_travel_dist: float = 0.0
        # Rolling buffer of (pose_at_capture, scan_2d) to widen narrow 45-deg FOV for scan matching
        self._scan_window: Deque[Tuple[Pose2D, List[Tuple[float, float]]]] = collections.deque(maxlen=8)

        # Semantic / vacuum-style annotations (preserved across additive learning!)
        self.rooms: Dict[int, Room] = {}
        self.room_cell_map: Dict[Tuple[int, int], int] = {}
        self.dividers: List[RoomDivider] = []
        self.no_go_zones: List[NoGoZone] = []
        self.landmarks: List[Landmark] = []
        # Rooms the user joined, as pairs of anchor points, so automatic segmentation never splits them again
        self.merged_room_anchors: List[Tuple[Tuple[float, float], Tuple[float, float]]] = []

        # Relocalizer & loop closure stats
        self.relocalizer = ParticleRelocalizer(num_particles=160)
        self.loop_closures: int = 0
        self.last_opt_stats: Dict[str, float] = {}
        self.last_projection: Optional[ToFProjection] = None
        self._last_mapped_tof_ts: float = -1.0
        self._last_odom_tof_ts: float = -1.0
        # P0-4 / P1-1 / P2-5: Consistent sensor model across live integration & rebuilds
        self._occ_lo: float = 0.95
        self._min_hits: int = 1
        self._sensor_offset_m: float = 0.0
        self._last_subscan_pose: Optional[Pose2D] = None
        self._subscans_here: int = 0
        self._initial_sweep_closed: bool = False
        # Odometry-first uncertainty model (real hardware): heading & position 1-sigma growth with motion,
        # shrinking ONLY on gated, well-conditioned scan matches (prevents runaway heading snaps!)
        self.sigma_theta: float = 0.0
        self.sigma_xy: float = 0.0
        self._is_real_hw: bool = False
        self.last_correction: Optional[List[float]] = None
        # Offline A/B switch (replay tool): False = pure odometry mapping (no scan-match/refine/loop corrections)
        self.corrections_enabled: bool = True
        # Drift-free wall-angle (Manhattan) heading constraint + switch for heading corrections from the matcher
        self.manhattan = ManhattanHeadingEstimator()
        self.manhattan_enabled: bool = True
        self.matcher_heading_enabled: bool = False
        self.matcher_enabled: bool = True
        self.loop_closure_enabled: bool = True
        # On the real 8-column ToF a revisited place tells the position well (69 % of closures improved it) but the
        # heading worse than the wall-angle filter does (71 % made it worse), so there it corrects the position only.
        self.real_hw_loop_closure: bool = True
        # Called right before the map is straightened, which can take seconds on the robot: brake first
        self.before_rebuild: Optional[Callable[[], None]] = None
        self._last_manhattan_ts: float = -1.0
        # Surface-adaptive linear odometry scale (encoders over-read on carpet) from angled-wall normal rate
        self.slip_estimation_enabled: bool = True
        self.linear_scale_est: float = 1.0
        self.slip_updates: int = 0
        self._slip_win: List[Tuple[float, float, float, float, float]] = []
        self._slip_s_enc: float = 0.0
        self._slip_last_ts: float = -1.0
        self._slip_prev_obs_ts: Optional[float] = None
        self._cached_wall_ts: float = -1.0
        self._cached_wall_fit: Optional[Tuple[float, float, int, float, float, float, float]] = None
        # Learned systematic gyro-turn scale bias (hardware cmd 21 under/over-rotation), from wall constraints
        self.turn_bias_enabled: bool = True
        self.turn_bias_est: float = 0.0
        self.turn_bias_updates: int = 0
        self._last_manh_update_ts: float = -1.0
        self.tof_odom: ToFScanOdometry = ToFScanOdometry()
        self.last_tof_odom: ToFOdomEstimate = ToFOdomEstimate()

        self.objects = ObjectMap()
        self.relocalizer.object_map = self.objects
        # Furniture seen by the camera helps to find the robot again; it never steers the pose while driving
        self.use_objects: bool = False
        # Line-landmark SLAM (walls as landmarks); replaces the per-frame matcher, slip and wall-angle filters.
        # A map keeps the algorithm it was drawn with: without its walls the new one could not find its way on it.
        self.wall_mode: bool = True
        self.new_map_walls: bool = True
        self.walls = WallSlam()
        self._kf_hits: Dict[int, list] = {}
        self._kf_step: Dict[int, Pose2D] = {}
        self._step_since_kf = Pose2D(0.0, 0.0, 0.0)
        self._walls_at_redraw: Dict[int, Tuple[float, float, float]] = {}
        self.wall_turns: bool = True
        self._turn_start: Optional[Tuple[Any, Pose2D]] = None
        self._turn_total = Pose2D(0.0, 0.0, 0.0)
        self._turn_angle = 0.0
        self._kf_at_redraw: int = 0
        # While driving on a finished map, the drawn floor plan checks the filter
        self.pose_guard: Optional[PoseGuard] = PoseGuard()
        self._walls_when_sure: int = 0

        # Keyframe spacing thresholds
        self.kf_dist_thresh_m: float = 0.38
        self.kf_angle_thresh_rad: float = math.radians(32.0)

    def reset_new_map(self, map_name: str = "Casa Mea") -> None:
        self.map_id = uuid.uuid4().hex[:10]
        self.map_name = map_name
        self.created_at = time.time()
        self.updated_at = self.created_at
        self.grid_2d.clear()
        self.voxels_3d.clear()
        self.keyframes.clear()
        self.edges.clear()
        self.objects.clear()
        self.wall_mode = self.new_map_walls
        self.walls.reset()
        self._kf_hits.clear()
        self._kf_step.clear()
        self._step_since_kf = Pose2D(0.0, 0.0, 0.0)
        self._walls_at_redraw.clear()
        self._turn_start = None
        self._kf_at_redraw = 0
        self._next_kf_id = 0
        self.session_id = "s1"
        self.session_count = 1
        self._last_kf_id = None
        self._last_loop_kf_id = self._last_kf_id if self._last_kf_id is not None else -100
        self._total_travel_dist = 0.0
        self._last_loop_travel = 0.0
        self._kf_travel_dist = {}
        self.pose = Pose2D(0.0, 0.0, 0.0)
        self._last_odom = None
        self.localization_confidence = 1.0
        self.trajectory = [(0.0, 0.0)]
        self._kf_travel_dist.clear()
        self._total_travel_dist = 0.0
        self._scan_window.clear()
        self.rooms.clear()
        self.room_cell_map.clear()
        self.dividers.clear()
        self.no_go_zones.clear()
        self.landmarks.clear()
        self.merged_room_anchors = []
        self.relocalizer.active = False
        self.relocalizer.confidence = 1.0
        self.loop_closures = 0
        self.last_opt_stats = {}
        self._last_mapped_tof_ts = -1.0
        self._last_odom_tof_ts = -1.0
        self._last_subscan_pose = None
        self._initial_sweep_closed = False
        self.sigma_theta = 0.0
        self.sigma_xy = 0.0
        self.last_correction = None
        self.manhattan.reset()
        self._last_manhattan_ts = -1.0
        self._slip_win = []
        self._slip_s_enc = 0.0
        self._slip_last_ts = -1.0
        self._slip_prev_obs_ts = None
        self._cached_wall_ts = -1.0
        self._cached_wall_fit = None
        self.linear_scale_est = 1.0
        self.slip_updates = 0
        self.turn_bias_est = 0.0
        self.turn_bias_updates = 0
        self._last_manh_update_ts = -1.0
        self.tof_odom.reset()
        self.last_tof_odom = ToFOdomEstimate()

    def begin_additive_session(
        self,
        pose_hint: Optional[Pose2D] = None,
        visual_descriptor: Optional[List[float]] = None,
        trusted_pose: bool = False,
        visual_quality: float = 1.0,
    ) -> Dict[str, Any]:
        """Begin a partial/additive mapping session on top of the already-saved map."""
        self.session_count += 1
        self.session_id = f"s{self.session_count}"
        self._last_odom = None
        self._last_kf_id = None
        self._scan_window.clear()

        if not self.keyframes:
            self.pose = pose_hint.copy() if pose_hint else Pose2D()
            self.relocalizer.active = False
            self.localization_confidence = 1.0
            return {"session_id": self.session_id, "relocalizing": False, "pose": self.pose.to_dict()}

        if trusted_pose and pose_hint is not None:
            self.pose = pose_hint.copy()
            self.relocalizer.active = False
            self.localization_confidence = 0.92
            self.sigma_theta = 0.05
            self.sigma_xy = 0.10
            return {"session_id": self.session_id, "relocalizing": False, "pose": self.pose.to_dict()}

        if self.use_objects:
            self.objects.touch()
            self.place_objects()
        self.relocalizer.object_map = self.objects if self.use_objects else None
        self.relocalizer.start_global(
            keyframes=self.keyframes,
            grid=self.grid_2d,
            visual_descriptor=visual_descriptor,
            pose_hint=pose_hint,
            visual_quality=visual_quality,
        )
        self.localization_confidence = 0.0
        return {
            "session_id": self.session_id,
            "relocalizing": True,
            "sensor_only": self.relocalizer.sensor_only_mode,
            "particles": len(self.relocalizer.particles),
        }

    def trigger_relocalization(
        self,
        pose_hint: Optional[Pose2D] = None,
        visual_descriptor: Optional[List[float]] = None,
        visual_quality: float = 1.0,
    ) -> Dict[str, Any]:
        self._last_odom = None
        self._last_kf_id = None
        self._scan_window.clear()
        if not self.keyframes:
            return {"relocalizing": False, "reason": "empty_map"}
        if self.use_objects:
            self.objects.touch()
            self.place_objects()
        self.relocalizer.object_map = self.objects if self.use_objects else None
        self.relocalizer.start_global(
            keyframes=self.keyframes,
            grid=self.grid_2d,
            visual_descriptor=visual_descriptor,
            pose_hint=pose_hint,
            visual_quality=visual_quality,
        )
        self.localization_confidence = 0.0
        return {
            "relocalizing": True,
            "sensor_only": self.relocalizer.sensor_only_mode,
            "particles": len(self.relocalizer.particles),
        }

    def _take_odom_delta(self, obs: SensorObservation) -> Pose2D:
        """Motion since the previous observation; garbage and odometry resets count as "did not move"."""
        zero = Pose2D(0.0, 0.0, 0.0)
        if not obs.odom_pose.is_finite():
            return zero
        prev, prev_ts = self._last_odom, self._last_obs_ts
        self._last_odom = obs.odom_pose.copy()
        self._last_obs_ts = obs.timestamp
        if prev is None:
            return zero
        delta = obs.odom_pose.relative_to(prev)
        elapsed = max(0.0, obs.timestamp - prev_ts)
        if math.hypot(delta.x, delta.y) > max(0.60, 0.9 * elapsed):
            # Faster than the motors can go: the odometry source restarted from zero, the robot did not teleport
            self.localization_confidence = min(self.localization_confidence, 0.5)
            return zero
        return delta

    def _grow_uncertainty(self, odom_delta: Pose2D, is_turning: bool) -> None:
        """About 1.2% heading and 3% position drift per metre.

        The gyro scale error of a turn is correlated over the whole rotation, so it is added ONCE when the turn
        completes instead of in quadrature per tick (which would shrink it about three times).
        """
        d_m = math.hypot(odom_delta.x, odom_delta.y)
        d_th = 0.0 if is_turning else abs(odom_delta.theta)
        if d_m > 1e-5 or d_th > 1e-5:
            self.sigma_theta = min(0.6, math.sqrt(self.sigma_theta ** 2 + (0.012 * d_m) ** 2 + (0.035 * d_th) ** 2))
            self.sigma_xy = min(1.0, math.sqrt(self.sigma_xy ** 2 + (0.03 * d_m) ** 2 + (0.01 * d_th) ** 2))

    def _build_rolling_local_scan(
        self, predicted_pose: Pose2D, cur_scan: List[Tuple[float, float]]
    ) -> List[Tuple[float, float]]:
        """Combine recent angularly-diverse scans into ``predicted_pose`` frame to widen 45-deg FOV."""
        pts = list(cur_scan)
        inv_pred = predicted_pose.inverse()
        used_angles: List[float] = [predicted_pose.theta]
        for prev_pose, prev_scan in reversed(self._scan_window):
            if predicted_pose.distance_to(prev_pose) > 1.15:
                continue
            if (
                all(abs(angle_diff(prev_pose.theta, a)) < 0.20 for a in used_angles)
                and predicted_pose.distance_to(prev_pose) < 0.15
            ):
                continue
            used_angles.append(prev_pose.theta)
            rel = inv_pred.compose(prev_pose)
            c = math.cos(rel.theta)
            s = math.sin(rel.theta)
            for lx, ly in prev_scan[::2]:
                pts.append((rel.x + c * lx - s * ly, rel.y + s * lx + c * ly))
            if len(pts) >= 36:
                break
        return pts[:36]

    def refresh_live_projection(self, obs: SensorObservation) -> ToFProjection:
        """Compute live 2D/3D ToF projection without modifying the map (for idle HUD rays)."""
        proj = project_tof_frame(obs.tof, dominant_rgb=obs.dominant_rgb)
        self.last_projection = proj
        return proj

    def step(
        self,
        obs: SensorObservation,
        mapping_enabled: bool = True,
        is_turning: bool = False,
    ) -> Dict[str, Any]:
        """Process one synchronized sensor observation (ToF 8x8 + odometry + visual descriptor)."""
        proj = project_tof_frame(obs.tof, dominant_rgb=obs.dominant_rgb)
        self.last_projection = proj

        odom_delta = self._take_odom_delta(obs)
        is_open_loop = obs.odom_source == "calibrated_cmd"
        is_graphic_hw = obs.odom_source in ("graphic_imu_encoders", "native_hal_imu_encoders")
        is_real_hw = is_open_loop or is_graphic_hw or (obs.tof.mount_pitch_deg >= 5.0)
        self._is_real_hw = bool(is_real_hw)

        # Being lifted must never be missed, even when the hand also covers the ToF sensor
        if obs.picked_up and self.keyframes:
            if self.relocalizer.active:
                self.relocalizer.restart_views()
            else:
                self.trigger_relocalization(
                    visual_descriptor=obs.visual_descriptor, visual_quality=obs.visual_quality
                )

        # P0-5: Invalid/stale ToF frame -> integrate odometry only, NEVER stamp or match fake free space!
        if not proj.valid:
            self._total_travel_dist += math.hypot(odom_delta.x, odom_delta.y)
            self.last_correction = None
            if is_real_hw and self.wall_mode and not self.relocalizer.active:
                self._wall_predict(odom_delta, is_turning)
            else:
                self.pose = self.pose.compose(odom_delta)
            if self.relocalizer.active:
                self.relocalizer.propagate(odom_delta)
            elif is_real_hw and not self.wall_mode:
                self._grow_uncertainty(odom_delta, is_turning)
            return {
                "pose": self.pose.to_dict(),
                "confidence": round(self.localization_confidence, 3),
                "relocalizing": self.relocalizer.active,
                "converged": False,
                "valid_tof": False,
                "cliff": False,
                "min_front_m": 0.0,
                "min_left_m": 0.0,
                "min_right_m": 0.0,
                "loop_closed": False,
                "stalled": False,
                "fused_ds": round(odom_delta.x, 4),
                "fused_dth": round(odom_delta.theta, 4),
            }

        # Closed-loop RF2O / Polar-ICP ToF odometry & physical wheel-spin stall guard!
        # P0-4 / P1-1 / P2-5: Store sensor model once and reuse identically on rebuilds!
        if is_real_hw:
            self._occ_lo = 0.62
            self._min_hits = 2
            self._sensor_offset_m = 0.08
        else:
            self._occ_lo = 0.95
            self._min_hits = 1
            self._sensor_offset_m = 0.0

        tof_est = ToFOdomEstimate(ds_m=odom_delta.x, dtheta_rad=odom_delta.theta)
        if is_open_loop or is_graphic_hw:
            # P1-2: Track _last_odom_tof_ts separately from _last_mapped_tof_ts (works during navigation too!)
            is_fresh_for_odom = (obs.tof.timestamp <= 0.0) or (obs.tof.timestamp != self._last_odom_tof_ts)
            if is_fresh_for_odom:
                self._last_odom_tof_ts = obs.tof.timestamp

            if is_graphic_hw:
                # P2-7: Lightweight stall-only check on Graphic Mode (no wasted Polar-ICP search!)
                tof_est = self.tof_odom.check_stall_only(
                    obs.timestamp,
                    odom_delta.x,
                    odom_delta.theta,
                    raw_dists_mm=obs.tof.distances_mm,
                    raw_statuses=obs.tof.statuses,
                    is_fresh_tof=is_fresh_for_odom,
                )
                self.last_tof_odom = tof_est
                if tof_est.stalled and abs(odom_delta.theta) < 0.03 and abs(odom_delta.x) > 0.004:
                    odom_delta = Pose2D(0.0, 0.0, 0.0)
            elif is_open_loop:
                if is_fresh_for_odom:
                    tof_est = self.tof_odom.estimate_step(
                        obs.timestamp,
                        proj.obstacles_2d,
                        odom_delta.x,
                        odom_delta.theta,
                        raw_dists_mm=obs.tof.distances_mm,
                        raw_statuses=obs.tof.statuses,
                    )
                else:
                    self.tof_odom.accumulate_motion(odom_delta.x, odom_delta.theta)
                    tof_est = ToFOdomEstimate(ds_m=odom_delta.x, dtheta_rad=odom_delta.theta)
                self.last_tof_odom = tof_est
                if tof_est.stalled:
                    odom_delta = Pose2D(0.0, 0.0, 0.0)
                else:
                    fused_ds = odom_delta.x
                    fused_dth = odom_delta.theta
                    if tof_est.valid_trans:
                        bt = max(0.30, min(0.76, tof_est.trans_confidence * 0.78))
                        fused_ds = (1.0 - bt) * fused_ds + bt * tof_est.ds_m
                    if tof_est.valid_rot:
                        br = max(0.30, min(0.80, tof_est.rot_confidence * 0.82))
                        fused_dth = (1.0 - br) * fused_dth + br * tof_est.dtheta_rad
                    if abs(fused_dth) < 1e-4:
                        odom_delta = Pose2D(fused_ds, 0.0, fused_dth)
                    else:
                        half = 0.5 * fused_dth
                        odom_delta = Pose2D(fused_ds * math.cos(half), fused_ds * math.sin(half), fused_dth)

        self._total_travel_dist += math.hypot(odom_delta.x, odom_delta.y)
        walls_on = is_real_hw and self.wall_mode and self.corrections_enabled
        if is_graphic_hw and self.corrections_enabled and self.slip_estimation_enabled and not walls_on:
            # Surface-adaptive encoder slip (parquet vs carpet): measured from angled-wall normal velocity
            odom_delta = self._update_slip_estimate(obs, proj, odom_delta, is_turning)
        if is_real_hw and not walls_on:
            self._grow_uncertainty(odom_delta, is_turning)
        self.last_correction = None

        # Case A: Active particle relocalization
        if self.relocalizer.active:
            est_pose, conf, converged = self.relocalizer.update(
                odom_delta=odom_delta,
                grid=self.grid_2d,
                keyframes=self.keyframes,
                scan_2d=proj.obstacles_2d,
                free_rays_2d=proj.free_rays_2d,
                visual_descriptor=obs.visual_descriptor,
                visual_quality=obs.visual_quality,
                is_turning=is_turning,
            )
            self.pose = est_pose
            self.localization_confidence = conf
            if converged:
                self._accept_relocalized_pose()
                if mapping_enabled:
                    self._add_keyframe(obs, proj)
            return {
                "pose": self.pose.to_dict(),
                "confidence": round(self.localization_confidence, 3),
                "relocalizing": self.relocalizer.active,
                "converged": converged,
                "valid_tof": True,
                "cliff": proj.cliff_detected,
                "min_front_m": round(proj.min_front_obstacle_m, 3),
                "min_left_m": round(proj.min_left_m, 3),
                "min_right_m": round(proj.min_right_m, 3),
                "loop_closed": False,
                "stalled": bool(tof_est.stalled),
                "fused_ds": round(odom_delta.x, 4),
                "fused_dth": round(odom_delta.theta, 4),
            }

        # Case B: Normal SLAM tracking / localization
        cur_scan = proj.obstacles_2d
        if walls_on:
            predicted = self._wall_predict(odom_delta, is_turning)
            if not is_turning and obs.tof.timestamp != self._last_manhattan_ts:
                self._last_manhattan_ts = obs.tof.timestamp
                predicted = self._wall_observe(cur_scan, obs.tof.timestamp)
                if not mapping_enabled:
                    predicted = self._check_against_floor_plan(obs.odom_pose, cur_scan)
        else:
            predicted = self.pose.compose(odom_delta)

        # P0-2 & P0-3: Never run scan matching or pollute _scan_window mid-turn while heading is provisional!
        # Use wide 20 cm Gaussian likelihood field so 3-5 deg heading errors land inside the matching basin!
        scan_score = (
            score_scan_at_pose(self.grid_2d, predicted, cur_scan, proj.free_rays_2d, use_wide_field=True)
            if cur_scan
            else 0.0
        )
        do_match = False
        wide_scan: List[Tuple[float, float]] = cur_scan
        min_pts = 5 if is_real_hw else 4
        min_cells = 90 if is_real_hw else 140
        if (not walls_on) and (not is_turning) and len(self.grid_2d.log_odds) >= min_cells and len(cur_scan) >= min_pts:
            wf = self.grid_2d.ensure_wide_field(max_radius=4)
            c_p, s_p = math.cos(predicted.theta), math.sin(predicted.theta)
            inv_r = self.grid_2d.inv_res
            wf_get = wf.get
            floor = math.floor
            near_hits = 0
            for lx, ly in cur_scan:
                gx = floor((predicted.x + c_p * lx - s_p * ly) * inv_r)
                gy = floor((predicted.y + s_p * lx + c_p * ly) * inv_r)
                if wf_get((gx, gy), 0.0) > 0.0:
                    near_hits += 1
            if near_hits >= 4 and scan_score < 0.84:
                wide_scan = self._build_rolling_local_scan(predicted, cur_scan)
                if len(wide_scan) >= 8:
                    mx = sum(p[0] for p in wide_scan) / len(wide_scan)
                    my = sum(p[1] for p in wide_scan) / len(wide_scan)
                    sxx = sum((p[0] - mx) ** 2 for p in wide_scan) / len(wide_scan)
                    syy = sum((p[1] - my) ** 2 for p in wide_scan) / len(wide_scan)
                    sxy = sum((p[0] - mx) * (p[1] - my) for p in wide_scan) / len(wide_scan)
                    tr = sxx + syy
                    det_term = math.sqrt(max(0.0, (sxx - syy) * (sxx - syy) + 4.0 * sxy * sxy))
                    lam_min = 0.5 * (tr - det_term)
                    if lam_min >= (0.018 if is_real_hw else 0.028):
                        do_match = True

        if do_match and not (self.corrections_enabled and self.matcher_enabled):
            do_match = False
            self.pose = predicted
        if do_match and is_real_hw:
            # Odometry-first gated correction (real Loona): search window & acceptance bounded by the
            # accumulated odometry uncertainty, small damped steps, per-tick caps. With only ~8 ToF rays per
            # frame an ungated matcher can "walk" the heading a few degrees EVERY tick (live run: +45 deg in 10 s!)
            th_win = clamp(2.5 * self.sigma_theta, 0.012, 0.09)
            xy_win = clamp(2.5 * self.sigma_xy, 0.03, 0.12)
            matched_pose, matched_score = correlative_scan_match(
                self.grid_2d,
                predicted,
                wide_scan,
                proj.free_rays_2d,
                xy_window_m=xy_win,
                theta_window_rad=th_win,
                prior_xy_weight=6.0,
                prior_theta_weight=9.0,
                use_wide_field=True,
            )
            cur_after = score_scan_at_pose(self.grid_2d, matched_pose, cur_scan, proj.free_rays_2d, use_wide_field=True)
            dth_c = angle_diff(matched_pose.theta, predicted.theta)
            dx_c = matched_pose.x - predicted.x
            dy_c = matched_pose.y - predicted.y
            dxy_c = math.hypot(dx_c, dy_c)
            gated = (
                abs(dth_c) <= 2.5 * self.sigma_theta + 0.004
                and dxy_c <= 2.5 * self.sigma_xy + 0.01
            )
            if gated and cur_after >= scan_score + 0.04 and matched_score >= 0.50:
                alpha = 0.5
                app_th = clamp(alpha * dth_c, -math.radians(1.2), math.radians(1.2)) if self.matcher_heading_enabled else 0.0
                k_xy = min(1.0, 0.03 / max(1e-6, alpha * dxy_c))
                app_dx = alpha * dx_c * k_xy
                app_dy = alpha * dy_c * k_xy
                self.pose = Pose2D(predicted.x + app_dx, predicted.y + app_dy, wrap_angle(predicted.theta + app_th))
                self.sigma_theta = max(0.006, self.sigma_theta * 0.8)
                self.sigma_xy = max(0.015, self.sigma_xy * 0.85)
                self.last_correction = [round(app_dx, 4), round(app_dy, 4), round(app_th, 5)]
                scan_score = cur_after
            else:
                self.pose = predicted
        elif do_match:
            matched_pose, matched_score = correlative_scan_match(
                self.grid_2d,
                predicted,
                wide_scan,
                proj.free_rays_2d,
                xy_window_m=0.10 if is_real_hw else (0.06 if mapping_enabled else 0.08),
                theta_window_rad=0.11 if is_real_hw else (0.06 if mapping_enabled else 0.08),
                prior_xy_weight=3.2 if is_real_hw else (7.0 if mapping_enabled else 5.5),
                prior_theta_weight=4.2 if is_real_hw else (10.0 if mapping_enabled else 8.0),
                use_wide_field=True,
            )
            cur_after = score_scan_at_pose(self.grid_2d, matched_pose, cur_scan, proj.free_rays_2d, use_wide_field=True)
            min_gain = 0.032 if is_real_hw else 0.05
            if cur_after >= scan_score + min_gain and matched_score >= (0.44 if is_real_hw else 0.50):
                alpha = 0.78 if is_real_hw else 0.60
                self.pose = Pose2D(
                    predicted.x + alpha * (matched_pose.x - predicted.x),
                    predicted.y + alpha * (matched_pose.y - predicted.y),
                    wrap_angle(predicted.theta + alpha * angle_diff(matched_pose.theta, predicted.theta)),
                )
                scan_score = cur_after
            else:
                self.pose = predicted
        else:
            self.pose = predicted

        if (not walls_on) and (not is_turning) and is_real_hw and obs.tof.timestamp != self._last_manhattan_ts:
            self._last_manhattan_ts = obs.tof.timestamp
            self._manhattan_update(proj.obstacles_2d, obs.tof.timestamp)

        if (not is_turning) and proj.obstacles_2d:
            self._scan_window.append((self.pose.copy(), list(proj.obstacles_2d)))

        if proj.obstacles_2d and len(self.grid_2d.log_odds) >= 60:
            inst_conf = max(0.45, min(1.0, 0.50 + 0.65 * max(0.0, scan_score)))
            self.localization_confidence = 0.80 * self.localization_confidence + 0.20 * inst_conf
        else:
            self.localization_confidence = max(0.75, self.localization_confidence)

        if not self.trajectory or math.hypot(
            self.pose.x - self.trajectory[-1][0], self.pose.y - self.trajectory[-1][1]
        ) >= 0.08:
            self.trajectory.append((round(self.pose.x, 3), round(self.pose.y, 3)))
            if len(self.trajectory) > 1500:
                self.trajectory = self.trajectory[-1200:]

        if obs.dock_visible and obs.dock_rel_xy is not None:
            dx_w, dy_w = self.pose.transform_point_2d(obs.dock_rel_xy[0], obs.dock_rel_xy[1])
            self._upsert_dock_landmark(dx_w, dy_w, wrap_angle(self.pose.theta + math.pi))

        loop_closed = False
        is_fresh_tof = (obs.tof.timestamp <= 0.0) or (obs.tof.timestamp != self._last_mapped_tof_ts)
        if mapping_enabled and (not is_turning) and is_fresh_tof and not tof_est.stalled:
            self._last_mapped_tof_ts = obs.tof.timestamp
            self.grid_2d.integrate_scan(
                self.pose,
                proj.obstacles_2d,
                proj.free_rays_2d,
                occ_lo=self._occ_lo,
                min_hits=self._min_hits,
                sensor_offset_m=self._sensor_offset_m,
            )
            self.voxels_3d.integrate_points(self.pose, proj.points_3d)
            self.updated_at = time.time()

            if self._should_create_keyframe():
                new_kf = self._add_keyframe(obs, proj)
                self._last_subscan_pose = self.pose.copy()
                loop_closed = self._redraw_from_walls() if walls_on else self._detect_and_close_loop(new_kf)
            else:
                self._record_sub_scan(self.pose, proj.obstacles_2d, proj.free_rays_2d)

        return {
            "pose": self.pose.to_dict(),
            "confidence": round(self.localization_confidence, 3),
            "relocalizing": False,
            "converged": False,
            "valid_tof": True,
            "cliff": proj.cliff_detected,
            "min_front_m": round(proj.min_front_obstacle_m, 3),
            "min_left_m": round(proj.min_left_m, 3),
            "min_right_m": round(proj.min_right_m, 3),
            "loop_closed": loop_closed,
            "stalled": bool(tof_est.stalled),
            "corr": self.last_correction,
            "fused_ds": round(odom_delta.x, 4),
            "fused_dth": round(odom_delta.theta, 4),
            "tof_odom": {
                "valid_rot": tof_est.valid_rot,
                "valid_trans": tof_est.valid_trans,
                "stalled": tof_est.stalled,
                "ds_m": round(tof_est.ds_m, 4),
                "dtheta_rad": round(tof_est.dtheta_rad, 4),
                "rot_conf": round(tof_est.rot_confidence, 2),
                "trans_conf": round(tof_est.trans_confidence, 2),
                "residual_m": tof_est.residual_m,
            },
        }

    def _record_sub_scan(
        self,
        pose: Pose2D,
        scan_2d: List[Tuple[float, float]],
        free_rays_2d: List[Tuple[float, float]],
    ) -> None:
        """Anchor deduplicated intermediate scans (every 6 cm or 6 deg) to the active keyframe (P0-4)."""
        if self._last_kf_id is None:
            return
        same_view = (
            self._last_subscan_pose is not None
            and pose.distance_to(self._last_subscan_pose) < 0.06
            and abs(angle_diff(pose.theta, self._last_subscan_pose.theta)) < math.radians(6.0)
        )
        # Keep as many scans per viewpoint as the map needs to confirm a wall: with a single one, everything seen
        # while standing still would vanish at the next rebuild.
        if same_view and self._subscans_here >= max(1, self._min_hits):
            return
        kf = self._get_keyframe(self._last_kf_id)
        if kf is None or len(kf.sub_scans) >= 40:
            return
        self._subscans_here = self._subscans_here + 1 if same_view else 1
        rel = pose.relative_to(kf.pose)
        kf.sub_scans.append((
            (round(rel.x, 3), round(rel.y, 3), round(rel.theta, 4)),
            list(scan_2d),
            list(free_rays_2d),
        ))
        self._last_subscan_pose = pose.copy()

    def _get_wall_fit(
        self, pts: List[Tuple[float, float]], tof_ts: float
    ) -> Optional[Tuple[float, float, int, float, float, float, float]]:
        """Cache RANSAC+TLS wall fit per ToF frame timestamp so slip & Manhattan share one fit."""
        if tof_ts > 0.0 and tof_ts == self._cached_wall_ts:
            return self._cached_wall_fit
        fit = fit_wall_line_geom(pts) if pts else None
        if tof_ts > 0.0:
            self._cached_wall_ts = tof_ts
            self._cached_wall_fit = fit
        return fit

    def _update_slip_estimate(
        self,
        obs: SensorObservation,
        proj: ToFProjection,
        odom_delta: Pose2D,
        is_turning: bool,
    ) -> Pose2D:
        """Estimate encoder-vs-ground scale from angled-wall normal velocity; rescale translation.

        Uses the projected 2D wall fit (``fit_wall_line_geom``) so ANY wall within ~63 deg of normal
        (``n_x >= 0.45``) yields an unbiased measurement without upward-pitch bias. Projecting each
        frame's wall centroid onto the window-averaged wall normal removes per-frame angle jitter, and
        subtracting ``v * (t_obs - t_tof)`` time-aligns encoder distance to the exact ToF timestamp.
        """
        ds = odom_delta.x
        self._slip_prev_obs_ts = obs.timestamp
        straight = (not is_turning) and abs(odom_delta.theta) < 0.01 and ds > 0.0005
        if not straight and (is_turning or abs(odom_delta.theta) >= 0.01 or ds < -0.0005):
            self._slip_win = []
            self._slip_s_enc = 0.0
        if straight:
            self._slip_s_enc += ds
        fresh = obs.tof.timestamp != self._slip_last_ts
        if straight and fresh and obs.tof.valid and proj.obstacles_2d and proj.min_front_obstacle_m >= 0.45:
            self._slip_last_ts = obs.tof.timestamp
            # obs.odom_pose from NativeHalBridge is ALREADY interpolated to
            # obs.tof.timestamp (-0.025..-0.030 s); subtracting v_est*(obs.timestamp - obs.tof.timestamp)
            # again double-compensates lag and injects sawtooth jitter that biases linear_scale_est!
            s_at_tof = self._slip_s_enc
            fit = self._get_wall_fit(proj.obstacles_2d, obs.tof.timestamp)
            # Require wall within +/-38 deg of perpendicular (n_x >= 0.78) so tiny heading errors don't bias 1/n_x!
            if fit is not None and fit[3] >= 0.78:
                _ang, _rms, _ninl, nx, ny, mx, my = fit
                win = self._slip_win
                if win:
                    s0, mx0, my0, nx0, ny0 = win[-1]
                    if (nx * nx0 + ny * ny0) < 0.990 or s_at_tof <= s0:
                        self._slip_win = []
                        win = self._slip_win
                    else:
                        p0 = mx0 * nx0 + my0 * ny0
                        p1 = mx * nx0 + my * ny0
                        exp_drop = (s_at_tof - s0) * nx0
                        if abs((p0 - p1) - exp_drop) > 0.05 + 0.30 * exp_drop:
                            self._slip_win = []
                            win = self._slip_win
                win.append((s_at_tof, mx, my, nx, ny))
                if len(win) > 30:
                    win.pop(0)
                if len(win) >= 5 and (win[-1][0] - win[0][0]) >= 0.18:
                    nxb = sum(w[3] for w in win)
                    nyb = sum(w[4] for w in win)
                    nlen = math.hypot(nxb, nyb)
                    if nlen > 1e-6:
                        nxb /= nlen
                        nyb /= nlen
                        if nxb >= 0.78:
                            ps = [w[1] * nxb + w[2] * nyb for w in win]
                            ss = [w[0] for w in win]
                            n = len(win)
                            ms = sum(ss) / n
                            mp = sum(ps) / n
                            sss = sum((s - ms) ** 2 for s in ss)
                            if sss > 1e-6:
                                slope = sum((s - ms) * (p - mp) for s, p in zip(ss, ps)) / sss
                                rms_f = math.sqrt(sum((p - (mp + slope * (s - ms))) ** 2 for s, p in zip(ss, ps)) / n)
                                ratio = -slope / nxb
                                # Reject < 0.82 (wheelspin during physical collision) and > 1.06 (noise)
                                if rms_f < 0.011 and 0.82 <= ratio <= 1.06:
                                    self.linear_scale_est = clamp(0.72 * self.linear_scale_est + 0.28 * ratio, 0.84, 1.03)
                                    self.slip_updates += 1
                                    self._slip_win = [win[-1]]
        k = self.linear_scale_est
        if abs(k - 1.0) > 1e-4 and (abs(odom_delta.x) > 1e-6 or abs(odom_delta.y) > 1e-6):
            return Pose2D(odom_delta.x * k, odom_delta.y * k, odom_delta.theta)
        return odom_delta

    def _manhattan_update(self, pts: List[Tuple[float, float]], tof_ts: float = -1.0) -> Optional[float]:
        """Fuse one straight-wall observation into the heading (Manhattan constraint). Returns correction."""
        if not (self.manhattan_enabled and self.corrections_enabled and pts):
            return None
        fit = self._get_wall_fit(pts, tof_ts)
        if fit is None:
            return None
        res = self.manhattan.observe(
            self.pose.theta, max(self.sigma_theta, math.radians(0.3)), fit[0], n_inliers=fit[2]
        )
        if res is None:
            return None
        dth, new_sig = res
        self.pose = Pose2D(self.pose.x, self.pose.y, wrap_angle(self.pose.theta + dth))
        self.sigma_theta = new_sig
        self._last_manh_update_ts = tof_ts
        prev = self.last_correction or [0.0, 0.0, 0.0]
        self.last_correction = [prev[0], prev[1], round(prev[2] + dth, 5)]
        return dth

    def process_tick(
        self,
        obs: SensorObservation,
        mapping_now: bool,
        is_turning: bool,
        completed_turn: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Shared per-tick SLAM ingest used IDENTICALLY by the live manager loop and the offline replay tool.

        On the tick a hardware-IMU turn completes, live scan matching is suppressed; instead the heading is
        refined once (gated) against an aggregated post-turn + mid-turn scan, buffered mid-turn frames are
        replayed arc-normalized, and only then the post-turn frame is stamped.
        """
        slam_res = self.step(
            obs,
            mapping_enabled=(mapping_now and completed_turn is None),
            is_turning=(is_turning or completed_turn is not None),
        )
        if completed_turn is None:
            return slam_res
        if self.relocalizer.active:
            self._feed_turn_views_to_relocalizer(completed_turn)
            return slam_res
        walls_on = self._is_real_hw and self.wall_mode and self.corrections_enabled
        if walls_on:
            self._wall_replay_turn(completed_turn)
            lp = self.last_projection
            if obs.tof.valid and lp is not None and lp.valid:
                self._last_manhattan_ts = obs.tof.timestamp
                self._wall_observe(lp.obstacles_2d, obs.tof.timestamp)
        elif self._is_real_hw:
            nominal_abs = abs(float(completed_turn.get("dtheta_rad", 0.0)))
            sig_t = float(completed_turn.get("sigma_rad", 0.1)) if completed_turn.get("partial") else (0.035 * nominal_abs)
            self.sigma_theta = min(0.6, math.sqrt(self.sigma_theta ** 2 + sig_t ** 2))
            self.sigma_xy = min(1.0, math.sqrt(self.sigma_xy ** 2 + (0.01 * nominal_abs) ** 2))
        # Wall-angle constraint on the crisp stationary post-turn frame BEFORE replay & stamping
        if self._is_real_hw and not walls_on and obs.tof.valid and self.last_projection is not None and self.last_projection.valid:
            nominal = float(completed_turn.get("dtheta_rad", 0.0))
            if self.corrections_enabled and self.turn_bias_enabled and not completed_turn.get("partial") and abs(self.turn_bias_est) > 1e-5:
                # Apply learned systematic hardware-turn scale bias
                self.pose = Pose2D(self.pose.x, self.pose.y, wrap_angle(self.pose.theta + self.turn_bias_est * nominal))
            had_recent_fix = (
                self._last_manh_update_ts > 0.0
                and abs(obs.tof.timestamp - self._last_manh_update_ts) < 4.0
                and self.manhattan.alpha is not None
            )
            self._last_manhattan_ts = obs.tof.timestamp
            corr = self._manhattan_update(self.last_projection.obstacles_2d, obs.tof.timestamp)
            if self.turn_bias_enabled and corr is not None and had_recent_fix and not completed_turn.get("partial") and abs(nominal) >= math.radians(40.0):
                sample = clamp(corr / nominal, -0.06, 0.06)
                self.turn_bias_est = clamp(self.turn_bias_est + 0.15 * sample, -0.06, 0.06)
                self.turn_bias_updates += 1
        true_dth, replayed, refined = self.replay_turn_buffered_scans(completed_turn, obs, mapping_enabled=mapping_now)
        lp = self.last_projection
        if mapping_now and obs.tof.valid and lp is not None and lp.valid:
            self.grid_2d.integrate_scan(
                self.pose,
                lp.obstacles_2d,
                lp.free_rays_2d,
                occ_lo=self._occ_lo,
                min_hits=self._min_hits,
                sensor_offset_m=self._sensor_offset_m,
            )
            self.voxels_3d.integrate_points(self.pose, lp.points_3d)
            self._record_sub_scan(self.pose, lp.obstacles_2d, lp.free_rays_2d)
        slam_res["pose"] = self.pose.to_dict()
        slam_res["turn_true_dth"] = round(true_dth, 5)
        slam_res["turn_replayed"] = replayed
        slam_res["turn_refined"] = round(refined, 5) if refined is not None else None
        return slam_res

    def _feed_turn_views_to_relocalizer(self, turn_info: Dict[str, Any]) -> None:
        """Hand the frames captured during a completed turn to the relocalizer at their true headings."""
        arc_total = float(turn_info.get("signed_arc_m", 0.0))
        nominal = float(turn_info.get("dtheta_rad", 0.0))
        if abs(arc_total) < 0.02:
            return
        for ts, arc_k, dists, states, waist_deg in turn_info.get("buffered_scans") or []:
            u = clamp(arc_k / arc_total, 0.0, 1.0)
            pk = project_tof_frame(_mid_turn_frame(ts, dists, states, waist_deg))
            if pk.valid:
                self.relocalizer.add_view(pk.obstacles_2d, pk.free_rays_2d, rel=Pose2D(0.0, 0.0, -nominal * (1.0 - u)))

    def refine_post_turn_heading(
        self,
        proj: ToFProjection,
        sigma_rad: float,
        points: Optional[List[Tuple[float, float]]] = None,
    ) -> Tuple[float, bool]:
        """Gated 1-deg heading search against the 20 cm wide field BEFORE stamping (P0-2).

        Uses an aggregated scan (post-turn frame + mid-turn frames) when ``points`` is given. On real
        hardware the window is bounded by odometry uncertainty (max +/-8 deg), with a meaningful prior
        penalty, >= 6 supporting points, and a clear margin over the second-best peak (>= 4 deg away).
        Returns ``(dtheta_correction_rad, accepted)``.
        """
        pts = list(points) if points is not None else list(proj.obstacles_2d)
        min_pts = 6 if self._is_real_hw else 4
        if (
            (not self.corrections_enabled)
            or (self._is_real_hw and not self.matcher_heading_enabled)
            or (not proj.valid)
            or len(pts) < min_pts
            or len(self.grid_2d.occ_cells) < 8
        ):
            return 0.0, False
        if self._is_real_hw:
            sig = max(float(sigma_rad), self.sigma_theta, math.radians(1.0))
            span = clamp(2.5 * sig, math.radians(2.0), math.radians(8.0))
            prior_k = 0.15
            min_raw, min_gain, min_margin = 0.50, 0.04, 0.04
        else:
            sig = max(float(sigma_rad), 0.03)
            span = clamp(2.5 * sig, math.radians(5.0), math.radians(28.0))
            prior_k = 0.06
            min_raw, min_gain, min_margin = 0.45, 0.025, 0.025
        step = math.radians(1.0)
        n_steps = max(2, int(round(span / step)))
        prior = self.pose.copy()
        prior_score = score_scan_at_pose(self.grid_2d, prior, pts, proj.free_rays_2d, use_wide_field=True)
        inv_2s2 = prior_k / (sig * sig)
        candidates: List[Tuple[float, float, float]] = []  # (obj, raw, dth)
        best_obj = prior_score
        best_raw = prior_score
        best_dth = 0.0
        for i in range(-n_steps, n_steps + 1):
            dth = i * step
            cand_p = Pose2D(prior.x, prior.y, wrap_angle(prior.theta + dth))
            raw = score_scan_at_pose(self.grid_2d, cand_p, pts, proj.free_rays_2d, use_wide_field=True)
            obj = raw - inv_2s2 * (dth * dth)
            candidates.append((obj, raw, dth))
            if obj > best_obj:
                best_obj, best_raw, best_dth = obj, raw, dth

        # Check peak margin against best candidate >= 4 deg away (ambiguity rejection!)
        sep = math.radians(4.0)
        second_raw = -1.0
        for _obj, raw, dth in candidates:
            if abs(dth - best_dth) >= sep and raw > second_raw:
                second_raw = raw

        if (
            abs(best_dth) >= math.radians(0.8)
            and best_raw >= min_raw
            and best_raw >= prior_score + min_gain
            and (second_raw < 0.0 or best_raw >= second_raw + min_margin)
            and not (self._is_real_hw and abs(best_dth) >= (n_steps - 0.5) * step)
        ):
            self.pose = Pose2D(prior.x, prior.y, wrap_angle(prior.theta + best_dth))
            if self._is_real_hw:
                self.sigma_theta = max(0.008, self.sigma_theta * 0.6)
            self.last_correction = [0.0, 0.0, round(best_dth, 5)]
            return best_dth, True
        return 0.0, False

    def _aggregate_turn_scan(
        self,
        turn_info: Dict[str, Any],
        proj_post: ToFProjection,
        nominal_dth: float,
        dominant_rgb: Tuple[int, int, int],
    ) -> List[Tuple[float, float]]:
        """Express post-turn + buffered mid-turn obstacle points in the END-of-turn robot frame (wider FOV)."""
        pts: List[Tuple[float, float]] = list(proj_post.obstacles_2d)
        buffered = turn_info.get("buffered_scans") or []
        arc_total = float(turn_info.get("signed_arc_m", 0.0))
        if abs(arc_total) < 0.02:
            return pts
        for _ts, arc_k, dists, states, waist_deg in buffered:
            u = clamp(arc_k / arc_total, 0.0, 1.0)
            rel_th = -nominal_dth * (1.0 - u)  # frame k heading relative to end-of-turn heading
            c, s = math.cos(rel_th), math.sin(rel_th)
            pk = project_tof_frame(_mid_turn_frame(_ts, dists, states, waist_deg), dominant_rgb=dominant_rgb)
            for lx, ly in pk.obstacles_2d:
                pts.append((c * lx - s * ly, s * lx + c * ly))
        return pts[:64]

    def replay_turn_buffered_scans(
        self,
        turn_info: Dict[str, Any],
        obs: SensorObservation,
        mapping_enabled: bool = True,
    ) -> Tuple[float, int, Optional[float]]:
        """Refine post-turn heading BEFORE stamping, then replay buffered mid-turn ToF frames (P0-2, P0-3).

        Because each mid-turn frame is placed at ``theta_k = theta_start + theta_final * (arc_k / arc_total)``,
        the wheel track width cancels out completely and a single 90 deg turn yields ~8-10 overlapping views!
        Returns ``(true_total_dtheta_rad, replayed_frame_count, accepted_heading_correction_or_None)``.
        """
        proj_post = project_tof_frame(obs.tof, dominant_rgb=obs.dominant_rgb)
        sigma = float(turn_info.get("sigma_rad", 0.08))
        nominal = float(turn_info.get("dtheta_rad", 0.0))
        agg = self._aggregate_turn_scan(turn_info, proj_post, nominal, obs.dominant_rgb)
        dth_corr, accepted = self.refine_post_turn_heading(proj_post, sigma, points=agg)
        true_dth = nominal + (dth_corr if accepted else 0.0)
        refined = dth_corr if accepted else None

        buffered = turn_info.get("buffered_scans") or []
        arc_total = float(turn_info.get("signed_arc_m", 0.0))
        if abs(arc_total) < 0.02 or not buffered:
            return true_dth, 0, refined

        end_pose = self.pose.copy()
        start_odom: Pose2D = turn_info.get("start_pose", end_pose)
        end_odom: Pose2D = turn_info.get("end_odom_pose", end_pose)
        # Reconstruct start SLAM pose consistently with the refined end pose, rotating any odom-frame
        # displacement into the SLAM world frame (critical after relocalization / map reload!).
        raw_dx = end_odom.x - start_odom.x
        raw_dy = end_odom.y - start_odom.y
        d_frame = angle_diff(end_pose.theta, end_odom.theta)
        cf, sf = math.cos(d_frame), math.sin(d_frame)
        odom_dx = cf * raw_dx - sf * raw_dy
        odom_dy = sf * raw_dx + cf * raw_dy
        start_slam_x = end_pose.x - odom_dx
        start_slam_y = end_pose.y - odom_dy
        start_slam_th = wrap_angle(end_pose.theta - true_dth)

        replayed = 0
        last_th: Optional[float] = None
        for ts, arc_k, dists, states, waist_deg in buffered:
            u = clamp(arc_k / arc_total, 0.0, 1.0)
            th_k = wrap_angle(start_slam_th + true_dth * u)
            skip_map = last_th is not None and abs(angle_diff(th_k, last_th)) < math.radians(8.0)
            need_early_alpha = (
                self._is_real_hw
                and self.manhattan_enabled
                and self.corrections_enabled
                and self.manhattan.alpha is None
                and len(self.keyframes) <= 3
                and 0.12 <= u <= 0.85
                and abs(u * true_dth) <= math.radians(80.0)
            )
            if skip_map and not need_early_alpha:
                continue
            p_k = Pose2D(
                x=start_slam_x + odom_dx * u,
                y=start_slam_y + odom_dy * u,
                theta=th_k,
            )
            proj_k = project_tof_frame(_mid_turn_frame(ts, dists, states, waist_deg), dominant_rgb=obs.dominant_rgb)
            if not proj_k.valid:
                continue
            # Lock Manhattan alpha early during Turn 1 (<= 80 deg from zero-drift start) when a crisp
            # >= 6-column straight wall sweeps across the FOV — avoids baking 2-turn gyro drift into alpha!
            if need_early_alpha and proj_k.obstacles_2d:
                fit_k = fit_wall_line_geom(proj_k.obstacles_2d)
                if fit_k is not None and fit_k[2] >= 6:
                    self.manhattan.observe(p_k.theta, math.radians(1.5), fit_k[0], n_inliers=fit_k[2])
            if skip_map:
                continue
            if proj_k.obstacles_2d:
                self._scan_window.append((p_k.copy(), list(proj_k.obstacles_2d)))
            if mapping_enabled:
                self.grid_2d.integrate_scan(
                    p_k,
                    proj_k.obstacles_2d,
                    proj_k.free_rays_2d,
                    occ_lo=self._occ_lo,
                    min_hits=self._min_hits,
                    sensor_offset_m=self._sensor_offset_m,
                )
                self.voxels_3d.integrate_points(p_k, proj_k.points_3d)
                self._record_sub_scan(p_k, proj_k.obstacles_2d, proj_k.free_rays_2d)
            last_th = th_k
            replayed += 1
        return true_dth, replayed, refined

    def close_initial_360_sweep(self) -> bool:
        """Close the initial 360-deg room sweep against its first keyframe and distribute residual error (P1-8)."""
        if (not (self.corrections_enabled and self.loop_closure_enabled)) or (self._is_real_hw and (self.wall_mode or not self.real_hw_loop_closure)) or self._initial_sweep_closed or len(self.keyframes) < 4:
            return False
        first_kf = self.keyframes[0]
        last_kf = self.keyframes[-1]
        if first_kf.pose.distance_to(last_kf.pose) > 0.65:
            return False
        if len(last_kf.scan_2d) < 4:
            return False
        sub_grid = OccupancyMap2D(resolution=self.grid_2d.resolution)
        for kf in self.keyframes[: min(4, len(self.keyframes) - 1)]:
            sub_grid.integrate_scan(kf.pose, kf.scan_2d, kf.free_rays_2d, occ_lo=0.95, min_hits=1)
            for (rx, ry, rth), s2d, fr2d in kf.sub_scans:
                sub_grid.integrate_scan(kf.pose.compose(Pose2D(rx, ry, rth)), s2d, fr2d, occ_lo=0.95, min_hits=1)
        agg = self._build_rolling_local_scan(last_kf.pose, last_kf.scan_2d)
        if len(agg) < 6:
            return False
        refined, geo_score = correlative_scan_match(
            sub_grid,
            last_kf.pose,
            agg,
            last_kf.free_rays_2d,
            xy_window_m=0.22,
            theta_window_rad=math.radians(20.0),
            prior_xy_weight=1.0,
            prior_theta_weight=1.2,
            use_wide_field=True,
        )
        if geo_score < 0.52:
            return False
        if self._is_real_hw:
            # Uncertainty gate: never accept a 360-sweep closure that implies more drift than odometry allows
            g_th = abs(angle_diff(refined.theta, last_kf.pose.theta))
            g_xy = refined.distance_to(last_kf.pose)
            if g_th > max(math.radians(5.0), 2.5 * self.sigma_theta) or g_xy > max(0.12, 2.5 * self.sigma_xy):
                return False
        delta = refined.relative_to(first_kf.pose)
        self.edges.append(
            PoseEdge(
                from_id=first_kf.kf_id,
                to_id=last_kf.kf_id,
                delta=delta,
                info_xy=120.0,
                info_theta=220.0,
                kind="loop",
            )
        )
        self._initial_sweep_closed = True
        self.loop_closures += 1
        self._last_loop_kf_id = last_kf.kf_id
        self.optimize_and_rebuild(force_rebuild=True)
        return True

    def rescale_initial_spin_keyframes(self, target_total_rad: float, est_total_rad: float) -> bool:
        """Rescale initial in-place spin keyframes evenly onto exact 360 deg and rebuild 2D/3D map."""
        if len(self.keyframes) < 4 or est_total_rad < 1.5:
            return False
        ratio = max(0.35, min(2.40, float(target_total_rad) / float(est_total_rad)))
        if abs(ratio - 1.0) < 0.03:
            return False
        origin = self.keyframes[0].pose.copy()
        unwrapped = 0.0
        prev_th = origin.theta
        for idx, kf in enumerate(self.keyframes):
            if idx == 0:
                continue
            step_th = angle_diff(kf.pose.theta, prev_th)
            prev_th = kf.pose.theta
            unwrapped += step_th
            kf.pose = Pose2D(kf.pose.x, kf.pose.y, wrap_angle(origin.theta + unwrapped * ratio))
        # Update edges & current pose consistently
        for e in self.edges:
            fk = self._get_keyframe(e.from_id)
            tk = self._get_keyframe(e.to_id)
            if fk is not None and tk is not None:
                e.delta = tk.pose.relative_to(fk.pose)
        self.pose = Pose2D(self.pose.x, self.pose.y, wrap_angle(origin.theta + unwrapped * ratio))
        self._rebuild_maps_from_keyframes()
        self._scan_window.clear()
        self.updated_at = time.time()
        return True

    def _move_voxels(self, old_kf_poses: Dict[int, Pose2D]) -> None:
        """Shift the 3D map with the keyframes. Their 3D points are only a part of it, so it cannot be built anew."""
        block = 0.5
        moves: Dict[Tuple[int, int], Tuple[Pose2D, Pose2D]] = {}
        kfs = [(old_kf_poses[k.kf_id], k.pose) for k in self.keyframes if k.kf_id in old_kf_poses]
        if not kfs:
            return

        def _move(x: float, y: float) -> Tuple[float, float]:
            key = (int(math.floor(x / block)), int(math.floor(y / block)))
            pair = moves.get(key)
            if pair is None:
                bx, by = (key[0] + 0.5) * block, (key[1] + 0.5) * block
                pair = moves[key] = min(kfs, key=lambda p: (p[0].x - bx) ** 2 + (p[0].y - by) ** 2)
            old, new = pair
            c, s = math.cos(new.theta - old.theta), math.sin(new.theta - old.theta)
            dx, dy = x - old.x, y - old.y
            return new.x + c * dx - s * dy, new.y + s * dx + c * dy

        self.voxels_3d.remap(_move)

    def _rebuild_maps_from_keyframes(self, old_kf_poses: Optional[Dict[int, Pose2D]] = None) -> None:
        """Rebuild the maps from all keyframes AND their deduplicated sub_scans with the exact sensor model (P0-4)."""
        self.grid_2d.clear()
        if old_kf_poses is None:
            self.voxels_3d.clear()
        else:
            self._move_voxels(old_kf_poses)
        self.grid_2d.begin_batch_rebuild()
        try:
            for kf in self.keyframes:
                self.grid_2d.integrate_scan(
                    kf.pose,
                    kf.scan_2d,
                    kf.free_rays_2d,
                    occ_lo=self._occ_lo,
                    min_hits=self._min_hits,
                    sensor_offset_m=self._sensor_offset_m,
                )
                if old_kf_poses is None:
                    self.voxels_3d.integrate_points(kf.pose, kf.points_3d)
                for (rx, ry, rth), s2d, fr2d in kf.sub_scans:
                    sp = kf.pose.compose(Pose2D(rx, ry, rth))
                    self.grid_2d.integrate_scan(
                        sp,
                        s2d,
                        fr2d,
                        occ_lo=self._occ_lo,
                        min_hits=self._min_hits,
                        sensor_offset_m=self._sensor_offset_m,
                    )
        finally:
            self.grid_2d.end_batch_rebuild()

    def _should_create_keyframe(self) -> bool:
        if self._last_kf_id is None or not self.keyframes:
            return True
        prev = self._get_keyframe(self._last_kf_id)
        if prev is None:
            return True
        dist = self.pose.distance_to(prev.pose)
        ang = abs(angle_diff(self.pose.theta, prev.pose.theta))
        return dist >= self.kf_dist_thresh_m or ang >= self.kf_angle_thresh_rad

    def _get_keyframe(self, kf_id: int) -> Optional[Keyframe]:
        for kf in reversed(self.keyframes):  # nearly always the newest one
            if kf.kf_id == kf_id:
                return kf
        return None

    def _add_keyframe(self, obs: SensorObservation, proj: ToFProjection) -> Keyframe:
        kf = Keyframe(
            kf_id=self._next_kf_id,
            session_id=self.session_id,
            pose=self.pose.copy(),
            raw_odom=obs.odom_pose.copy(),
            scan_2d=list(proj.obstacles_2d),
            free_rays_2d=list(proj.free_rays_2d),
            points_3d=list(proj.points_3d),
            visual_descriptor=list(obs.visual_descriptor),
            visual_quality=float(obs.visual_quality),
            lighting_condition=str(obs.lighting_condition),
            semantic_hints=list(obs.semantic_hints),
            timestamp=obs.timestamp,
        )
        self._next_kf_id += 1
        self.keyframes.append(kf)
        self._kf_travel_dist[kf.kf_id] = self._total_travel_dist
        self._kf_hits[kf.kf_id] = list(self.walls.last_hits)
        if self._last_kf_id is not None:
            self._kf_step[kf.kf_id] = self._step_since_kf
        self._step_since_kf = Pose2D(0.0, 0.0, 0.0)

        if self._last_kf_id is not None:
            prev = self._get_keyframe(self._last_kf_id)
            if prev is not None:
                delta = kf.pose.relative_to(prev.pose)
                # P1-9: Physical inverse-variance edge weights so accurate straights stay straight
                # while higher-uncertainty turns absorb loop-closure angular corrections!
                dist_e = math.hypot(delta.x, delta.y)
                dth_e = abs(delta.theta)
                info_xy = clamp(1.0 / ((0.012 + 0.025 * dist_e) ** 2), 35.0, 2000.0)
                info_th = clamp(1.0 / ((0.012 + 0.045 * dth_e) ** 2), 40.0, 2000.0)
                self.edges.append(
                    PoseEdge(
                        from_id=prev.kf_id,
                        to_id=kf.kf_id,
                        delta=delta,
                        info_xy=info_xy,
                        info_theta=info_th,
                        kind="odom",
                    )
                )
        elif len(self.keyframes) > 1:
            # First keyframe of a new session: without this edge the session would be a separate island in the
            # pose graph, and optimizing one part of the home would tear it away from the other.
            near = min(
                self.keyframes[:-1],
                key=lambda k: k.pose.distance_to(kf.pose) + 0.3 * abs(angle_diff(k.pose.theta, kf.pose.theta)),
            )
            self.edges.append(
                PoseEdge(
                    from_id=near.kf_id,
                    to_id=kf.kf_id,
                    delta=kf.pose.relative_to(near.pose),
                    info_xy=80.0,
                    info_theta=120.0,
                    kind="reloc_anchor",
                )
            )
            self._last_loop_kf_id = kf.kf_id
            self._last_loop_travel = self._total_travel_dist
        self._last_kf_id = kf.kf_id
        self._subscans_here = 1
        return kf

    def _accept_relocalized_pose(self) -> None:
        """The robot knows where it is again: reset the drift bookkeeping (the map itself is not touched)."""
        self.sigma_theta = 0.04
        self.sigma_xy = 0.08
        self.walls.lose_pose(self.pose, self.sigma_xy, self.sigma_theta)
        if self.pose_guard is not None:
            self.pose_guard.clear()
            self._walls_when_sure = self.walls.next_id
        self._scan_window.clear()
        self._last_loop_travel = self._total_travel_dist
        self._last_subscan_pose = None

    # ---------------- furniture recognised by the camera ----------------

    def observe_objects(self, dets: List[Detection], rel: Optional[Pose2D] = None) -> None:
        """Detections of one picture; ``rel`` is where it was taken, seen from the current pose."""
        if not self.use_objects or not dets:
            return
        if self.relocalizer.active:
            self.relocalizer.add_objects(dets, rel)
            return
        kf = self._get_keyframe(self._last_kf_id) if self._last_kf_id is not None else None
        if kf is not None:
            at = self.pose.compose(rel) if rel is not None else self.pose
            self.objects.add(kf.kf_id, at.relative_to(kf.pose).compose(CAMERA_AT), dets)

    def place_objects(self) -> None:
        self.objects.rebuild({kf.kf_id: kf.pose for kf in self.keyframes}, self.grid_2d)

    # ---------------- walls as landmarks ----------------

    def _wall_predict(self, odom_delta: Pose2D, is_turning: bool) -> Pose2D:
        if self.pose.distance_to(self.walls.pose) > 1e-6 or abs(angle_diff(self.pose.theta, self.walls.pose.theta)) > 1e-6:
            self.walls.lose_pose(self.pose, max(0.05, self.sigma_xy), max(0.03, self.sigma_theta))
        if is_turning and self._turn_start is None:
            self.walls.begin_turn()
            self._turn_start = (self.walls.snapshot(), self._step_since_kf)
            self._turn_total = Pose2D(0.0, 0.0, 0.0)
            self._turn_angle = 0.0
        elif not is_turning:
            self._turn_start = None
        if is_turning:
            self._turn_total = self._turn_total.compose(odom_delta)
            self._turn_angle += odom_delta.theta
        step = self.walls.predict(odom_delta, is_turning)
        self._step_since_kf = self._step_since_kf.compose(step)
        self._sync_from_walls()
        return self.pose

    def _wall_replay_turn(self, info: Dict[str, Any]) -> None:
        """Go back to where the turn began and drive it again, this time looking at the walls on the way."""
        nominal = float(info.get("dtheta_rad", 0.0))
        partial = float(info.get("sigma_rad", 0.1)) if info.get("partial") else None
        frames = info.get("buffered_scans") or []
        arc = float(info.get("signed_arc_m", 0.0))
        start = self._turn_start
        self._turn_start = None
        if start is None or partial is not None or abs(arc) < 0.02 or not self.wall_turns:
            self.walls.add_turn_noise(nominal, partial)
            return
        self.walls.restore(start[0])
        self._step_since_kf = start[1]
        total, angle = self._turn_total, self._turn_angle
        done = 0.0
        for ts, arc_k, dists, states, waist_deg in frames:
            u = clamp(arc_k / arc, 0.0, 1.0)
            if u <= done:
                continue
            step = self.walls.predict(Pose2D(total.x * (u - done), total.y * (u - done), angle * (u - done)), True)
            self._step_since_kf = self._step_since_kf.compose(step)
            done = u
            pk = project_tof_frame(_mid_turn_frame(ts, dists, states, waist_deg))
            if pk.valid and len(pk.obstacles_2d) >= 3:
                self.walls.observe(pk.obstacles_2d, fit_wall_line_geom(pk.obstacles_2d), blur=self.TURN_BLUR)
                self._note_hits()
        step = self.walls.predict(Pose2D(total.x * (1.0 - done), total.y * (1.0 - done), angle * (1.0 - done)), True)
        self._step_since_kf = self._step_since_kf.compose(step)
        self.walls.add_turn_noise(nominal)
        self._sync_from_walls()

    def _note_hits(self) -> None:
        """Remember which walls were seen from the current keyframe (or a step away from it) for ``smooth``."""
        if self._last_kf_id is None or not self.walls.last_hits:
            return
        hits = self._kf_hits.setdefault(self._last_kf_id, [])
        rel = self._step_since_kf
        for wid, mx, my, na, va, vd in self.walls.last_hits:
            if sum(1 for h in hits if h[0] == wid) >= 3:
                continue
            x, y = rel.transform_point_2d(mx, my)
            hits.append((wid, x, y, None if na is None else na + rel.theta, va, vd))

    def _sync_from_walls(self) -> None:
        self.pose = self.walls.pose.copy()
        self.sigma_theta = max(0.004, self.walls.sigma_theta)
        self.sigma_xy = max(0.01, self.walls.sigma_xy)
        self.linear_scale_est = 1.0 + self.walls.scale

    def _wall_observe(self, pts: List[Tuple[float, float]], tof_ts: float) -> Pose2D:
        before = self.pose
        self.walls.observe(pts, self._get_wall_fit(pts, tof_ts))
        self._note_hits()
        self._sync_from_walls()
        self.last_correction = [
            round(self.pose.x - before.x, 4), round(self.pose.y - before.y, 4), round(angle_diff(self.pose.theta, before.theta), 5)
        ]
        return self.pose

    def _check_against_floor_plan(self, odom: Pose2D, scan: List[Tuple[float, float]]) -> Pose2D:
        guard = self.pose_guard
        if guard is None or not self.keyframes:
            return self.pose
        guard.add(odom, scan)
        better = guard.check(self.grid_2d, self.pose, odom)
        if better is not None:
            self.walls.forget_from(self._walls_when_sure)  # learned while the pose was wrong
            self.walls.lose_pose(better, 0.06, math.radians(2.0))
            self._sync_from_walls()
        elif guard.fit >= guard.FITS:
            self._walls_when_sure = self.walls.next_id
        return self.pose

    def _redraw_from_walls(self, force: bool = False) -> bool:
        """Re-place the keyframes and redraw the map when the filter has moved walls the map already shows."""
        now = {}
        shift = 0.0
        for w in self.walls.walls:
            mid = 0.5 * (w.t0 + w.t1)
            nx, ny = math.cos(w.a), math.sin(w.a)
            spot = (nx * w.d - ny * mid, ny * w.d + nx * mid, w.a)
            now[w.wall_id] = spot
            old = self._walls_at_redraw.get(w.wall_id)
            if old is not None:
                shift = max(shift, abs(nx * (spot[0] - old[0]) + ny * (spot[1] - old[1])) + abs(angle_diff(w.a, old[2])))
            else:
                self._walls_at_redraw[w.wall_id] = spot
        since = len(self.keyframes) - self._kf_at_redraw
        # Redrawing takes longer the larger the map is (seconds on the robot), so it also happens less often
        if not force and not (shift > 0.05 and since >= max(5, len(self.keyframes) // 8)):
            return False
        old_poses = {kf.kf_id: kf.pose.copy() for kf in self.keyframes}
        chain = [(kf.pose, self._kf_step.get(kf.kf_id) if i else None, self._kf_hits.get(kf.kf_id, [])) for i, kf in enumerate(self.keyframes)]
        if self.before_rebuild is not None:
            self.before_rebuild()
        for kf, p in zip(self.keyframes, self.walls.smooth(chain)):
            kf.pose = p
        moved = max((kf.pose.distance_to(old_poses[kf.kf_id]) for kf in self.keyframes), default=0.0)
        self.last_opt_stats = {"max_correction_m": round(moved, 4)}
        self._rebuild_maps_from_keyframes(old_poses)
        self._transform_annotations_with_keyframes(old_poses)
        self._scan_window.clear()
        self._walls_at_redraw = now
        self._kf_at_redraw = len(self.keyframes)
        self.loop_closures += 1
        return True

    def _detect_and_close_loop(self, cur_kf: Keyframe) -> bool:
        """High-precision multi-scan visual+geometric loop closure (zero false positives)."""
        if not (self.corrections_enabled and self.loop_closure_enabled):
            return False
        if self._is_real_hw and not self.real_hw_loop_closure:
            return False
        if len(self.keyframes) < 14 or len(cur_kf.scan_2d) < 4:
            return False
        loop = LOOP_REAL_HW if self._is_real_hw else LOOP_IDEAL
        if cur_kf.kf_id - self._last_loop_kf_id < loop.min_keyframes:
            return False
        if (self._total_travel_dist - self._last_loop_travel) < loop.min_travel_m:
            return False

        cur_travel = self._kf_travel_dist.get(cur_kf.kf_id, self._total_travel_dist)
        best_cand: Optional[Keyframe] = None
        best_sim = 0.0
        sensor_only_loop = False

        for old_kf in self.keyframes:
            # Must represent a real spatial revisit (>= 3.0 m travel in same session, OR cross-session)
            if old_kf.session_id == cur_kf.session_id:
                old_travel = self._kf_travel_dist.get(old_kf.kf_id, 0.0)
                if (cur_travel - old_travel) < 3.0 or (cur_kf.kf_id - old_kf.kf_id) < 12:
                    continue
            dist = cur_kf.pose.distance_to(old_kf.pose)
            if dist > 0.95:
                continue
            # Heading compatibility for directional matching
            if abs(angle_diff(cur_kf.pose.theta, old_kf.pose.theta)) > math.radians(40.0):
                continue
            sim, eff_w = cosine_visual_similarity(
                cur_kf.visual_descriptor,
                old_kf.visual_descriptor,
                cur_kf.visual_quality,
                old_kf.visual_quality,
            )
            if eff_w >= 0.40:
                if sim < 0.91:
                    continue
                cand_score = sim
            else:
                # Darkness / low-light fallback: never reject valid geometric revisit just because photo is dark!
                if dist > 0.85 or abs(angle_diff(cur_kf.pose.theta, old_kf.pose.theta)) > math.radians(35.0):
                    continue
                cand_score = 0.91 - 0.15 * dist
            if cand_score > best_sim:
                best_sim = cand_score
                best_cand = old_kf
                sensor_only_loop = eff_w < 0.40

        if best_cand is None:
            return False

        # Build local reference submap around old_kf (including sub_scans!) AND wide aggregated scan around cur_kf
        sub_grid = OccupancyMap2D(resolution=self.grid_2d.resolution)
        for kf in self.keyframes:
            if kf.pose.distance_to(best_cand.pose) <= 1.8 and abs(kf.kf_id - best_cand.kf_id) <= 8:
                sub_grid.integrate_scan(kf.pose, kf.scan_2d, kf.free_rays_2d, occ_lo=0.95, min_hits=1)
                for (rx, ry, rth), s2d, fr2d in kf.sub_scans:
                    sub_grid.integrate_scan(kf.pose.compose(Pose2D(rx, ry, rth)), s2d, fr2d, occ_lo=0.95, min_hits=1)

        agg_scan = self._build_rolling_local_scan(cur_kf.pose, cur_kf.scan_2d)
        if len(agg_scan) < 8:
            return False

        # P1-8: Require 2D corner conditioning (lam_min) so a flat wall in the dark cannot false-close a loop!
        mx = sum(p[0] for p in agg_scan) / len(agg_scan)
        my = sum(p[1] for p in agg_scan) / len(agg_scan)
        sxx = sum((p[0] - mx) ** 2 for p in agg_scan) / len(agg_scan)
        syy = sum((p[1] - my) ** 2 for p in agg_scan) / len(agg_scan)
        sxy = sum((p[0] - mx) * (p[1] - my) for p in agg_scan) / len(agg_scan)
        tr = sxx + syy
        lam_min = 0.5 * (tr - math.sqrt(max(0.0, (sxx - syy) * (sxx - syy) + 4.0 * sxy * sxy)))
        if lam_min < 0.020:
            return False

        refined_pose, geo_score = correlative_scan_match(
            sub_grid,
            cur_kf.pose,
            agg_scan,
            cur_kf.free_rays_2d,
            xy_window_m=0.32,
            theta_window_rad=loop.theta_window_rad,
            prior_xy_weight=0.9,
            prior_theta_weight=1.3,
            use_wide_field=True,
        )
        # Slightly stricter ToF geometric fit when camera is dark so zero false loop closures occur
        min_geo = 0.66 if sensor_only_loop else 0.60
        if geo_score < min_geo:
            return False
        if self._is_real_hw:
            # Mahalanobis-style gate against accumulated odometry uncertainty: a loop closure implying a
            # larger correction than odometry could have drifted is almost always a false match (live run:
            # a -29 deg false loop rebuilt the whole map = the visible "reset")!
            g_th = abs(angle_diff(refined_pose.theta, cur_kf.pose.theta))
            g_xy = refined_pose.distance_to(cur_kf.pose)
            if g_th > min(math.radians(15.0), max(math.radians(6.0), 2.5 * self.sigma_theta)) or g_xy > min(0.40, max(0.15, 2.5 * self.sigma_xy)):
                return False

        delta = refined_pose.relative_to(best_cand.pose)
        self.edges.append(
            PoseEdge(
                from_id=best_cand.kf_id,
                to_id=cur_kf.kf_id,
                delta=delta,
                info_xy=110.0,
                info_theta=loop.info_theta,
                kind="loop",
            )
        )
        self.loop_closures += 1
        self._last_loop_kf_id = cur_kf.kf_id
        self._last_loop_travel = self._total_travel_dist
        if self._is_real_hw:
            self.sigma_theta = min(self.sigma_theta, 0.03)
            self.sigma_xy = min(self.sigma_xy, 0.06)
        self.optimize_and_rebuild()
        return True

    def _transform_annotations_with_keyframes(self, old_kf_poses: Dict[int, Pose2D]) -> None:
        """Keep landmarks, dividers & no-go zones anchored in the optimized map frame (P1-9)."""
        if not self.keyframes or not old_kf_poses:
            return

        def _remap_xy(wx: float, wy: float) -> Tuple[float, float]:
            nearest = min(
                self.keyframes,
                key=lambda k: math.hypot(wx - old_kf_poses[k.kf_id].x, wy - old_kf_poses[k.kf_id].y),
            )
            old_p = old_kf_poses[nearest.kf_id]
            new_p = nearest.pose
            if old_p.distance_to(new_p) < 1e-4 and abs(angle_diff(old_p.theta, new_p.theta)) < 1e-4:
                return wx, wy
            # Transform point from old_p local frame into new_p world frame
            dx = wx - old_p.x
            dy = wy - old_p.y
            co, so = math.cos(-old_p.theta), math.sin(-old_p.theta)
            lx = co * dx - so * dy
            ly = so * dx + co * dy
            return new_p.transform_point_2d(lx, ly)

        def _turned(wx: float, wy: float) -> float:
            nearest = min(
                self.keyframes,
                key=lambda k: math.hypot(wx - old_kf_poses[k.kf_id].x, wy - old_kf_poses[k.kf_id].y),
            )
            return angle_diff(nearest.pose.theta, old_kf_poses[nearest.kf_id].theta)

        for lm in self.landmarks:
            lm.theta = wrap_angle(lm.theta + _turned(lm.x, lm.y))
            lm.x, lm.y = _remap_xy(lm.x, lm.y)
        for room in self.rooms.values():
            room.anchor = _remap_xy(*room.anchor)
            room.centroid = _remap_xy(*room.centroid)
        self.merged_room_anchors = [(_remap_xy(*a), _remap_xy(*b)) for a, b in self.merged_room_anchors]
        for div in self.dividers:
            div.x1, div.y1 = _remap_xy(div.x1, div.y1)
            div.x2, div.y2 = _remap_xy(div.x2, div.y2)
        for z in self.no_go_zones:
            z.x1, z.y1 = _remap_xy(z.x1, z.y1)
            z.x2, z.y2 = _remap_xy(z.x2, z.y2)

    def optimize_and_rebuild(self, force_rebuild: bool = False) -> Dict[str, float]:
        """Run SE(2) pose-graph optimization and re-integrate crisp 2D + 3D maps when poses shifted."""
        if len(self.keyframes) < 2:
            return {
                "chi2_before": 0.0, "chi2_after": 0.0, "iterations_run": 0, "max_correction_m": 0.0, "max_correction_rad": 0.0,
            }
        if self.wall_mode and self.corrections_enabled and self.walls.walls:
            before = [kf.pose for kf in self.keyframes]
            self._redraw_from_walls(force=True)
            self.updated_at = time.time()
            return {
                "chi2_before": 0.0, "chi2_after": 0.0, "iterations_run": 3,
                "max_correction_m": max(a.distance_to(kf.pose) for a, kf in zip(before, self.keyframes)),
                "max_correction_rad": max(abs(angle_diff(a.theta, kf.pose.theta)) for a, kf in zip(before, self.keyframes)),
            }
        # Preserve relative pose from last keyframe so we never snap robot heading/position backwards!
        rel_after_kf: Optional[Pose2D] = None
        last_kf = self._get_keyframe(self._last_kf_id) if self._last_kf_id is not None else None
        if last_kf is None:
            last_kf = min(self.keyframes, key=lambda k: k.pose.distance_to(self.pose))
        if last_kf is not None:
            rel_after_kf = self.pose.relative_to(last_kf.pose)
        old_kf_poses = {kf.kf_id: kf.pose.copy() for kf in self.keyframes}

        if self.before_rebuild is not None:
            self.before_rebuild()
        stats = optimize_pose_graph(self.keyframes, self.edges, iterations=12)
        self.last_opt_stats = stats

        # P0-4 & P1-9: Rebuild densely from keyframes + all sub_scans using the exact same sensor model,
        # and move map annotations + clear _scan_window so nothing stays in the pre-optimization frame!
        # A 0.5 deg heading change already moves a wall 3 m away by half a cell.
        if (
            force_rebuild
            or stats.get("max_correction_m", 0.0) >= 0.05
            or stats.get("max_correction_rad", 0.0) >= math.radians(0.5)
        ):
            self._rebuild_maps_from_keyframes(old_kf_poses)
            self._transform_annotations_with_keyframes(old_kf_poses)
            self._scan_window.clear()

        if last_kf is not None:
            self.pose = last_kf.pose.compose(rel_after_kf) if rel_after_kf is not None else last_kf.pose.copy()
        self.updated_at = time.time()
        return stats

    def _upsert_dock_landmark(self, x: float, y: float, theta: float, docked: bool = False) -> None:
        """Remember the charging dock; a pose measured on its contacts always beats one seen by the camera."""
        for lm in self.landmarks:
            if lm.kind != "dock":
                continue
            if docked:
                keep = 0.5 if lm.confirmed and math.hypot(lm.x - x, lm.y - y) < 0.6 else 0.0
                lm.x, lm.y = keep * lm.x + (1.0 - keep) * x, keep * lm.y + (1.0 - keep) * y
                lm.theta = theta
                lm.confirmed = True
            elif not lm.confirmed:
                lm.x, lm.y = 0.7 * lm.x + 0.3 * x, 0.7 * lm.y + 0.3 * y
                lm.theta = theta
            return
        self.landmarks.append(
            Landmark(
                landmark_id="dock", name="Stație încărcare", kind="dock", x=x, y=y, theta=theta, icon="⚡", confirmed=docked
            )
        )

    def dock_contact(self, pose_trusted: bool) -> str:
        """The robot has just touched its charging contacts, the one place whose exact pose is known.

        Returns ``"anchored"`` (pose reset to the known dock), ``"learned"`` (dock stored or moved on the map) or
        ``"unknown"`` (nothing can be said: the robot is lost and no dock was ever confirmed).
        """
        dock = next((lm for lm in self.landmarks if lm.kind == "dock" and lm.confirmed), None)
        if dock is not None:
            home = Pose2D(dock.x, dock.y, wrap_angle(dock.theta))
            moved = False
            if pose_trusted and self.pose.distance_to(home) > 0.8:
                # Either the odometry drifted that much or somebody moved the dock: let the walls decide
                proj = self.last_projection
                if proj is not None and proj.valid and len(proj.obstacles_2d) >= 4:
                    here, there = (
                        score_scan_at_pose(self.grid_2d, p, proj.obstacles_2d, proj.free_rays_2d, use_wide_field=True)
                        for p in (self.pose, home)
                    )
                    moved = here > there + 0.05
            if not moved:
                self.pose = home
                self._last_odom = None
                self._last_kf_id = None
                self.relocalizer.active = False
                self.localization_confidence = 0.95
                self._accept_relocalized_pose()
                return "anchored"
        if not pose_trusted or not self.keyframes:
            return "unknown"
        self._upsert_dock_landmark(self.pose.x, self.pose.y, self.pose.theta, docked=True)
        return "learned"

    def current_room(self) -> Optional[Room]:
        gx, gy = self.grid_2d.world_to_grid(self.pose.x, self.pose.y)
        rid = self.room_cell_map.get((gx, gy))
        if rid is not None and rid in self.rooms:
            return self.rooms[rid]
        best: Optional[Room] = None
        best_d = 1.5
        for room in self.rooms.values():
            d = math.hypot(self.pose.x - room.centroid[0], self.pose.y - room.centroid[1])
            if d < best_d:
                best_d = d
                best = room
        return best

    # ---------------- Persistence ----------------

    @property
    def algorithm(self) -> str:
        """How this map is drawn and followed. The ideal sensors of the page simulator do not need the wall filter."""
        return "walls" if self.wall_mode and (self._is_real_hw or bool(self.walls.walls)) else "classic"

    def _wall_links(self) -> List[List[Any]]:
        """Per keyframe: the odometry step that led to it and the walls seen from it (needed to straighten it later)."""
        rows = []
        for kf in self.keyframes:
            step = self._kf_step.get(kf.kf_id)
            hits = [
                [w, round(x, 4), round(y, 4), None if a is None else round(a, 5), float("%.3g" % va), float("%.3g" % vd)]
                for w, x, y, a, va, vd in self._kf_hits.get(kf.kf_id, [])
            ]
            if step is not None or hits:
                rows.append([kf.kf_id, None if step is None else [round(step.x, 4), round(step.y, 4), round(step.theta, 5)], hits])
        return rows

    def _load_wall_links(self, rows: Optional[List[List[Any]]]) -> None:
        self._kf_hits = {}
        self._kf_step = {}
        for kf_id, step, hits in rows or []:
            if step is not None:
                self._kf_step[int(kf_id)] = Pose2D(float(step[0]), float(step[1]), float(step[2]))
            self._kf_hits[int(kf_id)] = [
                (int(w), float(x), float(y), None if a is None else float(a), float(va), float(vd)) for w, x, y, a, va, vd in hits
            ]

    def to_dict(self) -> Dict[str, Any]:
        rcm = [[gx, gy, rid] for (gx, gy), rid in self.room_cell_map.items()]
        return {
            "version": 1,
            "map_id": self.map_id,
            "map_name": self.map_name,
            "created_at": round(self.created_at, 3),
            "updated_at": round(self.updated_at, 3),
            "session_count": self.session_count,
            "loop_closures": self.loop_closures,
            "pose": self.pose.to_dict(),
            "grid_2d": self.grid_2d.to_sparse_dict(),
            "voxels_3d": self.voxels_3d.to_dict(),
            "keyframes": [kf.to_dict() for kf in self.keyframes],
            "edges": [e.to_dict() for e in self.edges],
            "rooms": [r.to_dict() for r in self.rooms.values()],
            "room_cell_map": rcm,
            "dividers": [d.to_dict() for d in self.dividers],
            "no_go_zones": [z.to_dict() for z in self.no_go_zones],
            "landmarks": [lm.to_dict() for lm in self.landmarks],
            "manhattan_alpha": self.manhattan.alpha,
            "algorithm": self.algorithm,
            "walls": self.walls.to_dict() if self.wall_mode else None,
            "wall_links": self._wall_links() if self.wall_mode else None,
            "objects": self.objects.to_dict(),
            "merged_room_anchors": [[list(a), list(b)] for a, b in self.merged_room_anchors],
            "linear_scale_est": round(self.linear_scale_est, 5),
            "turn_bias_est": round(self.turn_bias_est, 6),
            "sensor_model": {
                "occ_lo": self._occ_lo, "min_hits": self._min_hits, "sensor_offset_m": self._sensor_offset_m,
            },
        }

    def load_dict(self, data: Dict[str, Any]) -> None:
        # The id becomes a file name, so an imported map must not be able to choose a path
        mid = str(data.get("map_id") or "")
        self.map_id = mid if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", mid) else uuid.uuid4().hex[:10]
        self.map_name = str(data.get("map_name") or "Casa Mea")[:80]
        self.created_at = float(data.get("created_at", time.time()))
        self.updated_at = float(data.get("updated_at", self.created_at))
        self.session_count = int(data.get("session_count", 1))
        self.session_id = f"s{self.session_count}"
        self.loop_closures = int(data.get("loop_closures", 0))
        self.pose = Pose2D.from_dict(data.get("pose", {}))
        self._last_odom = None
        self._scan_window.clear()
        self.grid_2d = OccupancyMap2D.from_sparse_dict(data.get("grid_2d", {}))
        self.voxels_3d = VoxelMap3D.from_dict(data.get("voxels_3d", {}))
        self.keyframes = [Keyframe.from_dict(k) for k in data.get("keyframes", [])]
        self.edges = [PoseEdge.from_dict(e) for e in data.get("edges", [])]
        self._next_kf_id = max((k.kf_id for k in self.keyframes), default=-1) + 1
        self._last_kf_id = self.keyframes[-1].kf_id if self.keyframes else None
        self._last_loop_kf_id = self._last_kf_id if self._last_kf_id is not None else -100
        self._total_travel_dist = 0.0
        self._last_loop_travel = 0.0
        self._kf_travel_dist = {}
        self.rooms = {}
        for rd in data.get("rooms", []):
            r = Room.from_dict(rd)
            self.rooms[r.room_id] = r
        self.room_cell_map = {
            (int(it[0]), int(it[1])): int(it[2]) for it in data.get("room_cell_map", [])
        }
        self.dividers = [RoomDivider.from_dict(d) for d in data.get("dividers", [])]
        self.no_go_zones = [NoGoZone.from_dict(z) for z in data.get("no_go_zones", [])]
        self.landmarks = [Landmark.from_dict(lm) for lm in data.get("landmarks", [])]
        self.wall_mode = data.get("algorithm") == "walls"
        self.walls.load_dict(data.get("walls") if self.wall_mode else None, self.pose)
        self.objects.load(data.get("objects"))
        self._load_wall_links(data.get("wall_links") if self.wall_mode else None)
        self._step_since_kf = Pose2D(0.0, 0.0, 0.0)
        self._walls_at_redraw.clear()
        self._turn_start = None
        self._kf_at_redraw = len(self.keyframes)
        self.manhattan.reset()
        if data.get("manhattan_alpha") is not None:
            self.manhattan.alpha = float(data["manhattan_alpha"])
        self._last_manhattan_ts = -1.0
        self._last_manh_update_ts = -1.0
        self._last_mapped_tof_ts = -1.0
        self._last_odom_tof_ts = -1.0
        self._last_subscan_pose = None
        self._initial_sweep_closed = bool(len(self.keyframes) >= 4)
        self.sigma_theta = 0.0
        self.sigma_xy = 0.0
        self.last_correction = None
        self.linear_scale_est = clamp(float(data.get("linear_scale_est", 1.0)), 0.84, 1.03)
        self.slip_updates = 0
        self._slip_win = []
        self._slip_s_enc = 0.0
        self._slip_last_ts = -1.0
        self._slip_prev_obs_ts = None
        self._cached_wall_ts = -1.0
        self._cached_wall_fit = None
        self.turn_bias_est = clamp(float(data.get("turn_bias_est", 0.0)), -0.06, 0.06)
        self.turn_bias_updates = 0
        self.merged_room_anchors = [
            ((float(a[0]), float(a[1])), (float(b[0]), float(b[1]))) for a, b in data.get("merged_room_anchors", [])
        ]
        # Rebuilding a map with another sensor model than the one it was drawn with would erase or bloat its walls
        sm = data.get("sensor_model") or {}
        self._occ_lo = float(sm.get("occ_lo", self._occ_lo))
        self._min_hits = int(sm.get("min_hits", self._min_hits))
        self._sensor_offset_m = float(sm.get("sensor_offset_m", self._sensor_offset_m))
        self.tof_odom.reset()
        self.last_tof_odom = ToFOdomEstimate()
        self.trajectory = [(round(self.pose.x, 3), round(self.pose.y, 3))]
        self.relocalizer.active = False
        self.localization_confidence = 0.9

    @classmethod
    def from_map(cls, data: Any) -> "HomeSLAMEngine":
        """Build an engine from a saved or imported map; raises ``ValueError`` when the data is not a usable map."""
        if not isinstance(data, dict):
            raise ValueError("not a Loona map")
        slam = cls()
        try:
            if not isinstance(data.get("grid_2d"), dict) or not isinstance(data.get("keyframes"), list):
                raise ValueError("missing grid or keyframes")
            slam.load_dict(data)
            problem = slam._find_map_problem()
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f"damaged map: {type(exc).__name__}: {exc}") from exc
        if problem:
            raise ValueError(problem)
        return slam

    def _find_map_problem(self) -> str:
        if len(self.grid_2d.log_odds) < 1 or not self.grid_2d.free_cells:
            return "the map has no explored floor"
        if not self.pose.is_finite():
            return "bad robot pose"
        ids = {k.kf_id for k in self.keyframes}
        if len(ids) != len(self.keyframes):
            return "duplicate keyframes"
        if any(not k.pose.is_finite() for k in self.keyframes):
            return "bad keyframe pose"
        self.edges = [e for e in self.edges if e.from_id in ids and e.to_id in ids and e.delta.is_finite()]
        if max(abs(v) for key in self.grid_2d.log_odds for v in key) > 20_000:
            return "map cells out of range"
        return ""

    def save_to_file(self, path: pathlib.Path) -> pathlib.Path:
        path = pathlib.Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        # The robot can lose power at any moment: the new file must be on disk before it replaces the old one
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        return path
