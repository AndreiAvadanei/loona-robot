"""Small cartoon sound effects, all computed (no samples)."""
from __future__ import annotations

import numpy as np
from scipy.signal import butter, sosfilt

FS = 16000


def _t(d: float) -> np.ndarray:
    return np.arange(int(d * FS)) / FS


def _noise(n: int, seed: int = 0) -> np.ndarray:
    return np.random.default_rng(seed).standard_normal(n)


def _bp(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    return sosfilt(butter(2, [lo, min(hi, 7900)], "bp", fs=FS, output="sos"), x)


def _fade(x: np.ndarray, a: float = .004, r: float = .02) -> np.ndarray:
    n, m = max(1, int(a * FS)), max(1, int(r * FS))
    x = x.copy()
    x[:n] *= np.linspace(0, 1, n)
    x[-m:] *= np.linspace(1, 0, m)
    return x


def tone(f, d: float, harm=(1, .4, .2), decay: float = 0.0) -> np.ndarray:
    """f: number or a curve (list of Hz spread over the duration)."""
    t = _t(d)
    fr = np.full(len(t), float(f)) if np.isscalar(f) else np.interp(np.linspace(0, 1, len(t)), np.linspace(0, 1, len(f)), f)
    ph = 2 * np.pi * np.cumsum(fr) / FS
    y = sum(a * np.sin(ph * (k + 1)) for k, a in enumerate(harm)) / sum(harm)
    return _fade(y * (np.exp(-t * decay) if decay else 1))


def pop(f: float = 500) -> np.ndarray:
    t = _t(.07)
    return _fade(np.sin(2 * np.pi * np.cumsum(f * (1 + 2.2 * t / .07)) / FS) * np.exp(-t * 45), .001, .01)


def boing(d: float = .7, f: float = 170) -> np.ndarray:
    t = _t(d)
    fr = f * (1 + .55 * np.sin(2 * np.pi * (11 - 5 * t) * t) * np.exp(-t * 3)) * (1 + .5 * t)
    ph = 2 * np.pi * np.cumsum(fr) / FS
    return _fade((np.sin(ph) + .6 * np.sin(2 * ph) + .4 * np.sin(3 * ph)) * np.exp(-t * 4.5) * .6)


def slide(up: bool = True, d: float = .8) -> np.ndarray:
    f = np.geomspace(420, 1700, 40)
    t = _t(d)
    vib = 1 + .012 * np.sin(2 * np.pi * 7 * np.linspace(0, d, 40))
    return tone((f if up else f[::-1]) * vib, d, (1, .12, .05)) * .7 * np.clip(t / .03, 0, 1)


def thud(f: float = 90, d: float = .28) -> np.ndarray:
    t = _t(d)
    return _fade(np.sin(2 * np.pi * np.cumsum(f * (1 + 1.6 * np.exp(-t * 40))) / FS) * np.exp(-t * 14) + .25 * _bp(_noise(len(t), 3), 200, 1500) * np.exp(-t * 45), .001)


def rubble(d: float = 1.2, seed: int = 1) -> np.ndarray:
    r = np.random.default_rng(seed)
    x = np.zeros(int((d + .4) * FS))
    for _ in range(int(22 * d)):
        at = d * r.beta(1.2, 2.2)
        y = thud(r.uniform(90, 330), r.uniform(.08, .25)) * r.uniform(.25, .9)
        i = int(at * FS)
        x[i:i + len(y)] += y[:len(x) - i]
    return _fade(x * .7)


def shatter(d: float = .9, seed: int = 2) -> np.ndarray:
    r = np.random.default_rng(seed)
    t = _t(d)
    x = _bp(_noise(len(t), seed), 2500, 7500) * np.exp(-t * 16) * .8
    for _ in range(26):
        at, f = d * r.beta(1, 3), r.uniform(2200, 6800)
        i = int(at * FS)
        u = t[:len(t) - i]
        x[i:] += np.sin(2 * np.pi * f * u) * np.exp(-u * r.uniform(18, 60)) * r.uniform(.1, .35)
    return _fade(x * .7, .001)


def whoosh(d: float = .5, seed: int = 4) -> np.ndarray:
    t = _t(d)
    return _bp(_noise(len(t), seed), 500, 3500) * np.sin(np.pi * t / d) ** 2 * .5


def tick(f: float = 1800) -> np.ndarray:
    t = _t(.03)
    return _fade(np.sin(2 * np.pi * f * t) * np.exp(-t * 160), .0005, .005) * .6


def clap(seed: int = 0) -> np.ndarray:
    t = _t(.12)
    e = np.exp(-t * 55) + .7 * np.exp(-np.clip(t - .011, 0, None) * 45) * (t > .011)
    return _fade(_bp(_noise(len(t), seed), 900, 3800) * e * .55, .0005)


def shaker(seed: int = 0) -> np.ndarray:
    t = _t(.07)
    return _bp(_noise(len(t), seed), 3800, 7800) * np.sin(np.pi * t / .07) ** 2 * .45


def engine(rpm, d: float, seed: int = 5) -> np.ndarray:
    """rpm: curve of firing frequency in Hz."""
    t = _t(d)
    f = np.interp(np.linspace(0, 1, len(t)), np.linspace(0, 1, len(rpm)), rpm)
    ph = 2 * np.pi * np.cumsum(f) / FS
    saw = sum(np.sin(k * ph + .3 * k) / k ** .7 for k in range(1, 14))
    y = np.tanh(saw * (1 + .25 * np.sin(ph / 2)) * .7) + .12 * _noise(len(t), seed)
    return _fade(_bp(y, 90, 3200) * .55, .05, .08)


def squeal(d: float = .7) -> np.ndarray:
    t = _t(d)
    f = 1150 + 60 * np.sin(2 * np.pi * 23 * t) - 250 * t / d
    ph = 2 * np.pi * np.cumsum(f) / FS
    return _fade((np.sin(ph) + .5 * np.sin(2.02 * ph) + .15 * _noise(len(t), 6)) * .35, .03, .12)


def horn(d: float = .3, f=(415, 523)) -> np.ndarray:
    return sum(tone(q, d, (1, .8, .6, .4, .25)) for q in f) * .4


def chuff(k: float = 1.0, seed: int = 0) -> np.ndarray:
    t = _t(.2)
    return _fade(_bp(_noise(len(t), seed), 300, 2300 * k) * np.exp(-t * 17) * .9, .008)


def train_whistle(d: float = .9) -> np.ndarray:
    t = _t(d)
    y = sum(np.sin(2 * np.pi * f * t * (1 - .012 * np.exp(-t * 9))) for f in (466, 554, 698)) / 3
    return _fade((y + .1 * _bp(_noise(len(t), 8), 800, 3000)) * .8, .05, .15)


def rocket(d: float, seed: int = 9) -> np.ndarray:
    t = _t(d)
    e = np.interp(t / d, [0, .08, .5, 1], [0, 1, .8, 0])
    return (_bp(_noise(len(t), seed), 60, 900) * 1.1 + _bp(_noise(len(t), seed + 1), 900, 4500) * .3) * e * .8


def siren(d: float, lo: float = 440, hi: float = 587, half: float = .5) -> np.ndarray:
    t = _t(d)
    f = np.where((t // half) % 2 == 0, hi, lo)
    f = np.convolve(np.r_[np.full(80, f[0]), f, np.full(80, f[-1])], np.ones(161) / 161, "valid")[:len(t)]
    ph = 2 * np.pi * np.cumsum(f) / FS
    return _fade(np.tanh(sum(np.sin(k * ph) / k for k in (1, 2, 3, 5)) * 1.2) * .5, .02, .1)


def beeps(seed: int, d: float = .5) -> np.ndarray:
    r = np.random.default_rng(seed)
    out = []
    while sum(map(len, out)) < d * FS:
        n = int(r.choice([400, 700, 1100, 1600]))
        t = np.arange(n) / FS
        out.append(_fade(np.sign(np.sin(2 * np.pi * r.choice([220, 330, 523, 880, 1320, 1760]) * t)) * .28, .002, .004))
    return np.concatenate(out)[:int(d * FS)]


def dice_roll(d: float = 1.3, seed: int = 0) -> np.ndarray:
    r = np.random.default_rng(seed)
    x = np.zeros(int((d + .15) * FS))
    at, gap = 0.0, .045
    while at < d:
        y = _bp(_noise(900, int(at * 1e4)), 900, 4200) * np.exp(-_t(900 / FS) * 90) * r.uniform(.5, 1) * .9
        i = int(at * FS)
        x[i:i + len(y)] += y[:len(x) - i]
        gap *= r.uniform(1.02, 1.16)
        at += gap
    return x


def drumroll(d: float) -> np.ndarray:
    x = np.zeros(int((d + .2) * FS))
    n = int(d / .043)
    for k in range(n):
        y = _bp(_noise(1300, k), 180, 3800) * np.exp(-_t(1300 / FS) * 38) * (.3 + .6 * k / n)
        i = int(k * .043 * FS)
        x[i:i + len(y)] += y[:len(x) - i]
    return x * .55


def bell(f: float = 1050, d: float = 1.4) -> np.ndarray:
    t = _t(d)
    return _fade(sum(a * np.sin(2 * np.pi * f * r * t) * np.exp(-t * q) for r, a, q in ((1, 1, 3), (2.0, .6, 5), (2.76, .5, 8), (5.4, .25, 14))) * .35, .001)


def inflate(d: float = 1.0, seed: int = 11) -> np.ndarray:
    t = _t(d)
    n = _noise(len(t), seed)
    f = 700 + 1500 * t / d
    carrier = np.sin(2 * np.pi * np.cumsum(f) / FS)
    return _fade((_bp(n, 600, 5000) * .35 + _bp(n * carrier, 500, 6000) * .3) * np.sin(np.pi * np.clip(t / d, 0, 1)) ** .5, .03, .06)


def raspberry(d: float = .8, f0: float = 95, seed: int = 12) -> np.ndarray:
    t = _t(d)
    r = np.random.default_rng(seed)
    j = np.interp(t, np.linspace(0, d, 30), r.uniform(.8, 1.25, 30))
    ph = 2 * np.pi * np.cumsum(f0 * j * (1 - .3 * t / d)) / FS
    y = np.clip(np.sin(ph), 0, 1) ** 4 * (1 + .6 * _noise(len(t), seed))
    return _fade(_bp(y, 120, 2600) * 1.2, .01, .08)


def snore(d_in: float = 1.1, d_out: float = 1.2, seed: int = 13, whistle: bool = True) -> np.ndarray:
    t = _t(d_in)
    am = np.clip(np.sin(2 * np.pi * np.cumsum(29 + 9 * t / d_in) / FS), -.1, 1) ** 2
    n = _noise(len(t), seed)
    a = (_bp(n, 180, 900) * 1.5 + _bp(n, 1200, 2600) * .5) * am * np.sin(np.pi * t / d_in) ** .7
    u = _t(d_out)
    b = _bp(_noise(len(u), seed + 1), 900, 3500) * .16 * np.sin(np.pi * u / d_out)
    if whistle:
        b += tone(np.r_[np.geomspace(700, 1250, 12), np.geomspace(1250, 620, 20)], d_out, (1, .1)) * .3 * np.sin(np.pi * u / d_out) ** .6
    return np.r_[_fade(a), np.zeros(int(.12 * FS)), b]
