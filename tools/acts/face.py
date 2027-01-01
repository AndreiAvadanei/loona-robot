"""Loona's face, drawn like the stock clips: two glowing amber eyes on black, plus props.

Props must not touch the eyes with amber, red or white: the face themes recolour whatever is joined
to an eye. Every prop therefore gets a dark outline (see Canvas),
reds and browns lean to pink, and nothing bright fills the outermost 4 pixels: a frame with a
bright border counts as a full picture and stays unthemed.

Her screen shows rows 16 to 255 only. What is drawn above row 52 is squeezed into the part of it that can be seen.
"""
from __future__ import annotations

import math
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

W, H, FPS = 320, 256, 24
_X, _Y = np.meshgrid(np.arange(W) + .5, np.arange(H) + .5)
FONT = "/System/Library/Fonts/Supplemental/Arial Rounded Bold.ttf"

# One eye: centre offset from its home, size, tilt (deg), dome of the top edge, notch of the bottom edge,
# upper lid (share of the height) and its slope, where the white glow sits, corner power.
BASE = dict(x=0., y=0., w=112., h=114., tilt=0., dome=.03, notch=.05, lid=0., slope=0., gx=0., gy=-.12, glow=1., p=4.2, spec=1.)


def _e(**k):
    return {**BASE, **k}


POSES: Dict[str, Tuple[dict, dict]] = {
    "neutral": (_e(), _e()),
    "smile": (_e(h=100, notch=.2, y=-4), _e(h=100, notch=.2, y=-4)),
    "happy": (_e(h=50, dome=.42, notch=.42, w=112, spec=0, p=3.4, glow=.8), _e(h=50, dome=.42, notch=.42, w=112, spec=0, p=3.4, glow=.8)),
    "wide": (_e(w=122, h=138, y=-4), _e(w=122, h=138, y=-4)),
    "small": (_e(w=78, h=78), _e(w=78, h=78)),
    "closed": (_e(h=11, w=112, y=20, p=2.6, spec=0, glow=.3, dome=0, notch=0), _e(h=11, w=112, y=20, p=2.6, spec=0, glow=.3, dome=0, notch=0)),
    "sleep": (_e(h=26, w=104, y=22, dome=-.45, notch=-.5, spec=0, p=3, glow=.4), _e(h=26, w=104, y=22, dome=-.45, notch=-.5, spec=0, p=3, glow=.4)),
    "sleepy": (_e(lid=.5, h=108), _e(lid=.55, h=108)),
    "squint": (_e(h=46, w=116, glow=.7), _e(h=46, w=116, glow=.7)),
    "strain": (_e(h=30, w=104, tilt=16, y=4, spec=0, glow=.5), _e(h=30, w=104, tilt=-16, y=4, spec=0, glow=.5)),
    "angry": (_e(lid=.22, slope=.45), _e(lid=.22, slope=-.45)),
    "sad": (_e(lid=.18, slope=-.4, gy=.2, h=100), _e(lid=.18, slope=.4, gy=.2, h=100)),
    "sly": (_e(lid=.42, slope=.12, gx=.7), _e(lid=.42, slope=-.12, gx=.7)),
    "wink": (_e(), _e(h=54, dome=.4, notch=.38, spec=0, p=3.4, y=8, w=118)),
    "winkl": (_e(h=54, dome=.4, notch=.38, spec=0, p=3.4, y=8, w=118), _e()),
    "brow": (_e(h=84, y=12, lid=.12), _e(h=134, y=-8)),
    "cross": (_e(gx=1.15, gy=.3, x=10, tilt=-6, spec=0), _e(gx=-1.15, gy=.3, x=-10, tilt=6, spec=0)),
    "apart": (_e(gx=-1.15, gy=-.7, y=-10, spec=0), _e(gx=1.15, gy=.9, y=12, spec=0)),
    "up": (_e(gy=-.95, y=-10), _e(gy=-.95, y=-10)),
    "down": (_e(gy=.95, y=10), _e(gy=.95, y=10)),
    "left": (_e(gx=-1., x=-10), _e(gx=-1., x=-10, w=104)),
    "right": (_e(gx=1., x=10, w=104), _e(gx=1., x=10)),
    "tilt": (_e(tilt=10, y=-14), _e(tilt=10, y=10)),
    "tiltr": (_e(tilt=-10, y=10), _e(tilt=-10, y=-14)),
}
HOME = ((84., 134.), (236., 134.))
_EDGE, _AMBER, _WHITE = np.array([197., 92, 24]), np.array([255., 198, 64]), np.array([255., 252, 249])


