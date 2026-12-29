"""Native Beat-Synchronized Music Dance & Now-Playing LCD Controller for ``loona-hald``.

Built by ``MusicService`` through its ``dance_factory``. Uses direct sub-millisecond ``HaldClient`` motor, ear LED, and 320x240
NV12 MIPI display calls:
  - ``off``       : no choreography
  - ``leds_only`` : beat-pulsed ear LEDs (0..100) + subtle ear twitch (zero wheel motion)
  - ``gentle``    : beat-synced ear LEDs + smooth waist/head bob (340..480) & ear sway (950..1550)
  - ``party``     : energetic beat-synced head/ears + brief safe zero-drift wheel wiggle + LED strobe

Zero external dependencies; safe hardware clamps (waist 0..1200, ear 0..3000, wheels -1024..1023).
"""
from __future__ import annotations

import collections
import os
import pathlib
import threading
import time
from typing import Any, Callable, Deque, Dict, Optional

from intent.hald_client import HaldClient
from web.screen_renderer import render_message_card


VALID_STYLES = ("off", "leds_only", "gentle", "party")
_NOW_PLAYING_NV12 = "/tmp/loona_now_playing.nv12"


def _normalize_style(raw: str) -> str:
    s = str(raw or "gentle").strip().lower()
    if s == "graphic_leds":
        return "leds_only"
    return s if s in VALID_STYLES else "gentle"


