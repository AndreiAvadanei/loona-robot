#!/usr/bin/env python3
"""The takeover from the retired gateway and the boot hooks (robot/), on a copy of the robot's own boot scripts."""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

HAL = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HAL))
from loona_core.config import DEFAULT_CONFIG, load_config  # noqa: E402
from robot import boot_hooks, migrate_gateway  # noqa: E402

ROOTFS = pathlib.Path(os.environ.get("LOONA_ROOTFS", HAL.parent / "system" / "rootfs"))
SCRIPTS = (boot_hooks.APPINIT, boot_hooks.INITSH)

# Exactly what the old gateway's installer wrote
GW_APPINIT = """# loona_gateway on-robot service (kill-switch: /userdata/loona_gateway/SAFE_MODE)
if [ ! -f /userdata/loona_gateway/SAFE_MODE ] && [ -x /etc/init.d/loona_gateway ]; then
    /etc/init.d/loona_gateway start >/dev/null 2>&1
fi

"""
GW_INIT = """        # loona_gateway private CA trust hook (kill-switch: touch /userdata/loona_gateway/SAFE_MODE)
        if [ ! -f /userdata/loona_gateway/SAFE_MODE ] && [ -f /userdata/loona_gateway/libmii_local_ca.so ] && [ -f /userdata/loona_gateway/loona_local_ca.pem ]; then
            export LOONA_LOCAL_CA="/userdata/loona_gateway/loona_local_ca.pem"
            if [ -n "${LD_PRELOAD:-}" ]; then
                export LD_PRELOAD="$LD_PRELOAD:/userdata/loona_gateway/libmii_local_ca.so"
            else
                export LD_PRELOAD="/userdata/loona_gateway/libmii_local_ca.so"
            fi
            echo_vtmaster "LD_PRELOAD with loona_gateway CA hook: $LD_PRELOAD"
        fi

"""
HOSTS = "127.0.0.1 localhost\n# BEGIN loona_gateway\n127.0.0.1 euloona.keyirobot.cn\n0.0.0.0 dui.ai\n# END loona_gateway\n10.0.0.1 mine\n"


class RobotCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)
        self.old = self.root / "userdata/loona_gateway"
        self.new = self.root / "userdata/loona_hal"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def put(self, base: pathlib.Path, rel: str, data: bytes = b"x", age: int = 0) -> pathlib.Path:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        if age:
            os.utime(str(p), (p.stat().st_atime - age, p.stat().st_mtime - age))
        return p

    def run_cli(self, script: str, cmd: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(HAL / "robot" / script), cmd], capture_output=True, text=True,
                              env={**os.environ, "LOONA_ROOT": str(self.root)}, timeout=30)


