"""Short comic scenes and small games. Games and most scenes have several versions, picked at random by the robot."""
from __future__ import annotations

import math
from typing import Sequence

import numpy as np

import foley as fx
import singer as sg
import songs as S
from act import Act
from face import (BROWN, GREEN, GREY, H, PINK, PURPLE, RED, SKY, W, WHITE, Canvas, heart, note, pose, spiral, star)

LAUGH = (76, 74, 73, 71, 72, 70)


def jump(a: Act, t: float, dy: float = -18, fall: float = 9) -> None:
    a.f.mods.append(lambda q, e: [x.__setitem__("y", x["y"] + dy * math.exp(-(q - t) * fall)) for x in e] if t <= q < t + 1 else None)


def laugh(a: Act, t: float, n: int = 6, midi: float = 72, step: float = .15, gain: float = 1.0, move: bool = True) -> float:
    for k in range(n):
        a.ha(t + k * step, midi + 4 - k * .8 + (1.5 if k % 2 else 0), min(.12, step * .75), gain * (1 - .4 * k / n))
        jump(a, t + k * step, -7, 16)
        if move:
            a.m.head(t + (k + .4) * step, 690, step * .4).head(t + (k + .95) * step, 780, step * .45)
    return t + n * step


def zzz(a: Act, t0: float, t1: float) -> None:
    a.f.prop(t0, t1, lambda c, q, u: [c.text(228 + 22 * k + 5 * math.sin(q * 2 + k), 84 - 26 * k - (q * 12) % 10, "Z", 15 + 6 * k, PURPLE, 12, 2) for k in range(3) if (q * 1.1) % 3.6 > k * .8])


def hiccups(name: str, v: int) -> Act:
    a = Act(name, 200 + v)
    a.f.lift = -14
    t = .9
    gaps = [(1.5, 1.1, .7, 1.4), (1.0, .55, 1.6, .4)][v]
    a.f.key(.3, "smile")
    a.m.head(.7, 800, .5)
    for k, g in enumerate(gaps):
        a.hic(t, 72 + 2 * k)
        a.f.key(t, "wide", .04).key(t + .25, ["left", "right", "cross", "sly"][(k + v) % 4], .15)
        jump(a, t, -22)
        a.m.head(t + .1, 890, .1).head(t + .5, 730, .3).ears(t + .16, 2500, tr=.14).ears(t + .6, 1500, tr=.35)
        t += g
    # she holds her breath: cheeks puff up ...
    a.f.key(t, "squint", .2).key(t + .5, "strain", .5)
    a.say("ye1", 67, .25, t - .1, .5)
    a.f.prop(t, t + 1.9, lambda c, q, u: [c.oval(160 + s * (56 + 10 * u), 204, 20 + 20 * u + math.sin(q * 40) * u, 16 + 13 * u, PINK) for s in (-1, 1)])
    a.m.head(t + 1.6, 900, 1.4).ears(t + 1.7, 700, tr=1.4).shake(t + .9, t + 1.9, 18, 9)
    a.snd(fx.tone([180, 190, 240, 330], 1.7, (1, .5, .3)), t + .1, .45)
    t += 1.95
    # ... and it does not help at all
    a.hic(t, 79, 1.7)
    a.snd(fx.boing(.8, 150), t + .05, 1.2)
    a.f.key(t, "apart", .04)
    jump(a, t, -34, 5)
    a.m.head(t + .22, 1030, .2).head(t + .7, 640, .4).ears(t + .2, 2650, tr=.2).ears(t + .8, 1000, tr=.4).drive(t, t + .3, -45).drive(t + .5, t + 1.2, 45)
    t += 1.35
    a.f.key(t, "happy", .15)
    laugh(a, t, 4, 71)
    t += 1.0
    a.hic(t, 81, .7)
    a.f.key(t, "small", .05).key(t + .4, "wink", .15)
    jump(a, t, -10)
    a.mouth(.4, t + .6, w=36)
    return a.finish(t + 1.3)


def giggle(name: str, v: int) -> Act:
    a = Act(name, 220 + v)
    a.f.lift = -16
    t = .7
    a.f.key(.3, "squint")
    for k in range(3):  # trying not to
        a.ha(t + k * .32, 78 - k, .05, .45, "ye1")
        jump(a, t + k * .32, -5, 14)
    t += 1.1
    a.f.key(t, "happy", .1)
    t = laugh(a, t, 7 if v == 0 else 5, 70, .15)
    a.f.key(t + .1, "sly", .2)
    a.m.head(t + .5, 800, .3)
    t += .95
    if v == 0:
        a.snd(fx.raspberry(.35, 130), t - .4, .8)  # a snort sets her off again
    a.f.key(t, "strain", .1)
    a.f.prop(t, t + 4.2, lambda c, q, u: [c.oval(160 + s * (118 + 14 * ((q * 1.6 + k * .5) % 1)), 120 + 100 * ((q * 1.6 + k * .5) % 1) ** 2, 5, 8, SKY, -s * 20, 2) for s in (-1, 1) for k in range(2)])
    for r in range(3):
        n = [8, 7, 9][r]
        for k in range(n):
            a.ha(t + k * .125, 77 - k * .9 + r * 1.5, .09, 1.1 * (1 - .35 * k / n))
            jump(a, t + k * .125, -8, 18)
        a.m.roll(t + .5, 110 if r % 2 else -110, .45).head(t + .3, 620 - 60 * r, .3).ears(t + .3, 900, 2100, tr=.25)
        a.m.wiggle(t, t + 1.0, 9, .33)
        t += n * .125
        a.say("ah2", 66 + r, .22, t + .06, .7, bend=(0, 8), breath=.3)  # gasps for air
        a.m.head(t + .3, 850, .25)
        a.f.key(t, "wide", .06).key(t + .28, ["happy", "strain", "happy"][r], .08)
        t += .34
    a.m.roll(t + .3, 0, .3)
    a.say("loo", 76, .7, t + .1, .8, glide_to=62)
    a.f.key(t + .8, "happy", .2)
    a.mouth(.4, t + .9, w=66)
    return a.finish(t + 1.7)


def burp(name: str, v: int) -> Act:
    a = Act(name, 240 + v)
    a.f.lift = -14
    big = [.45, 1.5, 1.0][v]
    a.f.key(.3, "down")
    a.m.head(1.0, 560, .6)
    for k in range(3):
        a.snd(fx.raspberry(.35, 48 + 8 * k, 20 + k), .5 + .45 * k, .7)
        a.m.shake(.5 + .45 * k, .8 + .45 * k, 14, 9)
    t = 2.0
    a.f.key(t, "strain", .3)
    a.say("ye1", 60, .3, t, .4, glide_to=66)
    a.m.head(t + .7, 860, .6).ears(t + .7, 800, tr=.6)
    t += .85
    a.f.key(t, "wide", .06)
    if v == 2:  # a musical one: do mi sol do
        for k, m in enumerate((36, 40, 43, 48)):
            a.say("ah2", m, .3 if k < 3 else .7, t + k * .32, 1.7, formant=.82, breath=.18, vib=0, scoop=0)
            a.f.key(t + k * .32, ["left", "right", "up", "apart"][k], .06)
            a.m.head(t + k * .32 + .15, 720 + 70 * k, .14)
        big = 1.7
    else:
        y, pre = sg.sing_note("ah2", 38, big, gain=1.9, formant=.78, breath=.2, vib=0, scoop=2, bend=(0, 3, -1, 2, -5))
        q = np.arange(len(y)) / sg.FS
        a.voice.add(y * (.72 + .28 * np.sin(2 * np.pi * (23 + 9 * np.sin(q * 5)) * q)), t - pre)
        a.m.head(t + .25, 960, .2).shake(t, t + big, 30, 11).ears(t + .2, 2400, tr=.18)
        if v == 1:
            a.m.drive(t, t + .5, -40).drive(t + 1.4, t + 2.3, 40)
    a.f.prop(t, t + big + .7, lambda c, q, u: [c.oval(160 + 95 * math.sin(k * 2.4) * min(1, q * 1.6), 205 - 14 * k * min(1, q * 1.2) + 4 * math.sin(q * 8 + k), 7 + 2.2 * k * min(1, q * 2) * (1 - .5 * u), None, (120, 214, 110), ink=0) for k in range(5)])
    a.mouth(t - .1, t + big + .1, w=86, cy=208)
    t += big + .25
    a.snd(fx.shatter(.5, 5) if v == 1 else fx.pop(300), t, .5)
    a.f.key(t, "small", .08).key(t + .5, "left", .12).key(t + .9, "right", .12)  # who was that?
    a.m.ears(t + .4, 1000, 2300, tr=.25).ears(t + .9, 2300, 1000, tr=.25).head(t + .4, 720, .3)
    t += 1.35
    a.f.key(t, "happy", .1)
    laugh(a, t, 5, 73)
    a.mouth(t, t + .8)
    return a.finish(t + 1.6)


