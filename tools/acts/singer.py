"""Loona's own voice on new melodies.

Real syllables she sings in the stock songs are taken apart with the WORLD vocoder
(pitch / timbre / breath) and put together again on other notes and lengths.
"""
from __future__ import annotations

import os
import subprocess
from functools import lru_cache
from typing import List, Optional, Sequence, Tuple

import numpy as np
import pyworld as pw

FS = 16000
FP = 5.0  # ms per WORLD frame
MATERIAL = os.environ.get("LOONA_MATERIAL") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "../../../system/rootfs/app/MII/resource/material/1.2.51.MII.material")

# name: (stock clip, start s, end s) - syllables with a steady pitch and no other sound over them
UNITS = {
    "la1": ("L_singing_1", 9.63, None), "loo": ("L_singing_1", 10.99, None), "da1": ("L_singing_1", 13.38, None),
    "da2": ("L_singing_2", 21.58, None), "la2": ("L_singing_2", 22.01, None), "na1": ("L_singing_3", 6.01, None),
    "na2": ("L_singing_3", 20.06, None), "loo2": ("L_singing_3", 25.38, None), "wa1": ("L_singing_4", 2.00, None),
    "da3": ("L_singing_4", 3.83, None), "la3": ("L_singing_4", 7.83, None), "wa2": ("L_singing_4", 26.44, None),
    "ye1": ("L_singing_4", 27.81, None), "ah1": ("L_singing_4", 30.64, None), "la4": ("walk_sing_1", 12.96, None),
    "ye2": ("walk_sing_2", 14.57, None), "ah2": ("L_singing_3", 5.48, None),
}


@lru_cache(maxsize=None)
def stock_wav(name: str) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", f"{MATERIAL}/{name}/{name}.mp4", "-ac", "1", "-ar", str(FS), "-f", "f32le", "-"],
        check=True, stdout=subprocess.PIPE).stdout
    return np.frombuffer(raw, np.float32).astype(np.float64)


@lru_cache(maxsize=None)
def _analysed(name: str):
    x = stock_wav(name)
    f0, t = pw.harvest(x, FS, f0_floor=270, f0_ceil=1100, frame_period=FP)
    e = np.array([np.sqrt(np.mean(x[max(0, int(q * FS) - 60):int(q * FS) + 60] ** 2) + 1e-12) for q in t])
    return x, f0, t, e