@unittest.skipUnless((ROOTFS / boot_hooks.APPINIT).exists(), "the robot's rootfs is not here")
class BootHooks(RobotCase):
    def setUp(self) -> None:
        super().setUp()
        self.stock = {}
        for rel in SCRIPTS:
            self.stock[rel] = (ROOTFS / rel).read_bytes()
            self.put(self.root, rel, self.stock[rel])

    def text(self, rel: str) -> str:
        return (self.root / rel).read_text(errors="surrogateescape")

    def add_gateway(self) -> None:
        app, ini = self.text(SCRIPTS[0]), self.text(SCRIPTS[1])
        at = app.index("if [ -x /usr/sbin/init.sh ]")
        self.put(self.root, SCRIPTS[0], (app[:at] + GW_APPINIT + app[at:]).encode("utf-8", "surrogateescape"))
        at = ini.index("        if [ ", ini.index("APP_NAME"))
        self.put(self.root, SCRIPTS[1], (ini[:at] + GW_INIT + ini[at:]).encode("utf-8", "surrogateescape"))

    def test_install_twice_then_restore(self) -> None:
        self.assertEqual(self.run_cli("boot_hooks.py", "install").returncode, 0)
        first = [self.text(r) for r in SCRIPTS]
        self.assertEqual(self.run_cli("boot_hooks.py", "install").returncode, 0)
        self.assertEqual(first, [self.text(r) for r in SCRIPTS])
        self.assertEqual(first[0].count("# >>> loona_hal boot hook >>>"), 1)
        self.assertEqual(first[1].count("/userdata/loona_hal/start_stack.sh; then"), 1)
        for rel in SCRIPTS:
            self.assertEqual((self.root / rel).stat().st_mode & 0o777, 0o755)
        self.assertEqual(self.run_cli("boot_hooks.py", "restore").returncode, 0)
        for rel in SCRIPTS:
            self.assertEqual((self.root / rel).read_bytes(), self.stock[rel])

    def test_ssh_and_wifi_come_before_the_app(self) -> None:
        self.run_cli("boot_hooks.py", "install")
        t = self.text(SCRIPTS[0])
        self.assertLess(t.index("/etc/init.d/loona_sshd start"), t.index("/userdata/loona_hal/wifi_boot.sh"))
        self.assertLess(t.index("/userdata/loona_hal/wifi_boot.sh"), t.index("/usr/sbin/init.sh &"))

    def test_old_gateway_hooks_disappear(self) -> None:
        self.run_cli("boot_hooks.py", "install")
        clean = [self.text(r) for r in SCRIPTS]
        for rel in SCRIPTS:
            self.put(self.root, rel, self.stock[rel])
            (self.root / (rel + boot_hooks.BACKUP_SUFFIX)).unlink()
        self.add_gateway()
        self.assertEqual(self.run_cli("boot_hooks.py", "install").returncode, 0)
        self.assertEqual([self.text(r) for r in SCRIPTS], clean)

    def test_check_changes_nothing_and_unknown_script_is_refused(self) -> None:
        self.assertEqual(self.run_cli("boot_hooks.py", "check").returncode, 0)
        self.put(self.root, SCRIPTS[1], self.stock[SCRIPTS[1]].replace(b"launching App in User mode", b"something else"))
        before = [(self.root / r).read_bytes() for r in SCRIPTS]
        for cmd in ("check", "install"):
            self.assertNotEqual(self.run_cli("boot_hooks.py", cmd).returncode, 0)
            self.assertEqual([(self.root / r).read_bytes() for r in SCRIPTS], before)
        self.assertEqual(sorted(p.name for p in (self.root / "etc/init.d").iterdir()), ["appinit.sh"])

    def test_remove_leaves_no_trace_of_the_gateway(self) -> None:
        self.add_gateway()
        self.put(self.root, "etc/hosts", HOSTS.encode())
        self.put(self.root, "etc/init.d/loona_gateway")
        self.put(self.old, "hosts.orig", b"127.0.0.1 localhost\n10.0.0.1 mine\n")
        self.put(self.old, "state/gallery/a.jpg", b"picture")
        self.put(self.new, "previous/start_stack.sh", b"--gateway-root /userdata/loona_gateway/app")
        self.run_cli("boot_hooks.py", "install")
        refused = self.run_cli("migrate_gateway.py", "remove")
        self.assertEqual(refused.returncode, 1)
        self.assertTrue((self.old / "state/gallery/a.jpg").exists())
        self.assertEqual(self.run_cli("migrate_gateway.py", "migrate").returncode, 0)
        plan = self.run_cli("migrate_gateway.py", "plan-remove").stdout
        for p in ("/userdata/loona_gateway ", "/etc/init.d/loona_gateway ", "/userdata/loona_hal/previous "):
            self.assertIn(p, plan)
        self.assertTrue(self.old.exists())
        self.assertEqual(self.run_cli("migrate_gateway.py", "remove").returncode, 0)
        self.assertFalse(self.old.exists() or (self.root / "etc/init.d/loona_gateway").exists() or (self.new / "previous").exists())
        self.assertEqual((self.new / "state/gallery/a.jpg").read_bytes(), b"picture")
        self.assertEqual((self.new / "backup/hosts.orig").read_bytes(), b"127.0.0.1 localhost\n10.0.0.1 mine\n")
        hosts = (self.root / "etc/hosts").read_text()
        self.assertTrue(hosts.startswith("127.0.0.1 localhost\n") and hosts.endswith("10.0.0.1 mine\n"))
        self.assertIn("0.0.0.0 euloona.keyirobot.cn\n0.0.0.0 dui.ai\n", hosts)
        self.run_cli("boot_hooks.py", "restore")
        for rel in SCRIPTS:
            self.assertEqual((self.root / rel).read_bytes(), self.stock[rel])


