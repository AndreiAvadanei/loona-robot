"""SE(2) Pose-Graph Optimizer (Gauss-Newton + Levenberg-Marquardt, pure Python 3.8+ stdlib).

Corrects accumulated wheel/IMU odometry drift across loop closures and multi-session
additive mapping anchors. Uses exact analytical SE(2) error Jacobians (Grisetti et al.,
"A Tutorial on Graph-Based SLAM", IEEE ITSM 2010) and a sparse 3x3-block solve, with keyframe 0
held fixed as gauge reference.
"""
from __future__ import annotations

import heapq
import math
from typing import Dict, List, Optional, Tuple

from .models import Keyframe, Pose2D, PoseEdge, wrap_angle


def _se2_error_and_jacobians(
    pi: Pose2D, pj: Pose2D, zij: Pose2D
) -> Tuple[Tuple[float, float, float], List[List[float]], List[List[float]]]:
    """Compute SE(2) residual e_ij and analytical 3x3 Jacobians A_ij = de/dp_i, B_ij = de/dp_j.

    Residual is expressed in measurement frame zij:
      pred = pi^(-1) (+) pj
      e    = zij^(-1) (+) pred
    """
    ci = math.cos(pi.theta)
    si = math.sin(pi.theta)
    cz = math.cos(zij.theta)
    sz = math.sin(zij.theta)

    dx = pj.x - pi.x
    dy = pj.y - pi.y

    # pred in frame i
    px = ci * dx + si * dy
    py = -si * dx + ci * dy
    pth = wrap_angle(pj.theta - pi.theta)

    # error in frame zij: Rz^T * (p - z_t)
    ex_raw = px - zij.x
    ey_raw = py - zij.y
    ex = cz * ex_raw + sz * ey_raw
    ey = -sz * ex_raw + cz * ey_raw
    eth = wrap_angle(pth - zij.theta)

    # R_iz^T = Rz^T * Ri^T = R(pi.theta + zij.theta)^T
    ciz = math.cos(pi.theta + zij.theta)
    siz = math.sin(pi.theta + zij.theta)

    # d(px)/d(th_i) = -si*dx + ci*dy = py
    # d(py)/d(th_i) = -ci*dx - si*dy = -px
    # d(e_xy)/d(th_i) = Rz^T * [py, -px]^T
    dex_dthi = cz * py - sz * px
    dey_dthi = -sz * py - cz * px

    A = [
        [-ciz, -siz, dex_dthi],
        [siz, -ciz, dey_dthi],
        [0.0, 0.0, -1.0],
    ]
    B = [
        [ciz, siz, 0.0],
        [-siz, ciz, 0.0],
        [0.0, 0.0, 1.0],
    ]
    return (ex, ey, eth), A, B


def _inv3(m: List[float]) -> Optional[List[float]]:
    """Inverse of a 3x3 matrix stored row-major as 9 floats (None when singular)."""
    a, b, c, d, e, f, g, h, i = m
    c00 = e * i - f * h
    c01 = f * g - d * i
    c02 = d * h - e * g
    det = a * c00 + b * c01 + c * c02
    if not math.isfinite(det) or abs(det) < 1e-18:
        return None
    k = 1.0 / det
    return [
        c00 * k, (c * h - b * i) * k, (b * f - c * e) * k,
        c01 * k, (a * i - c * g) * k, (c * d - a * f) * k,
        c02 * k, (b * g - a * h) * k, (a * e - b * d) * k,
    ]


def _mul3(p: List[float], q: List[float]) -> List[float]:
    a, b, c, d, e, f, g, h, i = p
    j, k, l, m, n, o, r, s, t = q
    return [
        a * j + b * m + c * r, a * k + b * n + c * s, a * l + b * o + c * t,
        d * j + e * m + f * r, d * k + e * n + f * s, d * l + e * o + f * t,
        g * j + h * m + i * r, g * k + h * n + i * s, g * l + h * o + i * t,
    ]


