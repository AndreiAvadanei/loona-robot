#!/usr/bin/env python3
"""Hardware-realistic Loona simulator: runs the REAL NativeHalBridge + SpatialManager code (the production path)
against simulated ``loona-hald`` / ``loona-perceptiond`` clients and a physics world that reproduces behaviors
measured on the physical robot:

  * VL53L5CX upward mount (+7 deg), perpendicular depth, ~2-2.8 m range with status 255 beyond, measured floor
    depths for bottom rows (r5 ~390 / r6 ~305 / r7 ~250 mm on parquet), row-6 status-255 quirk with valid distance,
    bottom rows 255 when a wall fills the view < 0.5 m, mixed pixels, noise.
  * Surfaces: parquet vs carpet (pile height seen by the ToF at carpet edges, wheels sinking, encoder slip on
    straights, more wheel scrub during in-place turns), chassis pitch transients on carpet edges.
  * The 50 Hz loop of ``src/spatial_motion.cpp``: IMU yaw read in whole degrees, turns closed on the IMU (stop within
    2 deg, 100 ms settle), heading hold on straights, 650 ms deadman. Its constants are copied below.
  * Assumed, not measured: how fast the body really turns for a commanded rate, and the gyro error (1% + 2% per turn).
  * Collisions stop the body while wheels keep slipping (encoders still report motion).
  * Control-loop timing jitter including occasional 0.5 s stalls (as recorded live).

Usage:
  python3 tools/loona_hw_sim.py                     # all scenarios, 240 s each, PNG + metrics in /tmp/loona_hw_sim
  python3 tools/loona_hw_sim.py --scenario carpet --seconds 180 --out /tmp/sim
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import random
import sys
import tempfile
import time as _real_time
from typing import Any, Dict, List, Optional, Tuple

ROOT = pathlib.Path(__file__).resolve().parents[1]
for p in (str(ROOT), str(ROOT / "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

from intent import native_spatial_bridge as _native_mod  # noqa: E402
from intent.native_spatial_bridge import NativeHalBridge  # noqa: E402
from loona_core.spatial import bridges as _bridges_mod  # noqa: E402
from loona_core.spatial import manager as _mgr_mod  # noqa: E402
from loona_core.spatial import recorder as _rec_mod  # noqa: E402
from loona_core.spatial import slam_engine as _slam_mod  # noqa: E402
from loona_core.spatial.bridges import Box3D, _ray_aabb_distance, build_default_apartment_3d  # noqa: E402
from loona_core.spatial.manager import SpatialManager  # noqa: E402
from loona_core.spatial.models import Pose2D, angle_diff, wrap_angle  # noqa: E402
from loona_core.spatial.tof_3d import TOF_BASE_HEIGHT_M, TOF_FORWARD_OFFSET_M  # noqa: E402

# ---------------- Virtual clock (patched into the spatial modules) ----------------


class VClock:
    def __init__(self, t0: float = 1_800_000_000.0) -> None:
        self.now = float(t0)

    def time(self) -> float:
        return self.now

    def monotonic(self) -> float:
        return self.now

    def perf_counter(self) -> float:
        return self.now

    def sleep(self, dt: float) -> None:
        self.now += max(0.0, float(dt))

    def strftime(self, fmt: str, *a: Any) -> str:
        return _real_time.strftime(fmt, _real_time.localtime(self.now))

    def localtime(self, *a: Any) -> Any:
        return _real_time.localtime(self.now)


def patch_clock(clock: VClock) -> None:
    for m in (_native_mod, _bridges_mod, _mgr_mod, _slam_mod, _rec_mod):
        m.time = clock  # type: ignore[attr-defined]


def unpatch_clock() -> None:
    for m in (_native_mod, _bridges_mod, _mgr_mod, _slam_mod, _rec_mod):
        m.time = _real_time  # type: ignore[attr-defined]


# ---------------- World ----------------

REAL_FLOOR_MM = {5: 390.0, 6: 305.0, 7: 250.0}
HALF_TAN = math.tan(math.radians(22.5))


class Surface:
    def __init__(self, x1: float, y1: float, x2: float, y2: float, pile_m: float, slip: float, turn_scrub: float, label: str) -> None:
        self.x1, self.y1, self.x2, self.y2 = min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)
        self.pile_m = pile_m
        self.slip = slip
        self.turn_scrub = turn_scrub
        self.label = label

    def contains(self, x: float, y: float) -> bool:
        return self.x1 <= x <= self.x2 and self.y1 <= y <= self.y2


class World:
    def __init__(self, scenario: str, seed: int = 7) -> None:
        self.rng = random.Random(seed)
        boxes, _zones, _dock = build_default_apartment_3d()
        self.boxes: List[Box3D] = list(boxes)
        self.surfaces: List[Surface] = []
        self.scenario = scenario
        if scenario in ("carpet", "mixed", "clutter"):
            pile = 0.015 if scenario != "mixed" else 0.022
            self.surfaces.append(Surface(1.15, 0.85, 3.05, 2.75, pile, 1.08, 1.18, "covor_sufragerie"))
            self.surfaces.append(Surface(0.25, 3.45, 3.25, 4.10, pile, 1.08, 1.18, "covor_dormitor"))
            self.surfaces.append(Surface(3.70, 0.30, 4.90, 5.90, 0.008, 1.04, 1.08, "traversa_hol"))
        if scenario == "clutter":
            # Dining chairs: 4 legs each around the kitchen table + a few shoes in the hall
            for cx, cy in ((5.55, 1.10), (5.55, 1.60), (6.65, 1.10), (6.65, 1.60)):
                for dx in (-0.17, 0.17):
                    for dy in (-0.17, 0.17):
                        self.boxes.append(Box3D(cx + dx - 0.015, cy + dy - 0.015, 0.0, cx + dx + 0.015, cy + dy + 0.015, 0.45, (150, 120, 90), "picior_scaun"))
            for sx, sy in ((3.95, 2.60), (4.40, 3.40), (4.00, 4.70)):
                self.boxes.append(Box3D(sx, sy, 0.0, sx + 0.26, sy + 0.10, 0.08, (60, 60, 70), "pantof"))
        # Robot true state
        self.x, self.y, self.th = 2.45, 1.05, 1.2
        self.v = 0.0
        self.w = 0.0
        self.v_target = 0.0
        self.w_target = 0.0
        self.enc_l = 0.0
        self.enc_r = 0.0
        self.pitch_tr = 0.0
        self.prev_surface: Optional[str] = None
        self.collisions = 0
        self.turns_exec = 0
        self.imu_deg = math.degrees(self.th)  # what the gyro believes, before rounding
        self.gyro_gain = 0.99
        self.gyro_drift = math.degrees(self.rng.gauss(0.0, 0.0015))  # deg/s while driving

    # --- geometry helpers ---
    def surface_at(self, x: float, y: float) -> Optional[Surface]:
        for s in self.surfaces:
            if s.contains(x, y):
                return s
        return None

    def collides(self, x: float, y: float, r: float = 0.13) -> bool:
        for b in self.boxes:
            if b.z1 > 0.20:
                continue
            cx = min(max(x, b.x1), b.x2)
            cy = min(max(y, b.y1), b.y2)
            if (x - cx) ** 2 + (y - cy) ** 2 < r * r:
                return True
        return False

    def dist_to_obstacle_2d(self, x: float, y: float) -> float:
        best = 9.9
        for b in self.boxes:
            dx = max(b.x1 - x, 0.0, x - b.x2)
            dy = max(b.y1 - y, 0.0, y - b.y2)
            d = math.hypot(dx, dy)
            if d < best:
                best = d
        return best

    # --- physics ---
    def step(self, now: float, dt: float) -> None:
        surf = self.surface_at(self.x, self.y)
        sname = surf.label if surf else "parchet"
        if self.prev_surface is not None and sname != self.prev_surface:
            self.pitch_tr = 1.6 if surf is not None else -1.2  # chassis rocks when climbing on/off carpet
        self.prev_surface = sname
        self.pitch_tr *= max(0.0, 1.0 - dt / 0.35)
        slip = surf.slip if surf else 1.0
        scrub = surf.turn_scrub if surf else 1.0

        acc = 0.8 if abs(self.v_target) > abs(self.v) else 1.2
        self.v += max(-acc * dt, min(acc * dt, self.v_target - self.v))
        self.w += max(-12.0 * dt, min(12.0 * dt, self.w_target - self.w))
        wheels_v = self.v
        nx = self.x + self.v * math.cos(self.th) * dt
        ny = self.y + self.v * math.sin(self.th) * dt
        if self.collides(nx, ny):
            if abs(self.v) > 1e-3:
                self.collisions += 1
            # Body blocked; wheels keep slipping at ~55% (encoders still report motion!)
            wheels_v = 0.55 * self.v
            self.v *= 0.5
        else:
            self.x, self.y = nx, ny
        dth = self.w * dt
        self.th = wrap_angle(self.th + dth)
        moving = abs(self.v) > 1e-3 or abs(self.w) > 1e-3
        self.imu_deg += math.degrees(dth) * self.gyro_gain + (self.gyro_drift * dt if moving else 0.0)
        # Encoder readout: carpet makes the wheels over-report ground motion
        common = wheels_v * slip
        diff = self.w * 0.18 * scrub
        self.enc_l = self.enc_r = 0.0
        if moving:
            self.enc_l = common - diff + self.rng.gauss(0.0, 0.004)
            self.enc_r = common + diff + self.rng.gauss(0.0, 0.004)

    # --- VL53L5CX frame synthesis ---
    def tof_frame(self, waist_deg: float = 30.0) -> Tuple[List[int], List[int]]:
        rng = self.rng
        surf_here = self.surface_at(self.x, self.y)
        lift = (surf_here.pile_m * 0.6) if surf_here else 0.0  # wheels sink ~40% into the pile
        pitch = math.radians(7.0 + (waist_deg - 30.0) * 0.5 + self.pitch_tr)
        cp, sp = math.cos(pitch), math.sin(pitch)
        c, s = math.cos(self.th), math.sin(self.th)
        ox = self.x + c * TOF_FORWARD_OFFSET_M
        oy = self.y + s * TOF_FORWARD_OFFSET_M
        oz = TOF_BASE_HEIGHT_M + lift
        near_boxes = [b for b in self.boxes if (min(abs(ox - b.x1), abs(ox - b.x2), abs(ox - (b.x1 + b.x2) / 2)) < 3.6 and min(abs(oy - b.y1), abs(oy - b.y2), abs(oy - (b.y1 + b.y2) / 2)) < 3.6)]
        dists = [0] * 64
        stats = [255] * 64
        for r in range(8):
            v = (3.5 - r) / 4.0 * HALF_TAN
            for col in range(8):
                u = (3.5 - col) / 4.0 * HALF_TAN
                rx = cp * 1.0 - sp * v
                rz = sp * 1.0 + cp * v
                dx = c * rx - s * u
                dy = s * rx + c * u
                best = None
                for b in near_boxes:
                    t = _ray_aabb_distance(ox, oy, oz, dx, dy, rz, b, 4.0)
                    if t is not None and (best is None or t < best):
                        best = t
                floor_t = None
                if r >= 5:
                    # Empirical VL53L5CX bottom-row floor depth (zone footprint picks the nearest floor), scaled by
                    # the effective sensor height above the floor surface the zone lands on (carpet edges ahead!)
                    gx = ox + dx * 0.35
                    gy = oy + dy * 0.35
                    surf_hit = self.surface_at(gx, gy)
                    h_eff = oz - (surf_hit.pile_m if surf_hit else 0.0)
                    pitch_fac = 1.0 + max(-0.20, min(0.35, (waist_deg - 30.0) * 0.5 * 0.035 + self.pitch_tr * 0.035))
                    floor_t = REAL_FLOOR_MM[r] / 1000.0 * (h_eff / TOF_BASE_HEIGHT_M) * pitch_fac
                elif rz < -1e-6:
                    floor_t = (0.0 - oz) / rz
                t_hit = best
                if floor_t is not None and (t_hit is None or floor_t < t_hit):
                    t_hit = floor_t
                idx = r * 8 + col
                radial = (t_hit or 9.9) * math.sqrt(dx * dx + dy * dy + rz * rz)
                max_r = rng.uniform(2.0, 2.8)
                if t_hit is None or radial > max_r:
                    dists[idx] = int(rng.uniform(1100, 1400))
                    stats[idx] = 255
                    continue
                d_mm = t_hit * 1000.0 + rng.gauss(0.0, 6.0 + 0.01 * t_hit * 1000.0)
                dists[idx] = max(20, int(round(d_mm)))
                stats[idx] = 5 if rng.random() > 0.03 else rng.choice((9, 10))
        # Quirk: row 6 frequently reports status 255 while keeping a normal floor distance
        for col in range(8):
            if rng.random() < 0.25:
                stats[48 + col] = 255
        # Quirk: wall filling the view < 0.5 m -> bottom rows return 255 (no target)
        for col in range(8):
            if any(stats[rr * 8 + col] in (5, 6) and dists[rr * 8 + col] < 500 for rr in range(5)):
                for rr in (5, 6, 7):
                    if rng.random() < 0.7:
                        stats[rr * 8 + col] = 255
        # Mixed pixels at depth discontinuities
        for r in range(5):
            for col in range(1, 7):
                a, b = dists[r * 8 + col - 1], dists[r * 8 + col + 1]
                if stats[r * 8 + col - 1] == 5 and stats[r * 8 + col + 1] == 5 and abs(a - b) > 400 and rng.random() < 0.3:
                    dists[r * 8 + col] = int((a + b) / 2)
                    stats[r * 8 + col] = 5
        return dists, stats


class SimHald:
    """The spatial commands of ``loona-hald``: the control loop of src/spatial_motion.cpp on the simulated world."""

    TURN_KP, TURN_MAX_W, TURN_MIN_W, TURN_CREEP_W = 0.068, 3.00, 1.15, 0.85
    TURN_STOP_TOL_DEG, TURN_SETTLE_S = 2.0, 0.10
    TURN_RATE_GAIN = 0.6  # assumed: the wheels scrub, so the body turns slower than commanded

    def __init__(self, world: World, clock: VClock) -> None:
        self.world = world
        self.clock = clock
        self.active = False
        self.cmd_v = self.cmd_w = 0.0
        self.deadline = 0.0
        self.hold_deg: Optional[float] = None
        self.yaw_deg = float(round(world.imu_deg))
        self.ds = 0.0
        self.dtheta_deg = 0.0
        self.turn_seq = 0
        self.turning = False
        self.turn_done = False
        self.turn_target = self.turn_start = self.turn_actual = self.turn_arc = 0.0
        self.settle_since: Optional[float] = None

    # --- commands ---
    def spatial_acquire(self, **_kw: Any) -> Dict[str, Any]:
        self.active = True
        return {**self._telemetry(), "ok": True}

    def spatial_release(self, return_mode: int = 0) -> Dict[str, Any]:
        self.active = self.turning = False
        self.world.v_target = self.world.w_target = 0.0
        return {"ok": True, "mode_id": return_mode or 1000}

    def spatial_drive(self, v: float, w: float, ttl_ms: int = 650) -> Dict[str, Any]:
        if self.turning:
            self.turning, self.turn_done = False, True
        self.cmd_v, self.cmd_w = v, w
        self.deadline = self.clock.now + ttl_ms / 1000.0
        return {"ok": self.active}

    def spatial_turn(self, angle_deg_ccw: float) -> Dict[str, Any]:
        self.turn_seq += 1
        self.turning, self.turn_done, self.settle_since = True, False, None
        self.turn_target, self.turn_start = angle_deg_ccw, self.yaw_deg
        self.turn_actual = self.turn_arc = 0.0
        self.hold_deg = None
        self.world.turns_exec += 1
        self.world.gyro_gain = 0.99 - self.world.rng.gauss(0.0, 0.02)
        return {"ok": True, "turn_seq": self.turn_seq}

    def spatial_odom(self) -> Dict[str, Any]:
        out = {**self._telemetry(), "ok": True, "active": self.active, "ds_m": self.ds,
               "imu_dtheta_rad": math.radians(self.dtheta_deg), "wheel_l_mps": self.world.enc_l,
               "wheel_r_mps": self.world.enc_r, "turn_seq": self.turn_seq, "turn_done": self.turn_done,
               "turn_actual_deg": self.turn_actual, "turn_enc_arc_m": self.turn_arc, "turn_stalled": False}
        self.ds = self.dtheta_deg = 0.0
        return out

    def _telemetry(self) -> Dict[str, Any]:
        return {"imu_yaw_deg": self.yaw_deg, "imu_valid": True, "waist_deg": 30.0, "battery_pct": 84,
                "charge_type": 0, "posture": 0, "foreign_moves": 0}

    # --- the 50 Hz loop ---
    def step(self, dt: float) -> None:
        w = self.world
        yaw = float(round(w.imu_deg))  # the MCU reports whole degrees
        self.dtheta_deg += yaw - self.yaw_deg
        self.yaw_deg = yaw
        self.ds += 0.5 * (w.enc_l + w.enc_r) * dt
        v_t = w_t = 0.0
        if self.active and self.turning:
            self.turn_actual = yaw - self.turn_start
            self.turn_arc += 0.5 * (w.enc_r - w.enc_l) * dt
            rem = self.turn_target - self.turn_actual
            if self.settle_since is not None:
                if self.clock.now - self.settle_since >= self.TURN_SETTLE_S:
                    self.turning, self.turn_done = False, True
            elif abs(rem) <= self.TURN_STOP_TOL_DEG or rem * self.turn_target < 0.0:
                self.settle_since = self.clock.now
            else:
                floor = self.TURN_CREEP_W if abs(rem) <= 8.0 else self.TURN_MIN_W
                mag = max(floor, min(self.TURN_MAX_W, abs(rem) * self.TURN_KP))
                w_t = math.copysign(mag * self.TURN_RATE_GAIN, rem)
        elif self.active and self.clock.now <= self.deadline and (abs(self.cmd_v) > 1e-4 or abs(self.cmd_w) > 1e-4):
            v_t, w_t = self.cmd_v, self.cmd_w
            if abs(self.cmd_w) < 0.04 and abs(self.cmd_v) >= 0.04:
                if self.hold_deg is None:
                    self.hold_deg = yaw
                w_t += max(-0.8, min(0.8, (self.hold_deg - yaw) * 0.045))
            else:
                self.hold_deg = None
        else:
            self.hold_deg = None
        w.v_target, w.w_target = v_t, w_t


class SimPerception:
    """``get_tof`` of ``loona-perceptiond`` on the simulated world."""

    def __init__(self, world: World, clock: VClock) -> None:
        self.world = world
        self.clock = clock
        self.sc = 0
        self.frame: Dict[str, Any] = {}

    def capture(self) -> None:
        d, st = self.world.tof_frame()
        self.sc += 1
        self.frame = {"ok": True, "valid": True, "d": d, "s": st, "sc": self.sc, "ts_ms": int(self.clock.now * 1000.0)}

    def get_tof(self) -> Dict[str, Any]:
        return {**self.frame, "age_ms": int(self.clock.now * 1000.0) - self.frame["ts_ms"]}


# ---------------- Scenario runner ----------------


def run_scenario(*args: Any, **kwargs: Any) -> Dict[str, Any]:
    """Run one scenario on a virtual clock (always restores the real clock afterwards)."""
    try:
        return _run_scenario(*args, **kwargs)
    finally:
        unpatch_clock()


def _run_scenario(
    scenario: str,
    seconds: float = 240.0,
    seed: int = 7,
    out_dir: Optional[pathlib.Path] = None,
    corrections: bool = True,
    verbose: bool = True,
    setup_hook: Any = None,
) -> Dict[str, Any]:
    clock = VClock()
    patch_clock(clock)
    world = World(scenario, seed=seed)
    rng = random.Random(seed + 101)
    td = tempfile.mkdtemp(prefix="loona_hwsim_")
    tdp = pathlib.Path(td)
    hald = SimHald(world, clock)
    perc = SimPerception(world, clock)
    perc.capture()
    mgr = SpatialManager(
        state_dir=tdp / "state",
        live_bridge_factory=lambda calib: NativeHalBridge(hald, perc, calibration=calib, enable_camera_vision=False),  # type: ignore[arg-type]
    )
    bridge = mgr.bridge
    mgr.slam.corrections_enabled = corrections
    if setup_hook is not None:
        setup_hook(mgr, bridge, world)
    start_true = Pose2D(world.x, world.y, world.th)

    mgr.start_learning(auto_explore=True, additive=False)
    t_end = clock.now + seconds
    phys_dt = 0.02
    ticks = 0
    turn_ticks = 0
    max_head_err = 0.0
    head_err_sum = 0.0
    pos_err_max = 0.0
    false_cliffs = 0
    n_err = 0
    done_reason = "time"
    traj_true: List[Tuple[float, float]] = []
    traj_slam: List[Tuple[float, float]] = []
    while clock.now < t_end:
        # Control tick period ~0.1 s with jitter and occasional long stalls (as recorded live)
        tick_period = 0.10 + abs(rng.gauss(0.0, 0.02))
        if rng.random() < 0.03:
            tick_period += rng.uniform(0.3, 0.5)
        t_tick_end = clock.now + tick_period
        t_frame = t_tick_end - rng.uniform(0.02, 0.07)  # the newest frame is up to one ToF period old
        while clock.now < t_tick_end:
            clock.now += phys_dt
            hald.step(phys_dt)
            world.step(clock.now, phys_dt)
            if clock.now >= t_frame:
                t_frame = float("inf")
                perc.capture()
        res = mgr.step_once(dt=0.1)
        ticks += 1
        if bridge.is_turning:
            turn_ticks += 1
        if res.get("cliff"):
            false_cliffs += 1
        # Ground truth in SLAM frame
        rel = Pose2D(world.x, world.y, world.th).relative_to(start_true)
        sp = mgr.slam.pose
        he = abs(math.degrees(angle_diff(sp.theta, rel.theta)))
        pe = math.hypot(sp.x - rel.x, sp.y - rel.y)
        if not (bridge.is_turning or bridge.imu_turn_settling):
            max_head_err = max(max_head_err, he)
            head_err_sum += he
            n_err += 1
        pos_err_max = max(pos_err_max, pe)
        if ticks % 5 == 0:
            traj_true.append((rel.x, rel.y))
            traj_slam.append((sp.x, sp.y))
        if mgr.mode == "idle":
            done_reason = "explorare_completa"
            break

    # Map precision: occupied cells within 10 cm of a real obstacle surface (in the true frame)
    occ = mgr.slam.grid_2d.despeckled_occ_cells()
    res_m = mgr.slam.grid_2d.resolution
    good = 0
    for gx, gy in occ:
        wx, wy = (gx + 0.5) * res_m, (gy + 0.5) * res_m
        tx, ty = start_true.transform_point_2d(wx, wy)
        if world.dist_to_obstacle_2d(tx, ty) <= 0.10:
            good += 1
    final_rel = Pose2D(world.x, world.y, world.th).relative_to(start_true)
    bstats = bridge.info()
    metrics = {
        "scenario": scenario,
        "corrections": corrections,
        "sim_seconds": round(ticks and (seconds if done_reason == "time" else clock.now - (t_end - seconds)), 1),
        "done_reason": done_reason,
        "ticks": ticks,
        "turning_fraction": round(turn_ticks / max(1, ticks), 3),
        "turns_executed": world.turns_exec,
        "imu_turns_completed": bstats.get("imu_turns_completed"),
        "imu_turns_stalled": bstats.get("imu_turns_stalled"),
        "collisions_phys_steps": world.collisions,
        "false_cliff_ticks": false_cliffs,
        "final_heading_err_deg": round(abs(math.degrees(angle_diff(mgr.slam.pose.theta, final_rel.theta))), 2),
        "mean_heading_err_deg": round(head_err_sum / max(1, n_err), 2),
        "max_heading_err_deg": round(max_head_err, 2),
        "final_pos_err_m": round(math.hypot(mgr.slam.pose.x - final_rel.x, mgr.slam.pose.y - final_rel.y), 3),
        "max_pos_err_m": round(pos_err_max, 3),
        "map_precision_10cm": round(good / max(1, len(occ)), 3),
        "occupied_cells": len(occ),
        "free_area_m2": round(mgr.slam.grid_2d.explored_area_m2(), 2),
        "keyframes": len(mgr.slam.keyframes),
        "loop_closures": mgr.slam.loop_closures,
        "linear_scale_learned": round(float(mgr.slam.linear_scale_est), 3),
        "slip_updates": mgr.slam.slip_updates,
        "manhattan_updates": mgr.slam.manhattan.updates,
        "events": [e["message"] for e in list(mgr.events)[-6:]],
    }
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        try:
            import spatial_replay as _sr  # tools/spatial_replay.py
            png = _sr.render_map_png(mgr.slam, traj_slam, traj_true)
            (out_dir / f"sim_{scenario}{'' if corrections else '_odom'}.png").write_bytes(png)
        except Exception as exc:  # pragma: no cover
            metrics["png_error"] = str(exc)
        (out_dir / f"sim_{scenario}{'' if corrections else '_odom'}.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False), encoding="utf-8")
    if verbose:
        print(
            f"[{scenario:8s}{'' if corrections else ' odom'}] {metrics['sim_seconds']:6.1f}s {done_reason:18s} "
            f"head err final/mean/max={metrics['final_heading_err_deg']}/{metrics['mean_heading_err_deg']}/{metrics['max_heading_err_deg']}° "
            f"pos err final/max={metrics['final_pos_err_m']}/{metrics['max_pos_err_m']}m map_prec={metrics['map_precision_10cm']} "
            f"free={metrics['free_area_m2']}m² turning={metrics['turning_fraction']} turns={metrics['turns_executed']} hits={world.collisions} "
            f"cliff={false_cliffs} loops={metrics['loop_closures']} lin_scale={metrics['linear_scale_learned']}"
        )
    return metrics


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scenario", action="append", choices=["parquet", "carpet", "mixed", "clutter"])
    ap.add_argument("--seconds", type=float, default=240.0)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--odom-baseline", action="store_true", help="also run with SLAM corrections disabled")
    ap.add_argument("--out", default="/tmp/loona_hw_sim")
    args = ap.parse_args(argv)
    out = pathlib.Path(args.out)
    for sc in args.scenario or ["parquet", "carpet", "mixed", "clutter"]:
        run_scenario(sc, seconds=args.seconds, seed=args.seed, out_dir=out)
        if args.odom_baseline:
            run_scenario(sc, seconds=args.seconds, seed=args.seed, out_dir=out, corrections=False)
    print(f"Outputs in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