class Takeover(RobotCase):
    def old_config(self) -> dict:
        return {
            "state_dir": "/userdata/loona_gateway/state", "allow_upstream": False, "ports": {"https_443": 443},
            "robot": {"lan_host": "192.168.1.2"},
            "music": {"yt_dlp_bin": "/userdata/loona_gateway/yt_runtime/bin/yt-dlp-musl", "dance_enabled": False},
            "live_voice": {"gemini_model": "some-live-model", "volume": 3},
            "providers": {"tts": {"supertonic_worker_bin": "/userdata/loona_gateway/supertonic_runtime/supertonic_worker",
                                  "supertonic_model_dir": "/userdata/loona_gateway/supertonic_models/supertonic3_q8"}},
        }

    def test_settings_keep_what_still_means_something(self) -> None:
        conf = migrate_gateway.convert_config(self.old_config())
        text = json.dumps(conf)
        self.assertNotIn("loona_gateway", text)
        self.assertNotIn("allow_upstream", conf)
        self.assertNotIn("https_443", text)
        self.assertEqual(conf["state_dir"], "/userdata/loona_hal/state")
        self.assertIs(conf["music"]["dance_enabled"], False)
        self.assertEqual(conf["live_voice"], {"model": "some-live-model"})
        self.assertEqual(conf["providers"]["tts"]["supertonic_model_dir"], "/userdata/loona_hal/models/supertonic3_q8")

    def test_the_settings_in_the_project_are_known_ones(self) -> None:
        path = HAL / "config/config.robot.json"
        conf = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(migrate_gateway.convert_config(conf), conf)
        self.assertNotIn("loona_gateway", path.read_text(encoding="utf-8"))
        self.assertEqual(load_config(str(path), create_dirs=False).raw["state_dir"], "/userdata/loona_hal/state")
        self.assertIn("providers", DEFAULT_CONFIG)

    def test_migrate_keeps_the_old_folder_and_the_newer_file(self) -> None:
        self.put(self.old, "config.robot.json", json.dumps(self.old_config()).encode())
        self.put(self.old, "secrets.env", b"A=1\n")
        big = self.put(self.old, "state/music/song.m4a", b"m" * 300_000)
        self.put(self.old, "state/tts_settings.json", b"old", age=100)
        self.put(self.new, "state/tts_settings.json", b"new")
        self.put(self.old, "state/stories/stories.json", b"old story")
        self.put(self.new, "state/stories/stories.json", b"older", age=100)
        for rel in ("state/logs/x.jsonl", "state/jwt_secret.key", "state/certs/gateway_server.key"):
            self.put(self.old, rel)
        self.put(self.old, "state/certs/loona_local_ca.pem", b"ca")
        before = {p: (p.read_bytes(), p.stat().st_mtime) for p in self.old.rglob("*") if p.is_file()}
        self.assertEqual(self.run_cli("migrate_gateway.py", "migrate").returncode, 0)
        self.assertEqual(before, {p: (p.read_bytes(), p.stat().st_mtime) for p in self.old.rglob("*") if p.is_file()})
        self.assertEqual((self.new / "config/secrets.env").stat().st_mode & 0o777, 0o600)
        self.assertTrue(os.path.samefile(str(big), str(self.new / "state/music/song.m4a")))
        self.assertEqual((self.new / "state/tts_settings.json").read_bytes(), b"new")
        self.assertEqual((self.new / "state/stories/stories.json").read_bytes(), b"old story")
        self.assertEqual(sorted(p.name for p in (self.new / "state").iterdir()),
                         [".migrated_from_gateway", "certs", "music", "stories", "tts_settings.json"])
        self.assertEqual([p.name for p in (self.new / "state/certs").iterdir()], ["loona_local_ca.pem"])

    def test_undo_makes_the_next_try_read_everything_again(self) -> None:
        conf = self.old_config()
        self.put(self.old, "config.robot.json", json.dumps(conf).encode())
        self.put(self.old, "secrets.env", b"A=1\n")
        self.run_cli("migrate_gateway.py", "migrate")
        self.assertIn("already done", self.run_cli("migrate_gateway.py", "migrate").stdout)
        self.assertEqual(self.run_cli("migrate_gateway.py", "undo").returncode, 0)
        self.assertFalse((self.new / "config/secrets.env").exists() or (self.new / "config/config.robot.json").exists())
        self.put(self.old, "secrets.env", b"A=2\n")
        self.run_cli("migrate_gateway.py", "migrate")
        self.assertEqual((self.new / "config/secrets.env").read_bytes(), b"A=2\n")

    def test_undo_does_not_touch_settings_it_did_not_bring(self) -> None:
        self.put(self.new, "config/secrets.env", b"MINE=1\n")
        self.put(self.old, "secrets.env", b"A=1\n")
        self.run_cli("migrate_gateway.py", "migrate")
        self.run_cli("migrate_gateway.py", "undo")
        self.assertEqual((self.new / "config/secrets.env").read_bytes(), b"MINE=1\n")

    def test_nothing_to_do_on_a_new_robot(self) -> None:
        p = self.run_cli("migrate_gateway.py", "migrate")
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "nothing to take over"))
        self.assertFalse(self.new.exists())


class Layout(RobotCase):
    def test_code_in_app_finds_settings_next_to_it(self) -> None:
        app = self.new / "app"
        shutil.copytree(str(HAL / "loona_core"), str(app / "loona_core"), ignore=shutil.ignore_patterns("__pycache__"))
        out = subprocess.run([sys.executable, "-B", "-c", "from loona_core import config as c; print(c.CONFIG_FILE, c.SECRETS_FILE, c.DEFAULT_CONFIG['state_dir'], sep='\\n')"],
                             cwd=str(app), capture_output=True, text=True, timeout=30).stdout.split()
        base = self.new.resolve()
        self.assertEqual([pathlib.Path(p).resolve() for p in out], [base / "config/config.robot.json", base / "config/secrets.env", base / "state"])


if __name__ == "__main__":
    unittest.main()
