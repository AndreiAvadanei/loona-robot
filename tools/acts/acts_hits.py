"""Twenty more songs: her own dance hits, and old tunes that go wrong. Each has a plain version and a sillier one."""
from __future__ import annotations

import math
from typing import List

import numpy as np
from PIL import Image

import foley as fx
import singer as sg
import songs as S
from acts_songs import DA, LA, LOO, NA, WA, animal_noise
from band import ORGAN, SAW, SQUARE, BandSong, cowbell, guitar, lead
from face import BROWN, GREEN, GREY, H, PINK, PURPLE, RED, SKY, W, WHITE, Canvas, heart, mouth, note, pose, star

DARK, LIME, GOLD = (44, 34, 54), (120, 226, 120), (232, 176, 120)
TAU = 2 * math.pi


def up(seq, st):
    return [(None if m is None else m + st, b) for m, b in seq]


def hop(a: BandSong, t: float, dy: float = -18, fall: float = 9) -> None:
    a.f.mods.append(lambda q, e: [x.__setitem__("y", x["y"] + dy * math.exp(-(q - t) * fall)) for x in e] if t <= q < t + 1 else None)


def look(a: BandSong, t0: float, t1: float, where) -> None:
    """Her eyes follow where(t) -> (-1..1, -1..1)."""
    def mod(q, e):
        if t0 <= q < t1:
            x, y = where(q)
            for s in e:
                s["gx"], s["gy"] = 1.0 * x, .9 * y
                s["x"] += 9 * x
                s["y"] += 8 * y
    a.f.mods.append(mod)


def close(a: BandSong, tail: float) -> BandSong:
    a.eyes_to_beat(0, a.t)
    return a.finish(a.t + tail)


def tada(a: BandSong, t: float) -> None:
    a.m.ears(t + .25, 2300, tr=.2).head(t + .3, 860, .28)


# ---------------------------------------------------------------- her own hits
def moped(a: BandSong, t: float, d: float, m0: float, m1: float, gain: float = .9) -> None:
    """She does the motor herself."""
    n = int(d / .072)
    for k in range(n):
        u = k / max(1, n - 1)
        a.say("da3" if k % 2 else "na1", m0 + (m1 - m0) * u + (1.5 if k % 2 else 0), .05, t + k * .072, gain * (.6 + .4 * u), vib=0, scoop=0, formant=1.15)
    a.snd(fx.engine(np.linspace(55 * 2 ** ((m0 - 60) / 24), 60 * 2 ** ((m1 - 60) / 12), 20), d + .1), t, .55)


def frog(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 301 + silly)
    bpm = 148 if silly else 140
    moped(a, .4, .55, 62, 67)
    moped(a, 1.05, .55, 62, 69)
    moped(a, 1.7, .9, 64, 79)
    a.f.key(.3, "squint").key(1.7, "wide", .5)
    a.m.shake(.4, .95, 22, 9).shake(1.05, 1.6, 26, 9).shake(1.7, 2.6, 34, 9).head(2.5, 900, .7)
    a.t = 2.75
    t0 = a.t
    a.part(S.FROG_A, bpm, NA, tp=9, move="bob+ears", face="smile")
    a.part(S.FROG_B, bpm, ["da3", "na1", "da2", "da1"], tp=9, move="sway+flap", face="happy", formant=1.1)
    a.band(t0, bpm, 4, None, "euro", .9)
    t1 = a.t  # the wild solo
    a.f.key(t1, "cross", .1)
    for k, (lo, hi) in enumerate(((64, 76), (67, 79), (62, 81))):
        moped(a, t1 + k * .85, .7, lo, hi)
        a.m.shake(t1 + k * .85, t1 + k * .85 + .7, 30, 9)
    a.m.turn(t1 + .1, t1 + 2.5, -360 if silly else 360)
    a.t = t1 + 2.6
    t2, fast = a.t, bpm * (1.22 if silly else 1.05)
    a.part(S.FROG_A, fast, LA, tp=11, move="bob+flap", face="wide", formant=1.12)
    a.part(S.FROG_B, fast, ["da3", "na1", "da2", "da1"], tp=11, move="sway+ears", face="happy", formant=1.12)
    a.band(t2, fast, 4, None, "euro", .95)
    t = a.t

    def rider(c: Canvas, q: float, u: float) -> None:
        s = 1.5 * math.sin(q * 60)
        for x in (84, 236):
            c.oval(x, 34 + s, 44, 15, GREEN)
            c.oval(x, 30 + s, 26, 7, LIME, ink=0)
        for d in (-1, 1):  # handlebars
            c.line([(160 + d * 92, 246), (160 + d * 118, 222 + s), (160 + d * 146, 226 + s)], GREY, 7, 3)
            c.line([(160 + d * 122, 222 + s), (160 + d * 146, 226 + s)], PURPLE, 11, 2.5)
    a.f.prop(.3, t + 2.4, rider)

    def smoke(c, q, u):
        for k in range(4):
            v = (q * 1.4 + k * .25) % 1
            c.oval(16, 206 - 110 * v, 4 + 8 * v, None, (122, 112, 140), ink=1)
    a.f.prop(.4, t, smoke)
    # and a fly for dinner
    fx_ = lambda q: (160 + 22 * math.sin(q * 5), 30 + 9 * math.sin(q * 9))
    end = t + 1.05

    def fly(c, q, u):
        x, y = fx_(q)
        for d in (-1, 1):
            c.oval(x + d * 7, y - 5 - 3 * math.sin(q * 70), 7, 4, (190, 200, 235), 30 * d, 1)
        c.oval(x, y, 6, 5, (120, 70, 150), ink=1.5)
    a.f.prop(t - 2.5, end, fly)
    a.snd(fx.tone(190, 1.0, SAW) * .3, t, .5)
    tongue = lambda c, q, u: c.line([(160, 204), (160, 204 - 172 * math.sin(math.pi * min(1, u)) ** .7)], PINK, 9, 3)
    a.f.prop(end - .1, end + .22, tongue)
    a.snd(fx.slide(True, .16), end - .1, .8)
    a.snd(fx.pop(420), end + .2, 1.2)
    look(a, t + .05, end, lambda q: (.35 * math.sin((q - t + 2.5) * 5), -.95))
    a.f.key(t, "wide", .1).key(end, "squint", .06).key(end + .45, "happy", .12)
    a.say("wa1", 60, .3, end + .55, 1, scoop=2, bend=(3, -4), formant=.8)
    a.say("wa1", 62, .34, end + 1.0, 1, scoop=2, bend=(3, -5), formant=.8)
    a.mouth(.3, end - .1, w=74)
    a.mouth(end + .3, end + 1.5, w=80)
    a.m.head(end, 930, .2).head(end + .35, 680, .2)
    tada(a, end + .6)
    return close(a, 2.9)


def shades(c: Canvas, dy: float = 0) -> None:
    for x in (84, 236):
        pts = [(x - 68, 54 + dy), (x + 68, 54 + dy), (x + 62, 162 + dy), (x + 30, 178 + dy), (x - 30, 178 + dy), (x - 62, 162 + dy), (x - 68, 54 + dy), (x + 60, 54 + dy)]
        c.line(pts, PURPLE, 6, 2.5)
    c.line([(150, 70 + dy), (170, 70 + dy)], PURPLE, 8, 2.5)


def pony(c: Canvas, x: float, y: float, s: float, q: float, d: int = 1) -> None:
    col = (170, 110, 190)
    for k, lx in enumerate((-14, -9, 9, 14)):
        w = 8 * math.sin(q * 16 + k * 1.7)
        c.line([(x + d * lx * s, y), (x + d * (lx + w) * s, y + 20 * s)], col, 4 * s, 1.5)
    c.oval(x, y, 20 * s, 10 * s, col)
    c.line([(x + d * 15 * s, y - 3 * s), (x + d * 24 * s, y - 20 * s)], col, 9 * s, 2)
    c.oval(x + d * 28 * s, y - 21 * s, 9 * s, 5.5 * s, col, 25 * d)
    c.line([(x + d * 14 * s, y - 10 * s), (x + d * 21 * s, y - 26 * s)], PINK, 4 * s, 1)
    c.line([(x - d * 19 * s, y - 3 * s), (x - d * 30 * s, y + (6 + 4 * math.sin(q * 16)) * s)], PINK, 4 * s, 1)


def whinny(a: BandSong, t: float, m: float = 78, g: float = 1.0) -> None:
    y, pre = sg.sing_note("ah1", m, .9, vib=0, glide_to=m - 12)
    q = np.arange(len(y)) / sg.FS
    a.voice.add(y * (.6 + .4 * np.sin(TAU * 11 * q)) * g, t - pre)


def horse(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 311 + silly)
    bpm = 132
    q = 60 / bpm
    a.f.key(.2, "squint")
    a.shout(.5, 64)
    a.t = .9
    t0 = a.t
    a.part(S.HORSE_TALK, bpm, DA + WA, tp=6, move="sway", face="squint", legato=.7)
    a.part(S.HORSE_TALK, bpm, WA + NA, tp=6, move="sway+ears", face="squint", legato=.7)
    a.band(t0, bpm, 4, None, "euro", .9)
    t1 = a.t  # it builds up ...
    a.part(S.HORSE_RISE, bpm, ["da2", "da1"], tp=6, move="bob", face="squint", legato=.6)
    a.snd(fx.drumroll(8 * q - .3), t1, .8)
    a.snd(fx.tone(np.geomspace(220, 1400, 40), 8 * q - .3, SAW) * .3, t1, .7)
    a.f.key(t1 + 4 * q, "wide", 3 * q)
    a.m.head(a.t - .1, 920, 1.2)
    t2 = a.t  # ... and off she rides
    for r in range(2):
        a.part(S.HORSE_DROP, bpm, ["wa1", "da3", "ye1", "da1"], tp=6, move="gallop+ears", face="squint", formant=1.05)
    a.band(t2, bpm, 4, None, "euro", 1.1)
    for k in range(16):
        for j, d in enumerate((0, .25, .5)):
            a.snd(fx.tick(760 + 200 * j), t2 + (k + d) * q, .9)
        if k % 4 == 3:
            a.shout(t2 + k * q, 66, g=.9)
    a.m.turn(t2 + 8 * q, t2 + 15.5 * q, 360)
    t = a.t
    if silly:  # the horse goes on without her
        a.snd(fx.slide(False, .5), t, .8)
        a.f.prop(t + .2, t + 1.7, lambda c, q_, u: pony(c, 20 + 300 * u if u < .93 else 330, 222, 1.0, q_))
        for k in range(12):
            a.snd(fx.tick(760 + 100 * (k % 3)), t + .2 + k * .11, .9 * (1 - k / 16))
        a.f.key(t + .15, "wide", .1).key(t + .3, "left", .1).key(t + 1.5, "right", 1.0).key(t + 2.0, "sad", .2)
        a.m.turn(t + .3, t + 1.5, -40).turn(t + 2.7, t + 3.3, 40)
        a.snd(fx.tone([900, 1500, 1500, 900, 1700], .55, (1, .1)) * .8, t + 2.05, .9)  # she whistles
        a.f.prop(t + 2.75, t + 3.6, lambda c, q_, u: pony(c, 330 - 170 * u, 222, 1.0, q_, -1))
        whinny(a, t + 2.8)
        a.f.key(t + 2.9, "happy", .15)
        a.f.prop(.3, t + .1, lambda c, q_, u: shades(c, 1.5 * math.sin(q_ * 14)))
        a.f.prop(t + 3.6, t + 4.6, lambda c, q_, u: pony(c, 160, 222, 1.0, .2, -1))
        a.mouth(.3, t + .2)
        tada(a, t + 3.2)
        return close(a, 4.6)
    whinny(a, t + .15)
    a.shout(t + .02, 66)
    a.f.prop(.3, t + 1.8, lambda c, q_, u: shades(c, 1.5 * math.sin(q_ * 14)))

    def lasso(c, q_, u):
        x, y = 160 + 6 * math.sin(q_ * 9), 26
        c.line([(x + 60 * math.cos(q_ * 9 + v), y + 13 * math.sin(q_ * 9 + v)) for v in np.linspace(0, TAU, 40)], GOLD, 4, 2)
    a.f.prop(t2, t + .1, lasso)

    def herd(c, q_, u):
        for k in range(2):
            pony(c, (q_ * 120 + k * 190) % 380 - 30, 224, .8, q_ + k)
    a.f.prop(t2, t + .1, herd)
    a.mouth(.3, t2 - .1)
    a.mouth(t + .1, t + 1.2)
    a.m.head(t + .45, 960, .35)
    a.m.ears(t + .4, 2500, tr=.3)
    return close(a, 1.9)


def fin(c: Canvas, x: float, s: float, col, d: int = 1) -> None:
    c.poly([(x - 20 * s * d, 236), (x + 2 * s * d, 236 - 42 * s), (x + 16 * s * d, 236)], col, 2.5)


def sea(c: Canvas, q: float, y0: float = 236, col=(72, 140, 220)) -> None:
    c.poly([(8, 250)] + [(x, y0 + 5 * math.sin(x * .07 + q * 4)) for x in range(8, 313, 8)] + [(312, 250)], col, 2)


def teeth(c: Canvas, k: float) -> None:
    """k = 0 open .. 1 shut; the two rows stop short of her eyes."""
    for x in range(34, 300, 28):
        c.poly([(x - 14, 13), (x + 14, 13), (x, 13 + 26 * k)], (168, 170, 206), 2)
        c.poly([(x - 14, 243), (x + 14, 243), (x, 243 - 40 * k)], (168, 170, 206), 2)


