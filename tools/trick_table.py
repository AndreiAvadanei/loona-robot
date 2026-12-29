#!/usr/bin/env python3
"""Measures every trick of the catalogue and writes loona_core/data/tricks.json.

For each one: how long it lasts, how far it carries her from where she stood, how much it leaves her turned, and its
clips (for the preview in the app). Tricks that never end by themselves (games, modes, settings) are left out: a
choreography cannot wait for them. Needs the robot's materials:  python3 tools/trick_table.py <materials folder>
"""
from __future__ import annotations

import json
import math
import pathlib
import sqlite3
import sys
from typing import Any, Dict, List, Optional, Tuple

HAL = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL))

from intent.intent_mapper import VERIFIED_MATERIAL_DB_EVENTS  # noqa: E402
from loona_core import extra_acts  # noqa: E402
from web.loona_webapp import LoonaWebApp  # noqa: E402

# They finish as clips, but then ask for something, switch her off, or belong to a conversation
NOT_FOR_A_SHOW = {
    "GoToCharge", "AutoChargeSetting", "TurnDownBrightness", "TurnDowmVolume", "PowerDisplay", "Sleep", "PowerOff", "Games",
    "GuardianMode", "BeQuiet", "EndAccompany", "EndGPT", "BadQuestion", "LuckyNumber", "LearningLanguage", "LearningWords",
    "SituationalDialogues", "Recognition", "FaceToFace", "TakeThis",
}
# In several parts, how many of them depends on who is in front of her: a choreography waits for them only this long
IN_PARTS = {"Welcome": 20.0, "FistBump": 12.0}
DANCE_STATE = 631


def measure(txt: pathlib.Path) -> Tuple[float, int, int]:
    x = y = yaw = far = 0.0
    n = 0
    for line in txt.read_text(errors="ignore").splitlines():
        v = line.split()
        if len(v) < 9:
            continue
        n += 1
        left, right = int(v[2]), int(v[3])
        yaw += (right - left) / 277.8
        step = (left + right) / 200
        x += step * math.cos(math.radians(yaw))
        y += step * math.sin(math.radians(yaw))
        far = max(far, math.hypot(x, y))
    return n / 100, round(far), round((yaw + 180) % 360 - 180)


def main() -> int:
    folder = pathlib.Path(sys.argv[1])
    roots = [folder] + sorted((p for p in folder.parent.glob("*.material") if p != folder), reverse=True)
    db = sqlite3.connect(str(folder / "material.db"))

    def find(clip: str) -> Optional[pathlib.Path]:
        for root in roots:
            hits = sorted((root / clip).glob("*.txt"))
            if hits:
                return hits[0]
        return None

    out: Dict[str, Dict[str, Any]] = {}
    names = {i["intent"]: i for i in LoonaWebApp._load_intent_catalog(None)}  # type: ignore[arg-type]
    names["Dance"] = {"label": "Dansează", "label_en": "Dance", "icon": "💃", "category": "Talente", "category_en": "Talents"}

    def add(intent: str, event: int, clips: List[str], paths: List[Optional[pathlib.Path]]) -> None:
        found = [(c, measure(p)) for c, p in zip(clips, paths) if p is not None]
        if not found:
            print("no motion script:", intent, clips)
            return
        secs = [m[0] for _, m in found]
        out[intent] = {
            "event": event,
            "sec": [round(min(secs), 1), round(max(secs), 1)],
            "cm": round(max(m[1] for _, m in found) / 10),
            "turn": max((m[2] for _, m in found), key=abs),
            "clips": [c for c, _ in found],
        }

    def clips_of(state: int) -> List[str]:
        """The clip a state plays, or nothing if the state goes on with others after it."""
        rsps = {r[0] for r in db.execute("SELECT end_rsp_id FROM rsp_rsp WHERE state_id=?", (state,))}
        if len(rsps) != 1:
            rsps = {r[0] for r in db.execute("SELECT end_rsp_id FROM rsp_rsp WHERE state_id=? AND event_code=0", (state,))}
            if len(rsps) != 1 or state not in part_states:
                return []
        return [r[0] for r in db.execute("SELECT DISTINCT rsp_name FROM rsp WHERE rsp_id=? AND rsp_type=0 AND is_mp4=1", (rsps.pop(),))]

    vi_path = HAL / "loona_core/data/voice_intents.json"
    if not vi_path.is_file():
        print(f"ERROR: {vi_path} not found — run: python3 tools/extract_vendor_intents.py --apk /path/to/Loona.xapk", file=sys.stderr)
        return 1
    events = {str(i["intent"]): int(i.get("intent_id") or 0) for i in json.loads(vi_path.read_text())["intents"]}
    events.update(VERIFIED_MATERIAL_DB_EVENTS)
    for intent, event in events.items():
        if intent in extra_acts.EVENTS or intent in NOT_FOR_A_SHOW:
            continue
        rows = db.execute(
            "SELECT DISTINCT r.end_state_id, s.mode_id FROM rsp_state r JOIN state s ON s.state_id=r.end_state_id "
            "WHERE r.state_id=411 AND r.event_code=?", (event,))
        states = [st for st, mode in rows if mode == 4]
        part_states = set(states) if intent in IN_PARTS else set()
        clips = sorted({c for st in states for c in clips_of(st)})
        if clips:
            add(intent, event, clips, [find(c) for c in clips])
            if intent in IN_PARTS and intent in out:
                out[intent]["sec"][1] = IN_PARTS[intent]
        else:
            print("not a single clip:", intent)
    part_states = set()
    dance = clips_of(DANCE_STATE)
    add("Dance", 0, dance, [find(c) for c in dance])
    for a in extra_acts.ACTS:
        if a["clips"]:
            add(a["intent"], a["event_code"], a["clips"], [extra_acts.DATA_DIR / "acts" / c / f"{c}.txt" for c in a["clips"]])
    # Their pools also hold our own (MaterialDb::load_extra_acts)
    for a in extra_acts.ACTS:
        for pool, name in ((extra_acts.SING, "Sing"), (extra_acts.SHOW, "Show"), (extra_acts.SURPRISE, "Surprise")):
            if a["clips"] and pool in extra_acts.pools(a):
                t, own = out.setdefault(name, {"event": pool, "sec": [99.0, 0.0], "cm": 0, "turn": 0, "clips": []}), out[a["intent"]]
                t["sec"] = [min(t["sec"][0], own["sec"][0]), max(t["sec"][1], own["sec"][1])]
                t["cm"] = max(t["cm"], own["cm"])
                t["clips"] = t["clips"] + a["clips"]
    for k, v in out.items():
        v.update({f: names[k][f] for f in ("label", "label_en", "icon", "category", "category_en")})
    rows = ",\n".join(f"  {json.dumps(k)}: {json.dumps(v, ensure_ascii=False)}" for k, v in sorted(out.items()))
    (HAL / "loona_core/data/tricks.json").write_text("{\n" + rows + "\n}\n")
    print(len(out), "tricks")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