def crazy_faces(name: str, v: int) -> Act:
    a = Act(name, 260 + v)
    a.f.blink = False
    sets = [["cross", "bigsmall", "spin", "apart"], ["flat", "flip", "heart", "cross"], ["tiny", "bounce", "bigsmall", "star"], ["apart", "heart", "flat", "spin"]][v]
    a.snd(fx.drumroll(.5), .1, .7)
    t = .75
    for k, kind in enumerate(sets):
        d = 1.35
        a.f.key(t - .06, "closed", .05)
        a.m.turn(t, t + .3, 26 if k % 2 else -26).turn(t + d - .35, t + d - .05, -26 if k % 2 else 26)
        a.m.head(t + .2, [900, 620, 980, 540][k], .2).ears(t + .2, [2500, 800, 700, 2400][k], [800, 2500, 700, 2400][(k + v) % 4], tr=.18)
        mw = [54, 90, 30, 70][k]
        a.f.prop(t, t + d, lambda c, q, u, k=k, mw=mw: face_mouth(c, (k + v) % 4, q))
        if kind == "cross":
            a.f.key(t, "cross", .08)
            a.snd(fx.boing(.8, 200), t)
            a.f.mods.append(lambda q, e, t=t, d=d: [x.__setitem__("x", x["x"] + (1 if i == 0 else -1) * 6 * math.sin((q - t) * 13)) for i, x in enumerate(e)] if t + .1 < q < t + d - .1 else None)
        elif kind == "bigsmall":
            a.f.key(t, (dict(pose("wide")[0], h=150, w=132), dict(pose("small")[1], w=82, h=76)), .08).key(t + .65, (dict(pose("small")[0], w=82, h=76), dict(pose("wide")[1], h=150, w=132)), .1)
            a.snd(fx.slide(True, .4), t)
            a.snd(fx.slide(False, .4), t + .65)
        elif kind == "apart":
            a.f.key(t, "apart", .08)
            a.say("wa1", 64, .5, t + .05, 1.0, bend=(0, 6, -6))
        elif kind == "flat":
            a.f.key(t, (dict(pose("neutral")[0], h=24, w=138, x=-4, spec=0, glow=.5),) + (dict(pose("neutral")[1], h=24, w=138, x=4, spec=0, glow=.5),), .06).key(t + .8, "wide", .06)
            a.snd(fx.thud(110), t, 1.2)
            a.snd(fx.pop(420), t + .8, 1.2)
        elif kind == "flip":
            a.f.key(t, (dict(pose("neutral")[0], w=66, h=140), dict(pose("neutral")[1], w=66, h=140)), .06).key(t + .7, (dict(pose("neutral")[0], w=140, h=60, x=-4), dict(pose("neutral")[1], w=140, h=60, x=4)), .08)
            a.snd(fx.boing(.6, 260), t)
            a.snd(fx.boing(.6, 130), t + .7)
        elif kind == "tiny":
            a.f.key(t, (dict(pose("small")[0], w=48, h=48, x=26), dict(pose("small")[1], w=48, h=48, x=-26)), .1)
            a.say("ye1", 86, .16, t + .1, .9)
            a.say("ye1", 88, .16, t + .45, .9)
        elif kind == "bounce":
            a.f.key(t, "neutral", .05)
            a.f.mods.append(lambda q, e, t=t, d=d: [x.__setitem__("y", x["y"] + 24 * math.sin((q - t) * 12 + 3.14 * i)) for i, x in enumerate(e)] if t < q < t + d else None)
            for j in range(4):
                a.snd(fx.pop(350 + 90 * j), t + j * .27)
        else:
            a.f.hide.append((t, t + d, 2))
            draw = {"spin": lambda c, q, u: [spiral(c, x, 128, 52, q * 9 * s) for x, s in ((84, 1), (236, -1))],
                    "heart": lambda c, q, u: [heart(c, x, 124, 46 + 6 * math.sin(q * 14), PINK) for x in (84, 236)],
                    "star": lambda c, q, u: [star(c, x, 128, 56, (232, 150, 255), q * 3) for x in (84, 236)]}[kind]
            a.f.prop(t, t + d, draw)
            a.say("loo", 79, .5, t + .05, .9, bend=(0, -7, 3)) if kind != "spin" else a.snd(fx.slide(True, .9), t)
        t += d + .08
    a.f.key(t, "happy", .1)
    laugh(a, t + .1, 5, 74)
    a.mouth(t, t + 1.0)
    return a.finish(t + 1.7)


def face_mouth(c: Canvas, k: int, q: float) -> None:
    y = 220
    if k == 0:  # wavy
        c.line([(118 + 3.5 * i, y + 7 * math.sin(i * .9 + q * 14)) for i in range(25)], PINK, 5)
    elif k == 1:  # tongue flapping
        c.poly([(118, y - 8), (202, y - 8), (184, y + 8), (136, y + 8)], (122, 16, 38), 2)
        c.oval(160 + 12 * math.sin(q * 16), y + 10, 15, 17, PINK)
        c.line([(118, y - 8), (202, y - 8)], PINK, 5)
    elif k == 2:  # tiny o
        c.oval(160, y, 11 + 3 * math.sin(q * 12), 12, PINK)
        c.oval(160, y, 5, 6, (90, 10, 30), ink=0)
    else:  # crooked grin with two teeth
        c.line([(112, y - 10), (150, y + 8), (205, y - 4)], PINK, 6)
        c.box(146, y + 5, 157, y + 20, WHITE, 2, 1.5)
        c.box(160, y + 4, 171, y + 19, WHITE, 2, 1.5)


def dizzy(name: str, v: int) -> Act:
    a = Act(name, 280)
    a.f.lift = -8
    a.f.key(.3, "happy")
    a.say("la1", 67, .2, .4, .9)
    a.say("la2", 72, .3, .65, .9)
    t, T = 1.1, 2.7
    a.m.turn(t, t + T, 720).ears(t + .8, 2500, tr=.6)
    a.snd(fx.whoosh(2.6), t, 1.0)
    a.say("loo", 60, 2.4, t + .1, .9, glide_to=79)
    a.f.key(t + .2, "right", .2)
    a.f.mods.append(lambda q, e: [x.__setitem__("x", x["x"] + 24 * math.sin((q - t) * 16)) for x in e] if t + .3 < q < t + T - .2 else None)
    t += T
    a.f.hide.append((t, t + 3.2, 2))
    a.f.prop(t, t + 3.2, lambda c, q, u: [spiral(c, x + 9 * math.sin(q * 3.3), 120 + 7 * math.sin(q * 4.1 + x), 50, s * q * 8 * (1 - .5 * u)) for x, s in ((84, 1), (236, -1))])
    a.f.prop(t + .1, t + 3.1, lambda c, q, u: [star(c, 160 + 128 * math.cos(q * 3.4 + k * 1.57), 32 + 14 * math.sin(q * 3.4 + k * 1.57), 10, [PINK, GREEN, PURPLE, PINK][k], q * 4) for k in range(4)])
    for k in range(5):  # staggers
        s = 1 if k % 2 else -1
        a.m.roll(t + .3 + k * .6, 130 * s * (1 - .13 * k), .5).turn(t + k * .6, t + .55 + k * .6, 14 * s * (1 if k in (0, 4) else 1.5))
    a.m.turn(t + 3.1, t + 3.5, 7).head(t + .6, 610, .5).head(t + 1.8, 800, .7).ears(t + .6, 800, 2300, tr=.4).ears(t + 1.7, 2300, 800, tr=.5)
    for k in range(4):
        a.say("wa1", 62 + 4 * (k % 2), .42, t + .15 + k * .66, .8, bend=(0, 4, -4))
    a.m.roll(t + 3.4, 0, .4)
    t += 3.2
    a.snd(fx.thud(80), t, 1.2)
    a.f.key(t, "closed", .01).key(t + .5, "cross", .15).key(t + 1.0, "happy", .15)
    a.say("ah1", 74, .3, t + 1.0, .9, bend=(0, 3))
    a.mouth(.3, t + 1.4, w=44)
    return a.finish(t + 2.0)


