"""JSON state files that survive a power cut."""
from __future__ import annotations

import json
import os
import pathlib
import threading
from typing import Any


def save_json(path: pathlib.Path, data: Any) -> None:
    """The file on disk is always either the old one or the new one, whole."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(str(tmp), "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(str(tmp), str(path))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def load_json(path: pathlib.Path) -> Any:
    """None when there is no such file. One that can't be read is kept as ``<name>.bad``, so the next save does not erase it."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        try:
            os.replace(str(path), str(path) + ".bad")
        except OSError:
            pass
        return None
