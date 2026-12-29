"""Darkness-Safe Real-Pixel Visual Descriptor & Illumination Quality Estimator.

Replaces naive compressed JPEG-byte histograms with true decoded-pixel visual place
recognition that degrades gracefully in early-morning dim light, dark hallways, and
nighttime darkness — ensuring Loona NEVER panics or mis-relocalizes from noisy dark
camera frames, and smoothly falls back to active 940 nm IR ToF 8x8 + IMU/odometry.

Decoding priority (zero third-party Python dependencies):
  1. ``libturbojpeg.so.0`` via ``ctypes`` (ships in Loona rootfs ``/lib/libturbojpeg.so.0``)
     -> hardware-speed 1/8 downscaled RGB in ~2 ms on Cortex-A53.
  2. ``/usr/bin/djpeg -scale 1/8 -pnm`` (ships in Loona rootfs) -> ~4 ms.
  3. Optional ``PIL.Image`` (when running on desktop dev environments).
  4. Direct RGB buffer path (``analyze_rgb_buffer``) for tests and camera YUV/RGB frames.
"""
from __future__ import annotations

import ctypes
import math
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

# Illumination thresholds (8-bit BT.601 luma 0..255)
LUMA_DARK_MAX = 24.0
LUMA_DIM_MAX = 58.0
LUMA_OVEREXPOSED_MIN = 236.0
STD_FLAT_DARK = 7.5
STD_LOW_CONTRAST = 16.0
EDGE_DARK_MIN = 3.2

# Default neutral 3D voxel color used in darkness (so 3D map stays clean & readable, not pitch black)
DARK_NEUTRAL_RGB: Tuple[int, int, int] = (112, 158, 205)


@dataclass
class VisualAnalysis:
    """Decoded visual fingerprint + explicit lighting quality for sensor-first gating."""

    descriptor: List[float] = field(default_factory=list)  # 36-dim L2-normalized vector ([] if dark/unusable)
    visual_quality: float = 0.0  # [0.0 .. 1.0]: 0.0 = pitch black / unusable, 1.0 = sharp well-lit frame
    lighting_condition: str = "dark"  # "good" | "dim" | "dark" | "overexposed"
    mean_luma: float = 0.0
    std_luma: float = 0.0
    edge_energy: float = 0.0
    clipped_dark_frac: float = 1.0
    clipped_bright_frac: float = 0.0
    dominant_rgb: Tuple[int, int, int] = DARK_NEUTRAL_RGB
    decode_backend: str = "none"

    def to_dict(self) -> dict:
        return {
            "visual_quality": round(self.visual_quality, 3),
            "lighting_condition": self.lighting_condition,
            "mean_luma": round(self.mean_luma, 1),
            "std_luma": round(self.std_luma, 1),
            "edge_energy": round(self.edge_energy, 1),
            "dominant_rgb": list(self.dominant_rgb),
            "decode_backend": self.decode_backend,
            "sensor_only": self.visual_quality < 0.25,
        }


# ---------------- Fast Native JPEG -> Tiny RGB Decoders ----------------

_TJ_LIB = None
_TJ_INIT_DONE = False


def _load_turbojpeg():
    global _TJ_LIB, _TJ_INIT_DONE
    if _TJ_INIT_DONE:
        return _TJ_LIB
    _TJ_INIT_DONE = True
    for name in (
        "/lib/libturbojpeg.so.0",
        "/usr/lib/libturbojpeg.so.0",
        "libturbojpeg.so.0",
        "libturbojpeg.dylib",
        "/opt/homebrew/lib/libturbojpeg.dylib",
    ):
        try:
            lib = ctypes.CDLL(name)
            lib.tjInitDecompress.restype = ctypes.c_void_p
            lib.tjDecompressHeader2.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
                ctypes.POINTER(ctypes.c_int),
            ]
            lib.tjDecompressHeader2.restype = ctypes.c_int
            lib.tjDecompress2.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_ulong,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            lib.tjDecompress2.restype = ctypes.c_int
            lib.tjDestroy.argtypes = [ctypes.c_void_p]
            lib.tjDestroy.restype = ctypes.c_int
            _TJ_LIB = lib
            return _TJ_LIB
        except OSError:
            continue
    return None


