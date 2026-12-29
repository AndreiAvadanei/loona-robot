"""The performances we made ourselves (songs in her own language, silly scenes, small games).

One list, ``data/extra_acts.json``, is read by everybody: the phrases that ask for an act, the event code that plays it,
its name in the app. ``loona-hald`` reads the same thing as ``data/acts/acts.tsv`` (see ``manifest``).
"""
from __future__ import annotations

import itertools
import json
import pathlib
import re
from typing import Any, Dict, List, Tuple

DATA_DIR = pathlib.Path(__file__).resolve().parent / "data"
SING, SHOW, SURPRISE = 45002, 45001, 45150
_POOLS = {"song": (SING, SURPRISE), "scene": (SHOW, SURPRISE)}

# "Nu mai cânta...", "am sughiț", "de ce râzi?" are talk, not requests
NOT_A_REQUEST_RE = re.compile(r"\b(?:nu|don t|dont|do not|never|stop|opreste|youtube|spotify)\b")
QUESTION_RE = re.compile(r"\b(?:de ce|cum|ce (?:e|este|inseamna)|cine|unde|cand|why|how|what|who|where|when|am|avem|have)\b(?! until)")


def load(data_dir: pathlib.Path = DATA_DIR) -> List[Dict[str, Any]]:
    try:
        acts = json.loads((data_dir / "extra_acts.json").read_text(encoding="utf-8"))["acts"]
    except (OSError, ValueError, KeyError):
        return []
    for a in acts:
        a["regex"] = re.compile(a["pattern"])
    return acts


def pools(act: Dict[str, Any]) -> Tuple[int, ...]:
    """The "sing something", "put on a show" and "surprise me" that may choose this act too."""
    return _POOLS.get(act["group"], ())


def manifest(acts: List[Dict[str, Any]]) -> str:
    """What loona-hald needs: each clip and the events that may choose it."""
    rows = [f"{clip}\t{','.join(map(str, (a['event_code'], *pools(a))))}" for a in acts for clip in a["clips"]]
    return "\n".join(rows) + "\n"


ACTS = load()
EVENTS: Dict[str, int] = {a["intent"]: int(a["event_code"]) for a in ACTS}


def _states() -> Dict[str, List[int]]:
    ids = itertools.count(97200000)  # as MaterialDb::load_extra_acts numbers the lines of acts.tsv
    return {a["intent"]: [next(ids) for _ in a["clips"]] for a in ACTS}


# The states that play an act right away, without the listening face in between
STATES = _states()