def sharks(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 321 + silly)
    fam = [(.55, 12, 1.2, NA, "smile", PINK), (.8, 7, 1.05, LA, "happy", PURPLE), (1.05, 0, .85, WA, "angry", SKY), (.95, 5, 1.0, LOO, "sleepy", GREY)]
    if silly:
        fam = [fam[2], fam[3], fam[0], (1.2, -5, .74, WA, "angry", (120, 90, 200))]
    bpm = 122
    a.snd(fx.tone([98, 104, 98, 104], .5, SAW) * .7, .3, .9)
    a.snd(fx.tone([98, 104], .3, SAW) * .7, .9, .9)
    a.f.key(.25, "left", .1).key(.85, "right", .1)
    a.t = 1.35
    t0 = a.t
    for k, (s, tp, fo, w, fc, col) in enumerate(fam):
        b, q = a.t, 60 / bpm
        a.part(S.SHARK, bpm, w, tp=tp, formant=fo, move="flap+" + ("sway" if k % 2 else "bob"), face=fc, legato=.6 if fc == "sleepy" else .9)
        d = 1 if k % 2 == 0 else -1
        a.f.prop(b, a.t, lambda c, q_, u, s=s, col=col, d=d: fin(c, 160 - d * (150 - 300 * u), s, col, d))
        for j in range(8):  # snap, snap
            a.snd(fx.clap(j), b + (j + .5) * q, .35 + .25 * s)
    a.band(t0, bpm, 8, None, "disco", .8)
    # swim for it
    t1, bp = a.t, 176
    a.shout(t1, 72, "ah1")
    a.part(S.SHARK, bp, NA, tp=12, formant=1.12, move="bob+flap", face="wide")
    a.part(up(S.SHARK, 1), bp, DA, tp=12, formant=1.12, move="sway+flap", face="wide")
    a.band(t1, bp, 4, None, "euro", .9)
    t2 = a.t
    a.f.prop(t1, t2, lambda c, q_, u: [fin(c, (40 + 90 * k + 40 * math.sin(q_ * 6 + k)), .6 + .2 * k, [PINK, PURPLE, SKY][k]) for k in range(3)])
    a.f.prop(.2, t2 + (.7 if silly else 2.4), lambda c, q_, u: sea(c, q_))
    if silly:  # too late
        a.f.prop(t2 + .1, t2 + 1.4, lambda c, q_, u: teeth(c, min(1, max(0, q_ * 4 - .3)) if q_ < 1.0 else 1 - (q_ - 1.0) * 2.5))
        a.snd(fx.thud(70, .4), t2 + .4, 1.4)
        a.snd(fx.clap(4), t2 + .4, 1.4)
        a.f.key(t2 + .35, "strain", .05).key(t2 + 1.5, "sly", .15).key(t2 + 2.6, "happy", .15)
        a.m.head(t2 + .45, 520, .2).head(t2 + 1.5, 760, .3).shake(t2 + 1.6, t2 + 2.3, 26, 9)
        a.snd(fx.raspberry(.65, 62, 4), t2 + 1.65, 1.5)  # the shark burps
        a.say("ye1", 80, .2, t2 + 2.6, .9)
        a.mouth(.3, t2)
        a.mouth(t2 + 1.6, t2 + 2.4, w=80)
        tada(a, t2 + 2.5)
        a.t = t2
        return close(a, 3.6)
    # safe: a long sigh
    a.say("loo2", 74, .8, t2 + .35, 1, glide_to=60, breath=.2)
    a.f.key(t2 + .3, "closed", .3).key(t2 + 1.4, "happy", .15)
    a.m.head(t2 + 1.1, 540, .7).head(t2 + 1.6, 850, .3)
    a.snd(fx.thud(90), t2 + 1.4, .6)
    a.mouth(.3, t2 + 1.8)
    a.m.ears(t2 + 1.6, 2300, tr=.25)
    return close(a, 2.4)


def pineapple(c: Canvas, x: float, y: float, s: float = 1.0, rot: float = 0) -> None:
    for k in (-2, -1, 0, 1, 2):
        c.poly([(x - 5 * s + k * 3 * s, y - 14 * s), (x + k * 9 * s, y - 38 * s + abs(k) * 5 * s), (x + 5 * s + k * 3 * s, y - 14 * s)], GREEN, 1.5)
    c.oval(x, y, 16 * s, 20 * s, (222, 170, 116))
    for k in (-1, 0, 1):
        c.line([(x - 11 * s, y + (k * 9 - 5) * s), (x + 11 * s, y + (k * 9 + 5) * s)], (160, 100, 90), 1.6)
        c.line([(x + 11 * s, y + (k * 9 - 5) * s), (x - 11 * s, y + (k * 9 + 5) * s)], (160, 100, 90), 1.6)


def apple(c: Canvas, x: float, y: float, s: float = 1.0) -> None:
    c.oval(x - 7 * s, y, 13 * s, 15 * s, (232, 84, 120))
    c.oval(x + 7 * s, y, 13 * s, 15 * s, (232, 84, 120), ink=0)
    c.line([(x, y - 13 * s), (x + 3 * s, y - 24 * s)], BROWN, 3 * s, 1)
    c.oval(x + 11 * s, y - 21 * s, 8 * s, 4 * s, GREEN, -25, 1.5)


def banana(c: Canvas, x: float, y: float, s: float = 1.0) -> None:
    c.line([(x + 22 * s * math.cos(v), y - 8 * s + 20 * s * math.sin(v)) for v in np.linspace(.2, 2.9, 20)], (222, 200, 128), 11 * s, 2.5)


def melon(c: Canvas, x: float, y: float, s: float = 1.0) -> None:
    c.oval(x, y, 22 * s, 18 * s, (52, 158, 82))
    for k in (-1, 0, 1):
        c.line([(x + k * 11 * s, y - 15 * s + abs(k) * 3), (x + k * 14 * s, y), (x + k * 11 * s, y + 15 * s - abs(k) * 3)], (28, 92, 50), 3 * s)


def fruit(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 331 + silly)
    bpm, q = 134, 60 / 134
    pairs = [(pineapple, apple), (banana, melon)] if not silly else [(banana, apple), (melon, pineapple)]
    a.f.key(.2, "sleepy", .2)
    a.t = .7
    a.band(a.t, bpm, 1, [43], "disco", .8)
    for k in range(8):
        a.snd(cowbell(), a.t + k * q / 2, .8 if k in (0, 3, 6) else .3)
    a.beats += [a.t + k * q for k in range(4)]
    a.m.wiggle(a.t, a.t + 4 * q, 8, 2 * q)
    a.t += 4 * q
    for r, (f1, f2) in enumerate(pairs):
        b = a.t
        # "I have a ..." and there it is
        for h, (fn, x) in enumerate(((f1, 44), (f2, 276))):
            a.part(S.FRUIT_SAY, bpm, LA if h == 0 else DA, tp=7 + 5 * h, move="", face="sleepy", legato=.7)
            t = a.t
            a.snd(fx.pop(520 + 200 * h), t, 1.0)
            a.say("ye2", 76 + 3 * h, .2, t + .02, 1.0, bend=(0, 3))
            a.f.key(t, "left" if h == 0 else "right", .1)
            a.m.ears(t + .15, *((2400, 1500) if h == 0 else (1500, 2400)), tr=.15).roll(t + .2, 60 if h == 0 else -60, .2)
            stop = b + 10 * q
            a.f.prop(t, stop, lambda c, q_, u, fn=fn, x=x: fn(c, x, 220 + 3 * math.sin(q_ * 14), min(1, q_ * 8)))
            a.t = t + 2 * q
            a.beats += [t, t + q]
        a.band(b, bpm, 3, None, "disco", .75)
        t = a.t  # crash
        a.m.roll(t, 0, .2).head(t + .5 * q, 880, .3).head(t + 2.1 * q, 520, .15).head(t + 3 * q, 780, .3)
        a.snd(fx.slide(True, 1.8 * q), t, .6)
        a.f.key(t, "squint", .3)
        for fn, x in ((f1, 44), (f2, 276)):
            a.f.prop(b + 10 * q, t + 2 * q + .02, lambda c, q_, u, fn=fn, x=x: fn(c, x + (160 - x) * max(0, u) ** 3 * .85, 220, 1))
        w = t + 2 * q
        a.shout(w, 60, "ah2", 1.4, .24)
        a.snd(fx.thud(95), w, 1.3)
        a.snd(fx.shatter(.4, r), w, .7)
        a.f.key(w, "cross", .05)
        hop(a, w, 12)
        a.f.prop(w, w + 2 * q, lambda c, q_, u, f1=f1, f2=f2: (f1(c, 160 - 12, 216 + 2 * math.sin(q_ * 14), 1), f2(c, 160 + 14, 224 + 2 * math.sin(q_ * 14), .85)))
        a.beats += [t, t + q, w, w + q]
        a.t = t + 4 * q
        if r == 0:
            a.t = b + 12 * q
            b2 = a.t
            a.part(S.FRUIT_DANCE, bpm, NA, tp=7, move="sway+ears", face="happy", formant=1.05)
            a.band(b2, bpm, 2, None, "disco", .85)
            a.f.prop(b2 + 2 * q, a.t, lambda c, q_, u: (f1_(c, 40, 222, .8), f2_(c, 280, 222, .8)))
    f1_, f2_ = pairs[0]
    b = a.t
    bp = bpm * (1.25 if silly else 1.05)
    a.part(S.FRUIT_DANCE, bp, DA + NA, tp=9, move="spin+ears", face="happy", formant=1.05)
    a.band(b, bp, 2, None, "disco", .95)
    t = a.t

    def rain(c, q_, u):
        for k in range(6):
            v = (q_ * .8 + k * .17) % 1
            [pineapple, apple, banana, melon][k % 4](c, 18 if k % 2 else 302, -20 + 240 * v, .6)
    a.f.prop(b, t, rain)
    a.shout(t, 62, "ah2", 1.3, .24)
    a.snd(fx.thud(95), t, 1.2)
    if silly:  # smoothie
        a.snd(fx.engine([120, 210, 210, 90], 1.3), t + .3, 1.0)
        a.m.shake(t + .3, t + 1.6, 38, 9)
        a.f.key(t + .3, "apart", .1).key(t + 1.7, "wide", .1).key(t + 2.1, "happy", .15)

        def glass(c, q_, u):
            k = min(1, q_ / 1.2)
            c.poly([(138, 200), (182, 200), (176, 246), (144, 246)], (92, 78, 110))
            c.poly([(144 - 3 * k, 244 - 38 * k), (176 + 3 * k, 244 - 38 * k), (174, 244), (146, 244)], PINK, 0)
            c.line([(166, 236), (178, 184)], GREEN, 4, 1.5)
        a.f.prop(t + .3, t + 3.2, glass)
        a.snd(fx.inflate(.5), t + 1.75, .8)
        a.say("ah1", 72, .5, t + 2.3, 1, bend=(0, 3, -4), breath=.15)
        a.f.key(t, "wide", .05)
        a.mouth(.3, t + .2, w=34)
        tada(a, t + 2.1)
        return close(a, 3.3)
    a.f.key(t, "cross", .05).key(t + .6, "wink", .15)
    a.mouth(.3, t + .5, w=34)
    a.f.prop(t, t + 1.3, lambda c, q_, u: (pineapple(c, 120, 222, 1), apple(c, 150, 226, .9), banana(c, 178, 222, .9), melon(c, 206, 226, .8)))
    tada(a, t + .4)
    return close(a, 1.6)


def chain(c: Canvas, q: float) -> None:
    for k in range(13):
        u = k / 12 * 2 - 1
        c.oval(160 + 104 * u, 206 + 34 * (1 - u * u) + 1.5 * math.sin(q * 13 + k), 7, 6, (236, 186, 128) if k % 2 else (206, 146, 104), 0, 2)
    star(c, 160, 240 + 1.5 * math.sin(q * 13), 9, (240, 200, 150), 0, 2)


def bill(c: Canvas, x: float, y: float, rot: float) -> None:
    r = math.radians(rot)
    f = lambda px, py: (x + px * math.cos(r) - py * math.sin(r), y + px * math.sin(r) + py * math.cos(r))
    c.poly([f(-14, -8), f(14, -8), f(14, 8), f(-14, 8)], (96, 196, 118), 2)
    c.oval(x, y, 5, 5, (40, 120, 70), ink=0)


def party(name: str, silly: bool) -> BandSong:
    """A wedding-party song with far too many trills."""
    a = BandSong(name, 341 + silly)
    bpm = 104 if not silly else 112

    def sigh(t):
        a.say("ah2", 76, .7, t, 1.1, bend=(0, 1, -1, 1, -2, 0, -5), vib=.8)
        a.f.key(t, "sad", .15)
        a.m.head(t + .3, 900, .3)
    sigh(.5)
    a.t = 1.45
    t0 = a.t
    a.part(S.PARTY_A, bpm, NA + LA, tp=2, move="sway+ears", face="sly")
    a.part(S.PARTY_B, bpm, DA + ["ye1"], tp=2, move="sway+flap", face="happy")
    a.band(t0, bpm, 4, [52, 53, 52, 52], "party", .9)
    t1 = a.t  # the keyboard shows off
    a.tune(up(S.PARTY_A, 0)[:9] + [(None, .5)], bpm, t1, 14, SAW, .5)
    fast = [(m + 14, .125) for m in (74, 75, 74, 72, 74, 72, 70, 69, 70, 69, 67, 66, 67, 66, 63, 62)]
    a.tune(fast + fast, bpm, t1 + 4 * 60 / bpm, 0, SQUARE, .5)
    a.band(t1, bpm, 2, [52, 53], "party", .9)
    a.f.key(t1, "brow", .15)
    a.m.wiggle(t1, t1 + 8 * 60 / bpm, 12, 60 / bpm * 2)
    a.beats += [t1 + k * 60 / bpm for k in range(8)]
    sigh(t1 + 6 * 60 / bpm)
    a.t = t1 + 8 * 60 / bpm
    bp = bpm * (1.08 if not silly else 1.3)
    t2 = a.t
    a.part(S.PARTY_A, bp, ["ye1", "na1", "la1", "na2"], tp=4, move="spin+ears", face="happy")
    a.part(S.PARTY_B, bp, NA, tp=4, move="sway+flap", face="wink" if not silly else "cross")
    a.band(t2, bp, 4, [54, 55, 54, 54], "party", 1.0)
    t = a.t
    a.f.prop(.3, t + 1.6, lambda c, q, u: chain(c, q))

    def money(c, q, u):
        for k in range(6 if silly else 4):
            v = (q * (.55 if silly else .4) + k * .29) % 1
            bill(c, (18 if k % 2 else 302) + 5 * math.sin(q * 3 + k), 14 + 186 * v, 40 * math.sin(q * 4 + k))
    a.f.prop(2.0, t + .6, money)
    a.shout(t, 68, g=1.1)
    a.shout(t + .3, 71, g=1.2)
    a.snd(fx.thud(80), t, 1.2)
    a.snd(fx.thud(80), t + .3, 1.2)
    a.mouths.append((.3, t + .7, dict(cy=196, w=44)))
    if silly:  # one note never ends
        a.say("ah1", 74, 2.0, t + .7, 1.0, bend=(0, 1, 0, 1, -1, 1, 0, 2, -1, 2, 0, 3, -2, -9), vib=1.0)
        a.f.key(t + .7, "closed", .15).key(t + 1.9, "strain", .3).key(t + 2.8, "wide", .06).key(t + 3.2, "happy", .15)
        a.mouths.append((t + .7, t + 2.9, dict(cy=196, w=60)))
        a.m.head(t + 1.8, 930, .9).head(t + 2.9, 480, .3)
        a.snd(fx.thud(90), t + 2.8, .9)
        a.f.prop(t + 1.6, t + 3.8, lambda c, q, u: chain(c, q))
        tada(a, t + 3.1)
        return close(a, 3.8)
    a.f.key(t, "sly", .12)
    tada(a, t)
    return close(a, 1.7)


