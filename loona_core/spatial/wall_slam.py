"""Line-landmark SLAM: straight walls and furniture fronts are the landmarks, the pose is corrected against them.

An 8x8 ToF frame has only eight usable directions, too few for ordinary scan matching, but one frame in front of a
wall measures that wall's angle and distance well. An extended Kalman filter keeps the robot pose, two odometry
scales (wheel slip on this floor, gyro gain) and every wall (direction of its normal, distance from the origin)
together with all their correlations. That has three effects the older per-frame corrections lacked:

  * a corrected heading also corrects the position that the wrong heading had already bent,
  * seeing a known wall again closes the loop, because the newer walls and the robot move together,
  * an oblique armchair is just one more line with its own angle, it cannot switch the heading correction off.

Right angles are a preference, not a rule: once enough wall length agrees on the same two directions, each such wall
is pulled towards them once, by one soft measurement. Walls that do not fit are left as they are.

The idea of line landmarks with sparse rangers and soft right angles is from Beevers and Huang, "SLAM with sparse
sensing" (2006), Choi, Lee and Oh, "A line feature based SLAM with low grade range sensors" (2008) and SoMaSLAM (2024).
"""
from __future__ import annotations

import math
from typing import Any, Callable, Dict, List, Optional, Tuple

from .models import Pose2D, angle_diff, wrap_angle

Point = Tuple[float, float]
# (wall id, group centroid in the robot frame, measured normal angle in the robot frame or None, its variance, distance variance)
WallHit = Tuple[int, float, float, Optional[float], float, float]

_POSE = 5  # x, y, theta, wheel scale error, gyro gain error


class Wall:
    """One straight surface. ``a`` (normal direction, pointing away from the robot) and ``d`` live in the filter state."""

    __slots__ = ("wall_id", "a", "d", "t0", "t1", "hits", "born", "seen", "squared", "views")

    def __init__(self, wall_id: int, a: float, d: float, t0: float, t1: float, now: float) -> None:
        self.wall_id = wall_id
        self.a, self.d, self.t0, self.t1 = a, d, t0, t1
        self.hits = 1
        self.born = self.seen = now  # metres travelled + radians turned, not time: a robot standing still learns nothing
        self.squared = False
        self.views = 1

    @property
    def length(self) -> float:
        return self.t1 - self.t0


