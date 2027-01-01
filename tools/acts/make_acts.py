#!/usr/bin/env python3
"""Builds the performances in loona_core/data/acts (video with sound + movement script).

    python3 tools/acts/make_acts.py [--out DIR] [--check] [name part ...]
    python3 tools/acts/make_acts.py --manifest      after a change in loona_core/data/extra_acts.json

Her syllables come from the stock clips of a robot copy (../system/rootfs, or LOONA_MATERIAL=<material dir>). Needs ffmpeg, numpy, scipy, pillow and pyworld on the build machine; the robot needs none of it.
"""
from __future__ import annotations

import argparse
import os
import sys
from multiprocessing import Pool

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def table():
    out = {}
    import acts_hits
    import acts_songs
    for k, fn in {**acts_songs.SONGS, **acts_hits.SONGS}.items():
        for v in (0, 1):
            out[f"LX_song_{k}_{v + 1}"] = (fn, (bool(v),))
    from acts_fun import ACTS
    out.update(ACTS)
    return out


def one(job):
    name, out, dry = job
    fn, args = table()[name]
    try:
        a = fn(name, *args)
        if not dry:
            a.write(out)
        size = 0 if dry else sum(os.path.getsize(os.path.join(out, name, f)) for f in os.listdir(os.path.join(out, name)))
        return name, a.dur, a.problems(), size
    except Exception as e:
        import traceback
        return name, 0, ["CRASH " + traceback.format_exc()[-900:]], 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(HERE, "../../loona_core/data/acts"))
    ap.add_argument("--check", action="store_true", help="only build in memory and report")
    ap.add_argument("--manifest", action="store_true", help="only write acts.tsv, the list loona-hald reads")
    ap.add_argument("only", nargs="*")
    o = ap.parse_args()
    if o.manifest:
        sys.path.insert(0, os.path.join(HERE, "../.."))
        from loona_core import extra_acts
        with open(os.path.join(o.out, "acts.tsv"), "w") as f:
            f.write(extra_acts.manifest(extra_acts.ACTS))
        sys.exit(0)
    names = [n for n in table() if not o.only or any(q in n for q in o.only)]
    bad = 0
    with Pool(max(2, (os.cpu_count() or 4) - 2)) as pool:
        for name, dur, probs, size in pool.imap(one, [(n, o.out, o.check) for n in names]):
            print(f"{name:26s} {dur:5.1f}s {size // 1024:5d}K", "ok" if not probs else "", flush=True)
            for p in probs:
                bad += 1
                print("    ", p)
    sys.exit(1 if bad else 0)
