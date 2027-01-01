#!/usr/bin/env python3
"""End-to-end tests for the Family Faces & Family Notes system.

Verifies:
  1. FamilyDirectory parsing (modern array, stock legacy {"face_call": N}, corrupt JSON)
     + 4-byte LE UID decoding (30005) + 30005->32005..36005 dedup + RO/EN prompt context.
  2. ProactiveArbitrator personalized name greetings (RO & EN), greet_family_by_name toggle,
     and per-person absence tracking (Ana + Dan both greeted; repeated frames suppressed).
  3. Full live mock stack (loona-hald + loona-perceptiond + loona-intentd + loona-webapp):
     - Read-only SQLite LoonaFaceID_v0.0.1.db orphan detection (`db_only_uids`) & UID collision avoidance
     - `POST /api/faces/claim` adopting an orphaned stock DB face without re-scanning
     - `POST /api/faces/enroll`, `POST /api/faces/update` (incl. empty-name rejection),
       `POST /api/faces/greet`, `POST /api/faces/delete` (incl. clearing last face roles)
     - Real-time recognition: perceptiond facerec -> hald 30005/33005 -> intentd `last_seen` -> `/api/faces`
     - `POST /api/proactive {greet_family_by_name}` toggle & persistence
     - Single Family Note deletion via `POST /api/memory {action: "delete_note", index}`
"""
from __future__ import annotations

import json
import os
import pathlib
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

HAL_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(HAL_ROOT) not in sys.path:
    sys.path.insert(0, str(HAL_ROOT))

from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from intent.proactive_loop import ProactiveArbitrator, ProactiveConfig  # noqa: E402
from loona_core.family_store import FamilyDirectory, decode_uid_from_param_hex, parse_face_call_cfg_data  # noqa: E402
from web.loona_webapp import LoonaWebApp  # noqa: E402

from tests.rootfs_paths import default_rootfs, find_material_db  # noqa: E402

MATERIAL_DB = find_material_db(default_rootfs(HAL_ROOT))


def _http_json(base: str, path: str, body=None, timeout: float = 15.0):
    url = base + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=("POST" if body is not None else "GET"))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", "replace")
        try:
            return int(e.code), json.loads(raw)
        except Exception:
            return int(e.code), {"ok": False, "raw": raw}


def _wait_sock(path: str, timeout: float = 8.0) -> None:
    dl = time.monotonic() + timeout
    while time.monotonic() < dl:
        if os.path.exists(path):
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.settimeout(0.3)
                s.connect(path)
                s.close()
                return
            except OSError:
                s.close()
        time.sleep(0.05)
    raise TimeoutError(f"Socket {path} did not become ready")


def _unix_rpc(sock_path: str, payload: dict, timeout: float = 4.0) -> dict:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(sock_path)
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        line = s.makefile("rb").readline()
        return json.loads(line.decode("utf-8"))
    finally:
        s.close()


