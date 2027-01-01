"""Zero-dependency 320x240 NV12 Screen Studio Renderer for ``loona-hald``.

Generates crisp 320x240 RGB -> ITU-R BT.601 NV12 (115,200 B) cards and 24-bit
BMP browser previews purely in Python 3.8+ (no Pillow/NumPy required), plus
optional ``ffmpeg`` image conversion for photo uploads. Pushes directly to
Loona's MIPI LCD via ``loona-hald`` ``show_screen_nv12`` — zero ``MII_python``
or Graphic Mode 3000 dependencies!
"""
from __future__ import annotations

import datetime
import os
import pathlib
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unicodedata
from typing import Dict, List, Optional, Tuple

_HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(_HAL_DIR) not in sys.path:
    sys.path.insert(0, str(_HAL_DIR))

from loona_core.text_norm import ascii_fold_for_lcd  # noqa: E402

WIDTH = 320
HEIGHT = 240
NV12_BYTES = WIDTH * HEIGHT * 3 // 2  # 115,200 bytes

# Crisp 5x7 uppercase/ASCII bitmap font (row-major, 5 MSB bits per byte)
_FONT_5X7: Dict[str, Tuple[int, ...]] = {
    " ": (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00),
    "!": (0x04, 0x04, 0x04, 0x04, 0x04, 0x00, 0x04),
    '"': (0x0A, 0x0A, 0x00, 0x00, 0x00, 0x00, 0x00),
    "#": (0x0A, 0x1F, 0x0A, 0x0A, 0x1F, 0x0A, 0x00),
    "$": (0x04, 0x0F, 0x14, 0x0E, 0x05, 0x1E, 0x04),
    "%": (0x19, 0x19, 0x02, 0x04, 0x08, 0x13, 0x13),
    "&": (0x0C, 0x12, 0x14, 0x08, 0x15, 0x12, 0x0D),
    "'": (0x04, 0x04, 0x08, 0x00, 0x00, 0x00, 0x00),
    "(": (0x02, 0x04, 0x08, 0x08, 0x08, 0x04, 0x02),
    ")": (0x08, 0x04, 0x02, 0x02, 0x02, 0x04, 0x08),
    "*": (0x00, 0x04, 0x15, 0x0E, 0x15, 0x04, 0x00),
    "+": (0x00, 0x04, 0x04, 0x1F, 0x04, 0x04, 0x00),
    ",": (0x00, 0x00, 0x00, 0x00, 0x04, 0x04, 0x08),
    "-": (0x00, 0x00, 0x00, 0x1F, 0x00, 0x00, 0x00),
    ".": (0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C),
    "/": (0x01, 0x02, 0x02, 0x04, 0x08, 0x08, 0x10),
    "0": (0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E),
    "1": (0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "2": (0x0E, 0x11, 0x01, 0x06, 0x08, 0x10, 0x1F),
    "3": (0x1E, 0x01, 0x01, 0x0E, 0x01, 0x01, 0x1E),
    "4": (0x02, 0x06, 0x0A, 0x12, 0x1F, 0x02, 0x02),
    "5": (0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E),
    "6": (0x06, 0x08, 0x10, 0x1E, 0x11, 0x11, 0x0E),
    "7": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x08, 0x08),
    "8": (0x0E, 0x11, 0x11, 0x0E, 0x11, 0x11, 0x0E),
    "9": (0x0E, 0x11, 0x11, 0x0F, 0x01, 0x02, 0x0C),
    ":": (0x00, 0x0C, 0x0C, 0x00, 0x0C, 0x0C, 0x00),
    ";": (0x00, 0x04, 0x04, 0x00, 0x04, 0x04, 0x08),
    "<": (0x02, 0x04, 0x08, 0x10, 0x08, 0x04, 0x02),
    "=": (0x00, 0x00, 0x1F, 0x00, 0x1F, 0x00, 0x00),
    ">": (0x08, 0x04, 0x02, 0x01, 0x02, 0x04, 0x08),
    "?": (0x0E, 0x11, 0x01, 0x02, 0x04, 0x00, 0x04),
    "@": (0x0E, 0x11, 0x17, 0x15, 0x17, 0x10, 0x0E),
    "A": (0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "B": (0x1E, 0x11, 0x11, 0x1E, 0x11, 0x11, 0x1E),
    "C": (0x0E, 0x11, 0x10, 0x10, 0x10, 0x11, 0x0E),
    "D": (0x1C, 0x12, 0x11, 0x11, 0x11, 0x12, 0x1C),
    "E": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x1F),
    "F": (0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10),
    "G": (0x0E, 0x11, 0x10, 0x17, 0x11, 0x11, 0x0F),
    "H": (0x11, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11),
    "I": (0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E),
    "J": (0x07, 0x02, 0x02, 0x02, 0x12, 0x12, 0x0C),
    "K": (0x11, 0x12, 0x14, 0x18, 0x14, 0x12, 0x11),
    "L": (0x10, 0x10, 0x10, 0x10, 0x10, 0x10, 0x1F),
    "M": (0x11, 0x1B, 0x15, 0x15, 0x11, 0x11, 0x11),
    "N": (0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11),
    "O": (0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    "P": (0x1E, 0x11, 0x11, 0x1E, 0x10, 0x10, 0x10),
    "Q": (0x0E, 0x11, 0x11, 0x11, 0x15, 0x12, 0x0D),
    "R": (0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11),
    "S": (0x0F, 0x10, 0x10, 0x0E, 0x01, 0x01, 0x1E),
    "T": (0x1F, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
    "U": (0x11, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E),
    "V": (0x11, 0x11, 0x11, 0x11, 0x11, 0x0A, 0x04),
    "W": (0x11, 0x11, 0x11, 0x15, 0x15, 0x1B, 0x11),
    "X": (0x11, 0x11, 0x0A, 0x04, 0x0A, 0x11, 0x11),
    "Y": (0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04),
    "Z": (0x1F, 0x01, 0x02, 0x04, 0x08, 0x10, 0x1F),
    "[": (0x0E, 0x08, 0x08, 0x08, 0x08, 0x08, 0x0E),
    "\\": (0x10, 0x08, 0x08, 0x04, 0x02, 0x02, 0x01),
    "]": (0x0E, 0x02, 0x02, 0x02, 0x02, 0x02, 0x0E),
    "^": (0x04, 0x0A, 0x11, 0x00, 0x00, 0x00, 0x00),
    "_": (0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x1F),
    "|": (0x04, 0x04, 0x04, 0x04, 0x04, 0x04, 0x04),
    "~": (0x00, 0x00, 0x08, 0x15, 0x02, 0x00, 0x00),
    "°": (0x06, 0x09, 0x09, 0x06, 0x00, 0x00, 0x00),
}

# Typography & non-Latin European fallback folding for 5x7 bitmap LCD display
_LCD_EXTRA_FOLD = str.maketrans(
    {
        "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u00ab": '"', "\u00bb": '"',
        "\u2013": "-", "\u2014": "-", "\u2212": "-", "\u2026": "...",
        "\u013f": "L", "\u0140": "l",  # Catalan Ŀ/ŀ
        "\u0166": "T", "\u0167": "t",  # Sami Ŧ/ŧ
        "\u0132": "IJ", "\u0133": "ij",  # Dutch Ĳ/ĳ
        "\u00a1": "!", "\u00bf": "?",  # Spanish ¡ ¿
        "\u20ac": "EUR", "\u00a3": "GBP",
        # Cyrillic uppercase -> readable ASCII for 5x7 LCD
        "А": "A", "Б": "B", "В": "V", "Г": "G", "Ґ": "G", "Д": "D", "Е": "E",
        "Ё": "E", "Є": "YE", "Ж": "ZH", "З": "Z", "И": "I", "І": "I", "Ї": "YI",
        "Й": "Y", "К": "K", "Л": "L", "М": "M", "Н": "N", "О": "O", "П": "P",
        "Р": "R", "С": "S", "Т": "T", "У": "U", "Ф": "F", "Х": "KH", "Ц": "TS",
        "Ч": "CH", "Ш": "SH", "Щ": "SHCH", "Ъ": "", "Ы": "Y", "Ь": "", "Э": "E",
        "Ю": "YU", "Я": "YA",
        # Greek uppercase -> readable ASCII for 5x7 LCD
        "Α": "A", "Β": "V", "Γ": "G", "Δ": "D", "Ε": "E", "Ζ": "Z", "Η": "I",
        "Θ": "TH", "Ι": "I", "Κ": "K", "Λ": "L", "Μ": "M", "Ν": "N", "Ξ": "X",
        "Ο": "O", "Π": "P", "Ρ": "R", "Σ": "S", "Τ": "T", "Υ": "Y", "Φ": "F",
        "Χ": "CH", "Ψ": "PS", "Ω": "O",
    }
)

THEMES: Dict[str, Tuple[Tuple[int, int, int], Tuple[int, int, int], Tuple[int, int, int]]] = {
    # (bg_top, bg_bot, accent)
    "cyan": ((8, 18, 36), (10, 32, 58), (56, 189, 248)),
    "violet": ((16, 12, 38), (34, 20, 66), (167, 139, 250)),
    "emerald": ((6, 26, 22), (10, 44, 36), (52, 211, 153)),
    "amber": ((34, 20, 8), (54, 30, 10), (251, 191, 36)),
    "rose": ((36, 10, 22), (56, 14, 34), (248, 113, 113)),
}


def _ascii_text(s: str) -> str:
    """Fold European/Latin diacritics & strokes cleanly via ``ascii_fold_for_lcd`` while preserving ``°``."""
    folded = ascii_fold_for_lcd(str(s or "").translate(_LCD_EXTRA_FOLD), allowed="°")
    folded = folded.translate(_LCD_EXTRA_FOLD)
    return "".join(ch if ch in _FONT_5X7 else " " for ch in folded)


def _wrap_text(text: str, max_chars: int, max_lines: int) -> List[str]:
    clean = " ".join(_ascii_text(text).split())
    if not clean:
        return []
    words = clean.split(" ")
    lines: List[str] = []
    cur = ""
    for w in words:
        while len(w) > max_chars:
            if cur:
                lines.append(cur)
                cur = ""
            lines.append(w[:max_chars])
            w = w[max_chars:]
        if not cur:
            cur = w
        elif len(cur) + 1 + len(w) <= max_chars:
            cur = cur + " " + w
        else:
            lines.append(cur)
            cur = w
        if len(lines) >= max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines[:max_lines]


class Canvas320x240:
    """Fast pure-Python RGB canvas producing both 320x240 NV12 and BMP previews."""

    def __init__(self, bg_top: Tuple[int, int, int], bg_bot: Tuple[int, int, int]):
        self.rgb = bytearray(WIDTH * HEIGHT * 3)
        r0, g0, b0 = bg_top
        r1, g1, b1 = bg_bot
        for y in range(HEIGHT):
            t = y / float(HEIGHT - 1)
            rr = int(r0 + (r1 - r0) * t)
            gg = int(g0 + (g1 - g0) * t)
            bb = int(b0 + (b1 - b0) * t)
            row = bytes((rr, gg, bb)) * WIDTH
            off = y * WIDTH * 3
            self.rgb[off : off + WIDTH * 3] = row

    def fill_rect(self, x: int, y: int, w: int, h: int, color: Tuple[int, int, int]) -> None:
        x0 = max(0, x)
        y0 = max(0, y)
        x1 = min(WIDTH, x + w)
        y1 = min(HEIGHT, y + h)
        if x1 <= x0 or y1 <= y0:
            return
        row = bytes(color) * (x1 - x0)
        row_len = (x1 - x0) * 3
        for yy in range(y0, y1):
            off = (yy * WIDTH + x0) * 3
            self.rgb[off : off + row_len] = row

    def draw_text(
        self,
        text: str,
        x: int,
        y: int,
        color: Tuple[int, int, int],
        scale: int = 2,
    ) -> None:
        s = _ascii_text(text)
        adv = 6 * scale
        cx = x
        for ch in s:
            glyph = _FONT_5X7.get(ch, _FONT_5X7[" "])
            for row_idx, bits in enumerate(glyph):
                if not bits:
                    continue
                py = y + row_idx * scale
                if py + scale <= 0 or py >= HEIGHT:
                    continue
                for col_idx in range(5):
                    if bits & (1 << (4 - col_idx)):
                        self.fill_rect(cx + col_idx * scale, py, scale, scale, color)
            cx += adv
            if cx >= WIDTH:
                break

    def draw_centered_text(
        self,
        text: str,
        y: int,
        color: Tuple[int, int, int],
        scale: int = 2,
    ) -> None:
        s = _ascii_text(text)
        if not s:
            return
        tw = len(s) * 6 * scale - scale
        x = max(8, (WIDTH - tw) // 2)
        self.draw_text(s, x, y, color, scale=scale)

    def to_nv12(self) -> bytes:
        """Convert 320x240 RGB24 buffer to ITU-R BT.601 NV12 (115,200 bytes)."""
        y_plane = bytearray(WIDTH * HEIGHT)
        uv_plane = bytearray(WIDTH * HEIGHT // 2)
        rgb = self.rgb
        for py in range(HEIGHT):
            row_off = py * WIDTH
            rgb_row = row_off * 3
            for px in range(WIDTH):
                i = rgb_row + px * 3
                r = rgb[i]
                g = rgb[i + 1]
                b = rgb[i + 2]
                yv = ((66 * r + 129 * g + 25 * b + 128) >> 8) + 16
                y_plane[row_off + px] = 16 if yv < 16 else (235 if yv > 235 else yv)
            if (py & 1) == 0:
                uv_row = (py // 2) * WIDTH
                for px in range(0, WIDTH, 2):
                    i = rgb_row + px * 3
                    r = rgb[i]
                    g = rgb[i + 1]
                    b = rgb[i + 2]
                    u = ((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128
                    v = ((112 * r - 94 * g - 18 * b + 128) >> 8) + 128
                    uv_plane[uv_row + px] = 16 if u < 16 else (240 if u > 240 else u)
                    uv_plane[uv_row + px + 1] = 16 if v < 16 else (240 if v > 240 else v)
        return bytes(y_plane) + bytes(uv_plane)

    def to_bmp(self) -> bytes:
        """Encode 320x240 24-bit BMP purely in Python for instant browser preview."""
        pixel_bytes = bytearray(WIDTH * HEIGHT * 3)
        rgb = self.rgb
        for y in range(HEIGHT):
            src_row = (HEIGHT - 1 - y) * WIDTH * 3
            dst_row = y * WIDTH * 3
            for x in range(WIDTH):
                si = src_row + x * 3
                di = dst_row + x * 3
                pixel_bytes[di] = rgb[si + 2]
                pixel_bytes[di + 1] = rgb[si + 1]
                pixel_bytes[di + 2] = rgb[si]
        file_size = 54 + len(pixel_bytes)
        hdr = struct.pack(
            "<2sIHHI",
            b"BM",
            file_size,
            0,
            0,
            54,
        ) + struct.pack(
            "<IiiHHIIiiII",
            40,
            WIDTH,
            HEIGHT,
            1,
            24,
            0,
            len(pixel_bytes),
            2835,
            2835,
            0,
            0,
        )
        return hdr + bytes(pixel_bytes)


def render_message_card(
    title: str,
    subtitle: str = "",
    *,
    theme: str = "cyan",
    badge: str = "LOONA",
) -> Tuple[bytes, bytes]:
    bg_top, bg_bot, accent = THEMES.get(theme, THEMES["cyan"])
    c = Canvas320x240(bg_top, bg_bot)
    c.fill_rect(0, 0, WIDTH, 6, accent)
    c.fill_rect(14, 18, WIDTH - 28, 22, (20, 34, 58))
    c.draw_centered_text(badge[:24], 23, accent, scale=2)

    lines = _wrap_text(title or "SALUT LOONA!", max_chars=16, max_lines=3)
    scale = 3 if (len(lines) <= 2 and all(len(ln) <= 15 for ln in lines)) else 2
    line_h = 9 * scale
    start_y = 66 + max(0, (92 - len(lines) * line_h) // 2)
    for idx, ln in enumerate(lines):
        c.draw_centered_text(ln, start_y + idx * line_h, (245, 250, 255), scale=scale)

    if subtitle:
        c.fill_rect(28, 174, WIDTH - 56, 2, accent)
        sub_lines = _wrap_text(subtitle, max_chars=24, max_lines=2)
        for idx, sl in enumerate(sub_lines):
            c.draw_centered_text(sl, 184 + idx * 18, (175, 198, 226), scale=2)
    c.fill_rect(0, HEIGHT - 4, WIDTH, 4, accent)
    return c.to_nv12(), c.to_bmp()


def render_clock_card(
    *,
    battery_pct: Optional[int] = None,
    charging: bool = False,
    theme: str = "cyan",
) -> Tuple[bytes, bytes]:
    bg_top, bg_bot, accent = THEMES.get(theme, THEMES["cyan"])
    c = Canvas320x240(bg_top, bg_bot)
    now = datetime.datetime.now()
    weekdays = ["LUNI", "MARTI", "MIERCURI", "JOI", "VINERI", "SAMBATA", "DUMINICA"]
    months = ["IAN", "FEB", "MAR", "APR", "MAI", "IUN", "IUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
    c.fill_rect(0, 0, WIDTH, 5, accent)
    c.draw_centered_text(f"{weekdays[now.weekday()]} {now.day:02d} {months[now.month - 1]} {now.year}", 24, accent, scale=2)
    c.draw_centered_text(now.strftime("%H:%M"), 72, (248, 252, 255), scale=7)
    c.draw_centered_text(now.strftime(":%S"), 142, (150, 185, 220), scale=2)
    if battery_pct is not None:
        chg = " INCARCA" if charging else ""
        bat_col = (52, 211, 153) if battery_pct >= 50 else ((251, 191, 36) if battery_pct >= 20 else (248, 113, 113))
        c.fill_rect(44, 186, WIDTH - 88, 30, (16, 28, 48))
        c.draw_centered_text(f"BAT {int(battery_pct)}%{chg}", 194, bat_col, scale=2)
    return c.to_nv12(), c.to_bmp()


def render_weather_card(
    city: str,
    temp_c: Optional[float],
    condition: str,
    *,
    feels_c: Optional[float] = None,
    theme: str = "amber",
) -> Tuple[bytes, bytes]:
    bg_top, bg_bot, accent = THEMES.get(theme, THEMES["amber"])
    c = Canvas320x240(bg_top, bg_bot)
    c.fill_rect(0, 0, WIDTH, 5, accent)
    c.draw_centered_text(f"VREME {city[:18]}", 20, accent, scale=2)
    t_str = f"{int(round(temp_c))}°C" if temp_c is not None else "--°C"
    c.draw_centered_text(t_str, 66, (250, 252, 255), scale=6)
    cond_lines = _wrap_text(condition or "SENIN", max_chars=22, max_lines=2)
    for idx, ln in enumerate(cond_lines):
        c.draw_centered_text(ln, 146 + idx * 20, (220, 232, 248), scale=2)
    if feels_c is not None:
        c.draw_centered_text(f"SE SIMTE {int(round(feels_c))}°C", 200, accent, scale=2)
    return c.to_nv12(), c.to_bmp()


def render_system_card(
    *,
    mode_id: int,
    state_id: int,
    battery_pct: int,
    ip_addr: str = "",
    active_algs: int = 0,
    port: int = 8095,
) -> Tuple[bytes, bytes]:
    bg_top, bg_bot, accent = THEMES["emerald"]
    c = Canvas320x240(bg_top, bg_bot)
    c.fill_rect(0, 0, WIDTH, 5, accent)
    c.draw_centered_text("LOONA NATIVE HAL", 18, accent, scale=2)
    c.draw_text(f"MODE : {mode_id}", 26, 62, (240, 248, 255), scale=2)
    c.draw_text(f"STATE: {state_id}", 26, 88, (240, 248, 255), scale=2)
    c.draw_text(f"BAT  : {battery_pct}%", 26, 114, (52, 211, 153), scale=2)
    c.draw_text(f"ALGS : {active_algs}", 26, 140, (180, 210, 240), scale=2)
    if ip_addr:
        c.fill_rect(14, 178, WIDTH - 28, 34, (14, 34, 34))
        c.draw_centered_text(f"{ip_addr}:{int(port)}", 188, accent, scale=2)
    return c.to_nv12(), c.to_bmp()


def render_wifi_ap_card(ssid: str, password: str, url: str = "http://192.168.14.1:8095") -> Tuple[bytes, bytes]:
    """Render a crisp 320x240 Wi-Fi Hotspot Setup card for Loona's face during AP Captive Portal mode."""
    bg_top, bg_bot, accent = THEMES["cyan"]
    c = Canvas320x240(bg_top, bg_bot)
    c.fill_rect(0, 0, WIDTH, 5, accent)
    c.draw_centered_text("WIFI SETUP MODE", 18, accent, scale=2)
    c.draw_text("WIFI:", 20, 66, (180, 210, 240), scale=2)
    c.draw_text(ssid[:16], 94, 66, (255, 255, 255), scale=2)
    c.draw_text("PASS:", 20, 102, (180, 210, 240), scale=2)
    c.draw_text((password or "OPEN")[:16], 94, 102, (52, 211, 153), scale=2)
    c.fill_rect(12, 156, WIDTH - 24, 52, (14, 30, 44))
    c.draw_centered_text("OPEN ON PHONE:", 164, (160, 200, 230), scale=1)
    short_url = url.replace("http://", "")[:24]
    c.draw_centered_text(short_url, 182, accent, scale=2)
    return c.to_nv12(), c.to_bmp()


def convert_image_to_nv12(raw_bytes: bytes) -> Tuple[bytes, bytes]:
    """Decode any JPEG/PNG/BMP image into 320x240 NV12 + 320x240 BMP via ``ffmpeg``."""
    ff = shutil.which("ffmpeg")
    if not ff:
        raise RuntimeError("ffmpeg not found on host for image conversion")
    with tempfile.TemporaryDirectory(prefix="loona_img_") as td:
        src = pathlib.Path(td) / "in.img"
        nv12_out = pathlib.Path(td) / "out.nv12"
        bmp_out = pathlib.Path(td) / "out.bmp"
        src.write_bytes(raw_bytes)
        vf = f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:black"
        p1 = subprocess.run(
            [ff, "-nostdin", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-frames:v", "1", "-pix_fmt", "nv12", "-f", "rawvideo", str(nv12_out)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=12.0,
        )
        if p1.returncode != 0 or not nv12_out.exists() or nv12_out.stat().st_size != NV12_BYTES:
            err = p1.stderr.decode("utf-8", "replace")[:180].strip()
            raise RuntimeError(f"ffmpeg NV12 conversion failed: {err}")
        p2 = subprocess.run(
            [ff, "-nostdin", "-y", "-v", "error", "-i", str(src), "-vf", vf, "-frames:v", "1", str(bmp_out)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=12.0,
        )
        nv12 = nv12_out.read_bytes()
        bmp = bmp_out.read_bytes() if (p2.returncode == 0 and bmp_out.exists()) else b""
        return nv12, bmp


def write_nv12_atomic(nv12_bytes: bytes, dst_path: str = "/tmp/loona_web_screen.nv12") -> str:
    if len(nv12_bytes) != NV12_BYTES:
        raise ValueError(f"Expected {NV12_BYTES} NV12 bytes, got {len(nv12_bytes)}")
    dst = pathlib.Path(dst_path)
    tmp = pathlib.Path(f"{dst_path}.tmp.{os.getpid()}.{threading.get_ident()}")
    tmp.write_bytes(nv12_bytes)
    os.replace(str(tmp), str(dst))
    return str(dst)
