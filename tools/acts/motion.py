"""100 Hz motion script (.txt) of a stock clip: ear lights, wheels, waist (head pitch and roll), ears.

The robot's own scripts never leave these speeds behind, so neither do ours (see check()).
Wheel moves are given as "turn N degrees" / "drive N mm": each has a smooth start and stop.
"""
from __future__ import annotations

from typing import Callable, List, Optional, Tuple

import numpy as np

HZ = 100
WAIST_UP, EAR_L0, EAR_R0 = 750, 1900, 1600


def _curve(keys: List[Tuple[float, float, Optional[float]]], n: int) -> np.ndarray:
    """keys: (time, value, seconds the move takes or None = since the previous key)."""
    keys = sorted(keys, key=lambda k: k[0])
    out = np.full(n, float(keys[0][1]))
    t = np.arange(n) / HZ
    prev_t, prev_v = keys[0][0], float(keys[0][1])
    for at, v, tr in keys[1:]:
        t0 = prev_t if tr is None else max(prev_t, at - tr)
        k = np.clip((t - t0) / max(at - t0, .01), 0, 1)
        k = k * k * (3 - 2 * k)
        out = np.where(t >= t0, prev_v + (v - prev_v) * k, out)
        prev_t, prev_v = at, float(v)
    return out


def _soft(x: np.ndarray, rate: float) -> np.ndarray:
    """The same curve at a speed the servo can follow."""
    y = x.copy()
    for i in range(1, len(y)):
        y[i] = y[i - 1] + min(rate, max(-rate, y[i] - y[i - 1]))
    y = np.convolve(np.pad(y, 3, "edge"), np.ones(7) / 7, "valid")
    return y


class Motion:
    def __init__(self) -> None:
        self.w = [(0., WAIST_UP, None)]
        self.r = [(0., 0., None)]
        self.l = [(0., EAR_L0, None)]
        self.e = [(0., EAR_R0, None)]
        self.wheel: List[Tuple[float, float, float, float]] = []
        self.led: Callable[[float], Tuple[float, float]] = lambda t: (100, 100)
        self.add_w: List[Callable] = []

    def head(self, t: float, waist: float, tr: Optional[float] = .25) -> "Motion":
        self.w.append((t, waist, tr))
        return self

    def roll(self, t: float, v: float, tr: Optional[float] = .25) -> "Motion":
        """v = half the difference between the two waist servos; + leans to her left"""
        self.r.append((t, v, tr))
        return self

    def ears(self, t: float, left: float, right: Optional[float] = None, tr: Optional[float] = .2) -> "Motion":
        self.l.append((t, left, tr))
        self.e.append((t, left if right is None else right, tr))
        return self

    def turn(self, t0: float, t1: float, deg: float) -> "Motion":
        self.wheel.append((t0, t1, 0., deg))
        return self

    def drive(self, t0: float, t1: float, mm: float) -> "Motion":
        self.wheel.append((t0, t1, mm, 0.))
        return self

    def shake(self, t0: float, t1: float, amp: float = 25., hz: float = 7.) -> "Motion":
        self.add_w.append(lambda t: np.where((t >= t0) & (t < t1), amp * np.sin(2 * np.pi * hz * (t - t0)) * np.clip((t - t0) / .1, 0, 1) * np.clip((t1 - t) / .1, 0, 1), 0))
        return self

    def wiggle(self, t0: float, t1: float, deg: float = 8., period: float = .3) -> "Motion":
        """Left-right shimmy on the spot, ends where it began."""
        n = 2 * max(1, int((t1 - t0) / period / 2))
        q = (t1 - t0) / n
        self.turn(t0, t0 + q / 2, deg)
        for i in range(n - 1):
            self.turn(t0 + q * (i + .5), t0 + q * (i + 1.5), -2 * deg if i % 2 == 0 else 2 * deg)
        self.turn(t1 - q / 2, t1, deg)
        return self

    def build(self, dur: float) -> np.ndarray:
        n = int(round(dur * HZ))
        t = np.arange(n) / HZ
        end = dur - .06
        for lst, v in ((self.w, WAIST_UP), (self.r, 0), (self.l, EAR_L0), (self.e, EAR_R0)):
            lst.append((end, v, .55))
        w, r, l, e = (_curve(q, n) for q in (self.w, self.r, self.l, self.e))
        w, r, l, e = _soft(w, 36), _soft(r, 24), _soft(l, 92), _soft(e, 92)
        for f in self.add_w:
            w = w + f(t)
        wl, wr = np.clip(w + r, 90, 1070), np.clip(w - r, 90, 1070)
        vl, vr = np.zeros(n), np.zeros(n)
        yaw = np.zeros(n)
        for t0, t1, mm, deg in self.wheel:
            i0, i1 = int(round(t0 * HZ)), min(n - 6, int(round(t1 * HZ)))
            if i1 - i0 < 3:
                continue
            k = i1 - i0
            edge = max(k / 2 if k <= 90 else 32, 1)  # long moves: soft start, steady speed, soft stop
            j = np.arange(k) + .5
            p = np.sin(np.pi / 2 * np.clip(np.minimum(j, k - j) / edge, 0, 1)) ** 2
            p /= p.sum()
            fwd, rot = p * mm * HZ, p * deg * 277.8 / 2
            vl[i0:i1] += fwd - rot
            vr[i0:i1] += fwd + rot
        vl, vr = np.rint(vl), np.rint(vr)
        yaw = np.cumsum(vr - vl) / 277.8
        led = np.array([self.led(q) for q in t])
        m = (wl + wr) / 2
        out = np.zeros((n, 13), int)
        out[:, 0:2] = np.clip(np.rint(led), 0, 100)
        out[:, 2], out[:, 3] = vl, vr
        out[:, 4], out[:, 5] = np.rint(wl), np.rint(wr)
        out[:, 6], out[:, 7] = np.rint(np.clip(l, 350, 2750)), np.rint(np.clip(e, 350, 2750))
        out[:, 8] = 1
        out[:, 9] = np.rint(yaw)
        out[:, 10] = np.rint(1600 - m)
        out[:, 12] = np.rint(np.abs(700 - m))
        out[-1] = [100, 100, 0, 0, 0, 0, 0, 0, 99, 0, 0, 0, 0]
        return out