def pose(name: str, **k) -> Tuple[dict, dict]:
    a, b = POSES[name]
    return {**a, **k}, {**b, **k}


def mix(p, q, k: float):
    return tuple({n: a[n] + (b[n] - a[n]) * k for n in a} for a, b in zip(p, q))


def draw_eye(img: np.ndarray, e: dict, home: Tuple[float, float], dy: float = 0., scale: float = 1.) -> None:
    w, h = max(8., e["w"] * scale), max(6., e["h"] * scale)
    cx, cy = 160 + (home[0] - 160) * (.5 + .5 * scale if scale < 1 else 1) + e["x"], home[1] + e["y"] + dy
    r = int(max(w, h) * .75) + 6
    x0, x1, y0, y1 = max(0, int(cx - r)), min(W, int(cx + r)), max(0, int(cy - r)), min(H, int(cy + r))
    if x1 <= x0 or y1 <= y0:
        return
    X, Y = _X[y0:y1, x0:x1] - cx, _Y[y0:y1, x0:x1] - cy
    a = math.radians(e["tilt"])
    u, v = X * math.cos(a) + Y * math.sin(a), -X * math.sin(a) + Y * math.cos(a)
    hw, hh = w / 2, h / 2
    n = np.clip(u / hw, -1.2, 1.2)
    top = -hh + e["dome"] * h * n ** 2
    bot = hh - e["notch"] * h * np.exp(-(n / .55) ** 2)
    if e["lid"] > .01 or abs(e["slope"]) > .01:
        top = np.maximum(top, -hh + h * (e["lid"] + e["slope"] * n * .5))
    half = np.maximum((bot - top) / 2, 1.)
    vn = (v - (bot + top) / 2) / half
    q = (np.abs(u / hw) ** e["p"] + np.abs(vn) ** e["p"]) ** (1 / e["p"])
    d = (1 - q) * np.minimum(hw, half)
    alpha = np.clip(d + .5, 0, 1)
    edge = max(4., min(20., .19 * min(w, h * 1.4)))
    k = np.clip(d / edge, 0, 1)
    k = k * k * (3 - 2 * k)
    low = np.clip((vn - .45) / .55, 0, 1) * np.clip(1 - e["notch"] * 5, 0, 1) * .55
    k = np.clip(k - low, 0, 1)[..., None]
    col = _EDGE + (_AMBER - _EDGE) * (.12 + .88 * k)
    gu, gv = (u - e["gx"] * hw * .48) / (hw * .62), (vn - e["gy"] * .8) / .66
    g = np.exp(-1.1 * (gu ** 4 + gv ** 4)) * e["glow"] * np.clip(d / (edge * .55), 0, 1)
    col = col + (_WHITE - col) * g[..., None]
    if e["spec"] > .05 and h > 40:
        rr = 9.5 * min(1, w / 100) * e["spec"]
        s = np.clip(rr - np.hypot(u - hw * .5, v + hh * .62) + .5, 0, 1)
        col = col + (255 - col) * s[..., None]
    reg = img[y0:y1, x0:x1]
    reg[:] = reg * (1 - alpha[..., None]) + col * alpha[..., None]


