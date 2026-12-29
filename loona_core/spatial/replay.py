"""Replay a recorded drive through the real mapping code, with either algorithm.

Every recorded tick (raw 8x8 ToF frames, wheel and gyro odometry, turns, furniture seen by the camera) goes into a fresh
``HomeSLAMEngine.process_tick``, the same path the live robot uses. Because the robot never drives the same way twice,
this is the only fair way to compare two algorithms: ``python3 -m loona_core.spatial.replay <recording> --compare``.
Command line with more options: ``tools/spatial_replay.py``.
"""
from __future__ import annotations

import base64
import json
import math
import os
import pathlib
import struct
import sys
import zipfile
import zlib
from typing import Any, Dict, Iterator, List, Optional, Tuple

from .models import Pose2D, SensorObservation, ToFFrame, angle_diff
from .slam_engine import HomeSLAMEngine


# ---------------- Recording loading ----------------

class Recording:
    def __init__(self, path: pathlib.Path) -> None:
        self.path = pathlib.Path(path)
        self._zip: Optional[zipfile.ZipFile] = None
        self._prefix = ""
        if self.path.is_file() and zipfile.is_zipfile(self.path):
            self._zip = zipfile.ZipFile(self.path)
            names = self._zip.namelist()
            tick_names = [n for n in names if n.endswith("ticks.jsonl")]
            if not tick_names:
                raise SystemExit(f"No ticks.jsonl inside {path}")
            self._prefix = tick_names[0][: -len("ticks.jsonl")]
        elif self.path.is_dir():
            if not (self.path / "ticks.jsonl").exists():
                raise SystemExit(f"No ticks.jsonl in folder {path}")
        else:
            raise SystemExit(f"Recording not found: {path}")

    def read_text(self, name: str) -> Optional[str]:
        if self._zip is not None:
            try:
                return self._zip.read(self._prefix + name).decode("utf-8")
            except KeyError:
                return None
        p = self.path / name
        return p.read_text(encoding="utf-8") if p.exists() else None

    def meta(self) -> Dict[str, Any]:
        t = self.read_text("meta.json")
        return json.loads(t) if t else {}

    def iter_jsonl(self, name: str) -> Iterator[Dict[str, Any]]:
        t = self.read_text(name)
        if not t:
            return
        for line in t.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue  # tolerate a truncated last line (robot powered off mid-write)


def _pose(v: Any) -> Pose2D:
    if isinstance(v, dict):
        return Pose2D.from_dict(v)
    if isinstance(v, (list, tuple)) and len(v) >= 3:
        return Pose2D(float(v[0]), float(v[1]), float(v[2]))
    return Pose2D()


def _completed_turn(ct: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    if not ct:
        return None
    out = dict(ct)
    for k in ("start_pose", "end_odom_pose"):
        if k in out:
            out[k] = _pose(out[k])
    out["buffered_scans"] = [
        (float(e[0]), float(e[1]), [int(x) for x in e[2]], [int(x) for x in e[3]], float(e[4]))
        for e in (ct.get("buffered_scans") or [])
    ]
    return out


# ---------------- Minimal PNG writer ----------------

def _png_bytes(width: int, height: int, rows: List[bytearray]) -> bytes:
    raw = b"".join(b"\x00" + bytes(r) for r in rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 6))
        + chunk(b"IEND", b"")
    )