class TestFamilyDirectoryAndGreetings(unittest.TestCase):
    def test_legacy_and_modern_face_call_cfg_parsing(self):
        entries, ok = parse_face_call_cfg_data({"face_call": 1})
        self.assertTrue(ok)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["callingName"], "Mama")
        self.assertEqual(entries[0]["callingNameIndex"], 1)

        entries2, ok2 = parse_face_call_cfg_data({"face_call": 2})
        self.assertTrue(ok2)
        self.assertEqual(entries2[0]["callingNameIndex"], 2)

        entries3, ok3 = parse_face_call_cfg_data({"face_call": 99})
        self.assertTrue(ok3)
        self.assertEqual(entries3[0]["callingNameIndex"], 0)

        _, bad = parse_face_call_cfg_data({"unrelated": True})
        self.assertFalse(bad)

        self.assertEqual(decode_uid_from_param_hex("00000000"), 0)
        self.assertEqual(decode_uid_from_param_hex("02000000"), 2)
        self.assertIsNone(decode_uid_from_param_hex("bad"))
        self.assertIsNone(decode_uid_from_param_hex("ffffffff"))

    def test_proactive_personalized_name_greeting_and_per_person_absence(self):
        with tempfile.TemporaryDirectory(prefix="loona_fam_") as td:
            cfg = pathlib.Path(td) / "face_call_cfg"
            cfg.write_text(
                json.dumps(
                    [
                        {"index": 0, "myName": "Mihai", "callingName": "Papa", "callingNameIndex": 0},
                        {"index": 1, "myName": "Ana", "callingName": "Mama", "callingNameIndex": 1},
                    ]
                ),
                encoding="utf-8",
            )
            fdir = FamilyDirectory(cfg)
            lang_box = ["ro"]
            arb = ProactiveArbitrator(
                ProactiveConfig(enabled=True, min_interval_sec=0.0, safety_cooldown_sec=0.0, face_greet_absence_sec=90.0),
                family_dir=fdir,
                reply_lang_fn=lambda: lang_box[0],
            )
            # 1. 30005 (UID 1 = Ana) followed immediately by 33005 (role Mama)
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "01000000"})
            arb.on_hald_event({"event": "sensor_event", "code": 33005, "param_hex": ""})
            seen = fdir.last_seen()
            self.assertIsNotNone(seen)
            self.assertEqual(seen["name"], "Ana")
            self.assertEqual(seen["uid"], 1)

            dec = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
            self.assertIsNotNone(dec)
            self.assertEqual(dec.reason, "greet_known_face")
            self.assertEqual(dec.event_code, 47014)
            self.assertEqual(dec.person_name, "Ana")
            self.assertIn("Ana", dec.say_text)
            self.assertIn("Hei, Ana", dec.say_text)

            # Prompt context includes both registered members and live person in front of camera
            ctx_ro = fdir.format_for_prompt(lang="ro")
            self.assertIn("Mihai (Tata)", ctx_ro)
            self.assertIn("Ana (Mama)", ctx_ro)
            self.assertIn("Ana", ctx_ro)

            # 2. Repeated frame of Ana within 90s does NOT re-trigger greet_known_face
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "01000000"})
            dec_repeat = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
            self.assertTrue(dec_repeat is None or dec_repeat.reason != "greet_known_face")

            # 3. A DIFFERENT family member (Mihai, UID 0) appears -> greeted in English when lang="en"
            lang_box[0] = "en"
            arb._drives.social = 0.50
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "00000000"})
            dec2 = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
            self.assertIsNotNone(dec2)
            self.assertEqual(dec2.reason, "greet_known_face")
            self.assertEqual(dec2.person_name, "Mihai")
            self.assertIn("Hey Mihai", dec2.say_text)

            # 4. Disabling greet_family_by_name silences voice greeting while keeping Welcome animation
            arb.set_greet_family_by_name(False)
            arb._last_seen_by_person.clear()
            arb._drives.social = 0.50
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "01000000"})
            dec3 = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
            self.assertIsNotNone(dec3)
            self.assertEqual(dec3.reason, "greet_known_face")
            self.assertEqual(dec3.say_text, "")

    def test_three_family_members_simultaneous_sequential_and_prompt_guard(self):
        with tempfile.TemporaryDirectory(prefix="loona_fam3_") as td:
            cfg = pathlib.Path(td) / "face_call_cfg"
            cfg.write_text(
                json.dumps(
                    [
                        {"index": 0, "myName": "Andrei", "callingName": "Papa", "callingNameIndex": 0},
                        {"index": 1, "myName": "Aria", "callingName": "Kiddo", "callingNameIndex": 2},
                        {"index": 2, "myName": "Florina", "callingName": "Mama", "callingNameIndex": 1},
                    ]
                ),
                encoding="utf-8",
            )
            fdir = FamilyDirectory(cfg)
            # 1. Before any face is visually recognized, prompt explicitly forbids assuming the 1st listed person
            unseen_ro = fdir.format_for_prompt(lang="ro")
            self.assertIn("Andrei (Tata), Aria (Copil), Florina (Mama)", unseen_ro)
            self.assertIn("Nicio față nu este identificată", unseen_ro)
            unseen_en = fdir.format_for_prompt(lang="en")
            self.assertIn("No face is visually identified", unseen_en)

            arb = ProactiveArbitrator(
                ProactiveConfig(enabled=True, min_interval_sec=55.0, safety_cooldown_sec=0.0, face_greet_absence_sec=90.0),
                family_dir=fdir,
                reply_lang_fn=lambda: "ro",
            )
            # 2. 25 high-frequency FACE_DETECT (30000..30004) frames MUST NOT drain social and block 30005 greeting
            for _ in range(25):
                arb.on_hald_event({"event": "sensor_event", "code": 30000, "param_hex": ""})
            # All 3 family members appear simultaneously in the same frame!
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "00000000"})
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "02000000"})
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "01000000"})
            arb.on_hald_event({"event": "sensor_event", "code": 34005, "param_hex": ""})

            cur_seen = fdir.recent_seen(max_age_sec=15.0)
            self.assertEqual([m["name"] for m in cur_seen], ["Aria", "Florina", "Andrei"])
            ctx_multi = fdir.format_for_prompt(lang="ro")
            self.assertIn("PERSOANE RECUNOSCUTE ACUM ÎN FAȚA CAMEREI:", ctx_multi)
            self.assertIn("Aria", ctx_multi)
            self.assertIn("Florina", ctx_multi)
            self.assertIn("Andrei", ctx_multi)

            dec_all = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
            self.assertIsNotNone(dec_all)
            self.assertEqual(dec_all.reason, "greet_known_face")
            for nm in ("Andrei", "Florina", "Aria"):
                self.assertIn(nm, dec_all.say_text)
            self.assertIn("să vă văd", dec_all.say_text)

            # 3. Sequential arrival: greeting person 1 must NOT starve person 2 or person 3 arriving 5s later
            arb._last_seen_by_person.clear()
            arb._last_action_mono -= 10.0
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "00000000"})
            d_p1 = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
            self.assertIsNotNone(d_p1)
            self.assertEqual(d_p1.person_name, "Andrei")

            arb._last_action_mono -= 5.0  # only 5s later (much less than min_interval_sec=55s!)
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "01000000"})
            d_p2 = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
            self.assertIsNotNone(d_p2)
            self.assertEqual(d_p2.person_name, "Aria")

            arb._last_action_mono -= 5.0
            arb.on_hald_event({"event": "sensor_event", "code": 30005, "param_hex": "02000000"})
            d_p3 = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
            self.assertIsNotNone(d_p3)
            self.assertEqual(d_p3.person_name, "Florina")


