"""Locate material.db inside an extracted robot rootfs (supports 1.2.70, 1.2.71, and future versions)."""
from __future__ import annotations

import os
import pathlib
import re

_MAT_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)\.MII\.material$")


def find_material_db(rootfs: pathlib.Path) -> pathlib.Path:
    mat_parent = rootfs / "app" / "MII" / "resource" / "material"
    best_ver = (-1, -1, -1)
    best_db = mat_parent / "1.2.70.MII.material" / "material.db"
    if mat_parent.is_dir():
        for d in mat_parent.iterdir():
            m = _MAT_RE.match(d.name)
            db = d / "material.db"
            if m and db.is_file():
                ver = (int(m.group(1)), int(m.group(2)), int(m.group(3)))
                if ver > best_ver:
                    best_ver = ver
                    best_db = db
    return best_db


def default_rootfs(hal_root: pathlib.Path) -> pathlib.Path:
    return pathlib.Path(os.environ.get("LOONA_ROOTFS", hal_root.parent / "system" / "rootfs"))
