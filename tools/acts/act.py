"""One performance: her voice, sound effects, face and movement on a common clock."""
from __future__ import annotations

import subprocess
from typing import List, Optional, Sequence, Tuple

import numpy as np

import foley as fx
import singer as sg
from face import FPS, H, W, Canvas, Face, mouth
from motion import Motion, check, text


class Act:
    def __init__(self, name: str, seed: int = 0) -> None:
        self.name = name
        self.voice, self.fx = sg.Track(1), sg.Track(1)
        self.f, self.m = Face(seed), Motion()
        self.r = np.random.default_rng(seed + 7)
        self.mouths: List[Tuple[float, float, dict]] = []
        self.dur = 0.0
        self.loud = -15.5

    # ---- sound
    def say(self, w: str, midi: float, dur: float, at: float, gain: float = 1.0, **kw) -> None:
        y, pre = sg.sing_note(w, midi, dur, gain=gain, **kw)
        self.voice.add(y, at - pre)

    def snd(self, y: np.ndarray, at: float, gain: float = 1.0) -> None:
        self.fx.add(y, at, gain * .34)

    def ha(self, at: float, midi: float, dur: float = .11, gain: float = 1.0, w: str = "ah2") -> None:
        n = int(.05 * fx.FS)
        self.voice.add(fx._fade(fx._bp(np.random.default_rng(int(at * 1000)).standard_normal(n), 900, 4200), .01, .02) * .35 * gain, at - .035)
        self.say(w, midi, dur, at, gain, scoop=1.5, breath=.1, bend=(0, -1.5))

    def hic(self, at: float, midi: float = 74, gain: float = 1.2) -> None:
        self.say("ah1", midi, .085, at, gain, scoop=-7, vib=0, bend=(0, 5))
        self.snd(fx.pop(700), at + .085, .35 * gain)

    # ---- face
    def mouth(self, t0: float, t1: float, **kw) -> None:
        """A mouth that follows her voice."""
        self.mouths.append((t0, t1, kw))

    # ---- output
    def finish(self, dur: float) -> "Act":
        self.dur = round(dur * FPS) / FPS
        n = int(self.dur * sg.FS)
        for tr in (self.voice, self.fx):
            tr.x = np.r_[tr.x, np.zeros(max(0, n - len(tr.x)))][:n]
        v = self.voice.x
        env = np.sqrt(np.convolve(v ** 2, np.ones(640) / 640, "same"))
        self.env = env / (np.percentile(env[env > .02 * env.max()], 90) + 1e-9) if env.max() > 0 else env
        e2 = np.sqrt(np.convolve((v + self.fx.x) ** 2, np.ones(960) / 960, "same"))
        self.env2 = np.clip(e2 / (np.percentile(e2, 95) + 1e-9), 0, 1)
        for t0, t1, kw in self.mouths:
            self.f.prop(t0, t1, lambda c, t, k, t0=t0, kw=kw: mouth(c, self.level(t0 + t) * .95, **kw))
        if self.m.led(0) == (100, 100):
            self.m.led = lambda t: (30 + 70 * self.level2(t),) * 2
        self.script = self.m.build(self.dur)
        x = self.voice.x + self.fx.x
        k = int(.03 * sg.FS)
        x[-k:] *= np.linspace(1, 0, k)
        self.audio = sg.master(x, self.loud)
        return self

    def level(self, t: float) -> float:
        i = int(t * sg.FS)
        return float(self.env[i]) if i < len(self.env) else 0.0

    def level2(self, t: float) -> float:
        i = int(t * sg.FS)
        return float(self.env2[i]) if i < len(self.env2) else 0.0

    def problems(self) -> List[str]:
        return check(self.script)

    def write(self, out_dir: str) -> str:
        import os
        import tempfile
        d = os.path.join(out_dir, self.name)
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, self.name + ".txt"), "w") as fh:
            fh.write(text(self.script))
        with tempfile.NamedTemporaryFile(suffix=".f32") as wav:
            wav.write(self.audio.astype(np.float32).tobytes())
            wav.flush()
            p = subprocess.Popen(
                ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
                 "-f", "f32le", "-ar", str(sg.FS), "-ac", "1", "-i", wav.name,
                 "-vf", "scale=out_color_matrix=bt601:out_range=tv", "-c:v", "libx264", "-profile:v", "main", "-level", "3.0", "-pix_fmt", "yuv420p",
                 "-crf", "23", "-maxrate", "300k", "-bufsize", "600k", "-preset", "slow", "-g", "48", "-bf", "2",
                 "-c:a", "aac", "-profile:a", "aac_low", "-b:a", "80k", "-ac", "2", "-ar", str(sg.FS), "-map_metadata", "-1",
                 "-fflags", "+bitexact", "-flags:v", "+bitexact", "-flags:a", "+bitexact", "-movflags", "+faststart",
                 os.path.join(d, self.name + ".mp4")], stdin=subprocess.PIPE)
            for fr in self.f.frames(self.dur):
                p.stdin.write(fr.tobytes())
            p.stdin.close()
            if p.wait():
                raise RuntimeError(self.name)
        return d