def handset(c: Canvas, x: float, y: float, rot: float, col=PINK) -> None:
    r = math.radians(rot)
    f = lambda px, py: (x + px * math.cos(r) - py * math.sin(r), y + px * math.sin(r) + py * math.cos(r))
    c.line([f(-26, 4), f(-14, -9), f(14, -9), f(26, 4)], col, 11, 3)
    for s in (-1, 1):
        c.oval(*f(26 * s, 7), 10, 8, col, rot, 2)


def ring(a: BandSong, t: float, g: float = .8) -> None:
    y = fx.tone([1180, 1480] * 8, .42, (1, .3)) * .7
    a.snd(y, t, g)


def hello(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 351 + silly)
    bpm = 132
    for k in range(2):
        ring(a, .3 + k * .6)
        a.m.shake(.3 + k * .6, .72 + k * .6, 20, 9)
    a.f.key(.3, "wide", .08).key(1.4, "left", .12)
    a.f.prop(.25, 1.5, lambda c, q, u: handset(c, 160, 222 + (4 * math.sin(q * 60) if q % .6 < .42 else 0), 0))
    a.say("ah2", 66, .16, 1.6, 1)
    a.say("loo", 74, .3, 1.8, 1, bend=(0, 3))
    a.t = 2.3
    t0 = a.t
    a.part(S.HELLO_A, bpm, LA + NA, tp=0, move="sway+ears", face="happy")
    a.part(S.HELLO_B, bpm, ["ye1", "ah1", "ye2", "na1"], tp=0, move="bob+flap", face="smile")
    a.band(t0, bpm, 4, None, "euro", .95)
    t1 = a.t  # somebody else calls
    n = 2 if not silly else 4
    for k in range(n):
        ring(a, t1 + .15 + k * .5, .8 + .1 * k)
    voice = [(["wa2"], 55, .75, (0, -2)), (["ye1"], 84, 1.35, (0, 4)), (["loo"], 60, .8, (0, 0)), (["na1"], 80, 1.3, (0, 5))]
    a.f.key(t1, "brow", .1)
    b = t1 + .15 + n * .5
    if silly:  # a whole conversation
        for k in range(6):
            w, m, fo, bd = voice[k % 4]
            for j in range(3):
                a.say(w[0], m + (2 if j == 1 else 0), .1, b + k * .42 + j * .11, .9, formant=fo, bend=bd, vib=0)
            a.f.key(b + k * .42, ["left", "right"][k % 2], .08)
        b += 2.6
        a.snd(fx.tone(425, .3, (1, .2)), b, .7)
        a.snd(fx.tone(425, .3, (1, .2)), b + .5, .7)
        a.f.key(b, "squint", .1)
        b += 1.0
    else:
        a.say("ah2", 66, .14, b, 1)
        a.say("loo", 74, .24, b + .2, 1, bend=(0, 3))
        for j in range(3):
            a.say("wa2", 53 - j, .1, b + .6 + j * .13, 1, formant=.75, vib=0)
        a.f.key(b + .6, "wide", .1)
        b += 1.2
    a.f.prop(t1, b, lambda c, q, u: handset(c, 160, 222 + (4 * math.sin(q * 60) if q < n * .5 else 0), 0, GREEN))
    a.m.roll(t1 + .5, 90, .3).roll(b, 0, .3)
    a.t = b
    t2, bp = a.t, bpm * (1.06 if not silly else 1.2)
    a.part(S.HELLO_A, bp, NA + LA, tp=2, move="spin+ears", face="happy")
    a.part(S.HELLO_B, bp, ["ye1", "ah1", "ye2", "na1"], tp=2, move="sway+flap", face="wide" if silly else "wink")
    a.band(t2, bp, 4, None, "euro", 1.05)
    t = a.t

    def hearts(c, q, u):
        for k in range(4):
            v = (q * .5 + k * .25) % 1
            heart(c, (16 if k % 2 else 304) + 4 * math.sin(q * 3 + k), 216 - 180 * v, 9 + 3 * math.sin(q * 6 + k), PINK if k < 2 else PURPLE)
    a.f.prop(t0, t1, hearts)
    a.f.prop(t2, t + .5, hearts)
    for k in range(3):
        a.say("ye1", 74 - k, .12, t + .1 + k * .2, .9 - .2 * k, bend=(0, 3))
    a.snd(fx.thud(110, .12), t + .75, .9)
    a.f.prop(t, t + 1.0, lambda c, q, u: handset(c, 160, 222 + 14 * max(0, q - .6) * 2, 0))
    a.mouth(1.5, t1)
    a.mouth(t2 - .05, t)
    a.f.key(t + .8, "happy")
    tada(a, t + .4)
    return close(a, 1.7)


def flames(c: Canvas, q: float, k: float = 1.0) -> None:
    for i in range(12):
        x = 20 + i * 25.5
        h = (24 + 14 * math.sin(q * 13 + i * 2.1) + 8 * math.sin(q * 23 + i)) * k
        c.poly([(x - 15, 250), (x - 5 + 4 * math.sin(q * 9 + i), 250 - h * .6), (x + 3 * math.sin(q * 11 + i), 250 - h), (x + 7, 250 - h * .5), (x + 15, 250)], (232, 74, 130) if i % 2 else (190, 70, 210), 1.5)
        c.poly([(x - 7, 250), (x, 250 - h * .5), (x + 7, 250)], (250, 160, 190), 0)


def metal(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 361 + silly)
    bpm, q = (152 if not silly else 164), 60 / (152 if not silly else 164)
    a.big = 1.25
    for k in range(4):
        a.snd(fx.tick(1500), .4 + k * q, 1.3)
    a.f.key(.4, "angry", .2)
    a.t = .4 + 4 * q
    growl = dict(formant=.74)
    t0 = a.t
    a.snd(guitar(46, 4 * q), t0, 1.2)
    a.snd(fx.thud(65, .4), t0, 1.3)
    a.m.shake(t0, t0 + 3.5 * q, 30, 8).head(t0 + .3, 920, .25)
    a.f.key(t0, "wide", .05).key(t0 + 2 * q, "angry", .2)
    a.say("ah1", 66, 3.4 * q, t0 + .05, 1.0, breath=.4, formant=.8, bend=(0, 3, 4, -6), vib=1.2)
    a.beats += [t0 + k * q for k in range(4)]
    a.t = t0 + 4 * q
    t1 = a.t
    a.part(S.METAL_A, bpm, WA, tp=-6, move="nod2+ears", face="angry", **growl)
    a.part(S.METAL_A, bpm, ["wa2", "ah2", "da1", "wa1"], tp=-6, move="bob+flap", face="strain", **growl)
    a.band(t1, bpm, 4, None, "rock", 1.0)
    t2 = a.t  # guitar solo
    solo = [64, 67, 71, 76, 71, 67, 64, 67, 69, 72, 76, 81, 76, 72, 69, 72, 71, 74, 78, 83, 78, 74, 71, 74, 76, 79, 83, 88, 83, 79, 76, 79]
    a.tune([(m, .25) for m in solo], bpm, t2, -6, SAW, .62)
    a.band(t2, bpm, 2, [46, 41], "rock", .9)
    a.f.key(t2, "closed", .12).key(t2 + 4 * q, "strain", .15)
    a.m.roll(t2 + .5, 100, .4).roll(t2 + 4 * q, -100, .6).roll(t2 + 8 * q, 0, .4).turn(t2 + .2, t2 + 7.6 * q, 360 if not silly else -360)
    a.beats += [t2 + k * q for k in range(8)]

    def axe(c, q_, u):  # her guitar
        w = 3 * math.sin(q_ * 30)
        c.line([(168, 222 + w), (268, 196 + w)], BROWN, 7, 2)
        c.box(262, 188 + w, 280, 200 + w, PURPLE, 3, 2)
        c.oval(130, 228 + w, 24, 15, (214, 60, 110), -14)
        c.oval(158, 222 + w, 17, 11, (214, 60, 110), -14, 0)
        for k in (-2, 2):
            c.line([(120, 230 + w + k), (268, 194 + w + k)], WHITE, 1)
    a.f.prop(t2, t2 + 8 * q, axe)
    a.t = t2 + 8 * q
    t3 = a.t
    a.part(S.METAL_A, bpm, WA, tp=-6, move="nod2+flap", face="angry", **growl)
    a.band(t3, bpm, 2, None, "rock", 1.05)
    t = a.t
    a.f.prop(t0, t2, lambda c, q_, u: flames(c, q_))
    a.f.prop(t3, t + .3, lambda c, q_, u: flames(c, q_))
    if silly:  # a string goes
        a.snd(fx.boing(.8, 260), t + .1, 1.4)
        a.f.key(t + .1, "wide", .05).key(t + .7, "cross", .12)
        a.f.prop(t + .1, t + 1.4, lambda c, q_, u: c.line([(160 + 34 * u * math.sin(v * 9 + q_ * 30), 250 - 60 * v) for v in np.linspace(0, 1, 30)], WHITE, 2, 1.5))
        a.say("ah2", 70, .2, t + 1.0, .9, bend=(0, -4))
        a.m.head(t + .2, 940, .15).head(t + 1.0, 600, .4)
        t += 1.3
    else:
        a.snd(guitar(46, 1.2), t, 1.2)
        a.snd(fx.thud(65, .4), t, 1.3)
        a.f.key(t, "strain", .05)
        a.m.head(t + .15, 480, .14)
        t += 1.2
    # and then, all sweetness
    lull = [(76, .5), (79, .5), (84, .5), (83, .5), (79, 1.2)]
    a.tune(lull, 110, t + .1, -2, (1, .2, .1), .7, decay=4)
    for k, m in enumerate((72, 76, 79)):
        a.say("loo", m - 2, .3 + .3 * (k == 2), t + 1.4 + k * .36, .8)
    a.f.key(t + .1, "neutral", .3).key(t + 1.4, "happy", .2)
    a.f.prop(t + 1.3, t + 3.1, lambda c, q_, u: [heart(c, x, 216 - 60 * u, 12 * min(1, q_ * 4), PINK) for x in (18, 302)])
    a.m.head(t + 1.4, 740, .4).roll(t + 1.8, 80, .4).roll(t + 2.6, 0, .4)
    a.mouths.append((.8, t2, dict(w=72)))
    a.mouths.append((t3, t - .3, dict(w=72)))
    a.mouths.append((t, t + 3.1, dict(w=40)))
    a.eyes_to_beat(0, t - 1.0, 9)
    return a.finish(t + 3.2)


def robo(a: BandSong, w: str, m: float, d: float, t: float, g: float = 1.0, bend=None) -> None:
    y, pre = sg.sing_note(w, m, d, gain=g, vib=0, scoop=0, bend=bend)
    q = np.arange(len(y)) / sg.FS
    a.voice.add(y * (.62 + .38 * np.sign(np.sin(TAU * 55 * q))) * 1.15, t - pre)