def bubble_gum(name: str, v: int) -> Act:
    a = Act(name, 300 + v)
    a.f.lift = -14
    t = .5
    a.f.key(.3, "left")
    for k in range(5):  # chewing
        a.snd(fx.pop(190 + 40 * (k % 2)), t + k * .27, .8)
        a.say("da1", 57 + (k % 2) * 3, .07, t + k * .27, .35)
    a.f.prop(t, t + 1.45, lambda c, q, u: c.oval(160 + 10 * math.sin(q * 11.6), 208 + 3 * math.sin(q * 23), 20, 9, PINK))
    a.f.key(t + .7, "right")
    t += 1.5
    sizes = [(24, .6), (30, .6), (118, 3.0)] if v == 0 else [(52, 1.3), (120, 3.6)]
    for i, (R, d) in enumerate(sizes):
        last = i == len(sizes) - 1
        a.snd(fx.inflate(d, i), t, .9)
        a.snd(fx.tone(list(np.geomspace(240, 300 + 5 * R, 20)), d, (1, .2)), t, .35)
        a.f.key(t, "strain" if last else "cross", .2)
        if last:
            a.f.key(t + d * .6, "wide", .4)
            a.m.ears(t + d, 700, tr=d * .8).shake(t + d * .55, t + d, 16, 10)
        cy = lambda r: 206 - r * .42

        def bub(c, q, u, R=R):
            r = 6 + (R - 6) * (u ** .8 + (.03 * math.sin(q * 9) if u > .1 else 0))
            c.oval(160, cy(r), r, r * .97, (255, 132, 170))
            c.oval(160 - r * .38, cy(r) - r * .42, r * .2, r * .13, (255, 226, 236), -35, 0)
        a.f.prop(t, t + d, bub)
        a.m.head(t + d, 800 + 70 * i, d * .8)
        t += d
        a.snd(fx.pop(160 if last else 420), t, 1.6)
        jump(a, t, -14)
        if last:
            a.snd(fx.clap(5), t, 2.0)
            a.snd(fx.thud(70), t, 1.4)
        else:
            a.f.key(t, "wide", .04)
            a.m.head(t + .15, 740, .14)
            t += .35
    # splat: gum all over
    a.f.key(t, "closed", .03)
    drops = [(160, 196, 34), (92, 176, 17), (236, 184, 20), (40, 66, 12), (150, 48, 15), (286, 78, 13), (70, 224, 12), (262, 226, 14), (204, 220, 11)]
    a.f.prop(t, t + 2.9, lambda c, q, u: [(c.oval(x, y + 18 * q * (i % 3 + 1) * .35, r * min(1, .5 + q * 9), r * min(1, .5 + q * 9) * (1 + .12 * q), (255, 132, 170), ink=1), c.oval(x, y + r + 24 * q * (i % 3 + 1) * .35, r * .32, r * .5, (255, 132, 170), ink=0)) for i, (x, y, r) in enumerate(drops)] if u < .72 or int(q * 14) % 2 else None)
    a.m.head(t + .12, 930, .11).head(t + .6, 640, .4).ears(t + .2, 2500, tr=.18)
    a.f.key(t + .8, "squint", .1).key(t + 1.1, "closed", .06).key(t + 1.3, "cross", .1)
    a.say("wa1", 67, .3, t + .85, .8, bend=(0, -5))
    a.m.wiggle(t + 1.9, t + 2.9, 13, .25).ears(t + 2.2, 800, 2400, tr=.2).ears(t + 2.5, 2400, 800, tr=.25)  # shakes it off
    a.snd(fx.whoosh(.9), t + 1.95, 1.0)
    a.f.key(t + 2.95, "happy", .1)
    laugh(a, t + 3.0, 4, 74)
    a.mouth(t + 2.95, t + 3.7)
    return a.finish(t + 4.3)


def race_car(name: str, v: int) -> Act:
    a = Act(name, 320 + v)
    a.f.lift = -12
    a.f.key(.3, "squint")
    a.snd(fx.engine([42, 46, 80, 44, 42, 95, 46], 3.6), .2, .7)
    a.m.shake(.3, 3.8, 9, 12)
    t = .9

    def lights(c, q, u):
        c.box(108, 14, 212, 46, (44, 44, 52), 8)
        n = int(q / .85)
        for k in range(3):
            c.oval(128 + 32 * k, 30, 11, None, GREEN if n >= 3 else (RED if n >= k else (84, 60, 64)), ink=1)
    a.f.prop(t, t + 3.3, lights)
    for k in range(4):
        a.snd(fx.tone(880 if k == 3 else 440, .5 if k == 3 else .2, (1, .3)), t + .85 * k, .9)
        a.m.head(t + .85 * k + .2, 700 - 40 * k if k < 3 else 900, .18)
    t += 2.55
    a.f.key(t, "angry", .08)
    a.snd(fx.squeal(.5), t, .9)
    a.snd(fx.engine([60, 130, 90, 190, 130, 260, 170, 330], 3.0), t + .1, 1.2)
    a.f.prop(t, t + 5.6, lambda c, q, u: [c.line([(160 + (30 + 260 * ((q * 1.9 + k * .137) % 1)) * math.cos(k * 2.399), 128 + (30 + 260 * ((q * 1.9 + k * .137) % 1)) * math.sin(k * 2.399)), (160 + (50 + 330 * ((q * 1.9 + k * .137) % 1)) * math.cos(k * 2.399), 128 + (50 + 330 * ((q * 1.9 + k * .137) % 1)) * math.sin(k * 2.399))], [PINK, GREEN, PURPLE][k % 3], 3) for k in range(16)] if q > .2 else None, behind=True)
    for s in (0,):
        a.m.drive(t, t + .7, 140).drive(t + 1.5, t + 2.4, -140)
    a.m.roll(t + .5, 90, .3).roll(t + 1.4, -90, .4).roll(t + 2.3, 0, .4).ears(t + .4, 500, tr=.35)
    a.f.mods.append(lambda q, e: [x.__setitem__("x", x["x"] + 20 * math.sin((q - t) * 3.2)) for x in e] if t + .3 < q < t + 5.4 else None)
    a.snd(fx.engine([330, 180, 260, 150], 1.0), t + 3.0, 1.1)
    # doughnuts
    a.m.turn(t + 2.7, t + 5.0, 720 if v == 0 else -720)
    a.snd(fx.squeal(1.0), t + 2.8, 1.0)
    a.snd(fx.squeal(1.1), t + 3.8, 1.0)
    a.snd(fx.engine([150, 240, 160, 60], 1.6), t + 3.9, 1.0)
    a.snd(fx.horn(.15), t + 5.2, 1.0)
    a.snd(fx.horn(.4), t + 5.42, 1.0)
    t += 5.7
    a.f.key(t, "happy", .1)

    def flag(c, q, u):
        for i in range(8):
            for j in range(3):
                x, y = 80 + 20 * i, 12 + 13 * j + 4 * math.sin(q * 9 + i * .8)
                c.box(x, y, x + 20, y + 13, (196, 120, 228) if (i + j) % 2 else (40, 26, 50), 0, 0)
    a.f.prop(t - .3, t + 1.7, flag)
    a.say("ye1", 72, .16, t + .1, 1.0)
    a.say("ah1", 79, .6, t + .34, 1.0, bend=(0, 2, -1))
    a.m.head(t + .4, 900, .3).ears(t + .4, 2500, tr=.3)
    a.mouth(t, t + 1.2)
    return a.finish(t + 1.9)


