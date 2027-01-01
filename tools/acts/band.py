"""The small orchestra behind the dance songs: bass, drums, organ, guitar, all computed."""
from __future__ import annotations

from typing import List, Optional, Sequence

import numpy as np
from scipy.ndimage import maximum_filter1d, uniform_filter1d

import foley as fx
import singer as sg
from acts_songs import Song
from singer import hz

SAW, SQUARE, ORGAN = tuple(1 / k for k in range(1, 11)), (1, 0, .33, 0, .2, 0, .14), (1, .7, .15, .5, 0, .3)


def snare(seed: int = 0) -> np.ndarray:
    t = fx._t(.16)
    return fx._fade((fx._bp(fx._noise(len(t), seed), 700, 6500) * .8 + np.sin(2 * np.pi * 190 * t) * .5) * np.exp(-t * 26), .001)


def hat(seed: int = 0, d: float = .05) -> np.ndarray:
    t = fx._t(d)
    return fx._fade(fx._bp(fx._noise(len(t), seed), 5000, 7800) * np.exp(-t * 60), .001, .01) * .7


def cowbell(f: float = 560) -> np.ndarray:
    return fx.tone(f, .16, SQUARE, 18) * .5 + fx.tone(f * 1.5, .16, SQUARE, 22) * .4


def guitar(midi: float, d: float, mute: bool = False) -> np.ndarray:
    """A distorted power chord."""
    t = fx._t(d)
    x = sum(fx.tone(hz(midi + k), d, SAW) for k in (0, 7, 12.05))
    x = np.tanh(x * 5 * np.exp(-t * (16 if mute else 1.2)))
    return fx._fade(fx._bp(x, 110, 3000) * .5, .003, .03)


def lead(midi: float, d: float, harm=SQUARE, vib: float = .25) -> np.ndarray:
    n = max(8, int(d * 80))
    q = np.linspace(0, d, n)
    return fx.tone(hz(midi) * 2 ** (vib * np.sin(2 * np.pi * 6 * q) * np.clip(q / .25, 0, 1) / 12), d, harm) * .5