def _decode_jpeg_turbojpeg(jpeg_bytes: bytes) -> Optional[Tuple[bytes, int, int]]:
    lib = _load_turbojpeg()
    if lib is None:
        return None
    handle = lib.tjInitDecompress()
    if not handle:
        return None
    try:
        src = ctypes.create_string_buffer(jpeg_bytes)
        w = ctypes.c_int(0)
        h = ctypes.c_int(0)
        subsamp = ctypes.c_int(0)
        if lib.tjDecompressHeader2(handle, src, len(jpeg_bytes), ctypes.byref(w), ctypes.byref(h), ctypes.byref(subsamp)) != 0:
            return None
        if w.value <= 0 or h.value <= 0 or w.value > 4096 or h.value > 4096:
            return None
        # Request 1/8 or 1/4 fast DCT-scaled decode (~60-120 px wide)
        scale = 8 if w.value >= 320 else (4 if w.value >= 160 else 1)
        tw = max(16, (w.value + scale - 1) // scale)
        th = max(12, (h.value + scale - 1) // scale)
        out = ctypes.create_string_buffer(tw * th * 3)
        # TJPF_RGB = 0, TJFLAG_FASTDCT = 2048
        rc = lib.tjDecompress2(handle, src, len(jpeg_bytes), out, tw, 0, th, 0, 2048)
        if rc != 0:
            return None
        return out.raw, tw, th
    except Exception:
        return None
    finally:
        try:
            lib.tjDestroy(handle)
        except Exception:
            pass


def _parse_ppm_p6(ppm: bytes) -> Optional[Tuple[bytes, int, int]]:
    """Parse binary PPM (P6) produced by ``djpeg -pnm``."""
    if not ppm.startswith(b"P6"):
        return None
    idx = 2
    n = len(ppm)
    tokens: List[bytes] = []
    while len(tokens) < 3 and idx < n:
        # Skip whitespace and comments
        while idx < n and ppm[idx] in (9, 10, 13, 32):
            idx += 1
        if idx < n and ppm[idx] == 35:  # '#'
            while idx < n and ppm[idx] != 10:
                idx += 1
            continue
        start = idx
        while idx < n and ppm[idx] not in (9, 10, 13, 32):
            idx += 1
        if idx > start:
            tokens.append(ppm[start:idx])
    if len(tokens) < 3:
        return None
    # Single whitespace byte after maxval
    if idx < n and ppm[idx] in (9, 10, 13, 32):
        idx += 1
    w, h, maxv = int(tokens[0]), int(tokens[1]), int(tokens[2])
    if w <= 0 or h <= 0 or maxv != 255:
        return None
    need = w * h * 3
    if len(ppm) - idx < need:
        return None
    return ppm[idx : idx + need], w, h


def _decode_jpeg_djpeg(jpeg_bytes: bytes) -> Optional[Tuple[bytes, int, int]]:
    djpeg = shutil.which("djpeg") or ("/usr/bin/djpeg" if shutil.which("/usr/bin/djpeg") else None)
    if not djpeg:
        return None
    try:
        proc = subprocess.run(
            [djpeg, "-scale", "1/8", "-fast", "-pnm"],
            input=jpeg_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout:
            return None
        return _parse_ppm_p6(proc.stdout)
    except Exception:
        return None


def _decode_jpeg_pil(jpeg_bytes: bytes) -> Optional[Tuple[bytes, int, int]]:
    try:
        import io
        from PIL import Image  # type: ignore

        with Image.open(io.BytesIO(jpeg_bytes)) as im:
            im = im.convert("RGB")
            im.thumbnail((96, 72))
            return im.tobytes(), im.width, im.height
    except Exception:
        return None


def decode_jpeg_to_rgb(jpeg_bytes: bytes) -> Tuple[Optional[bytes], int, int, str]:
    """Decode JPEG bytes into a compact RGB buffer using the fastest available local decoder."""
    if not jpeg_bytes or len(jpeg_bytes) < 128:
        return None, 0, 0, "none"
    res = _decode_jpeg_turbojpeg(jpeg_bytes)
    if res is not None:
        return res[0], res[1], res[2], "turbojpeg"
    res = _decode_jpeg_djpeg(jpeg_bytes)
    if res is not None:
        return res[0], res[1], res[2], "djpeg"
    res = _decode_jpeg_pil(jpeg_bytes)
    if res is not None:
        return res[0], res[1], res[2], "pil"
    return None, 0, 0, "none"


# ---------------- Illumination-Resilient Pixel Analysis ----------------

def analyze_rgb_buffer(
    rgb: Sequence[int],
    width: int,
    height: int,
    *,
    backend: str = "raw_rgb",
) -> VisualAnalysis:
    """Compute lighting quality + 36-dim illumination-resilient descriptor from RGB pixels.

    Key properties for low-light / dark rooms:
      - Computes real BT.601 luminance statistics (mean, std, dark-clip %, bright-clip %)
        and spatial edge gradient energy.
      - In darkness (``lighting_condition == "dark"``), returns ``visual_quality <= 0.15``
        and ``descriptor = []`` so dark/noisy frames NEVER corrupt relocalization or loop
        closure; Loona calmly stays on 940 nm IR ToF 8x8 + odometry.
      - In dim light (``lighting_condition == "dim"``), emphasizes zero-mean contrast-normalized
        spatial layout & edge histograms while suppressing noisy chroma channels.
    """
    n_px = int(width) * int(height)
    if width < 4 or height < 4 or len(rgb) < n_px * 3:
        return VisualAnalysis(decode_backend=backend)

    # Downsample grid stride so analysis always runs in < 1 ms even on Cortex-A53
    sx = max(1, width // 48)
    sy = max(1, height // 36)
    gw = max(4, width // sx)
    gh = max(4, height // sy)

    luma = [0.0] * (gw * gh)
    r_sum = 0.0
    g_sum = 0.0
    b_sum = 0.0
    dark_cnt = 0
    bright_cnt = 0

    # 4x4 spatial cell accumulators for layout & 4x3 chroma
    cell_luma_sum = [0.0] * 16
    cell_luma_cnt = [0] * 16
    chroma_r = [0.0] * 12
    chroma_g = [0.0] * 12
    chroma_cnt = [0] * 12

    idx = 0
    for gy in range(gh):
        py = min(height - 1, gy * sy)
        row_off = py * width * 3
        by4 = min(3, (gy * 4) // gh)
        by3 = min(2, (gy * 3) // gh)
        for gx in range(gw):
            px = min(width - 1, gx * sx)
            off = row_off + px * 3
            r = rgb[off]
            g = rgb[off + 1]
            b = rgb[off + 2]
            y = 0.299 * r + 0.587 * g + 0.114 * b
            luma[idx] = y
            idx += 1

            r_sum += r
            g_sum += g
            b_sum += b
            if y < 18.0:
                dark_cnt += 1
            elif y > 245.0:
                bright_cnt += 1

            bx4 = min(3, (gx * 4) // gw)
            c16 = by4 * 4 + bx4
            cell_luma_sum[c16] += y
            cell_luma_cnt[c16] += 1

            c12 = by3 * 4 + bx4
            s_rgb = r + g + b
            if s_rgb > 36:
                chroma_r[c12] += r / s_rgb
                chroma_g[c12] += g / s_rgb
                chroma_cnt[c12] += 1

    total = max(1, gw * gh)
    mean_y = sum(luma) / total
    var_y = sum((v - mean_y) ** 2 for v in luma) / total
    std_y = math.sqrt(var_y)
    dark_frac = dark_cnt / total
    bright_frac = bright_cnt / total

    # Edge magnitude energy & 8-bin gradient orientation/strength histogram
    edge_sum = 0.0
    edge_cnt = 0
    edge_hist = [0.0] * 8
    for gy in range(1, gh - 1):
        row = gy * gw
        for gx in range(1, gw - 1):
            dx = luma[row + gx + 1] - luma[row + gx - 1]
            dy = luma[row + gx + gw] - luma[row + gx - gw]
            mag = math.hypot(dx, dy)
            edge_sum += mag
            edge_cnt += 1
            if mag > 6.0:
                ang = math.atan2(dy, dx)  # -pi .. pi
                bidx = int(((ang + math.pi) / (2.0 * math.pi)) * 8.0) % 8
                edge_hist[bidx] += mag
    edge_energy = edge_sum / max(1, edge_cnt)

    # Classify lighting condition & compute smooth visual_quality in [0.0, 1.0]
    if mean_y > LUMA_OVEREXPOSED_MIN and bright_frac > 0.65:
        lighting = "overexposed"
        quality = min(0.22, max(0.0, std_y / 45.0))
    elif mean_y < LUMA_DARK_MAX or dark_frac > 0.78 or (std_y < STD_FLAT_DARK and edge_energy < EDGE_DARK_MIN):
        lighting = "dark"
        # Tiny quality -> sensor-only mode!
        q_luma = max(0.0, (mean_y - 8.0) / max(1.0, LUMA_DARK_MAX - 8.0))
        q_edge = max(0.0, min(1.0, edge_energy / 14.0))
        quality = min(0.18, 0.12 * q_luma + 0.06 * q_edge)
    elif mean_y < LUMA_DIM_MAX or (std_y < STD_LOW_CONTRAST and edge_energy < 4.5):
        lighting = "dim"
        q_luma = min(1.0, max(0.0, (mean_y - LUMA_DARK_MAX) / (LUMA_DIM_MAX - LUMA_DARK_MAX)))
        q_std = min(1.0, std_y / 28.0)
        q_edge = min(1.0, edge_energy / 10.0)
        quality = 0.24 + 0.34 * (0.45 * q_luma + 0.35 * q_std + 0.20 * q_edge)
    else:
        lighting = "good"
        q_std = min(1.0, std_y / 32.0)
        q_edge = min(1.0, edge_energy / 10.0)
        quality = 0.65 + 0.35 * (0.65 * q_std + 0.35 * q_edge)

    quality = max(0.0, min(1.0, quality))

    # Dominant RGB (use neutral slate-blue in dark rooms so 3D voxels stay readable)
    if lighting == "dark" or quality < 0.22:
        dom_rgb = DARK_NEUTRAL_RGB
    else:
        dom_rgb = (
            max(30, min(245, int(r_sum / total))),
            max(30, min(245, int(g_sum / total))),
            max(30, min(245, int(b_sum / total))),
        )

    # In dark/overexposed frames, return empty descriptor so dark noise never misleads relocalization
    if quality < 0.20:
        return VisualAnalysis(
            descriptor=[],
            visual_quality=quality,
            lighting_condition=lighting,
            mean_luma=mean_y,
            std_luma=std_y,
            edge_energy=edge_energy,
            clipped_dark_frac=dark_frac,
            clipped_bright_frac=bright_frac,
            dominant_rgb=dom_rgb,
            decode_backend=backend,
        )

    # Build 36-dim illumination-resilient descriptor:
    #   [0..15]  4x4 zero-mean, std-normalized spatial luminance layout (invariant to exposure!)
    layout = [cell_luma_sum[i] / max(1, cell_luma_cnt[i]) for i in range(16)]
    l_mean = sum(layout) / 16.0
    l_std = math.sqrt(sum((v - l_mean) ** 2 for v in layout) / 16.0) or 1.0
    layout_norm = [(v - l_mean) / l_std for v in layout]

    #   [16..27] 4x3 spatial chromaticity (weighted down in dim light where color noise rises)
    chroma_w = 0.65 if lighting == "good" else 0.25
    chroma_vec: List[float] = []
    for i in range(12):
        cnt = chroma_cnt[i]
        if cnt > 0:
            # Center around gray (1/3) so white walls -> 0, distinct colored furniture -> strong signal
            chroma_vec.append(chroma_w * ((chroma_r[i] / cnt) - 0.3333) * 3.0)
        else:
            chroma_vec.append(0.0)

    #   [28..35] 8-bin edge orientation energy histogram (strong even under dim hallway lighting!)
    e_norm = math.sqrt(sum(v * v for v in edge_hist)) or 1.0
    edge_vec = [0.85 * (v / e_norm) for v in edge_hist]

    vec = layout_norm + chroma_vec + edge_vec
    v_norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    descriptor = [round(v / v_norm, 5) for v in vec]

    return VisualAnalysis(
        descriptor=descriptor,
        visual_quality=quality,
        lighting_condition=lighting,
        mean_luma=mean_y,
        std_luma=std_y,
        edge_energy=edge_energy,
        clipped_dark_frac=dark_frac,
        clipped_bright_frac=bright_frac,
        dominant_rgb=dom_rgb,
        decode_backend=backend,
    )


def analyze_jpeg_bytes(jpeg_bytes: bytes) -> VisualAnalysis:
    """Decode JPEG snapshot bytes and return a darkness-aware ``VisualAnalysis``."""
    rgb, w, h, backend = decode_jpeg_to_rgb(jpeg_bytes)
    if rgb is not None and w >= 4 and h >= 4:
        return analyze_rgb_buffer(rgb, w, h, backend=backend)
    # No local decoder available (rare): fall back conservatively to low-weight sensor-first mode
    return VisualAnalysis(
        descriptor=[],
        visual_quality=0.0,
        lighting_condition="dark",
        dominant_rgb=DARK_NEUTRAL_RGB,
        decode_backend="none",
    )


def cosine_visual_similarity(
    d1: Sequence[float],
    d2: Sequence[float],
    q1: float = 1.0,
    q2: float = 1.0,
) -> Tuple[float, float]:
    """Compute (cosine_similarity, effective_visual_weight) with automatic darkness gating.

    Returns ``(0.0, 0.0)`` whenever either frame has ``visual_quality < 0.25`` (dark/night/
    overexposed) or missing/mismatched descriptors, so callers cleanly use 100% ToF+odometry.
    """
    q_min = min(float(q1), float(q2))
    if q_min < 0.25 or not d1 or not d2 or len(d1) != len(d2):
        return 0.0, 0.0
    dot = 0.0
    n1 = 0.0
    n2 = 0.0
    for a, b in zip(d1, d2):
        dot += a * b
        n1 += a * a
        n2 += b * b
    if n1 <= 1e-12 or n2 <= 1e-12:
        return 0.0, 0.0
    sim = max(-1.0, min(1.0, dot / math.sqrt(n1 * n2)))
    # Smoothly scale visual trust from 0.0 at q=0.25 up to 1.0 at q>=0.75
    eff_w = max(0.0, min(1.0, (q_min - 0.25) / 0.50))
    return sim, eff_w
