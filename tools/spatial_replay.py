#!/usr/bin/env python3
"""Offline replay of a Loona spatial flight recording (ZIP or folder) through the REAL SLAM code.

Feeds every recorded tick (raw 8x8 ToF frames, wheel/IMU odometry, turn metadata, mapping flags) into a
fresh ``HomeSLAMEngine.process_tick`` -- the exact same ingest path the live robot uses -- and produces:

  * ``map_<variant>.png``      final occupancy map (white = walls, blue = free) + SLAM path (green)
                               + raw odometry path (orange) + final pose (red)
  * ``frames_<variant>/``      optional map frames every N seconds (``--frames-every 5``)
  * ``metrics_<variant>.json`` heading divergence SLAM vs odometry over time, accepted corrections,
                               loop closures, close-range obstacle counts, tick timing, turn stats ...

Variants (``--variant``, repeatable):
  current  -> the algorithm the robot used (default)
  walls    -> walls as landmarks
  classic  -> per-frame scan matching
  odom     -> pure odometry mapping (no scan-match / refine / loop closure) = baseline to compare against

Examples:
  python3 tools/spatial_replay.py ~/Downloads/loona_rec_20261227_183317_auto.zip --variant current --variant odom
  python3 tools/spatial_replay.py rec.zip --out /tmp/replay --frames-every 5

Pure Python 3.8+ stdlib.
"""
from __future__ import annotations

import argparse
import pathlib
import sys
from typing import List, Optional

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from loona_core.spatial.replay import VARIANTS, Recording, replay  # noqa: E402


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording", help="loona_rec_*.zip or an extracted session folder")
    ap.add_argument("--out", default="", help="output folder (default: <recording>_replay)")
    ap.add_argument("--variant", action="append", choices=list(VARIANTS), help="repeatable; default: current + odom")
    ap.add_argument("--frames-every", type=float, default=0.0, help="also write a map PNG every N seconds")
    args = ap.parse_args(argv)

    rec = Recording(pathlib.Path(args.recording).expanduser())
    out = pathlib.Path(args.out).expanduser() if args.out else pathlib.Path(str(rec.path).rstrip("/").replace(".zip", "") + "_replay")
    out.mkdir(parents=True, exist_ok=True)
    variants = args.variant or ["current", "odom"]
    meta = rec.meta()
    print(f"Recording: {meta.get('session_id', rec.path.name)}  label={meta.get('label', '')}  ticks={meta.get('ticks', '?')}")
    for v in variants:
        m = replay(rec, v, out, frames_every=args.frames_every)
        print(
            f"[{v:7s}] {m['duration_s']:6.1f}s ticks={m['ticks']} kf={m['keyframes']} loops={m['loop_closures']} "
            f"corr={m['accepted_corrections']} turns={m['turns']}(refined {m['turns_heading_refined']}) "
            f"max|dθ vs odom|={m['max_heading_divergence_vs_odom_deg']}° final dxy={m['final_xy_divergence_vs_odom_m']}m "
            f"occ={m['occupied_cells']} free={m['free_area_m2']}m² close_hits/frame={m['close_hits_lt_30cm_per_frame']} "
            f"tick p95={m['tick_dur_p95_s']}s"
        )
    print(f"Outputs in: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
