"""Ten songs in her own language. Each has a plain version and a sillier one."""
from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional, Sequence

import numpy as np

import foley as fx
import singer as sg
import songs as S
from act import Act
from face import (BROWN, GREEN, GREY, PINK, PURPLE, RED, SKY, WHITE, Canvas, heart, note, pose, star)

LA = ["la1", "la2", "da1", "la3"]
NA = ["na1", "na2", "ye1", "na1"]
LOO = ["loo", "loo2", "loo", "la1"]
DA = ["da1", "da2", "da3", "da2"]
WA = ["wa1", "da3", "wa2", "ye2"]


def shift(seq, st):
    return [(None if m is None else m + st, b) for m, b in seq]


class Song(Act):
    """Parts follow one another; every part has its own tempo, key, words and dance."""

    def __init__(self, name: str, seed: int = 0, start: float = .7) -> None:
        super().__init__(name, seed)
        self.t = start
        self.beats: List[float] = []
        self.notes: List = []
        self.f.lift = -20
        self.big = 1.0

    def part(self, seq, bpm: float, words: Sequence[str], *, tp: float = 5, move: str = "sway", face: Optional[str] = None,
             drums: str = "", chords: Optional[Sequence] = None, formant: float = 1.0, gain: float = 1.0, hic: int = 0,
             up: float = 0.0, legato: float = .93, stay: bool = False) -> float:
        q, t0 = 60 / bpm, self.t
        ev, t1 = sg.note_events(seq, bpm, t0)
        i = 0
        for t, d, m in ev:
            if m is None:
                continue
            if hic and i % hic == hic - 1:
                self.hic(t, m + tp + 12)
                self.f.key(t, "wide", .05).key(t + .22, face or "smile", .12)
                self.f.mods.append(lambda q_, e, a=t: [x.__setitem__("y", x["y"] - 16 * math.exp(-(q_ - a) * 12)) for x in e] if q_ >= a else None)
            else:
                self.say(words[i % len(words)], m + tp, min(d * legato, d - .02) if d > .12 else d, t, gain, formant=formant,
                         scoop=-1.2 if d > .16 else -.4)
                self.notes.append((t, d, m + tp))
            i += 1
        n = int(round((t1 - t0) / q))
        pick = up * q
        for k in range(n):
            b = t0 + pick + k * q
            if b >= t1 - .02:
                break
            self.beats.append(b)
            if "k" in drums and k % 2 == 0:
                self.snd(fx.thud(95, .16), b, .8)
            if "c" in drums and k % 2 == 1:
                self.snd(fx.clap(k), b, .8)
            if "s" in drums:
                self.snd(fx.shaker(k), b + q / 2, .7)
                self.snd(fx.shaker(k + 50), b, .4)
            if "t" in drums:
                self.snd(fx.tick(1500 if k % 2 else 2100), b, .6)
        if chords:
            b = t0 + pick
            for root, nb in chords:
                for j in range(int(nb)):
                    if root is not None and b < t1 - .05:
                        self.say("da2", root + tp + (0 if j % 2 == 0 else 7) - 12, q * .5, b, .42, vib=0, scoop=0)
                    b += q
        if face:
            self.f.key(t0 - .1, face)
        self.dance(move, t0 + pick, q, int((t1 - t0 - pick) / q + .01), t1)
        if not stay:
            self.t = t1
        return t1

    def dance(self, move: str, t0: float, q: float, n: int, t1: float) -> None:
        m, a = self.m, min(1.0, q / .42) * self.big
        base = 750
        for mv in move.split("+"):
            if mv == "sway":
                for k in range(n):
                    m.roll(t0 + (k + .9) * q, (75 if k % 2 else -75) * a, q * .85)
                m.roll(t0 + n * q + .25, 0, .25)
                if n >= 4:
                    m.wiggle(t0, t0 + (n // 2 * 2) * q, 7, 2 * q)
            elif mv == "bob":
                for k in range(n):
                    m.head(t0 + (k + .45) * q, base - 85 * a, q * .4)
                    m.head(t0 + (k + .95) * q, base + 45 * a, q * .45)
            elif mv == "nod2":
                for k in range(0, n - 1, 2):
                    m.head(t0 + (k + .9) * q, base - 130 * a, q * .8)
                    m.head(t0 + (k + 1.9) * q, base + 60 * a, q * .8)
            elif mv == "ears":
                for k in range(n):
                    lo, hi = 1500 - 650 * a, 1500 + 550 * a
                    m.ears(t0 + (k + .5) * q, *((lo, hi) if k % 2 else (hi, lo)), tr=min(.45 * q, .3))
                m.ears(t0 + n * q + .2, 1500)
            elif mv == "flap":
                for k in range(n):
                    m.ears(t0 + (k + .4) * q, 1500 - 600 * a, tr=.35 * q)
                    m.ears(t0 + (k + .9) * q, 1500 + 600 * a, tr=.4 * q)
            elif mv == "spin":
                k = 0
                while k + 4 <= n:
                    m.turn(t0 + k * q, t0 + (k + 4) * q, 360 if (k // 4) % 2 == 0 else -360)
                    k += 4
            elif mv == "march":
                for k in range(0, n - 1, 2):
                    m.drive(t0 + k * q, t0 + (k + 1) * q, 28)
                    m.drive(t0 + (k + 1) * q, t0 + (k + 2) * q, -28)
            elif mv == "gallop":
                for k in range(n):
                    m.head(t0 + (k + .4) * q, base - 75 * a, q * .35)
                    m.head(t0 + (k + .9) * q, base + 50 * a, q * .4)
            elif mv == "low":
                m.head(t0 + .5, 420, .5)
                for k in range(n):
                    m.roll(t0 + (k + .9) * q, (55 if k % 2 else -55) * a, q * .8)
                m.roll(t0 + n * q + .2, 0, .2)
            elif mv == "sleepy":
                for k in range(0, n - 1, 2):
                    m.head(t0 + (k + 1.8) * q, base - 60 - 260 * k / n, q * 1.7)

    def eyes_to_beat(self, t0: float, t1: float, amp: float = 7) -> None:
        bs = np.array([b for b in self.beats if t0 <= b < t1])

        def mod(t, e):
            if t0 <= t < t1 and len(bs):
                i = np.searchsorted(bs, t, "right") - 1
                if i >= 0:
                    k = math.exp(-(t - bs[i]) * 7)
                    s = 1 if i % 2 else -1
                    for j, x in enumerate(e):
                        x["y"] += amp * k
                        x["x"] += s * amp * .6
                        x["tilt"] += s * 3
                        x["h"] *= 1 - .07 * k
        self.f.mods.append(mod)

    def note_rain(self, t0: float, t1: float, every: float = .8) -> None:
        cols = [PINK, GREEN, PURPLE]
        t, k = t0, 0
        while t < t1 - .4:
            side = 13 if k % 2 == 0 else 304
            c0, rot, two = cols[k % 3], float(self.r.uniform(-18, 18)), k % 3 == 1
            self.f.prop(t, min(t1, t + 1.5), lambda c, q, u, s=side, c0=c0, rot=rot, two=two: note(c, s + 4 * math.sin(q * 5) - (10 if two else 0), 215 - 150 * u, .72 * min(1, q * 6), c0, two, rot))
            t += every * self.r.uniform(.8, 1.2)
            k += 1

    def end(self, tail: float = 1.1, face: str = "happy", tada: bool = True) -> "Song":
        t = self.t
        self.eyes_to_beat(0, t)
        self.f.key(t + .05, face)
        if tada:
            self.m.ears(t + .25, 2300, tr=.2).head(t + .3, 860, .28)
        self.mouth(.3, t + .5)
        self.finish(t + tail)
        return self


HELIUM = dict(tp=6, formant=1.2)


def balloon_sip(a: Song, col=GREEN) -> float:
    """She breathes in a balloon: everything after it is squeaky."""
    t = a.t + .15
    a.snd(fx.inflate(.8), t, .9)
    a.f.key(t, "squint").key(t + .85, "wide", .12)

    def draw(c, q, u):
        r = 34 * (1 - u) ** .6 + 3
        c.line([(160, 196), (160, 206)], WHITE, 2, 2)
        c.oval(160, 196 - r * .4, r, r * 1.15, col)
        c.oval(160 - r * .35, 196 - r * .8, r * .2, r * .3, (190, 250, 200), 20, 0)
    a.f.prop(t - .1, t + .8, draw)
    a.m.head(t + .7, 860, .6).ears(t + .7, 2400, tr=.6)
    a.t = t + 1.05
    return a.t


def giant(a: Song) -> float:
    """She puffs herself up: everything after it is deep and slow."""
    t = a.t + .1
    a.snd(fx.thud(60, .5), t + .3, 1.2)
    a.f.key(t, "angry", .3)
    a.m.head(t + .5, 930, .45).ears(t + .4, 700, tr=.3)
    a.t = t + .75
    return a.t


def bridge(n_gone: Callable[[float], int]):
    def draw(c: Canvas, q: float, u: float) -> None:
        gone = n_gone(q)
        for k in range(11):
            x, fall = 20 + k * 28, 0.0
            if k < gone:
                continue
            c.box(x - 12, 222 - 10 * math.sin(math.pi * k / 10), x + 12, 236, GREY if k % 2 else (120, 122, 134), 3, 2)
    return draw


def podul(name: str, silly: bool) -> Song:
    a = Song(name, 11 + silly)
    c1, c2 = [(48, 4), (43, 2), (48, 2)], [(48, 4), (43, 4)]
    c3 = [(48, 4), (43, 2), (48, 2)]
    a.part(S.PODUL_A, 126, LA, tp=7, move="sway+ears", face="smile", drums="kc", chords=c1)
    a.part(S.PODUL_A, 126, NA, tp=7, move="sway+bob", face="happy", drums="kc", chords=c1)
    if silly:
        giant(a)
        a.part(S.PODUL_B, 96, WA, tp=-5, formant=.8, move="nod2", face="angry", drums="k")
        balloon_sip(a, PINK)
        a.part(S.PODUL_C, 168, LA, tp=14, formant=1.2, move="bob+ears", face="wide", drums="kcs")
    else:
        a.part(S.PODUL_B, 132, DA, tp=7, move="spin+ears", face="smile", drums="kc", chords=c2)
        a.part(S.PODUL_C, 138, LA, tp=7, move="sway+flap", face="happy", drums="kcs", chords=c3)
    # ... and the stone bridge really comes down
    t = a.t + .15
    a.snd(fx.rubble(1.0), t, 1.5)
    a.f.prop(t - .5, t + 1.3, lambda c, q, u: [c.box(20 + k * 28 - 12, 222 - 10 * math.sin(math.pi * k / 10) + max(0, q - .5 - .07 * abs(k - 5)) ** 2 * 420, 20 + k * 28 + 12, 236 - 10 * math.sin(math.pi * k / 10) + max(0, q - .5 - .07 * abs(k - 5)) ** 2 * 420, GREY if k % 2 else (120, 122, 134), 3, 2) for k in range(11)])
    a.f.key(t, "wide", .08).key(t + .9, "cross", .15)
    a.m.shake(t, t + .9, 35, 8).head(t + .2, 880, .2).head(t + .9, 560, .4)
    a.say("loo2", 72, .55, t + 1.15, .9, glide_to=60)
    a.note_rain(.7, t - .6)
    a.mouth(.3, t - .5)
    a.mouth(t + 1.1, t + 1.9, w=30)
    a.t = t + 1.7
    a.eyes_to_beat(0, t)
    a.f.key(a.t + .2, "happy")
    return a.finish(a.t + 1.0)


def alunelu(name: str, silly: bool) -> Song:
    a = Song(name, 21 + silly)
    bpm = 84
    a.part(S.ALUNELU_A, bpm, NA + LA, tp=1, move="sway+ears", face="smile", drums="kct")
    a.part(S.ALUNELU_B, bpm, DA, tp=1, move="march+bob", face="happy", drums="kc")
    if silly:
        for k, b in enumerate((92, 104, 118)):
            a.part(S.ALUNELU_A if k == 1 else S.ALUNELU_B, b, [NA, LA, DA][k], tp=2 + 2 * k, move="bob+ears", face=["smile", "wide", "cross"][k], drums="kcts", formant=1 + .05 * k)
    else:
        a.part(S.ALUNELU_A, bpm * 1.06, NA + LA, tp=1, move="spin+ears", face="wink", drums="kct")
        a.part(S.ALUNELU_B, bpm * 1.1, WA, tp=1, move="march+flap", face="happy", drums="kcs")
    t1 = a.t

    def nut(c, q, u):
        for i, b in enumerate(a.beats[::2]):
            if 0 <= q + .7 - b < .9:
                k = (q + .7 - b) / .9
                x = 24 if i % 2 == 0 else 296
                y = 60 + 150 * k
                c.oval(x, y, 12, 13, BROWN, 20)
                c.poly([(x - 12, y - 5), (x, y - 16), (x + 12, y - 5), (x, y - 1)], GREEN, 1)
    a.f.prop(.7, t1, nut)
    a.snd(fx.boing(.5), t1 + .1, .9)
    a.end(1.4, "wink")
    return a


def twinkle(name: str, silly: bool) -> Song:
    a = Song(name, 31 + silly)
    stars = [(float(x), float(y), float(s)) for x, y, s in zip(a.r.permutation(np.linspace(14, 306, 9)), [26, 34, 22, 30, 40, 24, 36, 28, 22], a.r.uniform(6, 11, 9))]
    a.part(S.TWINKLE_A, 100, LOO, tp=5, move="sway", face="smile")
    if not silly:
        a.part(S.TWINKLE_B + S.TWINKLE_B, 96, LA, tp=5, move="sway", face="up")
        a.part(S.TWINKLE_A, 84, LOO, tp=5, move="sleepy", face="sleepy", gain=.85)
        t = a.t
        a.f.prop(.4, t + 1.2, lambda c, q, u: [star(c, x, y, s * (1 + .35 * math.sin(q * 4 + x)), (232, 150, 255) if i % 2 else (150, 240, 170), q * .6 + i, 0) for i, (x, y, s) in enumerate(stars)])
        a.f.key(t, "sleep", .3)
        a.m.head(t + .6, 420, .6).ears(t + .6, 800, tr=.6)
        a.snd(fx.snore(.8, .8), t + .5, .8)
        a.f.key(t + 2.3, "wide", .08).key(t + 2.9, "happy", .15)
        a.m.head(t + 2.6, 860, .3).ears(t + 2.6, 2300, tr=.25)
        a.say("ah1", 76, .3, t + 2.35, .9, bend=(0, 4))
        a.eyes_to_beat(0, t, 4)
        a.mouth(.3, t + .1)
        return a.finish(t + 3.9)
    # one star will not stay put: it lands on her nose
    a.part(S.TWINKLE_B, 104, LA, tp=5, move="sway", face="up", hic=5)
    a.part(S.TWINKLE_B, 112, LA, tp=8, move="bob", face="left", hic=4)
    a.part(S.TWINKLE_A, 132, NA, tp=10, move="bob+ears", face="cross", drums="kc", formant=1.1)
    t = a.t

    def draw(c, q, u):
        for i, (x, y, s) in enumerate(stars[1:]):
            star(c, x, y, s * (1 + .3 * math.sin(q * 5 + x)), (232, 150, 255) if i % 2 else (150, 240, 170), q + i, 0)
        k = min(1, max(0, (q - 5) / max(1, t - 11)))
        x = 160 + 130 * math.cos(q * 2.4) * (1 - k)
        star(c, x, 24 + 136 * k + 8 * math.sin(q * 6), 13 + 5 * k, PINK, q * 3)
    a.f.prop(.4, t + .9, draw)
    a.snd(fx.pop(900), t + .15, .9)
    return a.end(1.4, "happy")


def jacques(name: str, silly: bool) -> Song:
    a = Song(name, 41 + silly)
    J = S.JACQUES
    tune = [n for p in J for n in p * 2]
    bpm = 126
    a.snd(fx.bell(1050), .35, .8)
    t0 = a.t = 1.0
    q = 60 / bpm
    if not silly:
        a.part(tune, bpm, ["da1", "la1", "da2", "la2"], tp=5, move="sway+ears", face="smile", drums="t")
        # the round: she comes in on top of herself, one part after the other
        t1 = a.t
        a.part(tune, bpm, LA, tp=5, move="sway+bob", face="happy", drums="kc", gain=.9)
        end = a.t
        for v, (words, tp, f, g) in enumerate([(NA, 17, 1.12, .6), (LOO, -7, .86, .7)]):
            ev, _ = sg.note_events(tune, bpm, t1 + 8 * q * (v + 1))
            for i, (t, d, m) in enumerate(ev):
                if t < end + .1 - d:
                    a.say(words[i % 4], m + tp, d * .9, t, g, formant=f)

        def heads(c, q_, u):  # little helpers either side
            for s, x in enumerate((26, 294)):
                if q_ > 8 * q * (s + 1):
                    y = 200 + 6 * math.sin(q_ * 2 * math.pi / q / 2 + s)
                    c.oval(x, y, 17, 15, PINK if s == 0 else GREEN)
                    for e in (-6, 6):
                        c.oval(x + e, y - 3, 3, 4, (20, 10, 20), ink=0)
                    c.oval(x, y + 6, 4, 2 + 3 * abs(math.sin(q_ * 9 + s)), (120, 20, 40), ink=0)
        a.f.prop(t1, end + .4, heads)
    else:
        # nobody wakes brother Jacques: she nods off herself and the bell gets louder each time
        a.part(J[0] * 2 + J[1] * 2, bpm, LA, tp=5, move="sway+ears", face="smile", drums="t")
        t = a.t
        a.f.key(t, "sleepy", .3).key(t + .7, "sleep", .3)
        a.m.head(t + .9, 430, .8).ears(t + .9, 800, tr=.6)
        a.snd(fx.snore(.9, .8, 5), t + .6, 1.0)
        for i in range(5):
            a.snd(fx.bell(1050 if i % 2 == 0 else 880, .5), t + 2.7 + i * .17, 1.1)
        a.f.key(t + 2.75, "wide", .06)
        a.m.head(t + 3.0, 900, .25).ears(t + 2.95, 2400, tr=.22).shake(t + 2.75, t + 3.5, 30, 8)
        a.f.prop(t + 2.65, t + 3.7, lambda c, q_, u: bellpic(c, 160, 40, 20 * math.sin(q_ * 26)))
        a.t = t + 3.8
        a.part(J[2] * 2 + J[3] * 2, bpm * 1.35, DA, tp=9, move="bob+ears", face="wide", drums="kcs", formant=1.08)
    a.note_rain(1.2, a.t)
    return a.end(1.2)


def bellpic(c: Canvas, x: float, y: float, rot: float) -> None:
    r = math.radians(rot)
    f = lambda px, py: (x + px * math.cos(r) - py * math.sin(r), y + px * math.sin(r) + py * math.cos(r))
    c.oval(*f(0, 22), 5, 5, PINK)
    c.poly([f(-20, 18), f(-14, 8), f(-11, -8), f(0, -16), f(11, -8), f(14, 8), f(20, 18)], (236, 110, 140))


ANIMALS = ("cow", "pig", "duck", "sheep")


def animal_noise(a: Song, kind: str, t: float, g: float = 1.0) -> None:
    if kind == "cow":
        a.say("loo", 52, .55, t, 1.1 * g, scoop=-3, formant=.72, bend=(0, 2, -1.5), vib=0)
    elif kind == "pig":
        for k in range(2):
            a.snd(fx.raspberry(.16, 70, k), t + k * .22, 1.4 * g)
            a.say("ah2", 57, .12, t + k * .22, .7 * g, formant=1.1, bend=(0, 6), vib=0)
    elif kind == "duck":
        for k in range(3):
            a.say("wa1", 64 - k, .11, t + k * .17, 1.0 * g, formant=1.35, scoop=2, bend=(2, -3), vib=0, breath=.25)
    else:
        y, pre = sg.sing_note("ah2", 65, .6, gain=1.0 * g, vib=0, scoop=0)
        q = np.arange(len(y)) / sg.FS
        a.voice.add(y * (.55 + .45 * np.sign(np.sin(2 * np.pi * 9 * q))), t - pre)


def animal_face(kind: str):
    def draw(c: Canvas, q: float, u: float) -> None:
        w = 2 * math.sin(q * 14)
        if kind == "pig":
            c.oval(160, 184 + w, 27, 19, PINK)
            for s in (-9, 9):
                c.oval(160 + s, 184 + w, 4.5, 7, (150, 40, 70), ink=0)
        elif kind == "cow":
            c.oval(160, 192 + w, 40, 22, (240, 170, 178))
            for s in (-15, 15):
                c.oval(160 + s, 188 + w, 6, 5, (130, 60, 70), ink=0)
            for s in (-1, 1):
                c.poly([(160 + s * 26, 34), (160 + s * 44, 12), (160 + s * 40, 36)], (222, 214, 236))
        elif kind == "duck":
            o = 9 * abs(math.sin(q * 18))
            c.poly([(124, 186 - o * .3), (160, 172 - o * .4), (196, 186 - o * .3), (160, 194)], (240, 112, 140))
            c.poly([(130, 194 + o), (190, 194 + o), (160, 206 + o)], (214, 82, 116))
        else:
            for k in range(9):
                an = math.pi * (k + .5) / 9
                c.oval(160 - 92 * math.cos(an), 44 - 26 * math.sin(an), 17, 15, (172, 118, 232), ink=1.5)
            c.poly([(150, 184), (170, 184), (160, 194)], PINK)
    return draw


def macdonald(name: str, silly: bool) -> Song:
    a = Song(name, 51 + silly)
    kinds = ["cow", "pig"] if not silly else ["duck", "sheep"]
    ch = [(43, 4), (48, 2), (43, 2), (43, 2), (38, 2), (43, 3)]
    for v, kind in enumerate(kinds):
        sp = dict(tp=2 + 2 * v)
        if v == 0:
            a.part(S.MACDONALD_A, 132, LA, move="sway+ears", face="smile", drums="kc", chords=ch, **sp)
        else:
            a.part(S.MACDONALD_ON, 138, DA, move="march+ears", face="happy", drums="kc", up=1, chords=ch, **sp)
        q, t = 60 / 138, a.t
        # "with a moo moo here and a moo moo there"
        a.f.prop(t - .1, t + 8 * q, animal_face(kind))
        for k in range(4):
            b = t + k * 2 * q
            animal_noise(a, kind, b + .05)
            a.beats += [b, b + q]
            a.f.key(b, ["left", "right", "cross", "wide"][k], .1)
            a.m.head(b + q * .6, 620, .25).head(b + q * 1.6, 820, .3).roll(b + q, 80 if k % 2 else -80, .3)
            a.snd(fx.clap(k), b + q, .6)
        a.m.roll(t + 8 * q + .2, 0, .3)
        a.t = t + 8 * q
    if silly:  # the whole farm at once
        t = a.t
        for k, kd in enumerate(ANIMALS * 2):
            animal_noise(a, kd, t + .05 + k * .16, .8)
        a.f.prop(t, t + 1.6, lambda c, q_, u: animal_face(ANIMALS[int(q_ * 6) % 4])(c, q_, u))
        a.f.key(t, "apart", .1)
        a.m.shake(t, t + 1.5, 28, 7).turn(t, t + 1.5, 360)
        a.t = t + 1.7
    a.part(S.MACDONALD_A, 144, NA, tp=6, move="spin+ears", face="happy", drums="kcs", chords=ch)
    t = a.t
    a.eyes_to_beat(0, t)
    a.f.key(t, "happy")
    a.m.ears(t + .25, 2300, tr=.2).head(t + .3, 860, .28)
    # her own mouth only where there is no snout
    busy = [(p[0], p[1]) for p in a.f.props]
    cur = .4
    for x0, x1 in sorted(busy):
        a.mouth(cur, x0)
        cur = x1
    a.mouth(cur, t + .4)
    return a.finish(t + 1.1)


def roach(c: Canvas, x: float, y: float, q: float, flip: int, s: float = 1.0) -> None:
    for k in range(3):
        w = 5 * math.sin(q * 40 + k * 2)
        for sg_ in (-1, 1):
            c.line([(x + (k - 1) * 8 * s, y), (x + (k - 1) * 8 * s + w, y + sg_ * 13 * s)], (150, 70, 88), 2.2)
    c.oval(x, y, 18 * s, 9 * s, (172, 62, 94))
    c.oval(x + flip * 17 * s, y - 1, 7 * s, 7 * s, (208, 92, 122), ink=1.5)
    for d in (-1, 1):
        c.line([(x + flip * 21 * s, y - 4), (x + flip * 33 * s, y - 10 + d * 4 + 3 * math.sin(q * 20))], (208, 92, 122), 1.6)


def cucaracha(name: str, silly: bool) -> Song:
    a = Song(name, 61 + silly)
    A = [(41, 4), (41, 4), (41, 4), (36, 2)]
    B = [(36, 4), (36, 4), (36, 4), (41, 2)]
    kw = dict(up=1.5)
    a.part(S.CUCARACHA_A, 140, DA, tp=5, move="sway+ears", face="smile", drums="kcs", chords=A, **kw)
    a.part(S.CUCARACHA_B, 140, LA, tp=5, move="bob+ears", face="sly", drums="kcs", chords=B, **kw)
    if silly:
        balloon_sip(a)
        a.part(S.CUCARACHA_A, 172, DA, tp=12, formant=1.18, move="bob+flap", face="wide", drums="kcs", **kw)
    else:
        a.part(S.CUCARACHA_A, 150, NA, tp=5, move="spin+ears", face="happy", drums="kcs", chords=A, **kw)
    a.part(S.CUCARACHA_B, 156, WA, tp=7, move="sway+flap", face="happy", drums="kcs", chords=B, **kw)
    t = a.t

    def hat(c, q, u):  # a moustache and a runaway cockroach
        y = 194 + 2 * math.sin(q * 14)
        for s in (-1, 1):
            c.poly([(160, y - 4), (160 + s * 16, y - 9), (160 + s * 34, y - 2), (160 + s * 46, y - 13), (160 + s * 38, y + 5), (160 + s * 18, y + 6), (160, y + 3)], (124, 58, 80), 2)
    a.f.prop(.5, t + 1.6, hat)
    for k, b in enumerate(np.arange(2.0, t - 1.5, 3.2)):
        d = 1 if k % 2 == 0 else -1
        a.f.prop(b, b + 1.7, lambda c, q, u, d=d: roach(c, (-30 + 380 * u) if d > 0 else (350 - 380 * u), 236 if d > 0 else 22, q, d))
    a.f.prop(t + .1, t + 1.6, lambda c, q, u: roach(c, 160, 100 + 2 * math.sin(q * 30), q if q > .6 else 0, 1, 1.3))
    a.f.key(t + .15, "cross", .12)
    a.say("ah1", 79, .5, t + .55, 1.0, bend=(0, 5, 2))
    a.m.shake(t + .55, t + 1.3, 35, 8).head(t + .4, 860, .25)
    a.mouth(.3, t + .1, cy=222, w=38)
    a.eyes_to_beat(0, t)
    a.f.key(t + 1.65, "happy")
    a.snd(fx.whoosh(.35), t + 1.45, .9)
    return a.finish(t + 2.5)


def cancan(name: str, silly: bool) -> Song:
    a = Song(name, 71 + silly)
    a.snd(fx.drumroll(.6), .1, .8)
    a.t = .9
    sp = [(150, 5), (158, 5), (172, 7)] if not silly else [(110, 2), (150, 5), (196, 9)]
    a.part(S.CANCAN, sp[0][0], LA + DA, tp=sp[0][1] - 5, move="bob+ears", face="smile", drums="kc")
    a.part(S.CANCAN_END, sp[1][0], NA + DA, tp=sp[1][1] - 5, move="march+ears", face="happy", drums="kc")
    a.part(S.CANCAN, sp[1][0] * 1.03, DA, tp=sp[1][1] - 5, move="spin+flap", face="wink", drums="kcs")
    a.part(S.CANCAN_END, sp[2][0], LA + DA, tp=sp[2][1] - 5, move="bob+ears", face="wide" if silly else "happy", drums="kcs", formant=1.08)
    t = a.t
    beats = np.array(a.beats)

    def legs(c, q, u):
        i = np.searchsorted(beats, q + .8, "right") - 1
        if i < 0:
            return
        k = math.exp(-((q + .8 - beats[i]) * 5) ** 2)
        for s in (0, 1):
            up = (.25 + .75 * k) if i % 2 == s else .05
            for x, d in ((40 + s * 26, -1 if s == 0 else 1), (254 + s * 26, -1 if s == 0 else 1)):
                an = d * up * 1.7
                kx, ky = x + 26 * math.sin(an), 262 - 26 * math.cos(an) * 1.6
                fx_, fy = kx + 22 * math.sin(an * 1.25), ky - 22 * math.cos(an * 1.25) if up > .3 else ky + 14
                c.line([(x, 262), (kx, ky), (fx_, fy)], PINK, 9, 2.5)
                c.oval(fx_ + d * 4, fy - 2, 9, 5, PURPLE, -30 * d, 2)
    a.f.prop(.8, t + .3, legs)
    if silly:  # too fast for her: she ends in a dizzy heap
        a.f.key(t + .1, "apart", .12)
        a.m.roll(t + .6, 100, .5).roll(t + 1.2, -90, .5).roll(t + 1.7, 0, .4)
        a.snd(fx.slide(False, .9), t + .1, .8)
        a.snd(fx.thud(80), t + 1.0, 1.2)
        a.f.key(t + 1.7, "happy")
        a.mouth(.3, t)
        a.eyes_to_beat(0, t)
        return a.finish(t + 2.6)
    return a.end(1.2)


TET = [((0, 0), (1, 0), (2, 0), (3, 0)), ((0, 0), (1, 0), (0, 1), (1, 1)), ((0, 0), (1, 0), (2, 0), (1, 1)), ((0, 0), (0, 1), (1, 1), (2, 1)), ((0, 1), (1, 1), (1, 0), (2, 0))]
TCOL = [(230, 90, 150), (90, 210, 110), (180, 100, 230), (232, 120, 170), (110, 220, 150)]


def blocks(name: str, silly: bool) -> Song:
    a = Song(name, 81 + silly)
    if silly:
        a.part(S.KOROBEINIKI, 126, DA, tp=-7, move="sway+ears", face="smile", drums="t")
        a.part(S.KOROBEINIKI_B, 152, LA, tp=-7, move="bob+ears", face="squint", drums="kct")
        a.part(S.KOROBEINIKI, 184, NA, tp=-5, move="bob+ears", face="wide", drums="kcts", formant=1.06)
        a.part(S.KOROBEINIKI_B, 216, DA, tp=-4, move="nod2+ears", face="cross", drums="kcts", formant=1.12)
    else:
        a.part(S.KOROBEINIKI, 144, DA, tp=-7, move="sway+ears", face="smile", drums="kc")
        a.part(S.KOROBEINIKI, 146, LA, tp=-7, move="march+ears", face="sly", drums="kcs")
        a.part(S.KOROBEINIKI_B, 150, NA, tp=-7, move="spin+ears", face="happy", drums="kcs")
    t = a.t
    beats = a.beats[::2]

    def fall(c, q, u):
        now = q + .7
        rows = {0: 0, 1: 0}
        for i, b in enumerate(beats):
            if b > now:
                break
            side = i % 2
            lvl = rows[side]
            rows[side] = (lvl + 1) % 5
            sh, col = TET[i % 5], TCOL[i % 5]
            if (i // 10) != (sum(1 for x in beats if x <= now) - 1) // 10:
                continue
            y1 = 232 - lvl * 24
            y = min(y1, 14 + (now - b) * 420)
            x0 = 4 if side == 0 else 278
            for px, py in sh:
                c.box(x0 + px * 10, y - py * 10 - 9, x0 + px * 10 + 9, y - py * 10, col, 1.5, 1)
    a.f.prop(.7, t + .2, fall)
    if silly:
        a.snd(fx.slide(False, .7), t + .05, .8)
        a.snd(fx.rubble(.7, 5), t + .5, 1.2)
        # two full lines land and are cleared from the middle; falling off the bottom edge would switch the face themes off
        a.f.prop(t + .1, t + 1.7, lambda c, q, u: [c.box(x * 20 + 1, y0, x * 20 + 19, y0 + 18, TCOL[(x + y) % 5], 2, 1)
                                                   for y in range(2) for y0 in [232 - 20 * y - (20 if q > .5 else 180 * (1 - q / .5))]
                                                   for x in range(16) if abs(x - 7.5) > (q - .9) * 13])
        a.f.key(t + .1, "up", .1).key(t + .6, "cross", .1)
        a.m.head(t + .3, 880, .25).head(t + .75, 480, .3).ears(t + .7, 800, tr=.3)
        a.f.key(t + 1.75, "happy")
        a.say("ah1", 76, .3, t + 1.8, .9, bend=(0, 4))
        a.mouth(.3, t)
        a.eyes_to_beat(0, t)
        return a.finish(t + 2.8)
    return a.end(1.2)


def mountain(name: str, silly: bool) -> Song:
    a = Song(name, 91 + silly)
    sp = [104, 128, 164, 208] if not silly else [96, 150, 216, 250]
    w = [["da2", "da3", "da2", "da1"], DA, NA, ["la3", "da1", "na1", "da3"]]
    fc = ["sly", "left", "wide", "angry"]
    mv = ["low", "low+ears", "bob+ears", "nod2+ears"]
    tps = [0, 0, 7, 12] if not silly else [-5, 2, 9, 12]
    for k in range(4):
        a.part(S.MOUNTAIN_A, sp[k], w[k], tp=tps[k] + 3, move=mv[k], face=fc[k], drums=["t", "t", "kc", "kcs"][k], gain=[.6, .75, 1, 1.15][k],
               legato=.6 if k < 2 else .85, formant=1 if tps[k] < 9 else 1.08)
        if k == 1:
            a.f.key(a.t - 2, "right", .15)
    t = a.t
    q = .28
    for k in range(3):  # the three big chords, then a mouse
        b = t + k * (q + .12)
        for m_ in (59, 66, 71):
            a.say("da1", m_ + 3, .2, b, .7)
        a.snd(fx.thud(70, .3), b, 1.3)
        a.f.key(b, "wide", .04).key(b + .2, "squint", .1)
        a.m.head(b + .15, 900 - 60 * k, .14).head(b + .34, 640, .15)
        a.beats.append(b)
    a.say("ye1", 84, .14, t + 1.75, .8)
    a.f.key(t + 1.3, "small", .15).key(t + 2.1, "happy", .15)
    a.f.prop(.6, t, lambda c, q_, u: [(c.oval(18 + 6 * math.sin(q_ * 2 + i), 60 + 60 * i, 9, 6, (120, 230, 130), ink=0), c.oval(18 + 6 * math.sin(q_ * 2 + i), 60 + 60 * i, 3, 5, (10, 20, 10), ink=0)) if (q_ * .9 + i * .37) % 1 < .75 else None for i in range(3)] + [(c.oval(302 + 6 * math.sin(q_ * 2.3 + i), 76 + 60 * i, 9, 6, (236, 120, 170), ink=0), c.oval(302 + 6 * math.sin(q_ * 2.3 + i), 76 + 60 * i, 3, 5, (20, 10, 10), ink=0)) if (q_ * .8 + i * .31) % 1 < .7 else None for i in range(3)])
    a.mouth(.3, t + 2.0)
    a.eyes_to_beat(sp[0] * 0 + 8, t)
    return a.finish(t + 3.0)


def gallop(name: str, silly: bool) -> Song:
    a = Song(name, 101 + silly)
    # trumpet call first
    q = 60 / 140
    for i, (m, b, at) in enumerate([(71, .2, 0), (71, .2, .25), (71, .45, .5), (76, .45, 1.0), (80, .9, 1.5)]):
        a.say("wa2" if i % 2 else "da1", m - 5, b * q * 1.3, .5 + at * q * 1.3, 1.0, formant=1.15)
    a.f.key(.4, "up")
    a.m.head(.7, 900, .4)
    a.t = .5 + 3.0 * q * 1.3
    bp = [140, 144, 150, 156] if not silly else [128, 150, 176, 200]
    W1 = ["da1", "da3", "la1", "da2", "da3", "la2"]
    for k, sq in enumerate([S.TELL_1, S.TELL_2, S.TELL_1, S.TELL_4] * 2):
        r = k // 4  # the second time around it goes up and faster
        a.part(sq + ([(None, .5)] if k % 2 == 0 else []), bp[k % 4] * (1 + .12 * r), W1 if r == 0 else NA, tp=10 + 2 * r, move="gallop+ears",
               face=["smile", "happy", "squint", "happy", "wink", "left", "right", "wide"][k], drums="k" if r == 0 else "kc", formant=1 + .03 * (k % 4))
    t0, t = .5 + 3.0 * q * 1.3, a.t
    b = t0
    while b < t - .1:  # hooves
        for d in (0, .09, .18):
            a.snd(fx.tick(820 + 260 * d), b + d, 1.0)
        b += 60 / 146

    def ride(c, q_, u):  # hills rush past under her, a horse's ears and mane on top
        for k in range(7):
            x = (k * 56 - q_ * 210) % 392 - 36
            c.poly([(x, 256), (x + 14, 226 + 6 * (k % 3)), (x + 30, 256)], GREEN if k % 2 else (54, 160, 80), 1)
    a.f.prop(t0, t + .4, ride)
    a.t = t
    if silly:
        # neigh
        y, pre = sg.sing_note("ah1", 78, 1.0, vib=0, glide_to=66)
        tt = np.arange(len(y)) / sg.FS
        a.voice.add(y * (.6 + .4 * np.sin(2 * np.pi * 11 * tt)), t + .15 - pre)
        a.f.key(t + .1, "wide", .08).key(t + 1.2, "wink", .12)
        a.m.head(t + .45, 1000, .35).head(t + 1.2, 720, .5).ears(t + .4, 2500, tr=.3)
        a.mouth(.3, t + 1.2, cy=206)
        a.eyes_to_beat(0, t)
        return a.finish(t + 2.1)
    a.mouths.append((.3, t + .4, dict(cy=206)))
    a.eyes_to_beat(0, t)
    a.f.key(t, "happy")
    a.m.ears(t + .25, 2300, tr=.2).head(t + .3, 880, .28)
    a.snd(fx.clap(3), t + .2, 1)
    return a.finish(t + 1.1)


SONGS = {"podul": podul, "alunelu": alunelu, "twinkle": twinkle, "jacques": jacques, "macdonald": macdonald,
         "cucaracha": cucaracha, "cancan": cancan, "blocks": blocks, "mountain": mountain, "gallop": gallop}
