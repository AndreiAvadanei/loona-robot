#!/usr/bin/env python3
"""Takes over from the retired ``/userdata/loona_gateway`` on the robot (Python 3.8, standard library only).

    migrate_gateway.py migrate       copy what is still needed into /userdata/loona_hal; the old folder is not changed
    migrate_gateway.py undo          forget that the migration happened (the installer calls it when it rolls back)
    migrate_gateway.py plan-remove   list what "remove" would delete
    migrate_gateway.py remove        delete the old folder and every hook of the old gateway

Taken over: settings, API keys, music, gallery, stories, memory, maps, the certificate phones already trust, the local
voice model and the YouTube program. Big files are hard-linked, so they need no extra space.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import sys
from typing import Any, Dict, List

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from loona_core.config import DEFAULT_CONFIG  # noqa: E402
from robot.boot_hooks import APPINIT, BACKUP_SUFFIX, INITSH, replace_script, without_gateway  # noqa: E402

OLD = "/userdata/loona_gateway"
NEW = "/userdata/loona_hal"
MARKER = ".migrated_from_gateway"
_LINK_FROM_BYTES = 256 * 1024
_PATHS = (
    (OLD + "/supertonic_runtime/supertonic_worker", NEW + "/bin/supertonic_worker"),
    (OLD + "/supertonic_models/", NEW + "/models/"),
    (OLD + "/yt_runtime/", NEW + "/yt_runtime/"),
    (OLD + "/state", NEW + "/state"),
)
_FREE_FORM = ("voice_map", "gesture_actions", "static")  # settings whose keys are the user's own
# Belongs only to the old proxy, or is made anew (the page's certificate: phones refuse the old, too long one)
_STATE_SKIP = re.compile(r"^(logs|robot_tls|jwt_secret\.key|config\.stage\.json|certs/(?!loona_local_ca\.).*)(/|$)")


def convert_config(old: Dict[str, Any]) -> Dict[str, Any]:
    """The old settings that still mean something, with their paths in the new place."""

    def keep(val: Any, known: Any) -> Any:
        if isinstance(val, dict) and isinstance(known, dict):
            return {k: (v if k in _FREE_FORM else keep(v, known[k])) for k, v in val.items() if k in known}
        if isinstance(val, str):
            for a, b in _PATHS:
                if val.startswith(a):
                    return b + val[len(a):]
        return val

    old = dict(old)
    live = dict(old.get("live_voice") or {})
    if "gemini_model" in live:
        live.setdefault("model", live["gemini_model"])
    old["live_voice"] = live
    new = keep(old, DEFAULT_CONFIG)
    new.pop("intent_db_path", None)
    new["state_dir"] = NEW + "/state"
    return new


def _write(path: pathlib.Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".new")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as fp:
        fp.write(data)
        fp.flush()
        os.fsync(fp.fileno())
    os.chmod(str(tmp), mode)
    os.replace(str(tmp), str(path))


def carry(src: pathlib.Path, dst: pathlib.Path, skip: Any = None) -> int:
    """Bring a folder over. A file that is already there stays, unless the old one was changed later."""
    count = 0
    for folder, dirs, files in os.walk(str(src)):
        rel = pathlib.Path(folder).relative_to(src)
        dirs[:] = [d for d in dirs if not (skip and skip.match((rel / d).as_posix()))]
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for name in files + [d for d in dirs if os.path.islink(os.path.join(folder, d))]:
            if skip and skip.match((rel / name).as_posix()):
                continue
            a, b = pathlib.Path(folder) / name, dst / rel / name
            if a.is_symlink():
                if not os.path.lexists(str(b)):
                    os.symlink(os.readlink(str(a)), str(b))
                    count += 1
                continue
            info = a.stat()
            if b.exists() and (b.samefile(a) or b.stat().st_mtime >= info.st_mtime):
                continue
            tmp = b.with_name(b.name + ".migrating")
            if tmp.exists():
                tmp.unlink()
            try:
                if info.st_size < _LINK_FROM_BYTES:
                    raise OSError("small files are copied")
                os.link(str(a), str(tmp))
            except OSError:
                shutil.copy2(str(a), str(tmp))
            os.replace(str(tmp), str(b))
            count += 1
    return count


def migrate(old: pathlib.Path, new: pathlib.Path) -> bool:
    marker = new / "state" / MARKER
    if marker.exists() or not old.is_dir():
        print("nothing to take over" + (" (already done)" if marker.exists() else ""))
        return False
    taken = []
    if (old / "secrets.env").exists() and not (new / "config" / "secrets.env").exists():
        _write(new / "config" / "secrets.env", (old / "secrets.env").read_bytes(), 0o600)
        taken.append("config/secrets.env")
        print("API keys: taken over")
    if (old / "config.robot.json").exists() and not (new / "config" / "config.robot.json").exists():
        conf = convert_config(json.loads((old / "config.robot.json").read_text(encoding="utf-8")))
        _write(new / "config" / "config.robot.json", (json.dumps(conf, ensure_ascii=False, indent=2) + "\n").encode("utf-8"), 0o644)
        taken.append("config/config.robot.json")
        print("settings: taken over")
    for name, src, dst, skip in (
        ("music, gallery, stories, memory, maps", old / "state", new / "state", _STATE_SKIP),
        ("local voice model", old / "supertonic_models", new / "models", None),
        ("YouTube program", old / "yt_runtime", new / "yt_runtime", None),
    ):
        if src.is_dir():
            print(f"{name}: {carry(src, dst, skip)} files")
    _write(marker, "".join(f"{t}\n" for t in taken).encode(), 0o644)
    os.sync()
    return True


def undo(new: pathlib.Path) -> None:
    """The old version runs again: the next migration must read its settings and keys afresh."""
    marker = new / "state" / MARKER
    if marker.exists():
        for rel in marker.read_text().split():
            if (new / rel).exists():
                (new / rel).unlink()
        marker.unlink()


def _hosts_blocked(text: str) -> str:
    """The stock app is only the fallback now and there is no local server left for it: keep its cloud blocked."""

    def block(m: Any) -> str:
        names = re.findall(r"^(?:127\.0\.0\.1|0\.0\.0\.0)\s+(\S+)", m.group(0), re.M)
        return "# BEGIN loona_hal: the stock app stays offline\n" + "".join(f"0.0.0.0 {n}\n" for n in names) + "# END loona_hal\n"

    return re.sub(r"^# BEGIN loona_gateway\n.*?^# END loona_gateway\n?", block, text, flags=re.M | re.S)


def leftovers(root: pathlib.Path) -> List[pathlib.Path]:
    found = [p for p in (root / "userdata/loona_gateway", root / "etc/init.d/loona_gateway") if p.exists()]
    previous = root / "userdata/loona_hal/previous"
    start = previous / "start_stack.sh"
    if start.exists() and "loona_gateway" in start.read_text(errors="replace"):  # that version cannot run without it
        found.append(previous)
    return found


def remove(root: pathlib.Path) -> int:
    old, new = root / OLD.strip("/"), root / NEW.strip("/")
    if old.exists() and not (new / "state" / MARKER).exists():
        print("refusing: the migration has not been done yet", file=sys.stderr)
        return 1
    if (old / "hosts.orig").exists():
        _write(new / "backup" / "hosts.orig", (old / "hosts.orig").read_bytes(), 0o644)
    hosts = root / "etc/hosts"
    if hosts.exists():
        text = hosts.read_text(encoding="utf-8", errors="surrogateescape")
        if _hosts_blocked(text) != text:
            _write(hosts, _hosts_blocked(text).encode("utf-8", "surrogateescape"), 0o644)
    for rel, shell in ((APPINIT, "sh"), (INITSH, "bash")):  # what --uninstall puts back must not mention it either
        bak = root / (rel + BACKUP_SUFFIX)
        if bak.exists():
            text = bak.read_bytes().decode("utf-8", "surrogateescape")
            if without_gateway(text) != text:
                replace_script(bak, without_gateway(text), shell)
    for p in leftovers(root):
        shutil.rmtree(str(p)) if p.is_dir() else p.unlink()
        print(f"deleted /{p.relative_to(root)}")
    os.sync()
    return 0


def main() -> int:
    root = pathlib.Path(os.environ.get("LOONA_ROOT", "/"))
    old, new = root / OLD.strip("/"), root / NEW.strip("/")
    cmd = sys.argv[1] if len(sys.argv) == 2 else ""
    if cmd == "migrate":
        migrate(old, new)
    elif cmd == "undo":
        undo(new)
    elif cmd == "plan-remove":
        for p in leftovers(root):
            size = sum(f.lstat().st_size for f in p.rglob("*") if f.is_file()) if p.is_dir() else p.stat().st_size
            print(f"/{p.relative_to(root)}  {size / 1e6:.1f} MB")
    elif cmd == "remove":
        return remove(root)
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