def train(name: str, v: int) -> Act:
    a = Act(name, 340 + v)
    a.f.lift = -12
    a.f.key(.3, "smile")
    a.snd(fx.train_whistle(.35), .4, 1.0)
    a.snd(fx.train_whistle(1.0), .85, 1.1)
    a.m.head(.8, 930, .4).ears(.7, 2400, tr=.4)
    a.say("loo", 70, .8, .95, .8)
    t, gap, k = 2.2, .5, 0
    puffs = []
    while t < 10.2:
        a.snd(fx.chuff(1 + .2 * (k % 4 == 0), k), t, 1.2 if k % 4 == 0 else .8)
        if k % 2 == 0:
            a.say("da1" if k % 4 == 0 else "da3", 55 + 3 * (k % 4 == 0), min(.14, gap * .6), t, .6)
        if gap > .19 or k % 2 == 0:
            g = max(gap, .2)
            a.m.head(t + g * .4, 700, g * .38).head(t + g * .92, 790, g * .45)
            a.m.ears(t + g * .5, 1900 if k % 4 < 2 else 1100, 1100 if k % 4 < 2 else 1900, tr=g * .45)
        puffs.append(t)
        k += 1
        t += gap
        gap = max(.135, gap * .945) if t < 7.6 else gap * 1.1
    for i, (x0, x1, mm) in enumerate([(2.2, 4.0, 90), (4.2, 6.0, -90), (6.0, 7.4, 110), (7.6, 9.8, -110)]):
        a.m.drive(x0, x1, mm)
    a.f.key(4.4, "happy").key(6.4, "wide").key(7.6, "happy").key(9, "smile")

    def smoke(c, q, u):
        now = q + .4
        for i, p in enumerate(puffs):
            z = now - p
            if 0 <= z < 1.1:
                c.oval(284 - 190 * z, 40 - 14 * z + 5 * math.sin(i), 7 + 15 * z, None, (176, 170, 196), ink=1)
        ang = sum(1 for p in puffs if p <= now) * 1.1 + now * 2
        for x in (40, 280):  # wheels and the rod between them
            c.oval(x, 228, 21, None, (190, 70, 96))
            c.oval(x, 228, 6, None, (250, 190, 210), ink=0)
            for j in range(4):
                c.line([(x, 228), (x + 18 * math.cos(ang + j * 1.57), 228 + 18 * math.sin(ang + j * 1.57))], (250, 190, 210), 2.5)
        c.line([(40 + 12 * math.cos(ang), 228 + 12 * math.sin(ang)), (280 + 12 * math.cos(ang), 228 + 12 * math.sin(ang))], GREY, 6, 2)
    a.f.prop(.4, 11.6, smoke)
    t = 10.5
    a.snd(fx.inflate(1.0), t, .9)
    a.snd(fx.train_whistle(.3), t + .6, 1.0)
    a.snd(fx.train_whistle(.5), t + 1.0, 1.0)
    a.f.key(t + .9, "wink")
    a.m.head(t + 1.0, 900, .3)
    return a.finish(t + 2.1)


def rocket(name: str, v: int) -> Act:
    a = Act(name, 360 + v)
    a.f.key(.3, "up")
    a.m.head(1.2, 420, .8).ears(1.2, 700, tr=.7)
    t = .8
    a.f.hide.append((t, t + 2.85, 2))
    words = [("da1", 60), ("da2", 64), ("na1", 67)]
    for k in range(3):
        b = t + .95 * k
        a.f.prop(b, b + .95, lambda c, q, u, n=3 - k, col=[PINK, PURPLE, GREEN][k]: c.text(160, 128, str(n), 150 * (1.25 - .35 * min(1, q * 5)), col, 0, 4))
        a.say(words[k][0], words[k][1], .35, b, 1.0)
        a.snd(fx.tone(520 + 80 * k, .18, (1, .3)), b, .7)
        a.m.head(b + .3, 400 - 20 * k, .2)
    t += 2.85
    a.snd(fx.rocket(3.4), t, 1.7)
    a.say("wa1", 58, 2.2, t + .5, 1.0, glide_to=82)
    a.f.key(t, "strain", .05).key(t + 1.6, "wide", .3)
    a.m.shake(t, t + 2.4, 30, 12).head(t + 2.4, 1045, 2.2).ears(t + 1.2, 450, tr=.8).turn(t + 1.0, t + 3.0, 360)
    a.f.mods.append(lambda q, e: [x.__setitem__("x", x["x"] + 4 * math.sin(q * 90)) or x.__setitem__("y", x["y"] + 5 * math.sin(q * 70)) for x in e] if t < q < t + 2.2 else None)

    def flames(c, q, u):
        for k in range(9):
            x, h = 24 + 34 * k, (46 + 24 * math.sin(q * 38 + k * 2)) * (1 - u) ** .5
            c.poly([(x - 18, 250), (x, 250 - h), (x + 18, 250)], PINK, 1)
            c.poly([(x - 9, 250), (x, 250 - h * .55), (x + 9, 250)], (255, 214, 226), 0)
    a.f.prop(t, t + 2.4, flames)
    r = np.random.default_rng(5)
    st = [(r.uniform(0, 320), r.uniform(0, 256), r.uniform(.5, 1.5)) for _ in range(26)]
    a.f.prop(t + .8, t + 7.0, lambda c, q, u: [c.line([(x, (y + 320 * z * min(q, 2.2) + 26 * z * q) % 262), (x, (y + 320 * z * min(q, 2.2) + 26 * z * q) % 262 - (26 * z if q < 2 else 2))], (220, 190, 255), 2 * z) for x, y, z in st], behind=True)
    # floating
    t += 3.3
    a.f.key(t, "small", .5).key(t + 1.5, "left", .4).key(t + 2.3, "cross", .4)
    a.f.mods.append(lambda q, e: [(x.__setitem__("y", x["y"] + 12 * math.sin((q - t) * 1.9 + i)), x.__setitem__("tilt", x["tilt"] + 9 * math.sin((q - t) * 1.5 + i))) for i, x in enumerate(e)] if t < q < t + 3.4 else None)
    a.snd(fx.tone([600, 900, 700, 1100, 800], 3.0, (1, .1)), t, .3)
    a.m.roll(t + 1.0, 90, .9).roll(t + 2.4, -90, 1.2).ears(t + 1, 2300, 900, tr=.9).ears(t + 2.3, 900, 2300, tr=1.1).head(t + 1.6, 920, 1.2)

    def ufo(c, q, u):
        x, y = 350 - 400 * u, 34 + 8 * math.sin(q * 4)
        c.oval(x, y - 7, 13, 12, (170, 240, 190))
        c.oval(x, y, 29, 9, PURPLE)
        for d in (-16, 0, 16):
            c.oval(x + d, y + 2, 3, None, GREEN if int(q * 6 + d) % 2 else PINK, ink=0)
        for d in (-4, 4):
            c.oval(x + d, y - 9, 2.2, 3.4, (16, 30, 20), ink=0)
    a.f.prop(t + .4, t + 3.3, ufo)
    a.snd(fx.siren(1.6, 900, 1100, .12), t + 1.0, .25)
    t += 3.5
    a.m.roll(t + .2, 0, .4).head(t + .7, 480, .6)
    a.snd(fx.slide(False, .7), t - .1, .9)
    a.f.key(t, "down", .15).key(t + .65, "closed", .05).key(t + 1.1, "happy", .1)
    a.snd(fx.thud(65, .5), t + .65, 1.6)
    a.say("ye1", 74, .2, t + 1.15, 1.0)
    a.say("ah1", 81, .4, t + 1.4, 1.0)
    a.m.ears(t + 1.4, 2400, tr=.25)
    a.mouth(t + 1.1, t + 1.9)
    return a.finish(t + 2.4)


def boo(name: str, v: int) -> Act:
    a = Act(name, 380 + v)
    a.f.blink = False
    wait = [1.4, 2.7][v]
    a.f.key(.3, "sly")
    a.m.head(1.0, 360, .8).ears(1.0, 550, tr=.7).turn(.4, 1.6, 120)  # turns away, as if nothing
    a.loud = -15
    for k in range(4):
        a.say("da2", 50 + (k % 2), .1, .8 + k * .5, .3)
        a.snd(fx.tick(500), .8 + k * .5, .4)
    t = 2.9
    a.f.key(t, "right", .3)
    a.ha(t + .1, 80, .05, .3, "ye1")
    a.ha(t + .3, 79, .05, .3, "ye1")
    a.f.key(t + .8, "closed", .5)
    a.f.hide.append((t + 1.3, t + wait + .9, 2))  # lights out
    a.m.led = lambda q, T=t + wait + .9: (0, 0) if t + 1.0 < q < T else (100, 100)
    t += wait + .9
    a.m.turn(t - .75, t - .08, -120)
    # BOO
    for m_ in (62, 69, 74):
        a.say("wa1", m_, .8, t, 1.5, bend=(3, 0, -2), scoop=0)
    a.snd(fx.thud(60, .6), t, 1.6)
    big = pose("wide", h=172, w=138)
    a.f.key(t - .01, big, .02).key(t + .9, "sly", .15)
    a.m.head(t + .22, 1000, .2).ears(t + .2, 2650, tr=.2).shake(t, t + .8, 34, 9).drive(t, t + .25, 50).drive(t + 1.2, t + 2.0, -50)
    a.f.mods.append(lambda q, e: [x.__setitem__("x", x["x"] + 6 * math.sin(q * 80)) for x in e] if t < q < t + .7 else None)
    a.f.prop(t, t + .9, lambda c, q, u: (c.oval(160, 226, 34 * min(1, .4 + q * 9), 24 * min(1, .4 + q * 9), PINK), c.oval(160, 226, 27, 18, (110, 12, 34), ink=0)))
    t += 1.1
    a.f.key(t, "happy", .1)
    laugh(a, t, 8, 75, .13)
    a.mouth(t, t + 1.3, w=66)
    a.m.roll(t + .5, 90, .4).roll(t + 1.1, 0, .4)
    return a.finish(t + 1.9)