def techno(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 371 + silly)
    a.f.blink = False
    SQ = dict(p=11, dome=0, notch=0, w=104, h=104)
    bpm, q = 128, 60 / 128
    say = ["da1", "da3", "wa1", "da2", "ye1", "na1"]
    a.snd(fx.beeps(4, .7), .3, .7)
    a.f.key(.1, "closed", .05).key(.5, pose("neutral", **SQ), .3)
    a.m.head(.2, 560, .1).head(1.0, 750, .5)
    a.t = 1.2

    def verse(bp, tp, words, st=0):
        b = a.t
        ev, a.t = sg.note_events(S.TECHNO_A, bp, b)
        for i, (t, d, m) in enumerate(x for x in ev if x[2] is not None):
            robo(a, words[i % len(words)], m + tp, d * .85, t)
            a.notes.append((t, d, m + tp))
        z = 60 / bp
        a.beats += [b + k * z for k in range(8)]
        for k in range(8):  # stiff, one joint at a time
            a.m.head(b + k * z + .12, 660 if k % 2 else 830, .1)
            if k % 2 == 0:
                a.m.turn(b + k * z, b + k * z + .3, 30 if k % 4 == 0 else -30)
            a.m.ears(b + (k + .5) * z + .1, *((2300, 800) if k % 2 else (800, 2300)), tr=.16)
        return b
    b0 = verse(bpm, 9, say)
    verse(bpm, 9, say[::-1])
    a.band(b0, bpm, 4, None, "techno", 1.0)
    t1 = a.t
    if silly:  # the record sticks
        for k in range(14):
            robo(a, "da3", 69, .07, t1 + k * .115, 1.0)
            a.snd(fx.thud(88, .08), t1 + k * .115, .8)
        a.f.key(t1, pose("cross", **SQ), .05)
        a.m.shake(t1, t1 + 1.6, 36, 8.7).head(t1 + 1.9, 940, .12).head(t1 + 2.1, 620, .1)
        a.snd(fx.thud(120, .2), t1 + 1.95, 1.5)  # she gives herself a knock
        a.snd(fx.tick(900), t1 + 1.95, 1.5)
        a.f.key(t1 + 1.95, pose("wide", **SQ), .05)
        a.t = t1 + 2.4
    else:  # the battery runs down
        for k in range(6):
            robo(a, say[k], 69 - k * 2.4, .16 + .05 * k, t1 + .2 * k + .035 * k * k, 1 - .1 * k, bend=(0, -2))
        a.snd(fx.tone(np.geomspace(330, 60, 30), 2.0, SAW) * .6, t1, .8)
        a.f.key(t1 + 1.2, pose("sleepy", **SQ), 1.0).key(t1 + 2.1, "closed", .4)
        a.m.head(t1 + 2.0, 420, 1.6).ears(t1 + 2.0, 700, tr=1.4)
        a.snd(fx.beeps(9, .6), t1 + 2.5, .8)
        a.f.key(t1 + 3.0, pose("wide", **SQ), .06)
        a.m.head(t1 + 3.2, 860, .3).ears(t1 + 3.2, 2300, tr=.3)

        def cell(c, q_, u):
            c.box(130, 214, 184, 240, GREY, 4)
            c.box(185, 221, 191, 233, GREY, 1, 1)
            n = max(0, 3 - int(q_ / .55)) if q_ < 2.4 else min(4, int((q_ - 2.4) / .12))
            for k in range(n):
                c.box(134 + 12 * k, 218, 143 + 12 * k, 236, LIME if n > 1 else RED, 1, 0)
        a.f.prop(t1, t1 + 3.2, cell)
        a.t = t1 + 3.3
    a.f.key(a.t, pose("happy" if not silly else "wide", **({} if not silly else SQ)), .1)
    bp = bpm * (1.1 if not silly else 1.28)
    b1 = verse(bp, 12, say)
    a.f.key(a.t, pose("squint", **{**SQ, "h": 46}), .1)
    verse(bp, 12, say[::-1])
    a.band(b1, bp, 4, None, "techno", 1.1)
    t = a.t

    def bars(c, q_, u):
        lv = a.level2(q_ + .3)
        for side in (0, 1):
            for k in range(3):
                h = int(1 + 6 * min(1, lv * (.55 + .45 * abs(math.sin(q_ * 11 + k * 2 + side)))))
                for j in range(h):
                    x = (8 if side == 0 else 280) + k * 11
                    c.box(x, 240 - j * 10, x + 8, 247 - j * 10, LIME if j < 3 else PURPLE if j < 5 else PINK, 1, 1)
    a.f.prop(.3, t, bars)
    robo(a, "da1", 57, .5, t + .05, 1.1)
    a.snd(fx.thud(70, .4), t + .05, 1.3)
    a.f.key(t + .05, pose("neutral", **SQ), .05).key(t + .9, "wink", .1)
    a.snd(fx.bell(1400, .6), t + .9, .8)
    for t0_, t1_ in ((.3, t1), (t1 + 3.3 if not silly else t1, t + .7)):
        a.f.prop(t0_, t1_, lambda c, q_, u, t0_=t0_: [c.box(132 + 8 * k, 218 - 13 * lv, 138 + 8 * k, 218 + 13 * lv + 2, PINK, 1, 1) for k in range(7) for lv in [min(1, a.level(t0_ + q_)) * (.4 + .6 * abs(math.sin(k * 1.9 + q_ * 20)))]])
    tada(a, t + .7)
    return close(a, 1.9)