class WallSlam:
    """Extended Kalman filter over the robot pose, its odometry scales and the walls of the home."""

    MAX_WALLS = 90
    POINT_SIGMA = (0.010, 0.012)  # range noise: metres + share of the range
    LINE_FLOOR = (0.010, math.radians(0.8))  # what one fit can never know better (sensor bias, crooked surfaces)
    TURN_NOISE = 0.01
    TURN_GAIN = 0.02  # the gyro gain differs from turn to turn by about this much
    EDGE_BIAS = 0.010  # a short piece can be tilted by this much across its half length
    MOVE_NOISE = (0.015, 0.010)  # along and across, metres per square root of a metre
    HEADING_NOISE = math.radians(0.5)  # per square root of a metre
    GATE = 3.0
    SQUARE_SIGMA = math.radians(0.7)
    SQUARE_GATE = math.radians(5.0)  # beyond it a single piece is taken for furniture that stands askew
    SQUARE_GROUP = 3.0  # metres of new walls turned by the same angle that prove the heading has slipped
    SQUARE_HITS = 4
    SQUARE_LENGTH = 0.6
    REPEATS = 4
    REACH = 0.45  # farthest a known wall may be from where it is seen
    GAP = 0.35  # and how far past its known end
    RIVAL = 4.0

    def __init__(self) -> None:
        self.square_walls = True
        self.learn_scales = True
        self.reset()

    # ---------------- state ----------------

    def reset(self, pose: Optional[Pose2D] = None) -> None:
        p = pose or Pose2D(0.0, 0.0, 0.0)
        self.pose = p.copy()
        self.scale = 0.0
        self.gain = 0.0
        self.walls: List[Wall] = []
        self.P: List[List[float]] = [[0.0] * _POSE for _ in range(_POSE)]
        self.P[3][3] = 0.03 ** 2
        self.P[4][4] = 0.015 ** 2
        self._next_id = 0
        self.travel = 0.0
        self.updates = 0
        self.last_hits: List[WallHit] = []
        self._repeat = 0
        self._last_update_pose: Optional[Pose2D] = None
        self.moved_walls = 0.0  # how far known walls have shifted since the map was last redrawn

    def lose_pose(self, pose: Pose2D, sigma_xy: float, sigma_theta: float) -> None:
        """The robot was put somewhere else (kidnap, dock contact): forget how its pose relates to the walls."""
        self.pose = pose.copy()
        P = self.P
        for i in range(3):
            for j in range(len(P)):
                P[i][j] = P[j][i] = 0.0
        P[0][0] = P[1][1] = sigma_xy ** 2
        P[2][2] = sigma_theta ** 2
        self._last_update_pose = None

    @property
    def sigma_theta(self) -> float:
        return math.sqrt(max(0.0, self.P[2][2]))

    @property
    def sigma_xy(self) -> float:
        return math.sqrt(max(0.0, 0.5 * (self.P[0][0] + self.P[1][1])))

    # ---------------- motion ----------------

    def predict(self, delta: Pose2D, turning: bool = False) -> Pose2D:
        """Move by one odometry step (robot frame) and return the scaled step that was applied."""
        if delta.x == 0.0 and delta.y == 0.0 and delta.theta == 0.0:
            return delta
        ks, kg = 1.0 + self.scale, 1.0 + self.gain
        step = Pose2D(delta.x * ks, delta.y * ks, delta.theta * kg)
        c, s = math.cos(self.pose.theta), math.sin(self.pose.theta)
        rx, ry = c * delta.x - s * delta.y, s * delta.x + c * delta.y
        dx, dy = rx * ks, ry * ks
        self.pose = Pose2D(self.pose.x + dx, self.pose.y + dy, wrap_angle(self.pose.theta + step.theta))
        P = self.P
        n = len(P)
        # F = I except: x,y depend on theta (-dy, dx) and on the wheel scale (rx, ry); theta on the gyro gain
        r2, r3, r4 = P[2], P[3], P[4]
        P[0] = [a - dy * b + rx * e for a, b, e in zip(P[0], r2, r3)]
        P[1] = [a + dx * b + ry * e for a, b, e in zip(P[1], r2, r3)]
        P[2] = [a + delta.theta * b for a, b in zip(r2, r4)]
        for i in range(n):
            row = P[i]
            t, k, g = row[2], row[3], row[4]
            row[0] += -dy * t + rx * k
            row[1] += dx * t + ry * k
            row[2] = t + delta.theta * g
        dist = math.hypot(dx, dy)
        if dist > 0.0:
            along, across = self.MOVE_NOISE[0] ** 2 * dist, self.MOVE_NOISE[1] ** 2 * dist
            c, s = math.cos(self.pose.theta), math.sin(self.pose.theta)
            P[0][0] += c * c * along + s * s * across + 1e-7
            P[1][1] += s * s * along + c * c * across + 1e-7
            cr = c * s * (along - across)
            P[0][1] += cr
            P[1][0] += cr
            P[2][2] += self.HEADING_NOISE ** 2 * dist
            if self.learn_scales:
                P[3][3] = min(0.05 ** 2, P[3][3] + 0.006 ** 2 * dist)  # the next rug slips differently
        if not turning and abs(step.theta) > 0.0:
            P[2][2] += (0.03 * step.theta) ** 2
        self.travel += dist + 0.3 * abs(step.theta)
        return step

    def begin_turn(self) -> None:
        """The gyro errs by its own share in every turn. As a state it is measured by the walls seen on the way."""
        self.P[4][4] = min(0.04 ** 2, self.P[4][4] + self.TURN_GAIN ** 2)

    def add_turn_noise(self, angle: float, sigma: Optional[float] = None) -> None:
        """A finished turn: what is left besides the gain (whole-degree readings, the body sliding sideways)."""
        self.P[2][2] += sigma ** 2 if sigma is not None else (self.TURN_NOISE * angle) ** 2 + math.radians(0.4) ** 2
        self.P[0][0] += (0.008 * angle) ** 2
        self.P[1][1] += (0.008 * angle) ** 2

    def snapshot(self) -> Tuple[Any, ...]:
        walls = [(w, w.a, w.d, w.t0, w.t1, w.hits, w.seen, w.squared, w.views) for w in self.walls]
        return self.pose.copy(), self.scale, self.gain, walls, [list(r) for r in self.P], self.travel, self._next_id, self._repeat, self._last_update_pose

    def restore(self, snap: Tuple[Any, ...]) -> None:
        self.pose, self.scale, self.gain, walls, P, self.travel, self._next_id, self._repeat, self._last_update_pose = snap
        self.pose = self.pose.copy()
        self.P = [list(r) for r in P]
        self.walls = []
        for w, w.a, w.d, w.t0, w.t1, w.hits, w.seen, w.squared, w.views in walls:
            self.walls.append(w)

    # ---------------- measurements ----------------

    def _measure(self, idx: List[int], h: List[float], residual: float, r: float, gate: float) -> bool:
        """One scalar Kalman update; ``residual`` is measurement minus prediction."""
        P = self.P
        ph = [sum(row[i] * v for i, v in zip(idx, h)) for row in P]
        s = sum(ph[i] * v for i, v in zip(idx, h)) + r
        if residual * residual > gate * gate * s:
            return False
        inv = 1.0 / s
        g = residual * inv
        for i, a in enumerate(ph):
            if a != 0.0:
                f = a * inv
                P[i] = [u - f * v for u, v in zip(P[i], ph)]
        self.pose = Pose2D(self.pose.x + ph[0] * g, self.pose.y + ph[1] * g, wrap_angle(self.pose.theta + ph[2] * g))
        if self.learn_scales:
            self.scale = max(-0.25, min(0.15, self.scale + ph[3] * g))
            self.gain = max(-0.05, min(0.05, self.gain + ph[4] * g))
        k = _POSE
        for w in self.walls:
            da, dd = ph[k] * g, ph[k + 1] * g
            w.a = wrap_angle(w.a + da)
            w.d += dd
            shift = abs(dd) + abs(da)
            if shift > self.moved_walls and w.views > 1:
                self.moved_walls = shift
            k += 2
        return True

    def _spread(self, idx: List[int], h: List[float]) -> float:
        P = self.P
        return sum(P[i][j] * u * v for i, u in zip(idx, h) for j, v in zip(idx, h))

    def _distance_row(self, j: int, mx: float, my: float) -> Tuple[List[int], List[float], float]:
        """Jacobian and residual of "the point (mx, my) seen by the robot lies on wall j"."""
        w = self.walls[j]
        c, s = math.cos(self.pose.theta), math.sin(self.pose.theta)
        lx, ly = c * mx - s * my, s * mx + c * my
        qx, qy = self.pose.x + lx, self.pose.y + ly
        nx, ny = math.cos(w.a), math.sin(w.a)
        k = _POSE + 2 * j
        # residual = 0 - (n.q - d)
        return [0, 1, 2, k, k + 1], [nx, ny, -nx * ly + ny * lx, -ny * qx + nx * qy, -1.0], w.d - (nx * qx + ny * qy)

    def _groups(self, pts: List[Point], fit: Optional[Tuple[float, ...]]) -> List[Tuple[float, float, Optional[float], float, float, float, float, int]]:
        """Split one frame into straight pieces: (mx, my, normal angle, var angle, var distance, half span, range, n)."""
        out = []
        rest = pts
        if fit is not None:
            _ang, _rms, _n, nx, ny, mx, my = fit
            inl = [p for p in pts if abs((p[0] - mx) * nx + (p[1] - my) * ny) <= 0.035]
            rest = [p for p in pts if abs((p[0] - mx) * nx + (p[1] - my) * ny) > 0.07]
            if len(inl) >= 4:
                out.append(self._describe(inl, mx, my, nx, ny))
        if 3 <= len(rest) <= 8:
            mx = sum(p[0] for p in rest) / len(rest)
            my = sum(p[1] for p in rest) / len(rest)
            sxx = sum((p[0] - mx) ** 2 for p in rest)
            syy = sum((p[1] - my) ** 2 for p in rest)
            sxy = sum((p[0] - mx) * (p[1] - my) for p in rest)
            ang = 0.5 * math.atan2(2.0 * sxy, sxx - syy)
            nx, ny = -math.sin(ang), math.cos(ang)
            if mx * nx + my * ny < 0.0:
                nx, ny = -nx, -ny
            rms = math.sqrt(sum(((p[0] - mx) * nx + (p[1] - my) * ny) ** 2 for p in rest) / len(rest))
            if rms <= 0.018:
                out.append(self._describe(rest, mx, my, nx, ny))
        return out

    def _describe(self, inl: List[Point], mx: float, my: float, nx: float, ny: float) -> Tuple[float, float, Optional[float], float, float, float, float, int]:
        n = len(inl)
        rng = math.hypot(mx, my)
        sig = self.POINT_SIGMA[0] + self.POINT_SIGMA[1] * rng
        tau = [-ny * (p[0] - mx) + nx * (p[1] - my) for p in inl]
        spread = sum(t * t for t in tau)
        half = 0.5 * (max(tau) - min(tau))
        var_d = sig * sig / n + self.LINE_FLOOR[0] ** 2
        if n >= 4 and half >= 0.12 and spread > 1e-6:
            return mx, my, math.atan2(ny, nx), sig * sig / spread + self.LINE_FLOOR[1] ** 2 + (self.EDGE_BIAS / half) ** 2, var_d, half, rng, n
        return mx, my, None, 1.0, var_d, half, rng, n

    def _match(self, mx: float, my: float, na: Optional[float], va: float, vd: float, half: float) -> Tuple[Optional[int], bool]:
        """Find the known wall a straight piece belongs to. Second value: a rival fits nearly as well."""
        c, s = math.cos(self.pose.theta), math.sin(self.pose.theta)
        qx, qy = self.pose.x + c * mx - s * my, self.pose.y + s * mx + c * my
        rx, ry = qx - self.pose.x, qy - self.pose.y
        cand: List[Tuple[float, int]] = []
        for j, w in enumerate(self.walls):
            nx, ny = math.cos(w.a), math.sin(w.a)
            r = nx * qx + ny * qy - w.d
            if abs(r) > self.REACH or nx * rx + ny * ry < 0.05:
                continue
            tau = -ny * qx + nx * qy
            if tau - half > w.t1 + self.GAP or tau + half < w.t0 - self.GAP:
                continue
            idx, h, _res = self._distance_row(j, mx, my)
            m = r * r / (self._spread(idx, h) + vd)
            if na is not None:
                e = angle_diff(self.pose.theta + na, w.a)
                if abs(e) > math.radians(20.0):
                    continue
                k = _POSE + 2 * j
                m += e * e / (self._spread([2, k], [1.0, -1.0]) + va)
            elif abs(r) > 0.15:
                continue
            cand.append((m, j))
        if not cand:
            return None, False
        cand.sort()
        best_m, best = cand[0]
        limit = self.GATE ** 2 * (1.6 if na is not None else 1.0)
        if best_m > limit:
            return None, best_m < 4.0 * limit
        rival = False
        for m, j in cand[1:]:
            a, b = self.walls[best], self.walls[j]
            apart = abs(a.d - b.d) > 0.05 or abs(angle_diff(a.a, b.a)) > math.radians(6.0)
            if m < best_m + self.RIVAL and apart:
                rival = True
        return best, rival

    def observe(self, pts: List[Point], fit: Optional[Tuple[float, ...]], blur: float = 0.0) -> bool:
        """Correct the pose with one fresh ToF frame. ``blur``: heading uncertainty of a frame taken in a turn."""
        self.last_hits = []
        still = (
            self._last_update_pose is not None
            and self.pose.distance_to(self._last_update_pose) < 0.03
            and abs(angle_diff(self.pose.theta, self._last_update_pose.theta)) < math.radians(2.0)
        )
        self._repeat = self._repeat + 1 if still else 0
        # The same view again averages the sensor noise a little, then it has nothing new to say
        fresh = self._repeat < self.REPEATS
        changed = False
        for mx, my, na, va, vd, half, rng, n in self._groups(pts, fit):
            va += blur * blur
            vd += (blur * rng) ** 2
            j, rival = self._match(mx, my, na, va, vd, half)
            if rival:
                continue
            if j is None:
                if na is not None and n >= 5 and half >= 0.17 and fresh:
                    j = self._add_wall(mx, my, na, va, vd, half)
                    if j is not None:
                        self.last_hits.append((self.walls[j].wall_id, mx, my, na, va, vd))
                continue
            w = self.walls[j]
            self.last_hits.append((w.wall_id, mx, my, na, va, vd))
            if not fresh:
                continue
            ok = True
            if na is not None:
                k = _POSE + 2 * j
                ok = self._measure([2, k], [-1.0, 1.0], angle_diff(self.pose.theta + na, w.a) * 1.0, va, 4.0)
            if ok:
                idx, h, res = self._distance_row(j, mx, my)
                ok = self._measure(idx, h, res, vd, 4.0)
            if ok:
                changed = True
                self.updates += 1
                self._extend(w, mx, my, half)
        if changed:
            self._last_update_pose = self.pose.copy()
            self._square_up()
        return changed

    def _extend(self, w: Wall, mx: float, my: float, half: float) -> None:
        c, s = math.cos(self.pose.theta), math.sin(self.pose.theta)
        qx, qy = self.pose.x + c * mx - s * my, self.pose.y + s * mx + c * my
        tau = -math.sin(w.a) * qx + math.cos(w.a) * qy
        w.t0, w.t1 = min(w.t0, tau - half), max(w.t1, tau + half)
        w.hits += 1
        if self.travel - w.seen > 1.0:
            w.views += 1
        w.seen = self.travel

    def _add_wall(self, mx: float, my: float, na: float, va: float, vd: float, half: float) -> Optional[int]:
        if len(self.walls) >= self.MAX_WALLS and not self._forget_one():
            return None
        th = self.pose.theta
        c, s = math.cos(th), math.sin(th)
        lx, ly = c * mx - s * my, s * mx + c * my
        qx, qy = self.pose.x + lx, self.pose.y + ly
        a = wrap_angle(th + na)
        nx, ny = math.cos(a), math.sin(a)
        d = nx * qx + ny * qy
        tau = -ny * qx + nx * qy
        # a = theta + na;  d = n(a).q(x, y, theta)
        ja = [0.0, 0.0, 1.0]
        jd = [nx, ny, -nx * ly + ny * lx + tau]
        P = self.P
        rows_a = [sum(ja[i] * P[i][k] for i in range(3)) for k in range(len(P))]
        rows_d = [sum(jd[i] * P[i][k] for i in range(3)) for k in range(len(P))]
        aa = sum(ja[i] * rows_a[i] for i in range(3)) + va
        ad = sum(jd[i] * rows_a[i] for i in range(3)) + tau * va
        dd = sum(jd[i] * rows_d[i] for i in range(3)) + vd + tau * tau * va
        for k, row in enumerate(P):
            row.append(rows_a[k])
            row.append(rows_d[k])
        P.append(rows_a + [aa, ad])
        P.append(rows_d + [ad, dd])
        self.walls.append(Wall(self._next_id, a, d, tau - half, tau + half, self.travel))
        self._next_id += 1
        return len(self.walls) - 1

    def _drop(self, j: int) -> None:
        k = _POSE + 2 * j
        del self.walls[j]
        del self.P[k:k + 2]
        for row in self.P:
            del row[k:k + 2]

    @property
    def next_id(self) -> int:
        return self._next_id

    def forget_from(self, wall_id: int) -> None:
        """Drop the walls numbered ``wall_id`` and later."""
        for j in range(len(self.walls) - 1, -1, -1):
            if self.walls[j].wall_id >= wall_id:
                self._drop(j)

    def _forget_one(self) -> bool:
        old = [(w.hits, w.seen, j) for j, w in enumerate(self.walls) if w.hits < 4 and self.travel - w.seen > 2.0]
        if not old:
            return False
        self._drop(min(old)[2])
        return True

    def _square_up(self) -> None:
        """Pull walls that agree on the same two directions onto them, once per wall."""
        if not self.square_walls:
            return
        good = [(j, w) for j, w in enumerate(self.walls) if w.hits >= self.SQUARE_HITS and w.length >= self.SQUARE_LENGTH]
        if len(good) < 2 or all(w.squared for _j, w in good):
            return
        quarter = math.pi / 2.0

        def off(a: float) -> float:
            return (a + quarter / 2.0) % quarter - quarter / 2.0

        best, ref = 0.0, None
        for j, w in good:
            total = sum(min(v.length, 3.0) for _k, v in good if abs(off(v.a - w.a)) < math.radians(4.0))
            if total > best + 1e-9 or (total > best - 1e-9 and ref is not None and w.length > self.walls[ref].length):
                best, ref = total, j
        if ref is None or best < 2.0 or best < 0.6 * sum(min(v.length, 3.0) for _k, v in good):
            return
        turned = [(j, w, off(w.a - self.walls[ref].a)) for j, w in good if not w.squared and j != ref]
        for j, w, e in turned:
            if abs(e) > self.SQUARE_GATE:
                same = [v for _k, v, f in turned if abs(e - f) < math.radians(3.0)]
                if len(same) < 2 or sum(min(v.length, 3.0) for v in same) < self.SQUARE_GROUP or abs(e) > math.radians(25.0):
                    continue
            e = off(w.a - self.walls[ref].a)  # an earlier one in this round may have turned it already
            self._measure([_POSE + 2 * j, _POSE + 2 * ref], [1.0, -1.0], -e, self.SQUARE_SIGMA ** 2, 9.0)
            w.squared = True

    # ---------------- keyframes ----------------

    def wall_by_id(self) -> Dict[int, Wall]:
        return {w.wall_id: w for w in self.walls}

    def smooth(self, chain: List[Tuple[Pose2D, Optional[Pose2D], List[WallHit]]], iterations: int = 3) -> List[Pose2D]:
        """Re-place old keyframes with the walls held where the filter knows them now.

        ``chain`` holds, per keyframe, its pose, the odometry step from the previous one (``None`` starts a new,
        unconnected piece) and the walls it saw. With the walls fixed this is a chain of 3x3 blocks, solved in one
        forward and one backward pass, so it takes the same short time per keyframe however large the home is.
        """
        poses = [p.copy() for p, _d, _h in chain]
        known = self.wall_by_id()
        n = len(poses)
        for _it in range(iterations):
            diag = [[1e-6, 0.0, 0.0, 0.0, 1e-6, 0.0, 0.0, 0.0, 1e-6] for _ in range(n)]
            rhs = [[0.0, 0.0, 0.0] for _ in range(n)]
            link: List[Optional[List[float]]] = [None] * n  # H between i-1 and i
            for i, (p0, delta, hits) in enumerate(chain):
                p = poses[i]
                d, b = diag[i], rhs[i]
                if delta is None:
                    # Nothing ties this piece to the previous one: hold its start softly where it is
                    for q, (w, e) in enumerate(((400.0, p0.x - p.x), (400.0, p0.y - p.y), (900.0, angle_diff(p0.theta, p.theta)))):
                        d[4 * q] += w
                        b[q] += w * e
                else:
                    self._link(poses[i - 1], p, delta, diag[i - 1], d, rhs[i - 1], b, link, i)
                c, s = math.cos(p.theta), math.sin(p.theta)
                for wid, mx, my, na, va, vd in hits:
                    w = known.get(wid)
                    if w is None:
                        continue
                    if na is not None:
                        e = angle_diff(w.a, p.theta + na)
                        k = 1.0 / va
                        if e * e * k > 9.0:
                            k *= 3.0 / math.sqrt(e * e * k)
                        d[8] += k
                        b[2] += k * e
                    lx, ly = c * mx - s * my, s * mx + c * my
                    nx, ny = math.cos(w.a), math.sin(w.a)
                    e = w.d - (nx * (p.x + lx) + ny * (p.y + ly))
                    k = 1.0 / vd
                    if e * e * k > 9.0:
                        k *= 3.0 / math.sqrt(e * e * k)
                    h2 = -nx * ly + ny * lx
                    d[0] += k * nx * nx
                    d[1] += k * nx * ny
                    d[2] += k * nx * h2
                    d[3] += k * nx * ny
                    d[4] += k * ny * ny
                    d[5] += k * ny * h2
                    d[6] += k * nx * h2
                    d[7] += k * ny * h2
                    d[8] += k * h2 * h2
                    b[0] += k * nx * e
                    b[1] += k * ny * e
                    b[2] += k * h2 * e
            step = _solve_chain(diag, link, rhs)
            if step is None:
                break
            biggest = 0.0
            for i, (dx, dy, dt) in enumerate(step):
                p = poses[i]
                poses[i] = Pose2D(p.x + dx, p.y + dy, wrap_angle(p.theta + dt))
                biggest = max(biggest, abs(dx) + abs(dy) + abs(dt))
            if biggest < 1e-3:
                break
        return poses

    @staticmethod
    def _link(pi: Pose2D, pj: Pose2D, z: Pose2D, di: List[float], dj: List[float], bi: List[float], bj: List[float], link: List[Optional[List[float]]], i: int) -> None:
        from .pose_graph import _se2_error_and_jacobians

        e, A, B = _se2_error_and_jacobians(pi, pj, z)
        dist, turn = math.hypot(z.x, z.y), abs(z.theta)
        wx = 1.0 / (0.008 + 0.03 * dist) ** 2
        wt = 1.0 / (0.008 + 0.03 * turn + 0.009 * math.sqrt(dist)) ** 2
        w = (wx, wx, wt)
        blk = [0.0] * 9
        for r in range(3):
            for c in range(3):
                di[3 * r + c] += sum(A[k][r] * w[k] * A[k][c] for k in range(3))
                dj[3 * r + c] += sum(B[k][r] * w[k] * B[k][c] for k in range(3))
                blk[3 * r + c] = sum(A[k][r] * w[k] * B[k][c] for k in range(3))
            bi[r] -= sum(A[k][r] * w[k] * e[k] for k in range(3))
            bj[r] -= sum(B[k][r] * w[k] * e[k] for k in range(3))
        link[i] = blk

    # ---------------- persistence ----------------

    def to_dict(self) -> Dict[str, Any]:
        """Walls with their own uncertainty; correlations are dropped, a loaded map is only localized in."""
        out = []
        for j, w in enumerate(self.walls):
            if w.hits < 3:
                continue
            k = _POSE + 2 * j
            out.append([
                w.wall_id, round(w.a, 5), round(w.d, 4), round(w.t0, 3), round(w.t1, 3), w.hits, int(w.squared),
                [float("%.3g" % self.P[k][k]), float("%.3g" % self.P[k][k + 1]), float("%.3g" % self.P[k + 1][k + 1])],
            ])
        return {"walls": out, "scale": round(self.scale, 5), "gain": round(self.gain, 5)}

    def load_dict(self, data: Optional[Dict[str, Any]], pose: Pose2D) -> None:
        self.reset(pose)
        if not data:
            return
        self.scale = float(data.get("scale", 0.0))
        self.gain = float(data.get("gain", 0.0))
        rows = data.get("walls") or []
        n = _POSE + 2 * len(rows)
        P = [[0.0] * n for _ in range(n)]
        for i in range(_POSE):
            P[i][i] = self.P[i][i]
        for j, (wid, a, d, t0, t1, hits, squared, (aa, ad, dd)) in enumerate(rows):
            w = Wall(int(wid), float(a), float(d), float(t0), float(t1), 0.0)
            w.hits, w.squared, w.views = int(hits), bool(squared), 2
            self.walls.append(w)
            k = _POSE + 2 * j
            P[k][k], P[k][k + 1], P[k + 1][k], P[k + 1][k + 1] = float(aa), float(ad), float(ad), float(dd)
            self._next_id = max(self._next_id, int(wid) + 1)
        self.P = P