class TestFamilyFullStackE2E(unittest.TestCase):
    def test_full_family_faces_and_notes_lifecycle(self):
        hald_bin = HAL_ROOT / "build" / "host" / "loona-hald"
        perc_bin = HAL_ROOT / "build" / "host" / "loona-perceptiond"
        if not (hald_bin.exists() and perc_bin.exists() and MATERIAL_DB.exists()):
            self.skipTest("Host mock daemons or material.db not available")

        # Short /tmp paths to stay well under macOS 104-byte sun_path limit
        td = tempfile.mkdtemp(prefix="lfam_", dir="/tmp")
        procs = []
        intentd = None
        app = None
        try:
            tpath = pathlib.Path(td)
            hald_sock = f"{td}/h.sock"
            perc_sock = f"{td}/p.sock"
            intent_sock = f"{td}/i.sock"
            face_cfg = tpath / "face_call_cfg"
            face_db = tpath / "LoonaFaceID_v0.0.1.db"
            logs = tpath / "logs"
            state = tpath / "state"
            logs.mkdir()
            state.mkdir()

            # Pre-seed SQLite DB with stock orphaned face UID "0" (not yet in face_call_cfg!)
            conn = sqlite3.connect(str(face_db))
            conn.execute('CREATE TABLE "LoonaFaceID_v0.0.1" (id TEXT, url TEXT, feature_attr TEXT, feature BLOB)')
            conn.execute("""INSERT INTO "LoonaFaceID_v0.0.1" (id, url, feature_attr, feature) VALUES ('0', '', '', X'00')""")
            conn.commit()
            conn.close()

            p_hald = subprocess.Popen(
                [
                    str(hald_bin),
                    "--mock-hw",
                    "--socket",
                    hald_sock,
                    "--perc-socket",
                    perc_sock,
                    "--db",
                    str(MATERIAL_DB),
                    "--materials",
                    str(MATERIAL_DB.parent),
                    "--log-dir",
                    str(logs),
                    "--playback-scale",
                    "0.02",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            procs.append(p_hald)
            _wait_sock(hald_sock)

            p_perc = subprocess.Popen(
                [
                    str(perc_bin),
                    "--mock-perception",
                    "--hald-socket",
                    hald_sock,
                    "--ctl-socket",
                    perc_sock,
                    "--config-dir",
                    str(tpath),
                    "--log-dir",
                    str(logs),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            procs.append(p_perc)
            _wait_sock(perc_sock)

            intentd = LoonaIntentDaemon(
                hald_socket=hald_sock,
                perc_socket=perc_sock,
                ctl_socket=intent_sock,
                face_cfg_path=str(face_cfg),
                state_dir=str(state),
                log_dir=str(logs),
                mock_providers=True,
                proactive_cfg=ProactiveConfig(enabled=True, tick_sec=1.0, min_interval_sec=5.0, safety_cooldown_sec=0.0),
            )
            intentd.start()
            _wait_sock(intent_sock)

            s_port = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s_port.bind(("127.0.0.1", 0))
            port = int(s_port.getsockname()[1])
            s_port.close()
            app = LoonaWebApp(
                host="127.0.0.1",
                port=port,
                hald_socket=hald_sock,
                perc_socket=perc_sock,
                intent_socket=intent_sock,
                log_dir=str(logs),
                face_cfg_path=str(face_cfg),
                face_db_path=str(face_db),
                gallery_dir=str(state / "gallery"),
                mock_providers=True,
            )
            app.start()
            base = f"http://127.0.0.1:{port}"

            # 1. GET /api/faces detects orphaned stock face "0" in SQLite
            st, d0 = _http_json(base, "/api/faces")
            self.assertEqual(st, 200)
            self.assertTrue(d0["ok"])
            self.assertTrue(d0["perception_online"])
            self.assertEqual(d0["db_only_uids"], ["0"])
            self.assertTrue(d0["greet_family_by_name"])

            # 2. Enrolling "Ana" MUST skip orphan UID "0" and allocate UID 1!
            st, de = _http_json(base, "/api/faces/enroll", {"name": "Ana", "role_index": 1, "timeout_ms": 5000})
            self.assertEqual(st, 200)
            self.assertTrue(de["ok"])
            self.assertEqual(de["face"]["index"], 1)
            self.assertEqual(de["face"]["myName"], "Ana")
            self.assertEqual(de["face"]["callingName"], "Mama")

            # 3. Claiming orphaned stock UID "0" adopts it without re-scanning
            st, dc = _http_json(base, "/api/faces/claim", {"uid": "0", "name": "Mihai", "role_index": 0})
            self.assertEqual(st, 200)
            self.assertTrue(dc["ok"])
            self.assertEqual(dc["face"]["index"], 0)
            self.assertEqual(dc["face"]["myName"], "Mihai")

            st, d1 = _http_json(base, "/api/faces")
            self.assertEqual(d1["db_only_uids"], [])
            self.assertEqual(len(d1["faces"]), 2)

            # 4. Empty name update is cleanly rejected (400), valid update succeeds
            st_bad, dbad = _http_json(base, "/api/faces/update", {"uid": "1", "name": "   "})
            self.assertEqual(st_bad, 400)
            self.assertEqual(dbad["reason"], "missing_name")

            st_u, du = _http_json(base, "/api/faces/update", {"uid": "1", "name": "Maria", "role_index": 1})
            self.assertEqual(st_u, 200)
            self.assertEqual(du["face"]["myName"], "Maria")

            # 5. Live face recognition via perceptiond -> hald -> intentd updates last_seen in /api/faces!
            inj = _unix_rpc(
                perc_sock,
                {
                    "id": 99,
                    "cmd": "inject_vision",
                    "topic": "facerec",
                    "face_info": [{"uid": "1", "is_simlar": 0, "box": {"x1": 10, "y1": 10, "x2": 120, "y2": 120}}],
                },
            )
            self.assertTrue(inj.get("ok"))
            seen_ok = False
            for _ in range(30):
                _, df = _http_json(base, "/api/faces")
                ls = df.get("last_seen")
                if ls and ls.get("name") == "Maria" and ls.get("uid") == 1:
                    seen_ok = True
                    break
                time.sleep(0.1)
            self.assertTrue(seen_ok, "Live facerec UID 1 must flow perceptiond -> hald -> intentd -> /api/faces last_seen")

            # 5b. Enrolling a 3rd member ("Aria", UID 2) and injecting all 3 + cached stranger-* in one frame
            #     recognizes ALL 3 in /api/faces currently_seen!
            st_e3, de3 = _http_json(base, "/api/faces/enroll", {"name": "Aria", "role_index": 2, "timeout_ms": 5000})
            self.assertEqual(st_e3, 200)
            self.assertTrue(de3["ok"])
            self.assertEqual(de3["face"]["index"], 2)
            inj3 = _unix_rpc(
                perc_sock,
                {
                    "id": 100,
                    "cmd": "inject_vision",
                    "topic": "facerec",
                    "face_info": [
                        {"uid": "stranger-20261231104543", "is_simlar": 0, "box": {"x1": 0, "y1": 0, "x2": 260, "y2": 260}},
                        {"uid": "0", "is_simlar": 0, "box": {"x1": 10, "y1": 10, "x2": 60, "y2": 60}},
                        {"uid": "1", "is_simlar": 0, "box": {"x1": 10, "y1": 10, "x2": 90, "y2": 90}},
                        {"uid": "2", "is_simlar": 0, "box": {"x1": 10, "y1": 10, "x2": 130, "y2": 130}},
                    ],
                },
            )
            self.assertTrue(inj3.get("ok"))
            seen3_ok = False
            for _ in range(30):
                _, df3 = _http_json(base, "/api/faces")
                cseen = df3.get("currently_seen") or []
                cnames = [m.get("name") for m in cseen]
                if set(cnames) == {"Mihai", "Maria", "Aria"} and df3.get("last_seen", {}).get("name") == "Aria":
                    seen3_ok = True
                    break
                time.sleep(0.1)
            self.assertTrue(seen3_ok, "Simultaneous 3-person facerec frame must report all 3 in /api/faces currently_seen")

            # 6. On-demand personalized greeting via POST /api/faces/greet
            st_g, dg = _http_json(base, "/api/faces/greet", {"uid": "1", "lang": "ro"})
            self.assertEqual(st_g, 200)
            self.assertTrue(dg["ok"])
            self.assertEqual(dg["person"], "Maria")
            self.assertIn("Maria", dg["text"])

            # 7. Toggle greet_family_by_name via /api/proactive
            st_p, dp = _http_json(base, "/api/proactive", {"greet_family_by_name": False})
            self.assertEqual(st_p, 200)
            self.assertFalse(dp["proactive"]["greet_family_by_name"])
            _, df2 = _http_json(base, "/api/faces")
            self.assertFalse(df2["greet_family_by_name"])

            # 8. Delete all faces cleanly (empty [] clears roles)
            st_d2, _ = _http_json(base, "/api/faces/delete", {"uid": "2"})
            st_d1, _ = _http_json(base, "/api/faces/delete", {"uid": "1"})
            st_d0, _ = _http_json(base, "/api/faces/delete", {"uid": "0"})
            self.assertEqual((st_d2, st_d1, st_d0), (200, 200, 200))
            _, df_empty = _http_json(base, "/api/faces")
            self.assertEqual(df_empty["faces"], [])

            # 9. Family Notes: add 2 notes, delete ONLY index 0, verify note 2 stays
            _http_json(base, "/api/memory", {"action": "add_note", "note": "Pisica se cheamă Luna"})
            _http_json(base, "/api/memory", {"action": "add_note", "note": "Lui Mihai îi place cafeaua"})
            st_dn, r_dn = _http_json(base, "/api/memory", {"action": "delete_note", "index": 0})
            self.assertEqual(st_dn, 200)
            self.assertTrue(r_dn["ok"])
            self.assertTrue(r_dn["removed"])
            remaining = [n["text"] for n in (r_dn["memory"]["notes"] or [])]
            self.assertEqual(remaining, ["Lui Mihai îi place cafeaua"])
        finally:
            if app is not None:
                app.stop()
            if intentd is not None:
                intentd.stop()
            for p in procs:
                try:
                    p.terminate()
                    p.wait(timeout=3.0)
                except Exception:
                    try:
                        p.kill()
                    except Exception:
                        pass
            import shutil
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)