def yodel(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 381 + silly)
    bpm, q = 184, 60 / 184

    def line(seq, bp, tp, g=1.0, move=True, fo=1.0):
        """Low notes from the chest, high ones flip over."""
        b = a.t
        ev, a.t = sg.note_events(seq, bp, b)
        for i, (t, d, m) in enumerate(ev):
            high = m >= 71
            a.notes.append((t, d, m + tp))
            a.say("ye1" if high else ["loo", "la1"][i % 2], m + tp, d * .92, t, g * (1.1 if high else .95), formant=fo * (1.14 if high else .96), scoop=-4 if high else 1)
            if high:
                a.m.ears(t + .1, 2400, tr=.12).ears(t + d + .08, 1300, tr=.14)
        z = 60 / bp
        n = int(round((a.t - b) / z))
        a.beats += [b + k * z for k in range(0, n, 3)]
        for k in range(0, n, 3):
            a.m.roll(b + (k + 2) * z, 85 if (k // 3) % 2 else -85, 2 * z)
        a.m.roll(a.t + .2, 0, .3)
        return b, z
    a.f.key(.3, "happy")
    # one long call first
    a.say("la1", 62, .35, .5, 1)
    a.say("ye1", 74, .3, .85, 1.1, formant=1.14)
    a.say("loo", 67, .3, 1.15, 1)
    a.say("ye1", 79, .8, 1.45, 1.1, formant=1.16, vib=.6)
    a.m.head(1.6, 930, .8).ears(1.6, 2500, tr=.5)
    for k, g in enumerate((.35, .14)):  # the valley answers
        at = 2.55 + k * .55
        if silly:
            continue
        a.say("ye1", 74, .2, at, g, formant=1.14)
        a.say("ye1", 79, .3, at + .2, g, formant=1.16)
    if silly:  # somebody else answers
        animal_noise(a, "sheep", 2.6, 1.1)
        a.f.key(2.55, "wide", .08)
        a.m.turn(2.7, 3.2, 35).turn(3.3, 3.7, -35)
    else:
        a.f.key(2.5, "left", .12).key(3.0, "right", .12)
    a.t = 3.8
    a.f.key(3.7, "happy", .1)
    b, z = line(S.YODEL_A, bpm, 2)
    line(S.YODEL_B, bpm, 2)
    a.band(b, bpm, 8, [50, 50, 45, 45, 50, 45, 50, 45], "waltz", 1.0)
    if silly:  # a duet
        for r in range(2):
            t = a.t
            a.say("ye1", 76 + 2 * r, .22, t, 1.1, formant=1.15)
            a.say("loo", 69 + 2 * r, .22, t + .24, 1)
            a.say("ye1", 81 + r, .4, t + .48, 1.1, formant=1.15)
            animal_noise(a, "sheep", t + 1.05, 1.1)
            a.f.key(t, "happy", .08).key(t + 1.05, "left" if r else "right", .08)
            a.m.head(t + .5, 900, .3).head(t + 1.2, 640, .3)
            a.t = t + 1.8
        a.f.key(a.t, "wide", .1)
    bp = bpm * (1.1 if not silly else 1.3)
    b, z = line(S.YODEL_B, bp, 4, fo=1.03)
    a.f.key(b, "wink" if not silly else "squint", .1)
    a.m.turn(b, a.t, 360)
    b2, _ = line(S.YODEL_B[:-2] + [(72, 3)], bp, 4, fo=1.03)
    a.f.key(b2, "happy", .1)
    a.band(b, bp, 8, [52, 47, 52, 47, 52, 47, 52, 52], "waltz", 1.05)
    t = a.t
    a.say("ye1", 83, .9, t + .05, 1.1, formant=1.18, vib=.8)
    a.f.key(t + .05, "closed", .1).key(t + 1.0, "happy", .12)

    def alps(c, q_, u):
        for x, s, col in ((20, 1.0, (112, 92, 190)), (300, 1.1, (112, 92, 190)), (66, .62, (92, 140, 210)), (256, .7, (92, 140, 210))):
            c.poly([(x - 34 * s, 248), (x, 248 - 58 * s), (x + 34 * s, 248)], col, 2)
            c.poly([(x - 10 * s, 248 - 41 * s), (x, 248 - 58 * s), (x + 10 * s, 248 - 41 * s), (x + 3 * s, 248 - 36 * s), (x - 4 * s, 248 - 42 * s)], (222, 222, 244), 0)
        w = 1.5 * math.sin(q_ * 8)  # a hat with a feather
        c.poly([(136, 32 + w), (142, 9 + w), (160, 13 + w), (178, 9 + w), (184, 32 + w)], (70, 160, 92))
        c.line([(112, 34 + w), (208, 34 + w)], (54, 132, 76), 8, 2.5)
        c.line([(178, 28 + w), (194, 12 + w), (204, 7 + w)], PINK, 5, 1.5)
    a.f.prop(.2, t + 2.0, alps)
    if silly:
        def lamb(c, q_, u):
            y = 232 + 26 * (1 - min(1, q_ * 5)) + 2 * math.sin(q_ * 20)
            for k in range(6):
                c.oval(160 + 17 * math.cos(k * TAU / 6), y - 2 + 9 * math.sin(k * TAU / 6), 9, None, (206, 196, 236), ink=1.5)
            c.oval(160, y, 12, 13, (90, 70, 100), ink=1.5)
            for d in (-1, 1):
                c.oval(160 + d * 5, y - 3, 3, None, WHITE, ink=0)
        a.f.prop(2.55, 3.6, lamb)
        a.f.prop(t + .9, t + 2.0, lamb)
        animal_noise(a, "sheep", t + 1.1, 1.1)
        a.mouths += [(.3, 2.5, {}), (3.7, t + .9, dict(cy=210, w=50))]
    else:
        a.mouths.append((.3, t + 1.1, {}))
    tada(a, t + .4)
    return close(a, 2.1)


def cluck(a: BandSong, t: float, m: float, long: bool = False, g: float = 1.0) -> None:
    if long:
        a.say("da1", m, .1, t, g, formant=1.25, bend=(0, 2), vib=0)
        a.say("ah1", m + 4, .28, t + .1, g * 1.1, formant=1.25, bend=(0, 6, 1), vib=0, scoop=-5)
    else:
        a.say("da3", m, .06, t, g, formant=1.25, bend=(0, 3), vib=0)


def hen(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 391 + silly)
    bpm = 120

    def verse(bp, tp, fc, move):
        b = a.t
        ev, a.t = sg.note_events(S.HEN, bp, b)
        for t, d, m in ev:
            cluck(a, t, m + tp, d > .4 * 60 / bp * 2)
            a.notes.append((t, d, m + tp))
        z = 60 / bp
        a.beats += [b + k * z for k in range(8)]
        a.f.key(b - .05, fc)
        a.dance(move, b, z, 8, a.t)
        for k in range(8):  # pecking
            a.f.mods.append(lambda q, e, at=b + k * z: [x.__setitem__("x", x["x"] + (8 if k % 2 else -8) * math.exp(-(q - at) * 9)) for x in e] if at <= q < at + z else None)
        return b
    for k, t in enumerate((.4, .75, 1.0)):
        cluck(a, t, 66, k == 2)
    a.f.key(.4, "left", .06).key(.75, "right", .06).key(1.0, "wide", .06)
    a.m.head(.5, 660, .1).head(.7, 780, .12).head(.85, 660, .1).head(1.05, 880, .12)
    a.t = 1.7
    b = verse(bpm, 4, "smile", "bob+flap")
    verse(bpm, 4, "happy", "sway+flap")
    a.band(b, bpm, 4, None, "disco", 1.0)
    b = a.t
    bp = bpm * (1.06 if not silly else 1.25)
    b1 = verse(bp, 6, "wink" if not silly else "wide", "spin+flap")
    verse(bp, 6, "happy" if not silly else "cross", "bob+flap")
    a.band(b1, bp, 4, None, "disco", 1.05)
    t = a.t

    def bird(c, q, u):
        w = 2 * math.sin(q * 25)
        for x, y, r in ((144, 26, 11), (160, 18, 13), (176, 26, 11)):  # comb
            c.oval(x, y + w, r, None, (232, 70, 118), ink=2.5)
        o = 13 * min(1, a.level(q + .3))
        c.poly([(134, 200 - o * .3), (160, 184 - o * .4), (186, 200 - o * .3), (160, 208)], (238, 150, 122))
        c.poly([(140, 207 + o), (180, 207 + o), (160, 220 + o)], (204, 104, 104))
    a.f.prop(.3, t + 2.6 + .9 * silly, bird)

    def lights(c, q, u):
        for k in range(8):
            if (k + int(q * 4)) % 2:
                c.oval(11 if k % 4 < 2 else 309, 36 + 26 * k, 6, 5, [PINK, LIME, PURPLE, SKY][(k + int(q * 4)) % 4], ink=2)
    a.f.prop(1.6, t, lights)
    # and out comes an egg
    a.f.key(t + .05, "strain", .15)
    a.m.shake(t + .1, t + 1.0, 26, 9)
    for k in range(5):
        cluck(a, t + .1 + k * .16, 64 + k * 1.5)
    a.snd(fx.pop(380), t + 1.05, 1.4)
    cluck(a, t + 1.25, 69, True, 1.1)
    a.f.key(t + 1.05, "wide", .05)
    hop(a, t + 1.05, -22)
    crack = 2.0

    def egg(c, q, u):
        y = 234 + 2 * math.sin(q * 9)
        if silly and q > crack - 1.05:
            c.oval(214, y - 6, 11, 11, (232, 196, 130))
            for d in (-1, 1):
                c.oval(214 + d * 4, y - 8, 2.2, None, (30, 14, 20), ink=0)
            c.poly([(210, y - 5), (218, y - 5), (214, y - 1)], (232, 110, 110), 0)
            c.poly([(202, y), (206, y - 5), (210, y), (214, y - 5), (218, y), (222, y - 5), (226, y), (222, y + 10), (206, y + 10)], (228, 220, 240), 2)
        else:
            c.oval(214, y - 4, 11, 14, (228, 220, 240))
    a.f.prop(t + 1.05, t + 2.6 + .9 * silly, egg)
    if silly:
        a.snd(fx.shatter(.25, 3), t + crack, .7)
        for k in range(3):
            a.say("ye1", 86, .07, t + crack + .25 + k * .2, .8, formant=1.4, bend=(0, 4), vib=0)
        a.f.key(t + crack + .1, "right", .1).key(t + crack + .8, "happy", .12)
        tada(a, t + crack + .6)
        return close(a, 3.5)
    a.f.key(t + 1.7, "happy", .15)
    tada(a, t + 1.5)
    return close(a, 2.6)


# ---------------------------------------------------------------- old tunes that go wrong
def danube(name: str, silly: bool) -> BandSong:
    """The most elegant waltz in the world, answered from behind."""
    a = BandSong(name, 401 + silly)
    bpm = 178
    q = 60 / bpm
    a.f.key(.2, "closed", .2)
    a.t = .8
    hi, mid, top = 147, 123, 196
    puffs = []

    def toot(t, f, d=.24, g=1.7):
        a.snd(fx.raspberry(d, f, int(t * 100)), t, g)
        puffs.append(t)
        a.m.head(t + .1, 830, .1).head(t + .3, 720, .18)
        hop(a, t, -9, 12)
    lines = [(0, hi, mid), (0, hi, 131), (2, top, hi), (3, top, 165)]
    if silly:
        lines = [lines[0], lines[2], lines[3]]
    b0 = a.t
    for k, (i, f1, f2) in enumerate(lines):
        b = a.t
        a.part(S.DANUBE[i], bpm, LOO if k % 2 == 0 else LA, tp=5, move="", face="closed", up=1)
        a.m.roll(b + 3 * q, 80, 2.4 * q).roll(b + 6 * q, -80, 2.4 * q)
        for n, (at, f) in enumerate(((6, f1), (7, f1), (9, f2), (10, f2))):
            toot(b + at * q, f)
            a.f.key(b + at * q, "wide" if n < 2 else ("left" if n == 2 else "right"), .05)
        a.f.key(b + 11.4 * q, "sly" if k < len(lines) - 1 else "happy", .12)
    b1 = a.t
    a.part(S.DANUBE_END, bpm, LA + LOO, tp=5, move="", face="happy", up=1)
    for k in range(4):
        a.m.turn(b1 + (1 + 6 * k) * q, b1 + (7 + 6 * k) * q, 180)
    a.band(b0 + q, bpm, (b1 - b0) / q / 3, None, "waltz", .9)
    a.band(b1 + q, bpm, 8, None, "waltz", .95)
    t = a.t
    if silly:  # the grand finale
        a.f.key(t + .1, "strain", .3)
        a.m.shake(t + .2, t + 1.2, 30, 9)
        a.snd(fx.inflate(.8), t + .2, .8)
        toot(t + 1.3, 74, 1.5, 2.3)
        a.f.key(t + 1.3, "wide", .06).key(t + 2.7, "cross", .15).key(t + 3.4, "happy", .15)
        a.m.turn(t + 1.35, t + 2.75, 360)
        puffs.extend((t + 1.6, t + 1.9, t + 2.2, t + 2.5))
        a.say("ah2", 78, .2, t + 3.0, .9, bend=(0, 5))
    else:
        toot(t + .25, 150, .13, 1.4)
        a.f.key(t + .25, "wide", .05).key(t + .9, "wink", .12)
        a.say("ye1", 79, .16, t + .8, .8)

    def clouds(c, q_, u):
        for k, p in enumerate(puffs):
            v = (q_ - p) / 1.0
            if 0 <= v < 1:
                x = 40 - 26 * v if k % 2 else 280 + 26 * v
                for j in range(3):
                    c.oval(x + 12 * (j - 1), 232 - 30 * v - (6 if j == 1 else 0), (7 + 7 * v) * (1 - v * .5), None, (120, 196, 110), ink=1.5)
    a.f.prop(0, t + 4, clouds)
    a.mouth(.6, t + .1, w=46)
    a.mouth(t + (2.9 if silly else .7), t + (3.3 if silly else 1.1))
    tada(a, t + (3.1 if silly else .8))
    return close(a, 4.2 if silly else 2.0)


def bolt(c: Canvas, x: float, d: int = 1) -> None:
    c.poly([(x, 8), (x + 13 * d, 10), (x + 4 * d, 44), (x + 15 * d, 44), (x - 8 * d, 96), (x - 1 * d, 58), (x - 11 * d, 58)], (190, 150, 255), 2)


def fate(name: str, silly: bool) -> BandSong:
    """Fate knocks at the door. Loona goes and looks."""
    a = BandSong(name, 411 + silly)
    bpm = 126
    q = 60 / bpm
    a.f.key(.3, "angry", .3)
    a.m.head(.6, 640, .4)
    a.t = .8

    def grand(seq, tp, g=1.0):
        b = a.t
        a.part(seq, bpm, ["da2", "da1", "da2", "da1"], tp=tp, move="", face=None, gain=g, stay=True)
        a.part(seq, bpm, ["wa2", "wa2", "wa2", "wa1"], tp=tp - 12, move="", face=None, gain=.8 * g, formant=.8)
        a.tune(seq, bpm, b, tp - 12, SAW, .5)
        return b
    b = grand(S.FATE, 3, 1.1)
    for at in (1.5, 6.0):
        t = b + at * q
        a.f.key(t, "wide", .04).key(t + .5, "angry", .3)
        a.snd(fx.thud(60, .5), t, 1.6)
        a.snd(fx.rubble(.8, int(at)), t + .05, .7)
        a.m.head(t + .14, 930, .14).head(t + 1.0, 660, .5).ears(t + .15, 2500, tr=.15).ears(t + 1.0, 1300, tr=.4)
        a.f.prop(t, t + .5, lambda c, q_, u: (bolt(c, 22), bolt(c, 298, -1)) if (q_ * 14) % 2 < 1.4 else None)
    a.m.shake(b + 1.5 * q, b + 2.6 * q, 26, 8).shake(b + 6 * q, b + 7.2 * q, 26, 8)
    if silly:  # knock knock knock KNOCK
        t = a.t + .2
        for k, at in enumerate((0, .2, .4, .6)):
            for j in range(1):
                a.snd(fx.thud(210, .09), t + at, 1.6 if k < 3 else 2.2)
        a.f.key(t, "left", .08).key(t + .9, "right", .1).key(t + 1.5, "brow", .12)
        a.m.turn(t + .1, t + .5, 25).turn(t + .9, t + 1.4, -25)
        a.say("loo", 72, .3, t + 1.5, .9, bend=(0, 4))
        for k, at in enumerate((0, .16, .32, .5)):  # a very small Fate
            a.say("ye1", 88 if k < 3 else 84, .1 if k < 3 else .3, t + 2.1 + at, .8, formant=1.4, vib=0)
        a.f.key(t + 2.1, "down", .1).key(t + 2.9, "happy", .12)

        def mouse(c, q_, u):
            y = 236 + 24 * max(0, 1 - q_ * 6)
            for d in (-1, 1):
                c.oval(160 + d * 12, y - 15, 9, None, (206, 160, 190))
            c.oval(160, y, 15, 14, (170, 150, 180))
            for d in (-1, 1):
                c.oval(160 + d * 5, y - 3, 2.4, None, (20, 10, 20), ink=0)
            c.oval(160, y + 4, 3, 2.2, PINK, ink=0)
        a.f.prop(t + 1.9, t + 3.3, mouse)
        a.t = t + 3.2
        a.mouth(.6, t)
        a.mouth(t + 1.4, t + 1.9)
    else:
        a.mouth(.6, a.t)
    # so everybody dances
    bpm = 138 if not silly else 150
    b = a.t
    a.part(S.FATE_RUN, bpm, DA + NA, tp=3, move="sway+ears", face="smile")
    a.part(S.FATE_RUN[:len(S.FATE_RUN) // 2 + 1], bpm, LA, tp=5, move="spin+flap", face="happy", formant=1.05)
    n = round((a.t - b) * bpm / 60 / 4, 2)
    a.band(b, bpm, n, None, "disco", 1.0)
    a.note_rain(b, a.t, .7)
    a.mouth(b - .1, a.t)
    t = a.t + .1
    a.t = t
    b = grand(S.FATE[:4], 3, 1.15)
    a.f.key(b, "squint", .05).key(b + 1.5 * q, "wide", .04)
    a.snd(fx.thud(60, .5), b + 1.5 * 60 / bpm, 1.6)
    a.f.prop(b + 1.5 * 60 / bpm, b + 1.5 * 60 / bpm + .5, lambda c, q_, u: (bolt(c, 22), bolt(c, 298, -1)))
    a.m.head(b + .8, 940, .2)
    a.f.key(a.t - .1, "wink", .12)
    a.mouth(b, a.t)
    tada(a, a.t)
    return close(a, 1.3)


def bowler(c: Canvas, q: float, y: float = 0, rot: float = 0) -> None:
    y += 1.5 * math.sin(q * 11)
    c.poly([(126, 33 + y), (128, 16 + y), (142, 7 + y), (178, 7 + y), (192, 16 + y), (194, 33 + y)], DARK)
    c.line([(104, 35 + y), (216, 35 + y)], (74, 58, 92), 8, 2.5)
    c.line([(128, 27 + y), (192, 27 + y)], PINK, 5)


def moustache(c: Canvas, q: float, y: float = 192) -> None:
    y += 1.5 * math.sin(q * 11)
    c.poly([(160, y - 5), (142, y - 9), (128, y + 6), (146, y + 7), (160, y + 1), (174, y + 7), (192, y + 6), (178, y - 9)], DARK, 0)
    c.line([(160, y - 5), (142, y - 9), (128, y + 6), (146, y + 7), (160, y + 1), (174, y + 7), (192, y + 6), (178, y - 9), (160, y - 5)], (130, 100, 160), 2.5)


def ragtime(name: str, silly: bool) -> BandSong:
    """A silent film with a pianist in a hurry."""
    a = BandSong(name, 421 + silly)
    bpm = 184
    for k in range(18):  # the projector
        a.snd(fx.tick(900), .1 + k * .045, .5)
    a.f.key(.2, "squint", .1).key(.8, "wide", .1)
    a.t = 1.0
    b = a.t
    a.part(S.RAGTIME_A, bpm, DA, tp=2, move="sway+ears", face="smile", up=1)
    a.tune(S.RAGTIME_A, bpm, b, 14, (1, .5, .25, .12), .45, decay=7)
    b2 = a.t
    a.part(S.RAGTIME_B, bpm, NA, tp=2, move="bob+ears", face="brow", up=1)
    a.tune(S.RAGTIME_B, bpm, b2, 14, (1, .5, .25, .12), .45, decay=7)
    a.band(b + 60 / bpm, bpm, 7.75, None, "oompah", 1.0)
    t = a.t
    if silly:  # enter a banana peel
        def peel(c, q, u):
            x = 300 - 140 * min(1, q / .7)
            for d in (-1, 0, 1):
                c.line([(x, 234), (x + d * 15, 242 + abs(d) * 2)], (222, 200, 128), 7, 2)
            c.line([(x, 234), (x + 2, 224)], (222, 200, 128), 6, 2)
        a.f.prop(t, t + .95, peel)
        a.f.key(t, "right", .1).key(t + .7, "wide", .05).key(t + 1.7, "apart", .1)
        a.snd(fx.slide(True, .5), t + .75, 1.0)
        a.snd(fx.slide(False, .6), t + 1.15, 1.0)
        a.snd(fx.thud(75, .4), t + 1.75, 1.6)
        a.snd(fx.shatter(.6), t + 1.8, .7)
        a.m.turn(t + .7, t + 1.82, 360).head(t + 1.1, 1000, .3).head(t + 1.85, 380, .3).head(t + 3.3, 750, .6)
        a.m.ears(t + 1.1, 2500, tr=.25).ears(t + 1.85, 700, tr=.25)
        a.say("ah1", 74, .9, t + .8, 1.1, bend=(0, 5, 7, -10))
        a.f.prop(.6, t + .75, lambda c, q, u: bowler(c, q))
        a.f.prop(t + .75, t + 1.9, lambda c, q, u: bowler(c, 0, 20 - 60 * math.sin(math.pi * min(1, u))))  # the hat takes off
        a.f.prop(t + 1.8, t + 3.2, lambda c, q, u: [star(c, 160 + 120 * math.cos(q * 4 + k * TAU / 4), 26 + 10 * math.sin(q * 4 + k * TAU / 4), 9, [PINK, PURPLE, LIME, SKY][k], q * 3) for k in range(4)])
        a.f.key(t + 3.0, "smile", .2)
        a.beats += [t + 1.75]
        a.t = t + 3.3
        a.f.prop(t + 3.2, a.t + 60, lambda c, q, u: bowler(c, q, 3 + 3 * math.sin(q)))
        a.mouth(t + .7, t + 1.9, cy=222)
    else:
        a.f.prop(.6, 90, lambda c, q, u: bowler(c, q))
    a.f.prop(.6, 90, lambda c, q, u: moustache(c, q))

    def cane(c, q, u):
        v = q * 7
        x, y = 296, 196
        dx, dy = 30 * math.sin(v), 30 * math.cos(v)
        c.line([(x - dx * .5, y - dy * .6), (x + dx * .5, y + dy * .9)], (200, 130, 150), 4.5, 2)
    a.f.prop(1.0, t, cane)
    bp = bpm * (1.12 if not silly else 1.25)
    b = a.t
    a.part(S.RAGTIME_A, bp, LA + DA, tp=4, move="spin+ears", face="happy", up=1)
    a.tune(S.RAGTIME_A, bp, b, 16, (1, .5, .25, .12), .45, decay=7)
    a.band(b + 60 / bp, bp, 3.75, None, "oompah", 1.05)
    t2 = a.t
    for k, m in enumerate((86, 81, 86)):  # shave and a haircut, more or less
        a.snd(fx.tone(sg.hz(m), .3, (1, .5, .25), 7) * .6, t2 + k * .2, .8)
        a.snd(fx.thud(90, .15), t2 + k * .2, .8)
    a.f.key(t2, "smile", .1).key(t2 + .5, "wink", .1)
    a.f.prop(t2 + .5, t2 + 1.9, lambda c, q, u: c.text(160, 234, "FIN", 22, (224, 216, 240), 0, 3))
    a.mouths.append((.8, t2 + .1, dict(cy=216, w=40)))
    tada(a, t2 + .2)
    a.f.props = [(p0, min(p1, t2 + 1.9), fn, bh) for p0, p1, fn, bh in a.f.props]
    return close(a, 1.9)


def bee(c: Canvas, x: float, y: float, q: float, s: float = 1.0) -> None:
    for d in (-1, 1):
        c.oval(x + d * 7 * s, y - 10 * s - 3 * math.sin(q * 90), 7 * s, 9 * s, (186, 206, 240), 28 * d, 1.5)
    c.oval(x, y, 13 * s, 9 * s, (236, 180, 96))
    for k in (-5, 3):
        c.line([(x + k * s, y - 7 * s), (x + k * s, y + 7 * s)], DARK, 4 * s)
    c.oval(x + 12 * s, y - 1 * s, 6 * s, None, DARK, ink=1)


def bumble(name: str, silly: bool) -> BandSong:
    """She sings the bee, and the bee does not like it."""
    a = BandSong(name, 431 + silly)
    bpm = 150 if not silly else 162
    W2 = ["da3", "na1", "da2", "la2"]
    at = lambda t: (160 + 150 * math.sin(t * 2.3 + .6 * math.sin(t * 1.1)), 24 + 10 * math.sin(t * 7) if math.cos(t * 1.15) > 0 else 232 + 8 * math.sin(t * 7))
    a.t = 1.1
    a.f.key(.3, "left", .15)
    b = a.t
    a.part(S.BUMBLE_RUN, bpm, W2, tp=-5, move="", face="wide", legato=.9)
    a.part(S.BUMBLE_A, bpm, W2, tp=7, move="ears", face="neutral")
    a.part(S.BUMBLE_A, bpm, W2, tp=7, move="bob", face="neutral")
    a.part(S.BUMBLE_B, bpm, W2, tp=7, move="ears", face="wide")
    a.part(S.BUMBLE_B, bpm, W2, tp=7, move="bob", face="squint")
    if silly:  # out of breath
        t = a.t
        a.say("ah2", 64, .5, t + .05, .8, breath=.6, bend=(-6, 3))
        a.snd(fx.whoosh(.5), t + .05, .9)
        a.f.key(t, "strain", .1).key(t + .5, "wide", .1)
        a.m.head(t + .45, 940, .4)
        a.t = t + .65
    a.part(S.BUMBLE_A, bpm * 1.08, W2, tp=8, move="ears", face="wide", formant=1.1)
    a.part(S.BUMBLE_B, bpm * 1.12, W2, tp=8, move="bob", face="squint", formant=1.1)
    a.part(S.BUMBLE_RUN[::-1], bpm * 1.18, W2, tp=4, move="ears", face="wide", formant=1.1)
    a.band(b, bpm, 5, [-40, -40, -40, -45, -45], "oompah", .8)
    t = a.t
    for k in range(4):
        s = b + 1 + k * (t - b - 2) / 4
        a.m.turn(s, s + 1.0, 40 if k % 2 else -40)
    n = int((t - .3) / .25)
    buzz = lambda d, sd: fx.tone(190 + 25 * np.sin(np.linspace(0, 9, 60) + sd), d, SAW) * .3
    a.snd(buzz(t - .3, 0), .3, .45)
    look(a, .3, t, lambda q: (lambda p: ((p[0] - 160) / 150, -1 if p[1] < 128 else 1))(at(q)))
    a.f.prop(.3, t, lambda c, q, u: bee(c, *at(q + .3), q))
    # it settles on her nose
    x0, y0 = at(t)

    def land(c, q, u):
        k = min(1, q / .5)
        k = k * k * (3 - 2 * k)
        bee(c, x0 + (160 - x0) * k, y0 + (120 - y0) * k, q, 1 + .15 * k)
    a.snd(buzz(1.3, 2), t, .5)
    a.f.key(t, "wide", .1).key(t + .5, "cross", .12)
    if silly:  # gulp
        a.f.prop(t, t + 1.3, land)
        a.snd(fx.pop(300), t + 1.3, 1.3)
        a.say("loo", 58, .2, t + 1.35, 1.2, bend=(4, -6), formant=.8)
        a.f.key(t + 1.3, "wide", .05)
        a.m.head(t + 1.5, 560, .2)
        y = buzz(1.6, 3) * (.6 + .4 * np.sin(TAU * 6 * fx._t(1.6)))
        a.snd(fx._bp(y, 90, 700) * 1.6, t + 1.9, 1.2)  # now it is inside
        a.m.shake(t + 1.9, t + 3.5, 32, 9)
        a.f.key(t + 1.9, "left", .1).key(t + 2.4, "right", .1).key(t + 2.9, "apart", .1)
        a.snd(fx.raspberry(.5, 75, 2), t + 3.55, 1.6)
        a.snd(buzz(.8, 4), t + 3.8, .6)
        a.f.prop(t + 3.6, t + 4.6, lambda c, q, u: bee(c, 160 + 150 * u, 226 - 190 * u * u, q))
        a.f.key(t + 3.55, "wide", .05).key(t + 4.3, "happy", .15)
        a.mouth(.9, t + .1)
        a.mouth(t + 1.2, t + 1.8)
        a.mouths.append((t + 3.4, t + 4.2, dict(w=70)))
        tada(a, t + 4.1)
        return close(a, 5.2)
    a.f.prop(t, t + 1.9, land)
    a.say("ah2", 60, .7, t + 1.0, .8, breath=.6, bend=(-5, 6))  # ah... ah...
    a.f.key(t + 1.0, "strain", .5)
    a.m.head(t + 1.7, 960, .6)
    z = t + 1.9
    a.say("wa1", 77, .22, z, 1.4, breath=.35, bend=(3, -9))
    a.snd(fx.whoosh(.45), z - .05, 2.2)
    a.f.key(z, "closed", .04).key(z + .5, "wide", .1).key(z + 1.1, "happy", .15)
    a.m.head(z + .13, 560, .13).head(z + .8, 800, .4)
    a.snd(buzz(.7, 5) * np.linspace(1, 0, int(.7 * fx.FS)), z + .1, .7)
    a.f.prop(z, z + .8, lambda c, q, u: bee(c, 160 + 170 * u, 120 - 110 * u, q, 1.15) if u > .35 else None)
    a.mouth(.9, t + .1)
    a.mouth(t + .9, z + .4)
    tada(a, z + .8)
    return close(a, 3.9)


def musicbox(c: Canvas, q: float, crank: float, lid: float, jack: float) -> None:
    """lid 0..1 open, jack 0..1 out of the box."""
    if jack > 0:
        y = 206 - 172 * jack
        c.line([(160 + 9 * math.sin(k * 1.9), 206 + (y - 206) * k / 14) for k in range(15)], (190, 170, 220), 4, 2)
        w = 5 * math.sin(q * 16)
        for d in (-1, 1):
            c.poly([(160 + w, y - 8), (160 + w + d * 20, y - 24), (160 + w + d * 8, y)], PURPLE if d < 0 else GREEN, 2)
            c.oval(160 + w + d * 21, y - 25, 3.5, None, PINK, ink=1)
        c.oval(160 + w, y, 14, 14, (240, 200, 190))
        for d in (-1, 1):
            c.oval(160 + w + d * 5, y - 3, 2.4, None, (20, 10, 20), ink=0)
        c.oval(160 + w, y + 2, 3.5, None, RED, ink=0)
        c.line([(154 + w, y + 7), (160 + w, y + 10), (166 + w, y + 7)], (150, 30, 60), 2)
    c.box(130, 208, 190, 247, (150, 86, 200), 3)
    star(c, 160, 228, 12, PINK, 0, 0)
    if lid > .1:
        c.poly([(130, 206), (190, 206), (196, 206 - 9 * lid), (124, 206 - 9 * lid)], (190, 120, 230), 2)
    else:
        c.box(127, 202, 193, 209, (190, 120, 230), 2, 2)
    x, y = 190 + 12 + 9 * math.cos(crank), 226 + 9 * math.sin(crank)
    c.line([(190, 226), (202, 226), (x, y)], GREY, 4, 2)
    c.oval(x, y, 4.5, None, PINK, ink=1.5)


def weasel(name: str, silly: bool) -> BandSong:
    """The box with the crank. Everybody knows what comes, nobody knows when."""
    a = BandSong(name, 441 + silly)
    MB = (1, .15, .3, .05)
    pops, cr = [], []

    def box(seq, bp, tp, sing=True, face=None):
        b = a.t
        a.tune(seq, bp, b, tp + 12, MB, .7, decay=5)
        if sing:
            a.part(seq, bp, ["da2", "da1", "la2", "la1"], tp=tp, move="", face=face, gain=.8)
        else:
            a.t = b + sum(x[1] for x in seq) * 60 / bp
        k = b
        while k < a.t - .05:
            a.snd(fx.tick(2600), k, .5)
            k += 30 / bp
        cr.append((b, a.t))
        return b

    def pop(t):
        pops.append(t)
        a.snd(fx.boing(.8, 220), t, 1.5)
        a.snd(fx.pop(500), t, 1.6)
        a.snd(fx.clap(1), t, 1.2)
        a.f.key(t, "wide", .04).key(t + .8, "cross", .1)
        hop(a, t, -26, 7)
        a.m.head(t + .14, 960, .14).ears(t + .15, 2550, tr=.15).head(t + 1.2, 760, .5).ears(t + 1.3, 1500, tr=.4)
        a.m.shake(t + .1, t + .6, 30, 9)
        a.say("ah1", 80, .32, t + .03, 1.2, bend=(0, 5, 2))
    a.f.key(.3, "down", .15)
    a.t = .8
    rounds = [(150, 5), (172, 7)] if not silly else [(156, 5)]
    for r, (bp, tp) in enumerate(rounds):
        b = box(S.WEASEL_1, bp, tp, face="down")
        a.f.key(b + .1, "smile", .15)
        box(S.WEASEL_2, bp, tp, face="smile")
        box(S.WEASEL_1, bp, tp, face="down")
        for k in range(6):
            a.m.roll(b + (k + 1) * 3 * 60 / bp, 70 if k % 2 else -70, 1.0)
        a.m.roll(a.t + .1, 0, .3)
        a.m.head(a.t - .1, 600, 1.2)
        t = a.t
        pop(t)
        a.part(S.WEASEL_POP, bp, ["ah1", "la1", "la2", "da1", "la1"], tp=tp, move="", face=None)
        a.tune(S.WEASEL_POP, bp, t, tp + 12, MB, .7, decay=5)
        a.f.key(a.t - .5, "happy", .1)
        a.beats += [t]
        a.t += .35
    # once more, slower and slower
    bp, tp = (120, 5) if not silly else (140, 7)
    a.f.key(a.t, "squint", .2)
    for k, seq in enumerate((S.WEASEL_1, S.WEASEL_2)):
        box(seq, bp * (1 - .12 * k), tp, face="squint" if k == 0 else "brow")
    b = a.t
    t = b
    for i, (m, d) in enumerate(S.WEASEL_1):  # ... note ... by ... note
        g = (.24 + .05 * i)
        a.snd(fx.tone(sg.hz(m + tp + 12), .5, MB, 5) * .6, t, .7)
        a.snd(fx.tick(2600), t, .7)
        a.f.key(t, ["left", "right"][i % 2], .06)
        t += g
    cr.append((b, t))
    a.m.head(t, 540, 1.6)
    a.f.key(t, "down", .1)
    if silly:  # nothing. She leans in.
        a.say("loo", 74, .3, t + .9, .7, bend=(0, 4))
        a.f.key(t + .9, "brow", .12).key(t + 1.6, "down", .2)
        a.m.head(t + 2.1, 440, .8)
        a.snd(fx.tick(2600), t + 1.7, .8)
        t += 2.6
    else:
        t += .5
    pop(t)
    a.snd(fx.thud(80), t + .05, 1.4)
    a.m.turn(t + .1, t + 1.25, 360)
    laugh_at = t + 1.3
    for k in range(6):
        a.ha(laugh_at + k * .14, 76 - k + (k % 2) * 2, .1, 1 - .08 * k)
    a.f.key(laugh_at, "happy", .1)

    def draw(c, q, u):
        now = q
        cra = 0.0
        for s, e in cr:
            cra += 7 * max(0, min(now, e) - s)
        out = 0.0
        for p in pops:
            last = p == pops[-1]
            v = now - p
            if v >= 0 and (last or v < 1.9):
                out = min(1, v / .09) * (1 + .22 * math.exp(-v * 4) * math.sin(v * 26)) * (1 if last else min(1, max(0, (1.9 - v) / .25)))
        musicbox(c, q, cra, min(1, out * 2), out)
    a.t = t
    a.f.prop(0, t + 2.7, draw)
    return close(a, 2.8)


def jolly(c: Canvas, q: float) -> None:
    w = 1.5 * math.sin(q * 6)
    c.poly([(100, 36 + w), (112, 18 + w), (138, 20 + w), (160, 6 + w), (182, 20 + w), (208, 18 + w), (220, 36 + w), (160, 30 + w)], DARK)
    c.line([(100, 37 + w), (160, 31 + w), (220, 37 + w)], (150, 110, 190), 4, 1)
    c.oval(160, 18 + w, 6.5, 6, (222, 216, 240), ink=0)
    c.box(156.5, 21 + w, 163.5, 27 + w, (222, 216, 240), 1, 0)
    for d in (-1, 1):
        c.oval(160 + d * 2.6, 18 + w, 1.7, None, DARK, ink=0)


def parrot(c: Canvas, x: float, y: float, q: float, talk: float) -> None:
    c.oval(x, y, 13, 18, (92, 206, 104), 8)
    c.oval(x - 9, y + 3, 6, 12, (70, 150, 220), 12 + 10 * math.sin(q * 12), 1.5)
    c.oval(x + 2, y - 20, 10, None, (232, 84, 120))
    c.oval(x + 4, y - 22, 3, None, WHITE, ink=0)
    c.oval(x + 5, y - 22, 1.5, None, (10, 10, 20), ink=0)
    o = 4 * talk
    c.poly([(x + 10, y - 23 - o), (x + 20, y - 18), (x + 10, y - 17 + o)], (230, 190, 150), 1.5)


def pirates(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 451 + silly)
    a.snd(fx._bp(fx._noise(int(2.2 * fx.FS), 3), 200, 1500) * np.sin(np.pi * np.linspace(0, 1, int(2.2 * fx.FS))) ** 2 * .5, .1, .9)
    a.say("ah1", 55, .8, .5, 1.2, formant=.75, breath=.3, bend=(0, 2, -3), vib=0)
    a.f.key(.4, "wink", .12)
    a.m.head(.8, 880, .4)
    a.t = 1.6
    speeds = [(118, 2, WA, "smile"), (132, 2, DA, "happy")] if not silly else [(120, 2, WA, "smile"), (148, 4, DA, "happy")]
    chatter = []
    for r, (bp, tp, w, fc) in enumerate(speeds):
        b, q = a.t, 60 / bp
        a.part(S.SAILOR, bp, w, tp=tp, move="ears", face=fc, formant=.92 if r == 0 else 1.0, legato=.8)
        a.band(b, bp, 4, None, "gallop", .9)
        for k in range(4):
            a.shout(b + (4 * k + 3.5) * q, 62, g=.9)
        if silly:
            for k in range(3):  # Polly repeats the end of each line
                for j, m in enumerate((90, 86, 88) if k % 2 == 0 else (86, 90, 86)):
                    at = b + (4 * k + 4) * q - .02 + j * .1
                    a.say("ye1", m, .08, at, .7, formant=1.45, vib=0, breath=.3)
                    chatter.append(at)
    if silly:
        t = a.t
        a.f.key(t, "squint", .1)
        a.say("wa2", 57, .4, t + .1, 1.1, formant=.78, vib=0)
        for j, m in enumerate((88, 91, 86, 92, 84)):
            a.say("ye1", m, .09, t + .75 + j * .12, .9, formant=1.45, vib=0, breath=.3)
            chatter.append(t + .75 + j * .12)
        a.f.key(t + .75, "right", .08).key(t + 1.4, "angry", .15)
        a.t = t + 1.7
        b = a.t
        a.part(S.SAILOR[-16:], 176, DA + NA, tp=6, move="ears", face="wide", formant=1.08)
        a.band(b, 176, 2, None, "gallop", 1.0)
    else:
        b = a.t
        a.part(S.SAILOR[-16:], 150, LA, tp=4, move="flap", face="happy")
        a.band(b, 150, 2, None, "gallop", 1.0)
    t = a.t
    a.shout(t, 66, g=1.3, d=.3)
    a.snd(fx.thud(60, .5), t + .02, 1.6)  # and a cannon
    a.snd(fx.whoosh(.6), t + .1, 1.4)
    for k in range(int(t / .95)):
        a.m.roll(1 + k * .95, 105 if k % 2 else -105, .9)
    a.m.roll(t + .5, 0, .5)

    def swell(q, img):
        an = 4.5 * math.sin(math.pi * q / .95 - .4) * min(1, q) * min(1, max(0, t + .6 - q) / .5)
        return img if abs(an) < .15 else np.asarray(Image.fromarray(np.clip(img, 0, 255).astype(np.uint8)).rotate(an, Image.BICUBIC), np.float32)
    a.f.prop(.2, t + 2, lambda c, q, u: jolly(c, q))
    a.f.prop(.2, t + 2, lambda c, q, u: sea(c, q, 238))
    if silly:
        a.f.prop(1.2, t + 2, lambda c, q, u: parrot(c, 284, 214, q, any(0 <= q + 1.2 - x < .09 for x in chatter)))
    a.f.post.append(swell)
    a.mouth(.3, t + .6, cy=210)
    a.f.key(t, "wide", .05).key(t + .7, "wink", .12)
    tada(a, t + .3)
    return close(a, 1.8)


def bat(c: Canvas, x: float, y: float, q: float, s: float = 1.0) -> None:
    w = 9 * math.sin(q * 15)
    for d in (-1, 1):
        c.poly([(x, y - 3 * s), (x + d * 14 * s, y - (6 + w) * s), (x + d * 26 * s, y - w * s), (x + d * 19 * s, y + (4 - w * .4) * s), (x + d * 12 * s, y + (2 - w * .3) * s), (x + d * 6 * s, y + 6 * s)], (126, 84, 176), 1.5)
    c.oval(x, y, 6 * s, 8 * s, (150, 100, 200), ink=1.5)
    for d in (-1, 1):
        c.poly([(x + d * 1 * s, y - 6 * s), (x + d * 5 * s, y - 13 * s), (x + d * 6 * s, y - 5 * s)], (150, 100, 200), 0)
        c.oval(x + d * 2.5 * s, y - 2 * s, 1.4, None, (240, 120, 160), ink=0)


def fangs(c: Canvas, k: float, y: float = 208) -> None:
    mouth(c, max(.3, k), 160, y, 74, .4)
    for d in (-1, 1):
        c.poly([(160 + d * 20 - 6, y - 7), (160 + d * 20 + 6, y - 7), (160 + d * 20, y + 11)], (228, 226, 246), 1.5)


def vampire(name: str, silly: bool) -> BandSong:
    """A terrible organ in a dark castle, until somebody finds the drum machine."""
    a = BandSong(name, 461 + silly)
    a.f.key(.2, "closed", .1).key(.75, "angry", .1)
    a.m.head(.3, 520, .3)

    def pipe(tp, bp=84):
        b = a.t
        a.part(S.TOCCATA, bp, ["ah1", "la1", "ah1", "da1", "la1", "da2", "da1", "ah1"], tp=tp, move="", face=None, formant=.92)
        for o in (-12, 0, 12):
            a.tune(S.TOCCATA, bp, b, tp + o, ORGAN, .42)
        return b
    a.t = .8
    b = pipe(3)
    a.m.head(b + .5, 960, .45).ears(b + .5, 2500, tr=.4)
    a.f.prop(b, b + .5, lambda c, q, u: (bolt(c, 22), bolt(c, 298, -1)) if (q * 14) % 2 < 1.4 else None)
    a.snd(fx.rubble(1.0, 3), b + .1, .6)
    a.f.key(b + .2, "wide", .1).key(b + 1.8, "sly", .2)
    if silly:  # dust in the organ
        t = a.t
        a.say("ah2", 62, .55, t + .1, .8, breath=.6, bend=(-5, 6))
        a.f.key(t + .1, "strain", .4)
        a.m.head(t + .6, 940, .4)
        a.say("wa1", 78, .2, t + .8, 1.4, breath=.35, bend=(3, -9))
        a.snd(fx.whoosh(.4), t + .75, 2.2)
        a.f.key(t + .8, "closed", .04).key(t + 1.2, "wide", .1).key(t + 1.7, "sly", .15)
        a.m.head(t + .93, 540, .13).head(t + 1.5, 760, .4)
        a.snd(fx.tick(1200), t + 1.3, .8)
        a.t = t + 1.9
    b = pipe(-9)
    a.m.head(b + 1.2, 620, .8).ears(b + 1.2, 900, tr=.6)
    a.f.key(b + 1.6, "sly", .2)
    # and now everybody
    bp = 132 if not silly else 146
    b, q = a.t, 60 / bp
    a.snd(fx.drumroll(.5), b, .9)
    a.f.key(b + .3, "wide", .1)
    b = a.t = b + .6
    a.part(S.FUGUE * 2, bp, DA + NA, tp=3, move="sway+flap", face="happy")
    a.part(up(S.FUGUE, 5) + S.FUGUE, bp, LA + DA, tp=3 + 5 * silly, move="bob+ears", face="cross" if silly else "wink")
    a.band(b, bp, 4, None, "euro", 1.0)
    for k in range(4):
        r = abs(a.chords[-4 + k][2])
        a.tune([(m, .5) for m in (r, r + 7, r + 12, r + 7)], bp, b + 4 * k * q, 24, ORGAN, .25)
    b2 = a.t
    a.part(S.FUGUE * 2, bp * 1.06, ["da3", "na1", "da2", "la2"], tp=5, move="spin+flap", face="happy", formant=1.06)
    a.band(b2, bp * 1.06, 2, None, "euro", 1.05)
    t = a.t

    def bats(c, q_, u):
        for k in range(3):
            v = q_ * (1.0 + .25 * k) + k * 2.1
            bat(c, 160 + 140 * math.sin(v), 28 + 11 * math.sin(v * 2.3), q_ + k, .8)
    a.f.prop(1.3, t, bats)
    # a last chord ... with a small voice
    b = a.t = t + .1
    for m in (43, 55, 62, 67, 71, 79):
        a.snd(fx.tone(sg.hz(m), 1.3, ORGAN) * .22, b, 1.0)
    a.say("ah1", 71, 1.1, b, 1.1, vib=.8)
    a.f.key(b, "angry", .06)
    a.m.head(b + .3, 960, .3).ears(b + .3, 2500, tr=.25)
    if silly:  # somebody switches the light on
        a.snd(fx.tick(1500), b + 1.4, 1.6)
        a.f.key(b + 1.4, "small", .06).key(b + 2.2, "happy", .15)
        a.f.prop(b + 1.4, b + 2.7, lambda c, q_, u: [c.line([(160 + r0 * math.cos(v), 30 + r0 * .5 * math.sin(v)), (160 + 30 * math.cos(v), 30 + 15 * math.sin(v))], (232, 206, 236), 3) for v in np.linspace(0, TAU, 9) for r0 in (18,)] + [c.oval(160, 28, 11, 12, (238, 214, 226)), c.box(155, 39, 165, 46, GREY, 1, 1)])
        a.say("ye1", 86, .3, b + 1.5, .8, bend=(0, 3, -3))
        a.m.head(b + 1.6, 520, .18).ears(b + 1.6, 700, tr=.2)
        end = 2.9
    else:
        a.snd(fx.pop(700), b + 1.6, .9)
        a.f.key(b + 1.6, "wink", .1)
        a.say("ye1", 82, .15, b + 1.6, .8)
        end = 2.4
    a.f.prop(.8, b + end, lambda c, q_, u: fangs(c, a.level(.8 + q_)))
    a.t = b
    tada(a, b + end - .9)
    return close(a, end)


def tutu(c: Canvas, q: float) -> None:
    w = 2 * math.sin(q * 5)
    for k in range(13):
        x = 160 + (k - 6) * 17
        c.oval(x, 240 - 9 * math.cos((k - 6) / 6 * 1.4) + (w if k % 2 else -w), 12, 9, (246, 160, 204) if k % 2 else (214, 130, 220), ink=1.5)
    for k in range(5):  # a tiara
        c.oval(160 + (k - 2) * 13, 26 - 8 * math.cos((k - 2) * .7) + w * .3, 4.5 + 2 * (k == 2), None, [SKY, PINK, LIME, PINK, SKY][k], ink=1.5)
    c.line([(128 + 8 * k, 34 - 5 * math.cos((k - 4) * .33) + w * .3) for k in range(9)], (206, 196, 236), 3, 1.5)


def swan(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 471 + silly)
    bpm = 92
    q = 60 / bpm
    a.f.key(.2, "closed", .3)
    a.t = 1.0
    a.band(.5, bpm, .25, [-45], "strings", 1.0)
    b = a.t
    a.part(S.SWAN, bpm, LOO + ["ah1"], tp=0, move="", face="closed", legato=1.0)
    a.band(b, bpm, 4, None, "strings", 1.3)
    a.tune(S.SWAN, bpm, b, 0, (1, .25, .4), .35)
    for k in range(3):
        a.m.turn(b + (4 * k + .3) * q, b + (4 * k + 3.8) * q, 360 if k != 1 else -360)
        a.f.key(b + (4 * k + 2) * q, ["up", "sad", "closed"][k], .5)
    for k in range(8):
        a.m.ears(b + (2 * k + 1) * q, *((2350, 1100) if k % 2 else (1100, 2350)), tr=.6).roll(b + (2 * k + 1.5) * q, 60 if k % 2 else -60, 1.0)
    t = b + 13 * q  # one turn too many
    a.m.roll(t, 0, .4).turn(t - .1, t + 1.05, 360)
    a.snd(fx.slide(True, .6), t + .1, .9)
    a.f.key(t + .1, "wide", .1)
    a.snd(fx.thud(72, .4), t + 1.0, 1.8)
    a.snd(fx.boing(.6), t + 1.05, 1.0)
    a.f.key(t + 1.0, "apart", .05)
    a.m.head(t + .5, 940, .3).head(t + 1.12, 400, .28).ears(t + 1.12, 700, tr=.25).head(t + 2.2, 780, .5).ears(t + 2.2, 1900, tr=.4)
    a.f.prop(t + 1.0, t + 2.2, lambda c, q_, u: [star(c, 160 + 125 * math.cos(q_ * 5 + k * TAU / 4), 24 + 9 * math.sin(q_ * 5 + k * TAU / 4), 8, [PINK, PURPLE, LIME, SKY][k], q_ * 3) for k in range(4)])
    a.f.prop(.2, t + 1.0, lambda c, q_, u: tutu(c, q_))
    a.mouth(.8, t + .1, w=36)
    a.t = t + 2.3
    if silly:  # the other swans turn up. They are ducks
        a.f.key(a.t - .1, "brow", .15)
        b, bp = a.t, 176
        ev, a.t = sg.note_events(S.SWAN[:-2] + [(69, 2)], bp, b)
        for t0, d, m in ev:
            a.notes.append((t0, d, m - 7))
            for k in range(2 if d > .5 else 1):
                a.say("wa1", m - 7, .13, t0 + k * .24, 1.0, formant=1.35, bend=(2, -3), vib=0, breath=.25)
        a.beats += [b + k * 60 / bp for k in range(14)]
        a.band(b, bp, 3.5, None, "oompah", 1.1)
        a.dance("bob+flap", b, 60 / bp, 14, a.t)
        a.f.key(b, "left", .1).key(b + 1.4, "right", .1).key(b + 2.8, "happy", .1)

        def ducks(c, q_, u):
            for k in range(4):
                x = (q_ * 78 + k * 96) % 400 - 40
                y = 230 - 6 * abs(math.sin(q_ * 9 + k))
                c.oval(x, y + 6, 19, 11, (206, 196, 236))
                c.oval(x + 14, y - 8, 9, None, (206, 196, 236))
                c.poly([(x + 21, y - 10), (x + 32, y - 6), (x + 21, y - 4)], (236, 130, 130), 1.5)
                c.oval(x + 16, y - 10, 1.8, None, (10, 10, 20), ink=0)
        a.f.prop(b, a.t + 1.9, ducks)
        t = a.t
        a.f.key(t, "happy", .1)
        for k in range(3):
            a.say("wa1", 64 - k, .11, t + .2 + k * .17, 1.0, formant=1.35, scoop=2, bend=(2, -3), vib=0, breath=.25)
        a.mouth(b, t + .2)
        tada(a, t + .2)
        return close(a, 1.9)
    # up again, as if it had been planned
    b, bp = a.t, 138
    a.part(S.SWAN[:-2] + [(69, 2)], bp, LA + NA, tp=2, move="sway+flap", face="happy")
    a.band(b, bp, 3.5, [-47, 43, -52, -47], "disco", 1.0)
    a.f.prop(b, a.t + 2.2, lambda c, q_, u: tutu(c, q_ * 2))
    t = a.t
    a.mouth(b - .1, t + .1)
    a.m.head(t + .8, 420, .6).head(t + 1.6, 800, .5)  # a bow
    a.f.key(t + .3, "closed", .2).key(t + 1.4, "happy", .2)
    for k in range(9):
        a.snd(fx.clap(k), t + .4 + k * .13 + .03 * math.sin(k * 5), .8)
    a.f.prop(t + .3, t + 2.2, lambda c, q_, u: [(c.line([(x, 60 + 150 * v), (x, 76 + 150 * v)], GREEN, 3, 1), c.oval(x, 56 + 150 * v, 7, None, (232, 84, 120))) for k in range(4) for x in [14 if k % 2 else 306] for v in [(q_ * .7 + k * .25) % 1]])
    return close(a, 2.3)


def rocketburst(c: Canvas, x: float, y: float, v: float, col, n: int = 9, r: float = 26) -> None:
    for k in range(n):
        an = k * TAU / n + x
        r1 = r * min(1, v * 2.2)
        px, py = x + r1 * math.cos(an), y + r1 * math.sin(an) + 22 * v * v
        c.oval(px, py, 3.6 * (1 - v) + .8, None, col, ink=1)
        c.line([(x + r1 * .5 * math.cos(an), y + r1 * .5 * math.sin(an) + 18 * v * v), (px, py)], col, 1.8 * (1 - v) + .4)


def new_year(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 481 + silly)
    for k, n in enumerate("321"):
        t = .4 + k * .75
        a.f.prop(t, t + .7, lambda c, q, u, n=n: c.text(160, 222, n, 40 * min(1, q * 9) * (1 - .15 * u), [PINK, LIME, PURPLE][int(n) % 3], 0, 3))
        a.snd(fx.bell(880, .6), t, .8)
        a.say(["da2", "da1", "da3"][k], 67, .2, t + .02, 1.0)
        a.f.key(t, ["left", "right", "wide"][k], .08)
        a.m.head(t + .2, 700 + 60 * k, .2)
    booms = []

    def boom(t, big=1.0):
        a.snd(fx.slide(True, .4) * .5, t - .4, .5)
        a.snd(fx.thud(66, .4), t, 1.1 * big)
        a.snd(fx.shatter(.8, int(t * 10)), t + .06, .5 * big)
        booms.append(t)
    t = 2.7
    boom(t, 1.4)
    a.shout(t, 69, g=1.3, d=.4)
    hop(a, t, -22)
    a.f.key(t, "happy", .06)
    a.m.ears(t + .2, 2500, tr=.2).head(t + .25, 940, .25)
    a.t = 3.4
    bp = 150 if not silly else 160
    b = a.t
    a.part(S.OLD_YEAR_A, bp, LA + LOO, tp=5, move="sway+ears", face="smile", up=1)
    a.band(b + 60 / bp, bp, 3.75, None, "oompah", 1.0)
    if silly:  # a party blower between the lines
        t = a.t
        for k in range(2):
            a.snd(fx.horn(.38, (392, 440)) * np.linspace(.4, 1, int(.38 * fx.FS)), t + .1 + k * .6, 1.1)
            a.f.prop(t + .1 + k * .6, t + .62 + k * .6, lambda c, q, u: (lambda L: (c.line([(160, 212), (160 + L, 214)], LIME, 12, 2.5), [c.line([(160 + j, 208), (160 + j, 220)], PINK, 3) for j in range(8, int(L), 14)], c.oval(160 + L, 210, 8, None, LIME)))(126 * math.sin(math.pi * min(1, u * 1.02)) ** .6 + 4))
            a.f.key(t + .1 + k * .6, "squint", .06).key(t + .55 + k * .6, "wide", .06)
        a.t = t + 1.4
    b = a.t
    bp2 = bp if not silly else 200
    a.part(S.OLD_YEAR_B, bp2, NA + LA, tp=5, move="sway+bob", face="happy", up=1)
    a.band(b + 60 / bp2, bp2, 3.75, None, "oompah" if not silly else "euro", 1.0)
    b = a.t
    bp3 = bp * 1.12 if not silly else 216
    a.part(S.OLD_YEAR_B, bp3, DA + LA, tp=7, move="spin+flap", face="wink" if not silly else "cross", up=1)
    a.band(b + 60 / bp3, bp3, 3.75, None, "euro", 1.05)
    t = a.t
    for k, x in enumerate(np.arange(5.0, t - .5, 2.1)):
        boom(float(x), .6)
    boom(t + .2, 1.3)
    boom(t + .65, 1.1)
    # the cork
    a.snd(fx.pop(300), t + 1.1, 1.8)
    a.snd(fx._bp(fx._noise(int(.9 * fx.FS), 8), 3500, 7500) * np.linspace(1, 0, int(.9 * fx.FS)) * .4, t + 1.12, .9)
    a.f.key(t + .1, "wide", .08).key(t + 1.1, "closed", .05).key(t + 1.5, "happy", .15)

    def sky(c, q, u):
        for k, p in enumerate(booms):
            v = (q - p) / 1.1
            if 0 <= v < 1:
                for d in (0, 1):
                    rocketburst(c, 25 if (k + d) % 2 else 295, 30 + 12 * ((k + d) % 3), v, [PINK, LIME, PURPLE, SKY][(k + d) % 4], r=20)
        for k in range(8):  # confetti
            if q > 2.7:
                y = (q * 60 + k * 31) % 236 + 8
                c.box((10 if k % 2 else 304) + 5 * math.sin(q * 5 + k), y, (10 if k % 2 else 304) + 6 + 5 * math.sin(q * 5 + k), y + 5, [PINK, LIME, PURPLE, SKY][k % 4], 1, 1)
        w = 1.5 * math.sin(q * 9)
        c.poly([(138, 36 + w), (160, 5 + w), (182, 36 + w)], PURPLE)
        c.line([(147, 25 + w), (171, 22 + w)], PINK, 5)
        c.oval(160, 7 + w, 5, None, LIME, ink=1.5)
    a.f.prop(.1, t + 2.6, sky)
    a.mouth(2.65, t + .5, w=46)
    a.shout(t + 1.55, 71, g=1.1)
    a.mouth(t + 1.5, t + 2.0)
    a.m.head(t + .5, 960, .3)
    tada(a, t + 1.4)
    return close(a, 2.7)


def elephant(c: Canvas, x: float, y: float, s: float, q: float, col=(140, 142, 172), trunk: float = 0) -> None:
    for d in (-9, 8):
        c.box(x + d * s - 4 * s, y + 6 * s, x + d * s + 4 * s, y + 18 * s, col, 2, 2)
    c.oval(x, y, 18 * s, 13 * s, col)
    c.oval(x + 17 * s, y - 7 * s, 11 * s, 10 * s, col)
    c.oval(x + 11 * s, y - 7 * s, 7 * s, 9 * s, (190, 140, 176), 8 * math.sin(q * 6), 1.5)
    c.oval(x + 20 * s, y - 9 * s, 1.8, None, (10, 10, 20), ink=0)
    up_ = -14 * trunk + 6 * (1 - trunk)
    c.line([(x + 26 * s, y - 4 * s), (x + 33 * s, y + (2 + up_ * .4) * s), (x + 36 * s, y + up_ * 1.3 * s)], col, 5 * s, 1.5)


def trumpet(a: BandSong, t: float, m: float = 69, g: float = 1.0) -> None:
    a.say("wa2", m, .5, t, g, formant=1.1, scoop=-5, bend=(0, 6, 7, 3), breath=.3, vib=.6)
    a.snd(fx.tone(sg.hz(m - 12) * np.array([1, 1.4, 1.5, 1.2]), .45, SAW) * .5, t, .8 * g)


def elephants(name: str, silly: bool) -> BandSong:
    a = BandSong(name, 491 + silly)
    first = S.ELEPHANT_A[:-10] + S.ELEPHANT_B[-10:]
    verses = [(158, 5, LA, S.ELEPHANT_A + S.ELEPHANT_B, "smile", 1.0), (172, 5, DA, first, "happy", 1.0), (184, 7, NA, first, "wide", 1.05)]
    if silly:  # each one is heavier
        verses = [(170, 9, NA, first, "smile", 1.12), (158, 4, LA, first, "happy", 1.0), (142, -3, WA, first, "squint", .84), (124, -8, WA, first, "strain", .74)]
    trumpet(a, .5, 69)
    a.f.key(.45, "wide", .1).key(1.1, "smile", .15)
    a.m.head(.8, 940, .3).head(1.4, 740, .4)
    a.t = 1.5
    came, blows = [], [.5]
    for k, (bp, tp, w, seq, fc, fo) in enumerate(verses):
        came.append(a.t)
        b, n = a.t, sum(x[1] for x in seq)
        a.part(seq, bp, w, tp=tp, move="sway+ears", face=fc, formant=fo)
        a.band(b, bp, n / 4, None, "oompah", 1.0)
        t = a.t
        if k < len(verses) - 1:
            blows.append(t + .02)
            trumpet(a, t + .02, 69 - (4 * k if silly else 0), .9)
            a.snd(fx.thud(80, .3), t + .5, 1.0 + .3 * k)
            hop(a, t + .5, 8 + 4 * k)
            a.f.key(t, "up", .1)
            a.t = t + .75
    t = a.t
    N = len(verses)
    a.f.key(t, "wide", .08)
    a.snd(fx.tone([600, 760, 900, 1300], .5, (1, .4, .3)) * .4, t + .05, .9)  # creak ...
    snap = t + .75
    a.snd(fx.boing(.5, 330), snap, 1.3)
    a.snd(fx.slide(False, .5), snap + .1, .8)
    for k in range(N):
        a.snd(fx.thud(64 + 5 * k, .4), snap + .55 + k * .16, 1.6)
        a.m.head(snap + .62 + k * .16, 560 if k % 2 else 860, .15)
    a.m.shake(snap + .5, snap + 1.3, 34, 8)
    a.f.key(snap + .55, "cross", .06).key(snap + 1.7, "happy", .15)

    def web(c, q, u):
        n = sum(1 for x in came if q >= x)
        sw = 6 * math.sin(q * 2.4)
        gone = q > snap
        dip = 3 + 4 * n
        lineof = lambda x: 232 + (dip * (1 - ((x - 160) / 150) ** 2)) - 4
        if not gone:
            c.line([(x, lineof(x)) for x in range(10, 311, 10)], (214, 206, 240), 2.5, 1.5)
        else:
            v = min(1, (q - snap) * 3)
            for d in (-1, 1):
                c.line([(160 + d * 150, 228), (160 + d * (150 - 50 * (1 - v)), 236 + 10 * v)], (214, 206, 240), 2.5, 1.5)
        for k in range(n):
            s = (.5 + .16 * k) if silly else .62
            x = 160 + (k - (n - 1) / 2) * (62 if N < 4 else 56) + (0 if gone else sw)
            drop = 0 if not gone else 60 * (min(1, (q - snap) * 2.2) ** 2)
            enter = max(0, 1 - (q - came[k]) * 3)
            tr = max((1 for p in blows if 0 <= q - p < .55), default=0)
            y = lineof(min(300, max(20, x))) - 19 * s - 130 * enter * 0 + drop
            if enter > 0:
                x += (190 + 40 * k) * enter
            if y < 250:
                elephant(c, x, y - (4 * abs(math.sin(q * 5 + k)) if not gone else 0), s, q + k, [(140, 142, 172), (150, 130, 180), (124, 150, 176), (160, 126, 160)][k], tr)
    a.f.prop(.1, snap + 1.2, web)
    a.mouths.append((.3, t, dict(cy=196, w=40)))
    trumpet(a, snap + 1.6, 72, .7)
    a.mouths.append((snap + 1.5, snap + 2.2, {}))
    a.f.prop(snap + 1.5, snap + 2.6, lambda c, q, u: [heart(c, x, 214 - 60 * u, 10, PINK) for x in (18, 302)])
    tada(a, snap + 1.6)
    return close(a, snap - t + 2.6)


SONGS = {"frog": frog, "horse": horse, "sharks": sharks, "fruit": fruit, "party": party, "hello": hello, "metal": metal,
         "techno": techno, "yodel": yodel, "hen": hen, "danube": danube, "fate": fate, "ragtime": ragtime, "bumble": bumble,
         "weasel": weasel, "pirates": pirates, "vampire": vampire, "swan": swan, "newyear": new_year, "elephants": elephants}