def _solve_chain(diag: List[List[float]], link: List[Optional[List[float]]], rhs: List[List[float]]) -> Optional[List[List[float]]]:
    """Solve a symmetric block-tridiagonal system of 3x3 blocks."""
    from .pose_graph import _inv3, _mul3

    n = len(diag)
    inv: List[List[float]] = []
    for i in range(n):
        up = link[i]
        if up is not None:
            low = [up[0], up[3], up[6], up[1], up[4], up[7], up[2], up[5], up[8]]
            f = _mul3(low, inv[i - 1])
            g = _mul3(f, up)
            diag[i] = [a - b for a, b in zip(diag[i], g)]
            r = rhs[i - 1]
            rhs[i] = [rhs[i][q] - (f[3 * q] * r[0] + f[3 * q + 1] * r[1] + f[3 * q + 2] * r[2]) for q in range(3)]
        m = _inv3(diag[i])
        if m is None:
            return None
        inv.append(m)
    x: List[List[float]] = [[0.0, 0.0, 0.0] for _ in range(n)]
    for i in range(n - 1, -1, -1):
        r = list(rhs[i])
        if i + 1 < n and link[i + 1] is not None:
            up, y = link[i + 1], x[i + 1]
            r = [r[q] - (up[3 * q] * y[0] + up[3 * q + 1] * y[1] + up[3 * q + 2] * y[2]) for q in range(3)]
        m = inv[i]
        x[i] = [m[3 * q] * r[0] + m[3 * q + 1] * r[1] + m[3 * q + 2] * r[2] for q in range(3)]
    return x