class Canvas:
    """Props, drawn three times larger and scaled down. Coordinates are screen pixels."""
    S = 3
    INK = (14, 8, 10, 255)

    def __init__(self) -> None:
        self.im = Image.new("RGBA", (W * self.S, H * self.S), (0, 0, 0, 0))
        self.d = ImageDraw.Draw(self.im)

    def _p(self, pts):
        return [(x * self.S, y * self.S) for x, y in pts]

    def poly(self, pts, fill, ink: float = 3.) -> None:
        q = self._p(pts)
        if ink:
            self.d.line(q + q[:2], fill=self.INK, width=int(2 * ink * self.S), joint="curve")
        self.d.polygon(q, fill=fill)

    def oval(self, cx, cy, rx, ry=None, fill=(255, 255, 255), rot: float = 0., ink: float = 3.) -> None:
        ry = rx if ry is None else ry
        a, n = math.radians(rot), 40
        pts = [(cx + rx * math.cos(t) * math.cos(a) - ry * math.sin(t) * math.sin(a),
                cy + rx * math.cos(t) * math.sin(a) + ry * math.sin(t) * math.cos(a)) for t in np.linspace(0, 2 * math.pi, n, endpoint=False)]
        self.poly(pts, fill, ink)

    def line(self, pts, fill, width: float = 4., ink: float = 0.) -> None:
        q = self._p(pts)
        for col, w in ((self.INK, width + 2 * ink), (fill, width)) if ink else ((fill, width),):
            self.d.line(q, fill=col, width=max(1, int(w * self.S)), joint="curve")
            r = w * self.S / 2
            for x, y in (q[0], q[-1]):
                self.d.ellipse((x - r, y - r, x + r, y + r), fill=col)

    def box(self, x0, y0, x1, y1, fill, r: float = 4., ink: float = 3.) -> None:
        s = self.S
        if ink:
            self.d.rounded_rectangle(((x0 - ink) * s, (y0 - ink) * s, (x1 + ink) * s, (y1 + ink) * s), (r + ink) * s, fill=self.INK)
        self.d.rounded_rectangle((x0 * s, y0 * s, x1 * s, y1 * s), r * s, fill=fill)

    def text(self, cx, cy, s: str, size: float, fill, rot: float = 0., ink: float = 3.) -> None:
        f = ImageFont.truetype(FONT, int(size * self.S))
        n = int(size * self.S * (len(s) + 1.2))
        t = Image.new("RGBA", (n, n), (0, 0, 0, 0))
        ImageDraw.Draw(t).text((n / 2, n / 2), s, font=f, fill=fill, anchor="mm", stroke_width=int(ink * self.S), stroke_fill=self.INK)
        if rot:
            t = t.rotate(rot, Image.BICUBIC)
        self._paste(t, cx, cy)

    def _paste(self, t: Image.Image, cx: float, cy: float) -> None:
        x, y = int(cx * self.S - t.width / 2), int(cy * self.S - t.height / 2)
        full = Image.new("RGBA", self.im.size, (0, 0, 0, 0))
        full.paste(t, (x, y))
        self.im.alpha_composite(full)
        self.d = ImageDraw.Draw(self.im)

    def over(self, img: np.ndarray) -> None:
        im, s = self.im.resize((W, H), Image.LANCZOS), self.S
        im.paste((0, 0, 0, 0), (0, 0, W, 52))
        im.paste(self.im.resize((W, 52 - 17), Image.LANCZOS, (0, 0, W * s, 52 * s)), (0, 17))
        a = np.asarray(im, dtype=np.float32)
        al = a[..., 3:] / 255
        img[:] = img * (1 - al) + a[..., :3] * al


PINK, RED, GREEN, PURPLE = (255, 128, 158), (226, 40, 52), (78, 204, 96), (176, 96, 226)
WHITE, GREY, SKY, BROWN = (250, 250, 250), (150, 150, 158), (90, 190, 255), (146, 84, 96)


def mouth(c: Canvas, k: float, cx: float = 160., cy: float = 212., w: float = 58., smile: float = .3) -> None:
    """k = how open (0 closed line .. 1 wide open)."""
    k = max(0., min(1.4, k))
    w = w * (1 - .22 * min(k, 1))
    n = 24
    xs = np.linspace(-1, 1, n)
    if k < .08:
        c.line([(cx + x * w / 2, cy + smile * 14 * (1 - x * x) - 4) for x in xs], PINK, 4.5)
        return
    h = 6 + 30 * k
    up = [(cx + x * w / 2, cy - h * .38 * (1 - x * x) ** .6) for x in xs]
    dn = [(cx + x * w / 2, cy + h * .62 * (1 - x * x) ** .6) for x in xs[::-1]]
    c.poly(up + dn, PINK, 2)
    c.poly([(cx + (x - cx) * .84, cy + (y - cy) * .8) for x, y in up + dn], (122, 16, 38), 0)
    if k > .3:
        c.oval(cx, cy + h * .34, w * .24, h * .17, (240, 82, 112), ink=0)