def _solve_block_sparse(
    diag: List[List[float]], off: List[Dict[int, List[float]]], rhs: List[List[float]]
) -> Optional[List[List[float]]]:
    """Solve the symmetric 3x3-block system ``H x = b`` by minimum-degree block elimination.

    ``off[i][j]`` holds block ``H_ij`` and is present in both rows. A SLAM pose graph is a chain plus a few
    loop edges, so elimination in order of increasing degree creates almost no fill-in and the cost is
    close to linear in the number of keyframes. The dense O((3n)^3) solve this replaces took minutes for a
    whole home and held the manager lock meanwhile. Inputs are modified in place.
    """
    n = len(diag)
    heap = [(len(off[i]), i) for i in range(n)]
    heapq.heapify(heap)
    done = [False] * n
    order: List[Tuple[int, List[float], Dict[int, List[float]]]] = []

    while heap:
        deg, k = heapq.heappop(heap)
        if done[k]:
            continue
        if deg != len(off[k]):
            heapq.heappush(heap, (len(off[k]), k))
            continue
        done[k] = True
        dinv = _inv3(diag[k])
        if dinv is None:
            return None
        row = off[k]
        order.append((k, dinv, row))
        bk = rhs[k]
        nbs = list(row.items())
        for i, h_ki in nbs:
            # L = H_ik * inv(H_kk); H_ik is the transpose of H_ki
            h_ik = [h_ki[0], h_ki[3], h_ki[6], h_ki[1], h_ki[4], h_ki[7], h_ki[2], h_ki[5], h_ki[8]]
            lik = _mul3(h_ik, dinv)
            bi = rhs[i]
            bi[0] -= lik[0] * bk[0] + lik[1] * bk[1] + lik[2] * bk[2]
            bi[1] -= lik[3] * bk[0] + lik[4] * bk[1] + lik[5] * bk[2]
            bi[2] -= lik[6] * bk[0] + lik[7] * bk[1] + lik[8] * bk[2]
            off_i = off[i]
            del off_i[k]
            for j, h_kj in nbs:
                upd = _mul3(lik, h_kj)
                tgt = diag[i] if j == i else off_i.get(j)
                if tgt is None:
                    off_i[j] = [-v for v in upd]
                else:
                    for q in range(9):
                        tgt[q] -= upd[q]
        for i, _h in nbs:
            heapq.heappush(heap, (len(off[i]), i))

    x: List[List[float]] = [[0.0, 0.0, 0.0] for _ in range(n)]
    for k, dinv, row in reversed(order):
        r0, r1, r2 = rhs[k]
        for j, h in row.items():
            xj = x[j]
            r0 -= h[0] * xj[0] + h[1] * xj[1] + h[2] * xj[2]
            r1 -= h[3] * xj[0] + h[4] * xj[1] + h[5] * xj[2]
            r2 -= h[6] * xj[0] + h[7] * xj[1] + h[8] * xj[2]
        x[k] = [
            dinv[0] * r0 + dinv[1] * r1 + dinv[2] * r2,
            dinv[3] * r0 + dinv[4] * r1 + dinv[5] * r2,
            dinv[6] * r0 + dinv[7] * r1 + dinv[8] * r2,
        ]
    return x


# Edges that claim two places are the same can be wrong; odometry edges are only ever noisy.
_ROBUST_KINDS = ("loop", "reloc_anchor")


def _total_chi2(poses: Dict[int, Pose2D], edges: List[PoseEdge]) -> float:
    """Evaluate total robust objective matching the exact Huber weighting used in Gauss-Newton (P1-9)."""
    total = 0.0
    for edge in edges:
        pi = poses.get(edge.from_id)
        pj = poses.get(edge.to_id)
        if pi is None or pj is None:
            continue
        (ex, ey, eth), _, _ = _se2_error_and_jacobians(pi, pj, edge.delta)
        err2 = edge.info_xy * (ex * ex + ey * ey) + edge.info_theta * (eth * eth)
        if edge.kind in _ROBUST_KINDS and err2 > 9.0:
            # Huber loss: quadratic up to delta=3.0 (err2=9.0), linear beyond
            total += 6.0 * math.sqrt(err2) - 9.0
        else:
            total += err2
    return total