class BandSong(Song):
    def __init__(self, name: str, seed: int = 0) -> None:
        super().__init__(name, seed)
        self.chords: List = []
        self.backing = sg.Track(1)

    def play(self, y: np.ndarray, at: float, gain: float = 1.0) -> None:
        self.backing.add(y, at, gain * .34)

    def finish(self, dur: float) -> "BandSong":
        """The orchestra steps back while she sings: in the range her speaker can play, her voice stays 6 dB above it."""
        n = int(dur * sg.FS)
        fit = lambda x: np.r_[x, np.zeros(max(0, n - len(x)))][:n]
        band, voice = fit(self.backing.x), fit(self.voice.x)
        level = lambda x: np.sqrt(np.maximum(uniform_filter1d(fx._bp(x, 350, 5000) ** 2, int(.3 * sg.FS)), 0))
        v = maximum_filter1d(level(voice), int(.8 * sg.FS))
        g = np.where(v > .1 * v.max(), np.clip(v / 2 / (level(band) + 1e-6), .15, 1), 1.0)
        self.fx.add(band * uniform_filter1d(g, int(.25 * sg.FS)), 0)
        return super().finish(dur)

    def harmony(self, t0: float, bar: float, bars: int) -> List[int]:
        """The common chord that fits what she sings in each bar, from the notes she uses in this stretch."""
        def sung(a, b):
            w = np.zeros(12)
            for t, d, m in self.notes:
                o = min(b, t + d) - max(a, t)
                if o > .01:
                    w[int(round(m)) % 12] += o * (1.4 if abs((t - t0) / (bar / 2) - round((t - t0) / (bar / 2))) < .06 else 1)
            return w
        everything = sung(t0, t0 + bar * bars)
        scale = everything > .02 * everything.sum()
        out: List[int] = []
        for k in range(bars):
            w, best = sung(t0 + k * bar, t0 + (k + 1) * bar), (-9.0, 48)
            if w.sum() < .1 * bar and out:
                out.append(out[-1])
                continue
            for r in range(12):
                for third in (4, 3):
                    tones = [(r + i) % 12 for i in (0, third, 7)]
                    fit = w[tones].sum() / (w.sum() + 1e-9) + .12 * w[r] / (w.sum() + 1e-9) + .06 * scale[tones].sum()
                    root = 40 + (r - 40) % 12
                    if out and abs(out[-1]) == root:
                        fit += .03
                    if fit > best[0]:
                        best = (fit, root if third == 4 else -root)
            out.append(best[1])
        return out

    def band(self, t0: float, bpm: float, bars: float, roots: Optional[Sequence[int]], style: str, gain: float = 1.0) -> None:
        """roots: one MIDI note a bar (negative = minor chord), None = whatever suits her tune, which must come first.

        A bar has 4 beats, 3 in a waltz."""
        q, s, seed = 60 / bpm, self.play, 0
        n = 3 if style == "waltz" else 4
        roots = roots or self.harmony(t0, n * q, int(np.ceil(bars)))
        self.chords += [(t0 + b * n * q, n * q, roots[b % len(roots)]) for b in range(int(np.ceil(bars)))]
        for b in range(int(np.ceil(bars))):
            r = roots[b % len(roots)]
            root, chord = abs(r), (0, 3, 7) if r < 0 else (0, 4, 7)
            t, seed = t0 + b * n * q, seed + 31
            beats = [k for k in range(n) if b * n + k < bars * n - .01]

            def bass(k, d, st=0, harm=SAW, g=.62):
                s(fx.tone(hz(root + st), d * q, harm, 5) * g, t + k * q, gain)

            def stab(k, d, harm=SQUARE, g=.17, up=12):
                for c in chord:
                    s(fx.tone(hz(root + up + c), d * q, harm, 6) * g, t + k * q, gain)
            for k in beats:
                if style in ("euro", "disco", "techno"):
                    s(fx.thud(88, .2), t + k * q, 1.0 * gain)
                    if k % 2:
                        s(fx.clap(seed + k), t + k * q, .75 * gain)
                    s(hat(seed + k, .09), t + (k + .5) * q, .8 * gain)
                    if style == "disco":
                        s(hat(seed + k + 5), t + k * q, .5 * gain)
                        bass(k, .42)
                        bass(k + .5, .42, 12)
                        if k % 2 == 0:
                            stab(k + .5, .3)
                    elif style == "techno":
                        for j in (.25, .5, .75):
                            bass(k + j, .22, 12 if j == .5 and k % 2 else 0, g=.55)
                    else:
                        bass(k + .5, .45)
                        stab(k + .5, .25)
                elif style == "gallop":
                    s(fx.thud(80, .22), t + k * q, 1.1 * gain)
                    if k % 2:
                        s(snare(seed + k), t + k * q, .8 * gain)
                    for j in (0, .5, .75):
                        bass(k + j, .3 if j == 0 else .2, g=.6)
                elif style == "party":  # doum-tek with the third stroke early
                    s(hat(seed + k), t + k * q, .4 * gain)
                    s(hat(seed + k + 9), t + (k + .5) * q, .6 * gain)
                    if k % 2 == 0:
                        s(fx.thud(92, .22), t + k * q, 1.1 * gain)
                        s(snare(seed + k), t + (k + .75) * q, .5 * gain)
                        s(fx.clap(seed + k), t + (k + 1.5) * q, .8 * gain)
                        bass(k, .7)
                        bass(k + 1.5, .4)
                    stab(k + .5, .2)
                elif style == "rock":
                    s(fx.thud(78, .22), t + k * q, 1.1 * gain)
                    if k % 2:
                        s(snare(seed + k), t + k * q, 1.0 * gain)
                    s(hat(seed + k, .1), t + k * q, .5 * gain)
                    s(guitar(root, .5 * q, True), t + k * q, .8 * gain)
                    s(guitar(root + (3 if k == 3 else 0), .48 * q, k != 3), t + (k + .5) * q, .8 * gain)
                elif style in ("oompah", "waltz"):
                    if k == 0 or (style == "oompah" and k == 2):
                        bass(k, .7, 7 if k == 2 else 0, (1, .6, .4, .2), .8)
                    else:
                        stab(k, .3, (1, .5, .3), .22)
                elif style == "strings":
                    for c in chord:
                        s(fx.tone(hz(root + 12 + c), q * 1.05, SAW) * .09 * (1 + .5 * np.sin(2 * np.pi * 9 * fx._t(q * 1.05))), t + k * q, gain)
                elif style == "organ":
                    for c in chord:
                        s(fx.tone(hz(root + 12 + c), q, ORGAN) * .12, t + k * q, gain)

    def tune(self, seq, bpm: float, t0: float, tp: float = 0, harm=SQUARE, g: float = .4, legato: float = .9, decay: float = 0) -> None:
        """The melody on an instrument."""
        t, q = t0, 60 / bpm
        for m, b in seq:
            if m is not None:
                self.play(lead(m + tp, max(.05, b * q * legato), harm) if not decay else fx.tone(hz(m + tp), max(.25, b * q * 1.6), harm, decay) * .6, t, g)
            t += b * q

    def shout(self, at: float, midi: float = 67, w: str = "ah2", g: float = 1.0, d: float = .16) -> None:
        """A small crowd: hey!"""
        for k, (dm, f) in enumerate(((0, 1.0), (5, 1.15), (-7, .85))):
            self.say(w, midi + dm, d, at + k * .008, .7 * g, formant=f, scoop=-3, bend=(0, 2, -4), vib=0, breath=.12)