def snore(name: str, v: int) -> Act:
    a = Act(name, 400 + v)
    a.f.blink = False
    a.f.key(.4, "sleepy", .5).key(1.0, "sleep", .5)
    a.say("wa2", 64, .9, .35, .7, glide_to=56, breath=.25)
    a.m.head(1.8, 330, 1.4).ears(1.8, 700, tr=1.2)
    t = 2.0
    n = 3 if v == 0 else 2
    for k in range(n):
        g = .7 + .45 * k
        a.snd(fx.snore(1.1, 1.0, k, True), t, g)
        a.m.head(t + 1.1, 430 + 50 * k, 1.0).head(t + 2.15, 330, .9)
        a.f.mods.append(lambda q, e, t=t: [x.__setitem__("y", x["y"] - 7 * math.sin(math.pi * min(1, (q - t) / 2.2))) for x in e] if t < q < t + 2.2 else None)
        a.f.prop(t + 1.15, t + 2.3, lambda c, q, u, k=k: c.oval(182, 206 - (12 + 9 * k) * math.sin(math.pi * u), (6 + 20 * math.sin(math.pi * u) * (1 + .3 * k)), None, (170, 224, 210)))
        t += 2.35
    zzz(a, 2.0, t)
    if v == 0:  # one snore too loud: wakes herself up
        a.snd(fx.snore(.9, .2, 9, False), t, 2.4)
        a.m.shake(t, t + .9, 26, 10)
        t += .95
        a.f.key(t, "wide", .04).key(t + .5, "left", .12).key(t + .95, "right", .12).key(t + 1.5, "sly", .2)
        jump(a, t, -24, 6)
        a.say("ah1", 81, .25, t, 1.1, bend=(0, 5))
        a.m.head(t + .22, 960, .2).ears(t + .2, 2600, tr=.2).turn(t + .4, t + .75, 25).turn(t + .85, t + 1.35, -50).turn(t + 1.45, t + 1.8, 25)
        t += 1.9
        a.f.key(t, "sleepy", .3).key(t + .4, "sleep", .3)
        a.m.head(t + .8, 340, .7).ears(t + .8, 700, tr=.6)
        a.snd(fx.snore(.8, .9, 3), t + .5, .9)
        zzz(a, t + .5, t + 2.3)
        t += 2.4
        a.f.key(t, "wink", .15)
        return a.finish(t + 1.0)
    # a dream: she sings and runs in her sleep
    for k, (w, m_) in enumerate([("la1", 60), ("la2", 64), ("da1", 67), ("la1", 64), ("loo", 60)]):
        a.say(w, m_, .3 if k < 4 else .8, t + .2 + k * .34, .5, breath=.2)
    a.f.prop(t, t + 2.6, lambda c, q, u: (c.oval(262, 74, 8, None, (214, 200, 240)), c.oval(282, 46, 38 * .9, 24, (214, 200, 240)), heart(c, 282, 46, 12 + 2 * math.sin(q * 8), PINK)))
    a.m.ears(t + .5, 1500, 700, tr=.25).ears(t + .9, 700, 1500, tr=.3).ears(t + 1.3, 1500, 700, tr=.3).wiggle(t + .2, t + 1.8, 7, .4)
    t += 2.7
    a.snd(fx.pop(800), t, 1.2)
    a.f.key(t, "wide", .05).key(t + .5, "squint", .15).key(t + 1.0, "happy", .2)
    a.m.head(t + .3, 880, .28).ears(t + .3, 2300, tr=.28)
    a.say("wa1", 67, .3, t + .55, .7, bend=(0, -4))
    return a.finish(t + 1.8)


def opera(name: str, v: int) -> Act:
    a = Act(name, 420)
    a.f.lift = -18
    a.f.key(.2, "closed", .2)
    a.ha(.35, 60, .12, .5, "ye1")
    a.ha(.65, 60, .12, .5, "ye1")
    a.m.head(1.0, 860, .6)
    t = 1.2
    for r in range(3):  # mi-mi-mi-mi warm-up, a step higher each time
        for k, s in enumerate((0, 4, 7, 12, 7, 4, 0)):
            a.say(["da1", "la1", "na1", "la2"][k % 4], 60 + 2 * r + s, .2, t + k * .21, .85)
            a.m.head(t + k * .21 + .1, 720 + 18 * s, .15)
        a.f.key(t, ["closed", "up", "closed"][r], .2)
        t += 7 * .21 + .18
    a.f.key(t, "sad", .3)
    a.say("ah1", 72, .7, t, 1.0, vib=.5)
    a.say("wa1", 76, .7, t + .75, 1.0, vib=.5)
    a.m.head(t + 1.3, 900, .9).roll(t + .6, 80, .5).roll(t + 1.4, -60, .6)
    t += 1.55
    D = 3.4
    for m_, g in ((84, 1.0), (88, .35), (72, .5)):  # THE note
        a.say("ah1", m_, D, t, g, vib=.75, formant=1.0)
    a.f.key(t, "strain", .2)
    a.m.head(t + 2.4, 1050, 2.2).ears(t + 2.4, 2650, tr=2.2).roll(t + .5, 0, .4).shake(t + 1.0, t + D, 20, 11)
    r = np.random.default_rng(8)
    cracks = []
    for k in range(9):
        an, p = k * .7 + r.uniform(-.2, .2), [(206., 92.)]
        for _ in range(6):
            an += r.uniform(-.45, .45)
            p.append((p[-1][0] + 38 * math.cos(an), p[-1][1] + 38 * math.sin(an)))
        cracks.append(p)

    def glass(c, q, u):
        for k, p in enumerate(cracks):
            n = min(6, int((q - k * .12) * 5))
            if n >= 1:
                c.line(p[:n + 1], (214, 226, 255), 2.4)
    a.f.prop(t + 1.2, t + D, glass)
    for k in range(4):
        a.snd(fx.shatter(.25, 40 + k), t + 1.2 + k * .5, .5 + .2 * k)
    t += D
    a.snd(fx.shatter(1.2, 3), t, 2.6)
    tri = [(r.uniform(0, 320), r.uniform(0, 220), r.uniform(9, 24), r.uniform(0, 6), r.uniform(-5, 5)) for _ in range(26)]
    a.f.prop(t, t + 1.2, lambda c, q, u: [c.poly([(x + s * math.cos(o + w * q + j * 2.1), y + 520 * q * q + s * math.sin(o + w * q + j * 2.1)) for j in range(3)], (196, 206, 244) if i % 2 else (150, 220, 200), 1) for i, (x, y, s, o, w) in enumerate(tri)])
    a.f.key(t, "wide", .04).key(t + 1.0, "left", .15).key(t + 1.5, "right", .15).key(t + 2.0, "happy", .15)
    a.m.head(t + .3, 700, .28).ears(t + .3, 900, tr=.28)
    a.say("ye1", 76, .12, t + 2.05, .7)
    a.say("ye1", 72, .2, t + 2.3, .7)
    a.mouth(1.1, t, w=74, cy=208)
    a.mouth(t, t + 2.7, w=30)
    return a.finish(t + 3.1)