def render_map_png(
    engine: HomeSLAMEngine,
    slam_path: List[Tuple[float, float]],
    odom_path: List[Tuple[float, float]],
    scale: int = 4,
    pad_m: float = 0.4,
) -> bytes:
    grid = engine.grid_2d
    res = grid.resolution
    xs = [p[0] for p in slam_path + odom_path] or [0.0]
    ys = [p[1] for p in slam_path + odom_path] or [0.0]
    if grid._has_bounds:
        xs += [grid.min_gx * res, (grid.max_gx + 1) * res]
        ys += [grid.min_gy * res, (grid.max_gy + 1) * res]
    x0, x1 = min(xs) - pad_m, max(xs) + pad_m
    y0, y1 = min(ys) - pad_m, max(ys) + pad_m
    gw = max(4, int(math.ceil((x1 - x0) / res)))
    gh = max(4, int(math.ceil((y1 - y0) / res)))
    gw, gh = min(gw, 900), min(gh, 900)
    W, H = gw * scale, gh * scale
    bg = (11, 18, 34)
    rows = [bytearray(bg * W) for _ in range(H)]

    def put(px: int, py: int, rgb: Tuple[int, int, int]) -> None:
        if 0 <= px < W and 0 <= py < H:
            i = px * 3
            rows[py][i:i + 3] = bytes(rgb)

    def w2p(wx: float, wy: float) -> Tuple[int, int]:
        return int((wx - x0) / res * scale), H - 1 - int((wy - y0) / res * scale)

    occ = grid.despeckled_occ_cells()
    gx0 = int(math.floor(x0 / res))
    gy0 = int(math.floor(y0 / res))
    for (gx, gy), lo in grid.log_odds.items():
        cx, cy = gx - gx0, gy - gy0
        if not (0 <= cx < gw and 0 <= cy < gh):
            continue
        if (gx, gy) in occ:
            col = (236, 242, 250)
        elif lo <= -0.35:
            col = (28, 86, 140)
        else:
            continue
        for dy in range(scale):
            py = H - 1 - (cy * scale + dy)
            r = rows[py]
            for dx in range(scale):
                i = (cx * scale + dx) * 3
                r[i:i + 3] = bytes(col)

    def draw_path(path: List[Tuple[float, float]], rgb: Tuple[int, int, int]) -> None:
        for a, b in zip(path, path[1:]):
            ax, ay = w2p(*a)
            bx, by = w2p(*b)
            n = max(abs(bx - ax), abs(by - ay), 1)
            for k in range(n + 1):
                put(ax + (bx - ax) * k // n, ay + (by - ay) * k // n, rgb)

    draw_path(odom_path, (255, 160, 60))
    draw_path(slam_path, (60, 220, 140))
    if slam_path:
        fx, fy = w2p(*slam_path[-1])
        for dx in range(-3, 4):
            for dy in range(-3, 4):
                put(fx + dx, fy + dy, (255, 70, 70))
    return _png_bytes(W, H, rows)


# ---------------- Replay ----------------

# What the robot does to the map between two sensor readings
MAP_OPERATIONS = (
    "reset_new_map", "begin_additive_session", "trigger_relocalization", "close_initial_360_sweep",
    "rescale_initial_spin_keyframes", "optimize_and_rebuild", "dock_contact", "observe_objects",
)

VARIANTS = ("current", "walls", "classic", "odom")


def _apply_operation(eng: HomeSLAMEngine, op: Dict[str, Any]) -> str:
    name = str(op.get("op"))
    if name not in MAP_OPERATIONS:
        return ""
    args = {k: v for k, v in op.items() if k != "op"}
    for key in ("pose_hint", "rel"):
        if args.get(key) is not None:
            args[key] = _pose(args[key])
    getattr(eng, name)(**args)
    return name


def replay(rec: Recording, variant: str, out_dir: pathlib.Path, frames_every: float = 0.0) -> Dict[str, Any]:
    meta = rec.meta()
    res = float((meta.get("slam_params") or {}).get("resolution", 0.05))
    eng = HomeSLAMEngine(map_name=f"replay_{variant}", resolution=res)
    eng.corrections_enabled = variant != "odom"
    # "current" is whatever the robot used; recordings older than the choice were made with the classic one
    used = meta.get("slam_options") or {}
    algorithm = variant if variant in ("walls", "classic") else str(used.get("algorithm") or "classic")
    eng.new_map_walls = eng.wall_mode = algorithm == "walls"
    eng.use_objects = bool(used.get("objects", False))
    start_map = rec.read_text("start_map.json")
    if start_map:
        eng.load_dict(json.loads(start_map))

    last_frame: Optional[ToFFrame] = None
    picture: List[float] = []
    slam_path: List[Tuple[float, float]] = []
    odom_path: List[Tuple[float, float]] = []
    live_path: List[Tuple[float, float]] = []
    divergence: List[Tuple[float, float, float]] = []  # (t_rel, heading_div_deg, xy_div_m)
    n_ticks = n_corr = n_turns = n_turn_refined = n_close_hits = n_obs_frames = 0
    durs: List[float] = []
    t0: Optional[float] = None
    odom0: Optional[Pose2D] = None
    next_frame_t = 0.0
    frames_dir = out_dir / f"frames_{variant}"
    if frames_every > 0:
        frames_dir.mkdir(parents=True, exist_ok=True)
    max_div_th = 0.0
    live_vs_replay_max = 0.0

    def operations(ops: Any) -> None:
        nonlocal odom0
        for op in ops or []:
            if variant == "odom" and op.get("op") != "reset_new_map":
                continue
            if _apply_operation(eng, op) == "reset_new_map":
                odom0 = None
                slam_path.clear()
                odom_path.clear()
                live_path.clear()

    for r in rec.iter_jsonl("ticks.jsonl"):
        tof_r = r.get("tof") or {}
        picture = r.get("vd", picture)
        if "d" in tof_r:
            last_frame = ToFFrame(
                distances_mm=[int(x) for x in tof_r["d"]],
                statuses=[int(x) for x in tof_r["s"]],
                mount_pitch_deg=float(tof_r.get("mp", 7.0)),
                head_pitch_deg=float(tof_r.get("hp", 0.0)),
                waist_pitch_deg=float(tof_r.get("wp", 0.0)),
                timestamp=float(tof_r.get("ts", 0.0)),
                valid=bool(tof_r.get("v", True)),
            )
        operations(r.get("ops_before"))
        if last_frame is None or r.get("unused"):
            operations(r.get("ops"))
            continue
        frame = last_frame
        if not bool(tof_r.get("v", True)) and frame.valid:
            frame = ToFFrame(
                distances_mm=frame.distances_mm, statuses=frame.statuses, mount_pitch_deg=frame.mount_pitch_deg,
                head_pitch_deg=frame.head_pitch_deg, waist_pitch_deg=frame.waist_pitch_deg,
                timestamp=float(tof_r.get("ts", frame.timestamp)), valid=False,
            )
        t = float(r.get("t", 0.0))
        if t0 is None:
            t0 = t
        odom = _pose(r.get("odom"))
        if odom0 is None:
            odom0 = odom.copy()
        obs = SensorObservation(
            timestamp=t,
            odom_pose=odom,
            tof=frame,
            visual_descriptor=list(picture),
            visual_quality=float(r.get("vq", 0.0)),
            lighting_condition=str(r.get("light", "dark")),
            tof_source=str(tof_r.get("src", "replay")),
            odom_source=str(r.get("osrc", "graphic_imu_encoders")),
            picked_up=bool(r.get("pu")),
        )
        ct = _completed_turn(r.get("ct"))
        sres = eng.process_tick(obs, mapping_now=bool(r.get("map")), is_turning=bool(r.get("turn")), completed_turn=ct)
        operations(r.get("ops"))
        n_ticks += 1
        if r.get("dur") is not None:
            durs.append(float(r["dur"]))
        if eng.last_correction:
            n_corr += 1
        if ct is not None:
            n_turns += 1
            if sres.get("turn_refined") is not None:
                n_turn_refined += 1
        if "d" in tof_r and eng.last_projection is not None:
            n_obs_frames += 1
            n_close_hits += sum(1 for (lx, ly) in eng.last_projection.obstacles_2d if math.hypot(lx, ly) < 0.30)

        # Odometry expressed in the SLAM start frame (both start at identity)
        rel_odom = odom.relative_to(odom0)
        p = eng.pose
        if not slam_path or math.hypot(p.x - slam_path[-1][0], p.y - slam_path[-1][1]) >= 0.02:
            slam_path.append((p.x, p.y))
        if not odom_path or math.hypot(rel_odom.x - odom_path[-1][0], rel_odom.y - odom_path[-1][1]) >= 0.02:
            odom_path.append((rel_odom.x, rel_odom.y))
        live = (r.get("slam") or {}).get("pose")
        if live:
            live_path.append((float(live[0]), float(live[1])))
            live_vs_replay_max = max(live_vs_replay_max, math.hypot(p.x - float(live[0]), p.y - float(live[1])))
        div_th = math.degrees(angle_diff(p.theta, rel_odom.theta))
        div_xy = math.hypot(p.x - rel_odom.x, p.y - rel_odom.y)
        max_div_th = max(max_div_th, abs(div_th))
        if not divergence or (t - t0) - divergence[-1][0] >= 1.0:
            divergence.append((round(t - t0, 2), round(div_th, 2), round(div_xy, 3)))

        if frames_every > 0 and (t - t0) >= next_frame_t:
            next_frame_t = (t - t0) + frames_every
            (frames_dir / f"t{t - t0:07.1f}.png").write_bytes(render_map_png(eng, slam_path, odom_path, scale=3))

    png = render_map_png(eng, slam_path, odom_path)
    (out_dir / f"map_{variant}.png").write_bytes(png)

    # Map consistency score: distinct occupied cells per stamped hit (lower = crisper / more consistent walls)
    occ = eng.grid_2d.despeckled_occ_cells()
    durs.sort()
    metrics = {
        "variant": variant,
        "algorithm": eng.algorithm,
        "ticks": n_ticks,
        "duration_s": round(divergence[-1][0], 1) if divergence else 0.0,
        "keyframes": len(eng.keyframes),
        "loop_closures": eng.loop_closures,
        "accepted_corrections": n_corr,
        "turns": n_turns,
        "turns_heading_refined": n_turn_refined,
        "final_pose": eng.pose.to_dict(),
        "max_heading_divergence_vs_odom_deg": round(max_div_th, 2),
        "final_heading_divergence_vs_odom_deg": divergence[-1][1] if divergence else 0.0,
        "final_xy_divergence_vs_odom_m": divergence[-1][2] if divergence else 0.0,
        "occupied_cells": len(occ),
        "free_area_m2": round(eng.grid_2d.explored_area_m2(), 2),
        "close_hits_lt_30cm_per_frame": round(n_close_hits / max(1, n_obs_frames), 3),
        "tick_dur_p50_s": durs[len(durs) // 2] if durs else None,
        "tick_dur_p95_s": durs[int(len(durs) * 0.95)] if durs else None,
        "tick_dur_max_s": durs[-1] if durs else None,
        "live_vs_replay_max_xy_m": round(live_vs_replay_max, 3) if live_path else None,
        "heading_divergence_timeline": divergence,
    }
    (out_dir / f"metrics_{variant}.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    return metrics


def compare(folder: pathlib.Path) -> Dict[str, Any]:
    """Draw one recording with both algorithms and leave the result in ``comparison.json`` beside it."""
    rec = Recording(folder)
    continued = rec.read_text("start_map.json") is not None
    maps = []
    for variant in ("classic", "walls"):
        m = replay(rec, variant, folder)
        png = folder / f"map_{variant}.png"
        maps.append({
            "algorithm": variant, "png": base64.b64encode(png.read_bytes()).decode("ascii"),
            "area_m2": m["free_area_m2"], "keyframes": m["keyframes"], "corrections": m["loop_closures"],
        })
    out = {"maps": maps, "continued": continued}
    tmp = folder / "comparison.tmp"
    tmp.write_text(json.dumps(out), encoding="utf-8")
    os.replace(tmp, folder / "comparison.json")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[2] != "--compare":
        raise SystemExit(__doc__)
    compare(pathlib.Path(sys.argv[1]))