class NativeMusicDanceController:
    """``MusicService.dance`` backed directly by ``loona-hald``."""

    def __init__(
        self,
        hald: HaldClient,
        *,
        enabled: bool = True,
        style: str = "gentle",
        now_playing_screen: bool = True,
        track_provider: Optional[Callable[[], Optional[Dict[str, Any]]]] = None,
        log_cb: Optional[Callable[[str, str, str], None]] = None,
    ):
        self._hald = hald
        self._lock = threading.Lock()
        self._enabled = bool(enabled)
        self._style = _normalize_style(style)
        self._now_playing_screen = bool(now_playing_screen)
        self._track_provider = track_provider
        self._log_cb = log_cb

        self._active = False
        self._voice_paused = False
        self._stop_ev = threading.Event()
        self._energy_hist: Deque[float] = collections.deque(maxlen=20)
        self._beat_count = 0
        self._last_beat_ts = 0.0
        self._last_move_ts = 0.0
        self._last_energy = 0.0
        self._step_idx = 0
        self._worker_busy = False

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(level, "music_dance", msg)
            except Exception:
                pass

    def set_track_provider(self, fn: Callable[[], Optional[Dict[str, Any]]]) -> None:
        self._track_provider = fn

    def configure(
        self,
        *,
        enabled: Optional[bool] = None,
        style: Optional[str] = None,
        now_playing_screen: Optional[bool] = None,
    ) -> Dict[str, Any]:
        should_reset = False
        with self._lock:
            if enabled is not None:
                self._enabled = bool(enabled)
            if style is not None:
                self._style = _normalize_style(style)
                if self._style == "off":
                    self._enabled = False
            if now_playing_screen is not None:
                self._now_playing_screen = bool(now_playing_screen)
            if self._active and (not self._enabled or self._style == "off"):
                self._active = False
                self._stop_ev.set()
                should_reset = True
        if should_reset:
            self._safe_reset_hw()
        return self.status()

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": self._enabled,
                "style": self._style,
                "active": self._active,
                "voice_paused": self._voice_paused,
                "now_playing_screen": self._now_playing_screen,
                "beat_count": self._beat_count,
                "last_energy": round(self._last_energy, 3),
            }

    def _move(self, **motors: int) -> bool:
        """Dance only when nobody else moves her: over mapping, navigation and the joystick only the music goes on."""
        return bool(self._hald.set_motors(background=True, **motors).get("ok"))

    def start_loading_reaction(self) -> None:
        with self._lock:
            if not self._enabled or self._style == "off":
                return
        try:
            self._hald.set_leds(85, 85)
            self._move(waist_l=480, waist_r=480, ear_l=1450, ear_r=1450)
        except Exception:
            pass

    def push_now_playing_card(self, track: Optional[Dict[str, Any]] = None) -> None:
        with self._lock:
            if not self._now_playing_screen:
                return
        tr = track or (self._track_provider() if self._track_provider else None)
        if not tr:
            return
        try:
            title = str(tr.get("title") or "Muzică").replace("📻", "").strip()
            artist = str(tr.get("artist") or "Loona DJ").strip()
            is_radio = str(tr.get("source") or "").lower() == "radio"
            nv12, _ = render_message_card(
                title[:42],
                artist[:44],
                theme="amber" if is_radio else "violet",
                badge="RADIO LIVE" if is_radio else "NOW PLAYING",
            )
            tmp = _NOW_PLAYING_NV12 + f".tmp.{os.getpid()}"
            pathlib.Path(tmp).write_bytes(nv12)
            os.replace(tmp, _NOW_PLAYING_NV12)
            self._hald.show_screen_nv12(_NOW_PLAYING_NV12)
        except Exception as exc:
            self._log("WARN", f"Now-Playing LCD render failed: {exc}")

    def start_session(self) -> None:
        with self._lock:
            self._stop_ev.clear()
            self._voice_paused = False
            self._energy_hist.clear()
            self._beat_count = 0
            self._last_beat_ts = 0.0
            self._last_move_ts = 0.0
            self._step_idx = 0
            if self._enabled and self._style != "off":
                self._active = True
            else:
                self._active = False
        threading.Thread(target=self.push_now_playing_card, name="loona-now-playing", daemon=True).start()

    def stop_session(self) -> None:
        with self._lock:
            was = self._active
            self._active = False
            self._voice_paused = False
            self._stop_ev.set()
        if was:
            self._safe_reset_hw()

    def pause_for_voice(self) -> None:
        with self._lock:
            if not self._active:
                return
            self._voice_paused = True
        try:
            self._move(wheel_l=0, wheel_r=0)
        except Exception:
            pass

    def resume_after_voice(self) -> None:
        with self._lock:
            if not self._active:
                return
            self._voice_paused = False

    def feed_pcm_energy(self, rms: float) -> None:
        """Called ~10x/sec by ``MusicService`` with normalized 0.0..1.0 audio RMS."""
        self.feed_energy(rms)

    def feed_energy(self, rms: float) -> None:
        """Process one normalized 0.0..1.0 audio RMS energy frame for beat detection."""
        now = time.monotonic()
        with self._lock:
            self._last_energy = float(rms)
            if not self._active or self._voice_paused or self._stop_ev.is_set():
                return
            style = self._style
            if style == "off" or not self._enabled:
                return
            self._energy_hist.append(float(rms))
            avg = (sum(self._energy_hist) / len(self._energy_hist)) if self._energy_hist else 0.0
            # Beat detection: energy spike above rolling average OR steady rhythmic pulse every ~0.85s
            is_beat = (rms > max(0.06, avg * 1.24) and (now - self._last_beat_ts) >= 0.32) or (
                rms > 0.04 and (now - self._last_move_ts) >= 0.90
            )
            if not is_beat or self._worker_busy:
                return
            min_gap = 0.35 if style in ("party", "leds_only") else 0.60
            if (now - self._last_move_ts) < min_gap:
                return
            self._beat_count += 1
            self._last_beat_ts = now
            self._last_move_ts = now
            step = self._step_idx
            self._step_idx += 1
            self._worker_busy = True

        threading.Thread(
            target=self._execute_beat,
            args=(style, step, float(rms)),
            name="loona-dance-beat",
            daemon=True,
        ).start()

    def _execute_beat(self, style: str, step: int, rms: float) -> None:
        try:
            if self._stop_ev.is_set():
                return
            # Compute vibrant LED intensity scaled by audio energy
            hi = max(35, min(100, int(45 + rms * 160)))
            lo = max(12, hi // 3)
            even = (step % 2) == 0
            self._hald.set_leds(hi if even else lo, lo if even else hi)

            if style == "leds_only":
                ear_l = 1350 if even else 1080
                ear_r = 1080 if even else 1350
                self._move(ear_l=ear_l, ear_r=ear_r)
            elif style == "gentle":
                # Smooth alternating head/waist bob + expressive ear sway (neutral waist=400, ear=1200)
                w = 460 if even else 340
                ear_l = 1520 if even else 960
                ear_r = 960 if even else 1520
                self._move(waist_l=w, waist_r=w, ear_l=ear_l, ear_r=ear_r)
            elif style == "party":
                w_l = 520 if even else 320
                w_r = 320 if even else 520
                ear_l = 1850 if even else 820
                ear_r = 820 if even else 1850
                # Zero-net-displacement playful wheel wiggle (balanced opposite bursts!)
                turn = 260 if (step % 4) in (0, 3) else -260
                self._move(
                    wheel_l=turn,
                    wheel_r=-turn,
                    waist_l=w_l,
                    waist_r=w_r,
                    ear_l=ear_l,
                    ear_r=ear_r,
                )
                time.sleep(0.16)
                self._move(wheel_l=0, wheel_r=0)
        except Exception:
            pass
        finally:
            with self._lock:
                self._worker_busy = False

    def _safe_reset_hw(self) -> None:
        try:
            self._move(wheel_l=0, wheel_r=0, waist_l=400, waist_r=400, ear_l=1200, ear_r=1200)
            self._hald.set_leds(60, 60)
        except Exception:
            pass