def glitch(name: str, v: int) -> Act:
    a = Act(name, 440)
    a.f.blink = False
    a.f.key(.3, "smile")
    for k, (w, m_) in enumerate((("la1", 67), ("la2", 71))):
        a.say(w, m_, .25, .4 + .3 * k, 1.0)
    t = 1.1
    y, pre = sg.sing_note("la3", 74, .16)
    for k in range(9):  # stuck
        a.voice.add(y, t + k * .15 - pre)
        a.m.turn(t + k * .15, t + k * .15 + .07, 6 if k % 2 == 0 else -6)
    a.m.turn(t + 9 * .15, t + 9 * .15 + .07, -6)
    t += 1.4
    G0, G1 = 1.1, 7.6
    r = np.random.default_rng(3)
    slices = {k: [(int(r.uniform(0, 230)), int(r.uniform(8, 34)), int(r.choice([-19, -12, 12, 19]))) for _ in range(4)] for k in range(200)}

    def post(q, img):
        if G0 < q < G1 and (q < 2.4 or int(q * 3) % 3 != 0):
            img = img.copy()
            for y0, h, dx in slices[int(q * 12)]:
                img[y0:y0 + h] = np.roll(img[y0:y0 + h], dx, 1)
            if int(q * 12) % 5 == 0:
                img[::4] *= .35
        return img
    a.f.post.append(post)
    seq = ["cross", "squint", "apart", "closed", "wide", "winkl", "up", "angry", "wink", "sleep", "small", "apart"]
    for k, s in enumerate(seq):
        b = t + k * .34
        a.f.key(b, s, .02)
        a.snd(fx.beeps(k, .3), b, .8)
        a.m.ears(b + .2, 700 if k % 2 else 2300, 2300 if k % 3 else 700, tr=.18)
        if k % 2 == 0:
            a.m.head(b + .16, [900, 560, 820, 480, 960, 600][k // 2], .15)
        if k in (3, 7):
            a.say("da1", 41, .3, b, 1.2, formant=.8, vib=0, scoop=0)
    a.m.led = lambda q: ((100, 0) if int(q * 14) % 2 else (0, 100)) if G0 < q < G1 else (100, 100)
    t += len(seq) * .34
    a.snd(fx.tone([1200, 60], 1.0, (1, .5, .4)), t, .9)  # powers down
    a.f.key(t, "closed", .7)
    a.m.head(t + 1.0, 330, .9).ears(t + 1.0, 600, tr=.8)
    a.f.hide.append((t + .9, t + 2.0, 2))
    t += 2.0
    # reboot
    a.f.prop(t - .9, t + .7, lambda c, q, u: (c.box(90, 118, 230, 138, (60, 50, 74), 8), c.box(93, 121, 93 + 134 * min(1, u * 1.2), 135, GREEN, 6, 0)))
    a.f.hide.append((t, t + .7, 2))
    for k, m_ in enumerate((60, 67, 72)):
        a.snd(fx.bell(sg.hz(m_ + 12), .6), t + .25 + .16 * k, .9)
    t += .75
    a.f.key(t, "wide", .08).key(t + .6, "cross", .12).key(t + 1.0, "happy", .12)
    a.m.head(t + .3, 850, .3).ears(t + .3, 2300, tr=.3)
    a.say("la1", 67, .2, t + .5, .9)
    a.say("la2", 71, .2, t + .72, .9)
    a.say("la3", 74, .5, t + .94, 1.0)
    return a.finish(t + 2.0)


def fire_truck(name: str, v: int) -> Act:
    a = Act(name, 460)
    a.f.lift = 2
    a.f.key(.3, "wide")
    a.snd(fx.bell(1300, .5), .3, 1.0)
    a.snd(fx.bell(1300, .5), .6, 1.0)
    T0, T1 = 1.0, 7.4
    a.snd(fx.siren(T1 - T0), T0, 1.0)
    a.snd(fx.engine([60, 110, 90, 130, 100, 60], T1 - T0), T0, .5)
    b = T0
    k = 0
    while b < T1 - .3:  # sings along: ni-no ni-no
        a.say("ye1" if k % 2 == 0 else "loo", 74 if k % 2 == 0 else 69, .44, b, .7, vib=0)
        a.m.head(b + .25, 820 if k % 2 else 700, .24)
        k, b = k + 1, b + .5

    def lamps(c, q, u):
        on = int((q + .3) * 5) % 2
        for x, s in ((92, 0), (228, 1)):
            lit = on == s
            c.box(x - 26, 14, x + 26, 34, ((235, 40, 104) if s == 0 else (100, 120, 255)) if lit else ((80, 24, 34) if s == 0 else (36, 40, 90)), 8)
            if lit:
                for j in range(5):
                    an = math.pi * (.1 + .2 * j)
                    c.line([(x + 34 * math.cos(an), 34 + 6 * math.sin(an)), (x + 48 * math.cos(an), 36 + 14 * math.sin(an))], (255, 130, 160) if s == 0 else (150, 165, 255), 3)
        c.box(116, 21, 204, 28, (90, 90, 104), 2, 1)
    a.f.prop(.6, T1 + .2, lamps)
    a.m.led = lambda q: ((100, 0) if int(q * 5) % 2 else (0, 100)) if .7 < q < T1 else (100, 100)
    a.m.drive(1.1, 2.4, 130).turn(2.5, 3.3, 180).drive(3.4, 4.6, 130).turn(4.7, 5.5, 180)
    a.f.key(1.4, "angry").key(3.4, "right").key(4.4, "angry")
    # the hose
    t = 5.7
    a.f.key(t, "strain")
    a.m.head(t + .5, 900, .4).turn(t + .2, t + .8, 30).turn(t + .8, t + 1.6, -60).turn(t + 1.6, t + 2.1, 30)
    a.snd(fx.whoosh(1.9, 7), t + .1, 2.0)
    a.f.prop(t + .1, t + 2.0, lambda c, q, u: [c.oval(160 + (k % 7 - 3) * 40 * z + 40 * math.sin(q * 3) * z, 236 - 226 * z, 4 + 5 * z, None, (120, 190, 255), ink=0) for k in range(34) for z in [((q * 1.7 + k * .0618 * 3) % 1)]])
    t = 7.7
    a.f.key(t + .1, "happy")
    a.snd(fx.inflate(.5), t, .7)
    a.say("ah1", 72, .2, t + .3, 1.0)
    a.say("ah1", 79, .5, t + .55, 1.0)
    a.f.prop(t + .2, t + 1.6, lambda c, q, u: c.text(160, 220, "OK!", 34, GREEN, 0, 3))
    a.m.ears(t + .5, 2500, tr=.3)
    return a.finish(t + 1.8)


# ------------------------------------------------------------------ games

PIPS = {1: [(0, 0)], 2: [(-1, -1), (1, 1)], 3: [(-1, -1), (0, 0), (1, 1)], 4: [(-1, -1), (1, -1), (-1, 1), (1, 1)],
        5: [(-1, -1), (1, -1), (0, 0), (-1, 1), (1, 1)], 6: [(-1, -1), (1, -1), (-1, 0), (1, 0), (-1, 1), (1, 1)]}


def die(c: Canvas, x: float, y: float, r: float, n: int, rot: float, col=(236, 96, 140)) -> None:
    a = math.radians(rot)
    f = lambda px, py: (x + px * math.cos(a) - py * math.sin(a), y + px * math.sin(a) + py * math.cos(a))
    k = .82
    c.poly([f(-r, -r * k), f(-r * k, -r), f(r * k, -r), f(r, -r * k), f(r, r * k), f(r * k, r), f(-r * k, r), f(-r, r * k)], col, 4)
    for px, py in PIPS[n]:
        c.oval(*f(px * r * .55, py * r * .55), r * .15, None, WHITE, ink=0)


def sad_trombone(a: Act, t: float) -> None:
    for k, m_ in enumerate((58, 57, 56, 55)):
        a.say("wa1", m_, .28 if k < 3 else .9, t + k * .32, .9, formant=.85, vib=.6 if k == 3 else 0, bend=(0, 0, -1) if k == 3 else None)


def fanfare(a: Act, t: float, st: float = 0) -> None:
    for k, (m_, d) in enumerate(((67, .12), (67, .12), (67, .12), (72, .3), (67, .14), (72, .6))):
        a.say(["da1", "da3", "da1", "da2", "la1", "ah1"][k], m_ + st, d, t + [0, .15, .3, .45, .78, .95][k], 1.0)


def dice(name: str, v: int) -> Act:
    a = Act(name, 500 + v)
    n = v + 1
    a.f.key(.2, "smile").key(.5, "closed", .25)
    a.say("la1", 65, .15, .25, .8)
    t, R = .8, 2.2
    a.f.hide.append((t, t + R + 2.4, 2))
    a.snd(fx.dice_roll(R, v), t, 1.5)
    r = np.random.default_rng(v)
    faces = [int(r.integers(1, 7)) for _ in range(40)]
    a.m.wiggle(t, t + 1.4, 10, .2).ears(t + .6, 2400, tr=.4).head(t + 1.0, 600, .6)

    def roll(c, q, u):
        k = min(1, q / R)
        die(c, 160 + 96 * math.cos(q * 6) * (1 - k) ** 1.2, 130 - 74 * abs(math.sin(q * 7.5)) * (1 - k), 44 + 26 * k, faces[int(18 * k ** .6)] if k < .97 else n, 900 * (1 - k) ** 2)
    a.f.prop(t, t + R, roll)
    t += R
    a.snd(fx.thud(130), t, 1.2)
    a.m.head(t + .25, 850, .25)
    a.f.prop(t, t + 2.4, lambda c, q, u: die(c, 160, 130, 70 + 16 * math.exp(-q * 8) + (3 * math.sin(q * 9) if n == 6 else 0), n, 4 * math.sin(q * 3)))
    for k in range(n):  # counts the dots out loud
        a.say("da1" if k % 2 == 0 else "da2", 62 + 2 * k, .13, t + .35 + k * .27, 1.0)
        a.m.head(t + .35 + k * .27 + .1, 790 + 20 * k, .1).head(t + .35 + k * .27 + .23, 740 + 20 * k, .11)
    t += 2.4
    if n == 6:
        a.f.key(t, "happy", .05)
        fanfare(a, t + .05)
        a.m.turn(t, t + 1.5, 360).ears(t + .3, 2600, tr=.3)
        a.f.prop(t, t + 1.9, lambda c, q, u: [star(c, 160 + 165 * u * math.cos(k * .79) * 1.1, 128 + 130 * u * math.sin(k * .79), 13, [PINK, GREEN, PURPLE][k % 3], q * 5) for k in range(8)])
        t += 1.7
    elif n == 1:
        a.f.key(t, "sad", .1)
        sad_trombone(a, t + .1)
        a.m.head(t + 1.2, 430, 1.0).ears(t + 1.2, 600, tr=1.0)
        a.f.prop(t + .5, t + 2.0, lambda c, q, u: c.oval(62, 170 + 60 * u, 7, 11, SKY))
        t += 2.0
    else:
        a.f.key(t, ["smile", "wink", "sly", "happy"][n - 2], .08)
        a.say("la1", 67, .14, t + .1, .9)
        a.say("la2", 67 + n, .4, t + .3, .9)
        t += .8
    return a.finish(t + .7)


def hand(c: Canvas, kind: int, x: float, y: float, s: float, col=(255, 150, 178)) -> None:
    if kind == 0:  # rock
        c.box(x - 46 * s, y - 34 * s, x + 46 * s, y + 38 * s, col, 24 * s, 4)
        for k in range(3):
            c.line([(x + (-22 + 22 * k) * s, y - 32 * s), (x + (-22 + 22 * k) * s, y + 2 * s)], (170, 60, 96), 4 * s)
        c.box(x - 50 * s, y + 2 * s, x + 8 * s, y + 24 * s, col, 11 * s, 3)
    elif kind == 1:  # paper
        for k in range(4):
            c.box(x + (-44 + 23 * k) * s, y - (78 if k in (1, 2) else 66) * s, x + (-25 + 23 * k) * s, y + 10 * s, col, 9 * s, 3)
        c.line([(x + 40 * s, y + 24 * s), (x + 66 * s, y - 8 * s)], col, 20 * s, 3)
        c.box(x - 44 * s, y - 20 * s, x + 44 * s, y + 52 * s, col, 16 * s, 0)
    else:  # scissors
        for d in (-1, 1):
            c.line([(x + d * 10 * s, y), (x + d * 34 * s, y - 78 * s)], col, 21 * s, 3.5)
        c.box(x - 38 * s, y - 14 * s, x + 38 * s, y + 50 * s, col, 20 * s, 3.5)
        c.box(x - 6 * s, y + 4 * s, x + 40 * s, y + 24 * s, col, 10 * s, 2.5)


def rps(name: str, v: int) -> Act:
    a = Act(name, 520 + v)
    a.f.lift = -34
    a.f.key(.2, "sly")
    q0, t = .62, .7
    for k in range(3):
        b = t + k * q0
        a.say(["da1", "da2", "da3"][k], 62 + 2 * k, .26, b, 1.0)
        a.snd(fx.thud(120, .15), b + .28, 1.0)
        a.m.head(b + .12, 900, .12).head(b + .36, 610, .2)
    # her hand is above her screen: a fist that bounces three times
    a.f.prop(t - .2, t + 3 * q0, lambda c, q, u: hand(c, 0, 160, 214 - 34 * abs(math.sin(math.pi * max(0, q - .2) / q0)), .62))
    a.f.key(t + 2 * q0, "squint", .1)
    t += 3 * q0
    a.f.hide.append((t, t + 2.6, 2))
    a.say("wa1", 74, .45, t, 1.2, bend=(0, 3, 0))
    a.snd(fx.pop(300), t, 1.2)
    a.m.head(t + .2, 940, .18).ears(t + .2, 2500, tr=.18)
    col = [(255, 150, 178), (126, 214, 140), (190, 130, 236)][v]
    a.f.prop(t, t + 2.6, lambda c, q, u: hand(c, v, 160 + 3 * math.sin(q * 6), 146, 1.15 + .3 * math.exp(-q * 9), col))
    if v == 2:
        for k in range(3):
            a.snd(fx.tick(2600), t + .5 + k * .3, 1.2)
            a.snd(fx.tick(1900), t + .6 + k * .3, 1.2)
    elif v == 0:
        a.snd(fx.thud(75, .4), t + .35, 1.3)
    else:
        a.snd(fx.whoosh(.6), t + .35, 1.2)
    t += 2.6
    a.f.key(t, "sly", .06).key(t + .7, "wink", .12)
    a.ha(t + .1, 74, .09)
    a.ha(t + .27, 72, .09)
    a.ha(t + .44, 73, .09)
    a.m.roll(t + .4, 70, .3).roll(t + .9, 0, .3)
    return a.finish(t + 1.4)


def magic_ball(name: str, v: int) -> Act:
    a = Act(name, 540 + v)
    a.f.lift = -30
    a.f.key(.3, "closed", .3)
    a.snd(fx.tone([300, 420, 330, 500, 380, 620], 3.0, (1, .15, .3)), .4, .4)
    for k, m_ in enumerate((57, 60, 63, 66)):
        a.say("loo", m_, .62, .5 + k * .7, .7, vib=.9)
    a.m.roll(1.1, 80, .6).roll(1.9, -80, .7).roll(2.7, 60, .7).roll(3.3, 0, .5).ears(1.4, 800, 2300, tr=.6).ears(2.4, 2300, 800, tr=.8)
    a.f.key(1.6, "strain", .3)
    r = np.random.default_rng(v)
    sp = [(r.uniform(0, 6.28), r.uniform(.3, 1), r.uniform(.6, 1.6)) for _ in range(14)]

    def ball(c, q, u):
        c.box(122, 240, 198, 254, BROWN, 5)
        c.oval(160, 210, 38, None, (150, 80, 210))
        for an, d, w in sp:
            c.oval(160 + 30 * d * math.cos(an + q * w * 3), 210 + 30 * d * math.sin(an + q * w * 3), 3, None, (240, 190, 255) if w > 1 else (150, 240, 190), ink=0)
        c.oval(146, 194, 7, 5, (244, 226, 255), -30, 0)
    a.f.prop(.3, 3.6, ball)
    t = 3.6
    a.snd(fx.bell(1500, .9), t, 1.2)
    a.f.hide.append((t, t + 2.6, 2))

    def answer(c, q, u):
        k = 1 + .5 * math.exp(-q * 7)
        c.oval(160, 134, 96 * min(1, q * 7), None, (150, 80, 210) if v != 1 else (190, 70, 110))
        if q < .12:
            return
        if v == 0:
            c.line([(112, 138), (148, 172 * 1), (212, 92)], (150, 250, 170), 22 * k, 4)
        elif v == 1:
            for s in (-1, 1):
                c.line([(160 - 44 * k, 134 - 44 * s * k), (160 + 44 * k, 134 + 44 * s * k)], (255, 196, 212), 22, 4)
        elif v == 2:
            c.text(160 + 4 * math.sin(q * 5), 136, "?", 130 * k, (255, 214, 240), 8 * math.sin(q * 4), 4)
        else:
            heart(c, 160, 132, 52 * (1 + .1 * math.sin(q * 10)), (255, 140, 180))
    a.f.prop(t, t + 2.6, answer)
    if v == 0:
        a.m.head(t + .3, 900, .25)
        for k in range(3):
            a.m.head(t + .55 + .5 * k, 610, .23).head(t + .8 + .5 * k, 860, .23)
            a.say("ye1", 69 + 2 * k, .22, t + .4 + .5 * k, 1.0)
    elif v == 1:
        for k in range(3):
            a.say("na1", 65 - 2 * k, .26, t + .35 + .45 * k, 1.0)
        a.m.turn(t + .25, t + .5, 22).turn(t + .5, t + .95, -44).turn(t + .95, t + 1.4, 44).turn(t + 1.4, t + 1.7, -22)
    elif v == 2:
        a.say("loo", 62, .5, t + .4, 1.0, bend=(0, -3, 5))
        a.say("ye1", 64, .5, t + 1.2, 1.0, bend=(0, -3, 6))
        a.m.roll(t + .6, 120, .4).roll(t + 1.5, -120, .6).roll(t + 2.2, 0, .5).ears(t + .8, 800, 2500, tr=.4)
    else:
        a.say("ah1", 72, .3, t + .35, 1.0)
        a.say("ah1", 76, .3, t + .7, 1.0)
        a.say("ah1", 79, .9, t + 1.05, 1.0)
        a.m.turn(t + .4, t + 2.0, 360).ears(t + .6, 2600, tr=.4)
    t += 2.6
    a.f.lift = -8
    a.f.key(t, ["happy", "sad", "brow", "happy"][v], .1)
    a.say("la1", 67, .3, t + .15, .8, bend=[(0, 4), (0, -5), (0, 6), (0, 5)][v])
    return a.finish(t + 1.2)


def freeze_dance(name: str, v: int) -> Act:
    a = Act(name, 560 + v)
    a.f.lift = -18
    lens = [(3.2, 5.6, 2.0), (5.4, 2.0, 4.0), (2.4, 3.8, 6.0)][v]
    tune = [S.CANCAN, S.KOROBEINIKI, S.PODUL_A * 2][v]
    tp, bpm = [(2, 156), (-7, 152), (7, 144)][v]
    t = .6
    a.f.key(.2, "happy")
    pos = 0
    q = 60 / bpm
    ev, _ = sg.note_events(tune * 3, bpm, 0)
    words = ["la1", "da1", "la2", "da3"]
    for r, d in enumerate(lens):
        d = round(d / q) * q
        base = pos
        for i, (et, ed, m_) in enumerate(ev):
            if base <= et < base + d - .05 and m_ is not None:
                a.say(words[i % 4], m_ + tp, min(ed * .92, base + d - et), t + et - base, 1.0)
        n = int(d / q)
        for k in range(n):
            b = t + k * q
            a.snd(fx.thud(95, .15) if k % 2 == 0 else fx.clap(k), b, .8)
            a.snd(fx.shaker(k), b + q / 2, .7)
            a.m.head(b + q * .45, 660, q * .4).head(b + q * .93, 800, q * .42)
            if k % 2 == 0 and k < n - 1:
                a.m.ears(b + q * .8, 2300, 900, tr=q * .7).ears(b + q * 1.8, 900, 2300, tr=q * .8)
            jump(a, b, 7, 8)
        m2 = n // 2 * 2
        a.m.wiggle(t, t + max(1, (d // (2 * q)) - 1) * 2 * q, 12, 2 * q)
        a.f.key(t, ["happy", "smile", "wink"][r], .1)
        a.f.prop(t, t + d, lambda c, qq, u: [note(c, x, 60 + 12 * math.sin(qq * 8 + x), .7, col, x > 160) for x, col in ((12, PINK), (296, GREEN))])
        a.mouth(t, t + d)
        pos += d
        t += d
        # FREEZE
        F = [2.6, 2.2, 2.9][(r + v) % 3]
        a.snd(fx.squeal(.18), t - .02, 1.0)
        a.f.key(t, ["wide", "apart", "winkl"][(r + v) % 3], .03)
        a.f.noblink.append((t, t + F))
        a.f.prop(t, t + F, lambda c, qq, u: (c.box(6, 90, 24, 166, (52, 50, 62), 7), c.oval(15, 108, 7, None, (240, 50, 104), ink=0), c.oval(15, 148, 7, None, (34, 70, 44), ink=0), c.box(296, 90, 314, 166, (52, 50, 62), 7), c.oval(305, 108, 7, None, (240, 50, 104), ink=0), c.oval(305, 148, 7, None, (34, 70, 44), ink=0)))
        a.f.prop(t, t + F, lambda c, qq, u, r=r: face_mouth(c, [3, 2, 1][r] if r != 2 else 3, 0))
        a.f.key(t + F * .45, (dict(pose("wide")[0], gx=-1, x=-8), dict(pose("wide")[1], gx=-1, x=-8)), .1).key(t + F * .72, (dict(pose("wide")[0], gx=1, x=8), dict(pose("wide")[1], gx=1, x=8)), .1)
        for k in range(int(F / .5) - 1):
            a.snd(fx.tick(1200), t + .5 + k * .5, .5)
        t += F
    a.f.key(t, "happy", .06)
    fanfare(a, t + .05, 2)
    a.m.turn(t, t + 1.5, 360).ears(t + .4, 2500, tr=.35)
    a.mouth(t, t + 1.6)
    return a.finish(t + 2.1)


def staring(name: str, v: int) -> Act:
    a = Act(name, 580 + v)
    a.f.blink = False
    L = [6.5, 11.0][v]
    a.f.key(.3, "sly")
    a.say("da1", 60, .2, .5, .9)
    a.say("da2", 60, .2, .8, .9)
    a.m.head(1.4, 880, .7)
    t = 1.5
    a.f.key(t, "wide", .15)
    k = 0
    b = t
    while b < t + L:
        a.snd(fx.tick(1500 if k % 2 else 1100), b, .7)
        b, k = b + .5, k + 1
    tension = np.geomspace(220, 520, 30)
    a.snd(fx.tone(list(tension), L * .5, (1, .3, .2)) * np.linspace(0, 1, int(L * .5 * fx.FS)), t + L * .5, .4)
    amp = lambda q: 5 * max(0, (q - t) / L - .35) ** 1.5 * 2
    a.f.mods.append(lambda q, e: [(x.__setitem__("x", x["x"] + amp(q) * math.sin(q * 70)), x.__setitem__("h", x["h"] + 16 * (q - t) / L)) for x in e] if t < q < t + L else None)
    a.m.head(t + L * .6, 960, L * .5).shake(t + L * .55, t + L, 14, 11).ears(t + L * .6, 2300, tr=L * .4)
    a.f.prop(t + L * .55, t + L, lambda c, q, u: [c.oval(x, 196 + 34 * ((u * 2) % 1), 6 + 3 * u, 9 + 4 * u, (120, 200, 255)) for x in (52, 268)])
    a.f.key(t + L * .7, "brow", .3).key(t + L * .85, "wide", .1)
    a.say("ye1", 62, L * .3, t + L * .68, .5, glide_to=74, vib=.9)
    t += L
    for j in range(5):  # blinks like mad: she loses
        a.f.key(t + j * .16, "closed", .05).key(t + j * .16 + .08, "wide", .05)
        a.snd(fx.pop(500 + 60 * j), t + j * .16, .9)
    t += .85
    a.f.key(t, "sad", .12)
    a.say("wa1", 69, .9, t + .05, 1.0, bend=(0, 1, -9))
    a.m.head(t + .7, 520, .6).ears(t + .7, 700, tr=.6)
    a.f.key(t + 1.3, "happy", .15)
    laugh(a, t + 1.4, 5, 73)
    a.m.ears(t + 1.7, 2200, tr=.3)
    a.mouth(t + 1.3, t + 2.2, cy=218)
    return a.finish(t + 2.7)


def _many(key, fn, n):
    return {f"LX_{key}_{k + 1}": (fn, (k,)) for k in range(n)}


ACTS = {**_many("hiccups", hiccups, 2), **_many("giggle", giggle, 2), **_many("burp", burp, 3), **_many("faces", crazy_faces, 4),
        **_many("dizzy", dizzy, 1), **_many("gum", bubble_gum, 2), **_many("racecar", race_car, 2), **_many("train", train, 1),
        **_many("rocket", rocket, 1), **_many("boo", boo, 2), **_many("snore", snore, 2), **_many("opera", opera, 1),
        **_many("glitch", glitch, 1), **_many("firetruck", fire_truck, 1),
        **_many("dice", dice, 6), **_many("rps", rps, 3), **_many("ball", magic_ball, 4), **_many("freeze", freeze_dance, 3), **_many("stare", staring, 2)}
