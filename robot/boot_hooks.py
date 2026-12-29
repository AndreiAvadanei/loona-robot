#!/usr/bin/env python3
"""Boot hooks of the native stack on the robot (Python 3.8, standard library only).

    boot_hooks.py check      can the scripts be hooked? (changes nothing)
    boot_hooks.py install    hook /etc/init.d/appinit.sh and /usr/sbin/init.sh
    boot_hooks.py restore    put back the scripts as they were before the first install

The first install keeps the scripts it found as ``*.loona_hal_orig``. Every later install starts again from those, a new
script replaces the old one only after a syntax check, and the hooks do nothing while ``/userdata/loona_hal/DISABLE``
exists. SSH comes up before anything else. ``/init.rc``, ``/etc/init.d/adbd`` and the stock app are never touched.
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys
from typing import Tuple

APPINIT = "etc/init.d/appinit.sh"
INITSH = "usr/sbin/init.sh"
BACKUP_SUFFIX = ".loona_hal_orig"

_WIFI_CHECK = "/usr/sbin/wifi_check.sh"
_APPINIT_HOOK = """
# >>> loona_hal boot hook >>>
# SSH and Wi-Fi come up first, before any app
if [ -x /etc/init.d/loona_sshd ]; then
    /etc/init.d/loona_sshd start >/dev/null 2>&1 || true
fi
if [ ! -f /userdata/loona_hal/DISABLE ] && [ -x /userdata/loona_hal/wifi_boot.sh ]; then
    mkdir -p /userdata/loona_hal/logs
    /userdata/loona_hal/wifi_boot.sh >/userdata/loona_hal/logs/wifi_boot.log 2>&1 &
fi
# <<< loona_hal boot hook <<<
"""

_LAUNCH = """        else
            echo_vtmaster "launching App in User mode"
            ./$APP_NAME &
        fi"""
_LAUNCH_HOOK = """        elif [ ! -f /userdata/loona_hal/DISABLE ] && [ -x /userdata/loona_hal/start_stack.sh ]; then
            echo_vtmaster "launching native Loona HAL stack"
            if ! /userdata/loona_hal/start_stack.sh; then
                echo_vtmaster "WARNING: Loona HAL failed; falling back to stock $APP_NAME"
                ./$APP_NAME &
            fi
""" + _LAUNCH

# What the retired loona_gateway installer had added to the same two scripts
_GATEWAY_BLOCKS = (
    re.compile(r"^# loona_gateway on-robot service[^\n]*\nif [^\n]*\n[^\n]*/etc/init\.d/loona_gateway start[^\n]*\nfi\n+", re.M),
    re.compile(r"^ *# loona_gateway private CA trust hook[^\n]*\n.*?\n        fi\n+", re.M | re.S),
)


def without_gateway(text: str) -> str:
    for pat in _GATEWAY_BLOCKS:
        text = pat.sub("", text)
    return text


def hook_appinit(text: str) -> str:
    text = without_gateway(text)
    if _WIFI_CHECK in text:
        return text.replace(_WIFI_CHECK, _WIFI_CHECK + _APPINIT_HOOK, 1)
    return text + "\n" + _APPINIT_HOOK


def hook_init(text: str) -> str:
    text = without_gateway(text)
    if text.count(_LAUNCH) != 1:
        raise RuntimeError("the launch block of init.sh is not the expected one: refusing to patch blindly")
    return text.replace(_LAUNCH, _LAUNCH_HOOK, 1)


def replace_script(path: pathlib.Path, text: str, shell: str) -> None:
    """Swap in the new script in one step, but only if the shell can parse it."""
    tmp = path.with_name(path.name + ".loona_hal_new")
    try:
        tmp.write_bytes(text.encode("utf-8", "surrogateescape"))
        os.chmod(str(tmp), 0o755)
        subprocess.run([shell, "-n", str(tmp)], check=True)
        os.replace(str(tmp), str(path))
    finally:
        if tmp.exists():
            tmp.unlink()


def _original(path: pathlib.Path) -> str:
    bak = path.with_name(path.name + BACKUP_SUFFIX)
    return (bak if bak.exists() else path).read_bytes().decode("utf-8", "surrogateescape")


def hooked(root: pathlib.Path) -> Tuple[str, str]:
    """Both new scripts, ready and parsed, before either is written: a robot is never left with only one hook."""
    texts = hook_appinit(_original(root / APPINIT)), hook_init(_original(root / INITSH))
    for text, shell in zip(texts, ("sh", "bash")):
        subprocess.run([shell, "-n"], input=text.encode("utf-8", "surrogateescape"), check=True)
    return texts


def install(root: pathlib.Path) -> None:
    texts = hooked(root)
    for rel, text, shell in zip((APPINIT, INITSH), texts, ("sh", "bash")):
        path = root / rel
        bak = path.with_name(path.name + BACKUP_SUFFIX)
        if not bak.exists():
            shutil.copy2(str(path), str(bak))
        replace_script(path, text, shell)


def restore(root: pathlib.Path) -> None:
    for rel, shell in ((APPINIT, "sh"), (INITSH, "bash")):
        path = root / rel
        bak = path.with_name(path.name + BACKUP_SUFFIX)
        if bak.exists():
            replace_script(path, bak.read_bytes().decode("utf-8", "surrogateescape"), shell)
            print(f"restored /{rel}")


def main() -> int:
    if len(sys.argv) != 2 or sys.argv[1] not in ("check", "install", "restore"):
        print(__doc__, file=sys.stderr)
        return 2
    root = pathlib.Path(os.environ.get("LOONA_ROOT", "/"))
    if sys.argv[1] == "check":
        hooked(root)
        return 0
    install(root) if sys.argv[1] == "install" else restore(root)
    os.sync()
    print("boot scripts ready and syntax-checked")
    return 0


if __name__ == "__main__":
    sys.exit(main())