def note(c: Canvas, x: float, y: float, s: float, col, two: bool = False, rot: float = 0.) -> None:
    a = math.radians(rot)
    f = lambda px, py: (x + (px * math.cos(a) - py * math.sin(a)) * s, y + (px * math.sin(a) + py * math.cos(a)) * s)
    c.line([f(6, 0), f(6, -28)], col, 3.4 * s, 2)
    if two:
        c.line([f(26, -3), f(26, -31)], col, 3.4 * s, 2)
        c.line([f(6, -28), f(26, -31)], col, 6 * s, 2)
        c.oval(*f(19, -2), 8 * s, 6 * s, col, rot - 20, 2)
    else:
        c.line([f(6, -28), f(17, -18)], col, 4 * s, 2)
    c.oval(*f(-1, 1), 8 * s, 6 * s, col, rot - 20, 2)


def star(c: Canvas, x, y, r, col, rot=0., ink=3.) -> None:
    c.poly([(x + (r if i % 2 == 0 else r * .45) * math.sin(math.pi * i / 5 + rot), y - (r if i % 2 == 0 else r * .45) * math.cos(math.pi * i / 5 + rot)) for i in range(10)], col, ink)


def heart(c: Canvas, x, y, r, col) -> None:
    c.poly([(x + r * .062 * 16 * math.sin(t) ** 3, y - r * .062 * (13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))) for t in np.linspace(0, 2 * math.pi, 40, endpoint=False)], col)


def spiral(c: Canvas, x, y, r, rot, col=(255, 190, 60), width=8., turns=2.6) -> None:
    c.line([(x + r * k * math.cos(k * turns * 2 * math.pi + rot), y + r * k * math.sin(k * turns * 2 * math.pi + rot)) for k in np.linspace(.04, 1, 90)], col, width)


class Face:
    """Expressions over time. key(t, pose, transition seconds)."""

    def __init__(self, seed: int = 0, blink: bool = True) -> None:
        self.keys: List[Tuple[float, tuple, float]] = [(0., pose("neutral"), .01)]
        self.mods: List[Callable] = []
        self.props: List[Tuple[float, float, Callable, bool]] = []
        self.hide: List[Tuple[float, float, int]] = []
        self.post: List[Callable] = []
        self.seed, self.blink, self.lift, self.noblink = seed, blink, 0., []

    def key(self, t: float, p, tr: float = .14, **k) -> "Face":
        self.keys.append((t, pose(p, **k) if isinstance(p, str) else p, tr))
        return self

    def prop(self, t0: float, t1: float, fn: Callable, behind: bool = False) -> "Face":
        """fn(canvas, seconds since t0, share of the time 0..1)"""
        self.props.append((t0, t1, fn, behind))
        return self

    def at(self, t: float):
        cur = self.keys[0][1]
        for t0, p, tr in self.keys[1:]:
            if t < t0:
                break
            k = min(1., (t - t0) / max(tr, .001))
            cur = p if k >= 1 else mix(cur, p, k * k * (3 - 2 * k))
        cur = tuple(dict(e) for e in cur)
        for m in self.mods:
            m(t, cur)
        return cur

    def frames(self, dur: float):
        self.keys = [self.keys[0]] + sorted(self.keys[1:], key=lambda q: q[0])
        r = np.random.default_rng(self.seed + 99)
        blinks, t = [], 1.6
        while self.blink and t < dur - .5:
            if not any(a - .2 < t < b for a, b in self.noblink):
                blinks.append(t)
            t += r.uniform(1.8, 4.2)
        for i in range(int(round(dur * FPS))):
            t = i / FPS
            img = np.zeros((H, W, 3), np.float32)
            act = [(t - a, (t - a) / (b - a), fn, bh) for a, b, fn, bh in self.props if a <= t < b]
            if any(q[3] for q in act):
                c = Canvas()
                for tt, k, fn, bh in act:
                    if bh:
                        fn(c, tt, k)
                c.over(img)
            eyes = self.at(t)
            bl = max((1 - abs((t - b) / .085 - 1) for b in blinks if b <= t < b + .17), default=0)
            for s, e in enumerate(eyes):
                if any(a <= t < b and w in (s, 2) for a, b, w in self.hide):
                    continue
                if bl > 0 and e["h"] > 60:
                    e["h"], e["y"] = e["h"] * (1 - .9 * bl) + 8 * bl, e["y"] + 16 * bl
                    e["notch"] *= 1 - bl
                draw_eye(img, e, HOME[s], self.lift)
            if any(not q[3] for q in act):
                c = Canvas()
                for tt, k, fn, bh in act:
                    if not bh:
                        fn(c, tt, k)
                c.over(img)
            for fn in self.post:
                img = fn(t, img)
            yield np.clip(img, 0, 255).astype(np.uint8)