def optimize_pose_graph(
    keyframes: List[Keyframe],
    edges: List[PoseEdge],
    iterations: int = 12,
    lm_lambda: float = 1e-3,
    fixed_ids: Optional[List[int]] = None,
) -> Dict[str, float]:
    """Optimize keyframe poses in place using sparse Levenberg-Marquardt SE(2) Gauss-Newton.

    Returns diagnostics dict with ``chi2_before``, ``chi2_after``, ``iterations_run``,
    ``max_correction_m`` and ``max_correction_rad``.
    """
    nothing = {
        "chi2_before": 0.0, "chi2_after": 0.0, "iterations_run": 0, "max_correction_m": 0.0, "max_correction_rad": 0.0,
    }
    n_kf = len(keyframes)
    if n_kf < 2 or not edges:
        return nothing

    poses: Dict[int, Pose2D] = {kf.kf_id: kf.pose.copy() for kf in keyframes}
    orig_poses: Dict[int, Pose2D] = {kf.kf_id: kf.pose.copy() for kf in keyframes}

    # Pinned keyframes are removed from the system (exact gauge fix) instead of being held by a huge prior.
    pinned = {pid for pid in (fixed_ids or []) if pid in poses} or {keyframes[0].kf_id}
    free_ids = [kf.kf_id for kf in keyframes if kf.kf_id not in pinned]
    idx: Dict[int, int] = {kid: i for i, kid in enumerate(free_ids)}
    if not free_ids:
        return nothing

    chi2_before = _total_chi2(poses, edges)
    cur_chi2 = chi2_before
    lam = float(lm_lambda)
    iters_run = 0

    for _it in range(iterations):
        iters_run += 1
        n = len(free_ids)
        diag: List[List[float]] = [[0.0] * 9 for _ in range(n)]
        off: List[Dict[int, List[float]]] = [{} for _ in range(n)]
        rhs: List[List[float]] = [[0.0, 0.0, 0.0] for _ in range(n)]

        for edge in edges:
            pi = poses.get(edge.from_id)
            pj = poses.get(edge.to_id)
            if pi is None or pj is None or edge.from_id == edge.to_id:
                continue
            e, A, B = _se2_error_and_jacobians(pi, pj, edge.delta)
            wx, wt = edge.info_xy, edge.info_theta

            # Huber robust weight so one wrong loop closure cannot bend the whole map
            err2 = wx * (e[0] * e[0] + e[1] * e[1]) + wt * e[2] * e[2]
            if edge.kind in _ROBUST_KINDS and err2 > 9.0:
                scale = 3.0 / math.sqrt(err2)
                wx *= scale
                wt *= scale
            w = (wx, wx, wt)

            ii = idx.get(edge.from_id)
            jj = idx.get(edge.to_id)
            for i, J in ((ii, A), (jj, B)):
                if i is None:
                    continue
                d = diag[i]
                g = rhs[i]
                for r in range(3):
                    for c in range(3):
                        d[3 * r + c] += J[0][r] * w[0] * J[0][c] + J[1][r] * w[1] * J[1][c] + J[2][r] * w[2] * J[2][c]
                    g[r] -= J[0][r] * w[0] * e[0] + J[1][r] * w[1] * e[1] + J[2][r] * w[2] * e[2]
            if ii is not None and jj is not None:
                blk = [
                    A[0][r] * w[0] * B[0][c] + A[1][r] * w[1] * B[1][c] + A[2][r] * w[2] * B[2][c]
                    for r in range(3)
                    for c in range(3)
                ]
                cur = off[ii].get(jj)
                if cur is None:
                    off[ii][jj] = blk
                    off[jj][ii] = [blk[0], blk[3], blk[6], blk[1], blk[4], blk[7], blk[2], blk[5], blk[8]]
                else:
                    other = off[jj][ii]
                    for r in range(3):
                        for c in range(3):
                            cur[3 * r + c] += blk[3 * r + c]
                            other[3 * c + r] += blk[3 * r + c]

        for d in diag:
            for q in (0, 4, 8):
                d[q] += lam * max(1.0, d[q]) + 1e-6

        delta = _solve_block_sparse(diag, off, rhs)
        if delta is None or not all(math.isfinite(v) for d in delta for v in d):
            lam = min(1e4, lam * 5.0)
            continue

        # Evaluate candidate update
        cand_poses: Dict[int, Pose2D] = {pid: poses[pid] for pid in pinned}
        max_step = 0.0
        for kid, (dx, dy, dth) in zip(free_ids, delta):
            max_step = max(max_step, math.hypot(dx, dy) + abs(dth))
            p = poses[kid]
            cand_poses[kid] = Pose2D(x=p.x + dx, y=p.y + dy, theta=wrap_angle(p.theta + dth))

        cand_chi2 = _total_chi2(cand_poses, edges)
        if cand_chi2 <= cur_chi2 + 1e-9:
            poses = cand_poses
            improvement = cur_chi2 - cand_chi2
            cur_chi2 = cand_chi2
            lam = max(1e-6, lam * 0.4)
            if max_step < 1e-4 or improvement < 1e-6:
                break
        else:
            lam = min(1e4, lam * 5.0)

    # Write back optimized poses
    max_corr = 0.0
    max_rot = 0.0
    for kf in keyframes:
        new_p = poses[kf.kf_id]
        old_p = orig_poses[kf.kf_id]
        max_corr = max(max_corr, new_p.distance_to(old_p))
        max_rot = max(max_rot, abs(wrap_angle(new_p.theta - old_p.theta)))
        kf.pose = new_p

    return {
        "chi2_before": round(chi2_before, 4),
        "chi2_after": round(cur_chi2, 4),
        "iterations_run": iters_run,
        "max_correction_m": round(max_corr, 4),
        "max_correction_rad": round(max_rot, 5),
    }