def check(a: np.ndarray) -> List[str]:
    """What this script asks of the motors beyond the stock clips, as readable complaints."""
    bad = []
    b = a[:-1]
    for name, cols, frame, tenth in (("waist", (4, 5), 60, 400), ("ear", (6, 7), 180, 1000), ("wheel", (2, 3), 165, 9999)):
        for c in cols:
            d1, d10 = np.abs(np.diff(b[:, c])).max(), np.abs(b[10:, c] - b[:-10, c]).max()
            if d1 > frame or d10 > tenth:
                bad.append(f"{name}{c}: {d1}/frame (max {frame}), {d10}/100ms (max {tenth}) at {np.abs(np.diff(b[:, c])).argmax() / HZ}s")
    if np.abs(b[:, 2:4]).max() > 700:
        bad.append(f"wheel speed {np.abs(b[:, 2:4]).max()}")
    yaw = np.cumsum(b[:, 3] - b[:, 2]) / 277.8
    v = (b[:, 2] + b[:, 3]) / 2 / HZ
    x, y = np.cumsum(v * np.cos(np.radians(yaw))), np.cumsum(v * np.sin(np.radians(yaw)))
    far, end = np.hypot(x, y).max(), np.hypot(x[-1], y[-1])
    if far > 160 or end > 15:
        bad.append(f"drifts: {far:.0f} mm away, ends {end:.0f} mm off")
    e = (yaw[-1] + 180) % 360 - 180
    if abs(e) > 6:
        bad.append(f"ends turned {e:.0f} deg")
    return bad


def text(a: np.ndarray) -> str:
    return "\n".join(" ".join(map(str, r)) + " " for r in a.tolist()) + "\n"