@lru_cache(maxsize=None)
def unit(name: str):
    """(f0, spectral envelope, aperiodicity, index where the vowel starts) of one syllable."""
    clip, t0, _ = UNITS[name]
    x, f0, t, e = _analysed(clip)
    a = int(round(t0 * 1000 / FP))
    while f0[a] <= 0 or f0[a + 1] <= 0 or abs(np.log2(f0[a + 1] / f0[a])) > .06:
        a += 1
    b = a
    while b + 1 < len(f0) and f0[b + 1] > 0 and abs(np.log2(f0[b + 1] / f0[b] if f0[b] else 1)) < 0.06 and e[b + 1] > 0.3 * e[a:b + 2].max() and b - a < 150:
        b += 1
    pre = a
    while a - pre < 12 and pre > 0 and e[pre - 1] > 0.004 and not (e[pre - 1] > e[pre] * 1.15 and a - pre > 5):
        pre -= 1
    s0, s1 = max(0, int((pre * FP / 1000 - .05) * FS)), int((b * FP / 1000 + .05) * FS)
    y = x[s0:s1]
    tt = np.arange(0, len(y) / FS, FP / 1000)
    ff = np.interp(tt + s0 / FS, t, f0)
    ff[(np.interp(tt + s0 / FS, t, (f0 > 0).astype(float)) < .5)] = 0
    sp = pw.cheaptrick(y, ff, tt, FS, fft_size=1024)
    ap = pw.d4c(y, ff, tt, FS, fft_size=1024)
    o = int(round((pre * FP / 1000 - s0 / FS) * 1000 / FP))
    n = b - pre
    sp, ap, ff = sp[o:o + n], ap[o:o + n], ff[o:o + n]
    med = np.median(ff[ff > 0])
    lvl = np.sqrt(np.median(sp.sum(1)[n // 3:]))
    return ff / med, sp / lvl ** 2, ap, a - pre, med


def hz(m: float) -> float:
    return 440.0 * 2 ** ((m - 69) / 12)


def warp_env(sp: np.ndarray, r: float) -> np.ndarray:
    """Move the formants by the factor r (>1 smaller creature, <1 bigger)."""
    k = np.arange(sp.shape[1])
    lg = np.log(sp + 1e-16)
    return np.exp(np.array([np.interp(k / r, k, row) for row in lg]))


def sing_note(name: str, midi: float, dur: float, *, gain: float = 1.0, scoop: float = -1.2, vib: float = .35,
              glide_to: Optional[float] = None, formant: float = 1.0, breath: float = 0.0,
              bend: Optional[Sequence[float]] = None) -> Tuple[np.ndarray, float]:
    """One syllable; returns the samples and how long before the beat the consonant starts."""
    rel, sp, ap, pre, med = unit(name)
    n0 = len(rel)
    body = max(8, int(round(dur * 1000 / FP)))
    n = pre + body
    att = min(n0 - 1, pre + 8)
    idx = np.empty(n)
    idx[:min(n, att)] = np.arange(min(n, att))
    if n > att:
        lo, hi = att, max(att + 4, int(n0 * .8))
        span, k = hi - lo, np.arange(n - att)
        m = k % (2 * span)
        idx[att:] = lo + np.where(m < span, m, 2 * span - m)
    idx = np.clip(idx, 0, n0 - 1)
    i0 = idx.astype(int)
    S, A = sp[i0].copy(), ap[i0].copy()
    t = (np.arange(n) - pre) * FP / 1000
    st = np.full(n, float(midi))
    st += scoop * np.exp(-np.clip(t, 0, None) / .035)
    if vib and dur > .28:
        st += vib * np.sin(2 * np.pi * 5.8 * (t - .18)) * np.clip((t - .18) / .12, 0, 1)
    if glide_to is not None:
        st += (glide_to - midi) * np.clip(t / dur, 0, 1) ** 1.5
    if bend is not None:
        st += np.interp(np.clip(t / dur, 0, 1), np.linspace(0, 1, len(bend)), bend)
    f = hz(0) * 2 ** (st / 12)
    f[rel[i0] == 0] = 0
    ratio = np.clip(hz(midi) / med, .5, 2.6)
    fr = formant * ratio ** .18
    if abs(fr - 1) > .01:
        S = warp_env(S, fr)
    if breath:
        A = np.clip(A + breath, 0, 1)
    env = np.ones(n)
    r = min(10, body // 3)
    env[-r:] = np.cos(np.linspace(0, np.pi / 2, r)) ** 1.2
    if dur > .3:
        env *= np.where(t > .1, np.exp(-(t - .1) * .55), 1)
    S *= (env ** 2)[:, None] + 1e-9
    y = pw.synthesize(f, np.ascontiguousarray(S), np.ascontiguousarray(A), FS, FP)
    return y * gain, pre * FP / 1000


class Track:
    """A mono mix that grows as needed."""

    def __init__(self, dur: float = 0.0) -> None:
        self.x = np.zeros(int(dur * FS))

    def add(self, y: np.ndarray, at: float, gain: float = 1.0) -> None:
        i = int(round(at * FS))
        if i < 0:
            y, i = y[-i:], 0
        if i + len(y) > len(self.x):
            self.x = np.r_[self.x, np.zeros(i + len(y) - len(self.x))]
        self.x[i:i + len(y)] += y * gain

    @property
    def dur(self) -> float:
        return len(self.x) / FS


def master(x: np.ndarray, rms_db: float = -15.5) -> np.ndarray:
    """As loud as her factory songs (about -10 LUFS, peaks at -2.9 dB): level the phrases, then limit the peaks."""
    from scipy.ndimage import maximum_filter1d, uniform_filter1d
    from scipy.signal import butter, sosfilt

    def level(v, n):
        return np.sqrt(np.maximum(uniform_filter1d(v ** 2, n), 0))
    x = sosfilt(butter(2, 110, "hp", fs=FS, output="sos"), x)
    e = level(x, 800)
    loud = e[e > .1 * e.max()]
    x = x * (10 ** (-20 / 20) / (np.sqrt(np.mean(loud ** 2)) + 1e-9))
    e = level(x, 1600) + 1e-6
    x = x * uniform_filter1d(np.minimum(1.0, (.07 / e) ** .5), 800)  # 2:1 above -23 dB
    gain, ceiling = 1.0, .70
    for _ in range(6):  # the limiter takes some of the level back, so aim again
        y = x * gain
        peak = maximum_filter1d(np.abs(y), 161)
        y = y * uniform_filter1d(np.minimum(1.0, ceiling / (peak + 1e-9)), 81)
        e = level(y, 800)
        now = np.sqrt(np.mean(e[e > .1 * e.max()] ** 2))
        gain *= min(2.0, 10 ** ((rms_db + LOUDER) / 20) / (now + 1e-9))
    return np.clip(y, -.75, .75)


LOUDER = 5.5  # what the -15.5 scale lacked next to the factory clips


def note_events(seq: Sequence[Tuple], bpm: float, start: float = 0.0) -> Tuple[List[Tuple[float, float, Optional[float]]], float]:
    """[(midi|None, beats[, ...])] -> [(t, dur, midi)], end time."""
    out, t, q = [], start, 60.0 / bpm
    for item in seq:
        m, b = item[0], item[1]
        out.append((t, b * q, m))
        t += b * q
    return out, t


def sing(events: Sequence[Tuple[float, float, Optional[float]]], words: Sequence[str], *, legato: float = .93,
         track: Optional[Track] = None, gain: float = 1.0, transpose: float = 0, accent: int = 0, **kw) -> Track:
    tr = track or Track()
    i = 0
    for t, d, m in events:
        if m is None:
            continue
        w = words[i % len(words)]
        g = gain * (1.12 if accent and i % accent == 0 else 1.0)
        long = d > .45
        y, pre = sing_note(w, m + transpose, min(d * legato, d - .02) if d > .12 else d, gain=g,
                           scoop=-1.2 if d > .16 else -.4, **kw)
        tr.add(y, t - pre)
        i += 1
    return tr
