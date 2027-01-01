#!/usr/bin/env python3
"""Offline unit, kinematics & material.db safety verification for Natural Pet Object Curiosity."""
from __future__ import annotations

import math
import os
import pathlib
import re
import sqlite3
import sys
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
ROOTFS = pathlib.Path(os.environ.get("LOONA_ROOTFS", HAL_DIR.parent / "system" / "rootfs"))
if str(HAL_DIR) not in sys.path:
    sys.path.insert(0, str(HAL_DIR))

from intent.object_curiosity import (  # noqa: E402
    FLOOR_HAZARD_CLASSES,
    IGNORED_CLASSES,
    OBJECT_PROFILES,
    VALID_VOICE_MODES,
    ObjectCuriosityConfig,
    ObjectCuriosityEngine,
    YoloWorkerClient,
    describe_detections,
    enrich_detections,
    estimate_object_distance_mm,
    normalize_voice_mode,
    tof_front_clearance_mm,
)
from intent.proactive_loop import (  # noqa: E402
    EV_EDGE_CLIFF,
    EV_MINI_OBSTACLE,
    EV_PICK_UP,
    EV_TOUCH,
    ProactiveArbitrator,
    ProactiveConfig,
)
from intent.intent_mapper import MODE_CHARGE_FG, MODE_FACE, MODE_GROUND, MODE_SLEEP  # noqa: E402
from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from loona_core import extra_acts  # noqa: E402


from tests.rootfs_paths import find_material_db  # noqa: E402

MATERIAL_DB = find_material_db(ROOTFS)


class TestMaterialDbDirectStateSafety(unittest.TestCase):
    def test_all_direct_states_verified_safe_no_mode4_listening_flash(self):
        if not MATERIAL_DB.exists():
            self.skipTest("the robot's rootfs is not here")
        conn = sqlite3.connect(str(MATERIAL_DB))
        cur = conn.cursor()
        valid_stances = {"curious", "playful", "startled", "affection", "sleepy"}
        forbidden_ev = {40012, 40013, 40014, 40030, 40032, 41005, 41006, 44004, 47013}
        checked_states = set()
        for label, prof in OBJECT_PROFILES.items():
            self.assertGreater(len(prof.reactions), 0, f"{label} has no reactions")
            for intent_name, direct_st, ev_code, quip, stance in prof.reactions:
                self.assertIn(stance, valid_stances, f"{label}/{intent_name} bad stance {stance}")
                self.assertNotIn(ev_code, forbidden_ev, f"{label}/{intent_name} uses forbidden code {ev_code}")
                self.assertTrue(quip.strip(), f"{label}/{intent_name} missing Romanian quip")
                self.assertLessEqual(len(quip.split()), 9, f"{label}/{intent_name} quip too verbose: {quip}")
                if direct_st == 0:  # one of our own performances
                    self.assertEqual(extra_acts.EVENTS.get(intent_name), ev_code, label)
                    self.assertTrue(extra_acts.STATES[intent_name], label)
                    continue
                if direct_st in checked_states:
                    continue
                checked_states.add(direct_st)
                row = cur.execute(
                    "SELECT state_id, mode_id, state_describe FROM state WHERE state_id=?",
                    (direct_st,),
                ).fetchone()
                self.assertIsNotNone(row, f"Direct state {direct_st} ({intent_name}) missing in material.db!")
                # MUST be Mode 1 (pure animal) or Mode 2 (expressive) — NEVER Mode 4 listening / Sleep / Quiet!
                self.assertIn(
                    row[1],
                    (1, 2),
                    f"Direct state {direct_st} ({intent_name}) has disallowed mode_id={row[1]}!",
                )
                ex_st = cur.execute(
                    "SELECT end_state_id FROM rsp_state WHERE state_id=? AND event_code=99999",
                    (direct_st,),
                ).fetchall()
                ex_m = cur.execute(
                    "SELECT end_mode_id FROM rsp_mode WHERE state_id=? AND event_code=99999",
                    (direct_st,),
                ).fetchall()
                self.assertTrue(
                    ex_st or ex_m,
                    f"Direct state {direct_st} ({intent_name}) has no 99999 clean exit!",
                )
        conn.close()
        self.assertGreaterEqual(len(OBJECT_PROFILES), 60)
        self.assertGreaterEqual(len(checked_states), 40)

    def test_the_page_says_how_many_kinds_she_reacts_to(self):
        page = (HAL_DIR / "web" / "static" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r">Reacts to (\d+) kinds of things", page), [str(len(OBJECT_PROFILES))])


class TestTofAndKinematics(unittest.TestCase):
    def test_estimate_object_distance_clearance_and_step_modes(self):
        dists = [900] * 64
        stats = [5] * 64
        snap = {"valid": True, "distances_mm": dists, "statuses": stats}
        self.assertEqual(estimate_object_distance_mm(snap, cx=0.5, cy=0.5), 900)
        self.assertEqual(tof_front_clearance_mm(snap), 900)

        # Curious object at 900 mm with wide clear ToF -> gentle creep!
        eng = ObjectCuriosityEngine(ObjectCuriosityConfig(seed=5, voice_mode="animal"))
        dec = eng.ingest_scan(
            {
                "ok": True,
                "infer_ms": 500.0,
                "luma": 110.0,
                "edge": 18.0,
                "dark": False,
                "blur": False,
                "detections": [{"label": "potted plant", "conf": 0.85, "cx": 0.25, "cy": 0.30, "area": 0.08}],
            },
            tof_snap=snap,
            now_mono=100.0,
        )
        self.assertIsNotNone(dec)
        assert dec is not None
        self.assertLess(dec.turn_err, -0.20)
        self.assertGreaterEqual(dec.look_waist, 340)
        self.assertLessEqual(dec.look_waist, 500)
        if dec.stance in ("curious", "playful"):
            self.assertEqual(dec.step_mode, "creep")
        elif dec.stance == "startled":
            self.assertEqual(dec.step_mode, "recoil")

        # Close obstacle at 300 mm -> NEVER creeps forward!
        close_snap = {"valid": True, "distances_mm": [300] * 64, "statuses": [5] * 64}
        self.assertEqual(ObjectCuriosityEngine._compute_step_mode("curious", 300, 300), "none")
        self.assertEqual(ObjectCuriosityEngine._compute_step_mode("startled", 450, 450), "recoil")
        self.assertEqual(ObjectCuriosityEngine._compute_step_mode("curious", 900, 350), "none")
        self.assertEqual(ObjectCuriosityEngine._compute_step_mode("curious", 900, 700), "creep")
        self.assertEqual(estimate_object_distance_mm(close_snap, 0.5, 0.5), 300)

    def test_distance_comes_from_the_tof_column_that_looks_at_the_object(self):
        # Every column at its own distance: 1000 mm on the left .. 1700 mm on the right
        snap = {"valid": True, "distances_mm": [1000 + 100 * c for _ in range(8) for c in range(8)], "statuses": [5] * 64}
        # Object 15 deg to the right: tan(15)/tan(22.5) = 65% of the way from the middle to the edge -> column 6
        cx = 0.5 + 0.5 * math.tan(math.radians(15)) / math.tan(math.radians(77.3 / 2))
        self.assertEqual(estimate_object_distance_mm(snap, cx), 1500)
        self.assertEqual(estimate_object_distance_mm(snap, 1.0 - cx), 1000)
        # Beyond 22.5 deg the ToF sees nothing: no distance instead of the distance of something else
        for side in (0.05, 0.20, 0.80, 0.95):
            self.assertIsNone(estimate_object_distance_mm(snap, side), side)


class TestDescription(unittest.TestCase):
    def test_sentence(self):
        raw = [
            {"label": "person", "conf": 0.9, "cx": 0.1, "cy": 0.5, "area": 0.3},
            {"label": "person", "conf": 0.8, "cx": 0.9, "cy": 0.5, "area": 0.2},
            {"label": "tv", "conf": 0.9, "cx": 0.5, "cy": 0.5, "area": 0.1},
            {"label": "orange", "conf": 0.9, "cx": 0.05, "cy": 0.5, "area": 0.05},
            {"label": "toothbrush", "conf": 0.45, "cx": 0.05, "cy": 0.5, "area": 0.04},  # below what this class needs
        ]
        dets = enrich_detections(raw, {"valid": True, "distances_mm": [700] * 64, "statuses": [5] * 64})
        self.assertEqual(describe_detections(dets), "2 persoane, televizorul, cam la 70 de centimetri, și o portocală")
        self.assertEqual(describe_detections(dets, "en"), "2 people, a TV, about 70 centimeters away, and an orange")
        self.assertEqual(describe_detections(dets[:1]), "o persoană")
        self.assertEqual(describe_detections([]), "")


FAKE_WORKER = """#!{python}
import json, sys
print(json.dumps({{"ready": True, "input_w": 416, "input_h": 416}}), flush=True)
for line in sys.stdin:
    if json.loads(line).get("cmd") == "quit":
        break
    print(json.dumps({{"ok": True, "luma": 120, "edge": 20, "detections": [
        {{"label": "cup", "conf": 0.9, "cx": 0.5, "cy": 0.5, "w": 0.2, "h": 0.5, "area": 0.1}}]}}), flush=True)
"""


class TestDaemonScans(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = pathlib.Path(tmp.name)
        worker, model = root / "yolo_worker", root / "m.onnx"
        worker.write_text(FAKE_WORKER.format(python=sys.executable), encoding="utf-8")
        worker.chmod(0o755)
        model.touch()
        self.d = d = self._daemon(yolo_worker_bin=str(worker), yolo_model_path=str(model))
        self.addCleanup(d._yolo_worker.close)
        self.st = SimpleNamespace(
            mode_id=MODE_GROUND, state_id=111, battery_pct=80, charge_type=0, posture=0,
            tts_playing=False, capturing=False, reconnects=0,
        )
        d._hald = mock.MagicMock()
        d._hald.state_snapshot.side_effect = lambda: self.st
        d._perc = mock.MagicMock()
        d._perc.get_tof.return_value = None
        d._perc.capture_snapshot.side_effect = self._snap
        self.react = mock.patch.object(d, "_execute_object_reaction", return_value={"ok": True}).start()
        self.addCleanup(mock.patch.stopall)

    def _snap(self, path, quality=80):
        self.addCleanup(pathlib.Path(path).unlink, missing_ok=True)
        pathlib.Path(path).write_bytes(b"jpg")
        return {"ok": True, "path": path}

    def _daemon(self, **kw):
        r = self.root
        return LoonaIntentDaemon(
            hald_socket=str(r / "h.sock"), perc_socket=str(r / "p.sock"), ctl_socket=str(r / "i.sock"),
            state_dir=str(r / "state"), log_dir=str(r / "logs"), mock_providers=True, **kw,
        )

    def _scan(self):
        return self.d._dispatch_ctl_rpc('{"id": 1, "cmd": "objects_scan", "react": true, "force": true}')

    def test_long_silence_does_not_restart_yolo_at_every_tick(self):
        d = self.d
        d._last_stt_mono = d._last_tts_mono = time.monotonic() - 3600.0
        d._obj_curiosity.cfg.scan_interval_sec = 0.0
        pids = []

        def tick(timeout=None):
            pids.append(d._yolo_worker._proc.pid if d._yolo_worker._proc else 0)
            return len(pids) > 4

        with mock.patch.object(d._stop_ev, "wait", tick), mock.patch.object(d, "run_proactive_tick"):
            d._proactive_loop()
        self.assertEqual(d._obj_curiosity.snapshot()["scans_count"], 4)
        self.assertEqual(len(set(pids[1:])), 1, f"yolo_worker was restarted: {pids}")

        # Not used for a while: it goes; and memory pressure takes it at once
        d._yolo_worker._last_used_mono -= 301.0
        self.assertIn("yolo", d.unload_idle_models(reason="idle_10m", yolo_idle_sec=300.0)["unloaded"])
        d._yolo_worker.detect("x.jpg")
        self.assertIn("yolo", d.unload_idle_models(reason="oom")["unloaded"])

    def test_scan_now_looks_but_does_not_move_when_it_is_not_safe(self):
        for change in ({"charge_type": 2, "mode_id": MODE_CHARGE_FG}, {"posture": 3}, {"tts_playing": True}):
            before = dict(vars(self.st))
            vars(self.st).update(change)
            rep = self._scan()
            self.assertEqual((rep["looked"], rep["reacted"]), (True, False), change)
            self.assertEqual(rep["objects"]["last_detections"][0]["label"], "cup")
            vars(self.st).update(before)
        self.react.assert_not_called()
        self.assertTrue(self._scan()["reacted"])
        self.react.assert_called_once()
        # Camera asleep: say so instead of showing what was seen before
        self.d._perc.capture_snapshot.side_effect = lambda **kw: {"ok": False, "err": "camera_suspended"}
        rep = self._scan()
        self.assertEqual((rep["looked"], rep["reacted"]), (False, False))

    def test_boxes_are_shared_and_leave_curiosity_alone(self):
        boxes = [self.d._dispatch_ctl_rpc('{"id": 1, "cmd": "objects_boxes"}') for _ in range(3)]
        self.assertEqual(self.d._perc.capture_snapshot.call_count, 1)
        self.assertTrue(all(b["ok"] for b in boxes))
        box = boxes[-1]["detections"][0]
        self.assertEqual((box["label"], box["w"], box["h"]), ("cup", 0.2, 0.5))
        self.assertEqual(self.d._obj_curiosity.snapshot()["scans_count"], 0)
        self.react.assert_not_called()
        # Watching on the charger does not start the program again at every tick
        self.st.charge_type = 2
        pid = self.d._yolo_worker._proc.pid
        self.d.run_object_curiosity_tick()
        self.assertEqual(self.d._yolo_worker._proc.pid, pid)

    def test_offline_she_says_what_she_sees_without_the_cloud(self):
        d = self.d
        d._perc.get_tof.return_value = {"valid": True, "distances_mm": [1100] * 64, "statuses": [5] * 64}
        d.set_offline_mode(True)
        with mock.patch.object(d, "mock_providers", False), mock.patch("urllib.request.urlopen") as net:
            rep = d.look_with_camera(speak=False, save_gallery=False)
            self.assertEqual((rep["ok"], rep["reply"]), (True, "Văd o cană, cam la 1,1 metri."))
            with d._replying_in("en"):
                self.assertEqual(d.look_with_camera(speak=False, save_gallery=False)["reply"], "I see a cup, about 1.1 meters away.")
            net.assert_not_called()

    def test_when_the_cloud_fails_she_still_looks_herself(self):
        with mock.patch.object(self.d, "_complete_chat_with_fallback", side_effect=OSError("down")):
            self.assertEqual(self.d.look_with_camera(speak=False, save_gallery=False)["reply"], "Văd o cană.")
            self.d._yolo_worker.model_path = "/nowhere"
            self.assertIn("nu am putut analiza", self.d.look_with_camera(speak=False, save_gallery=False)["reply"])

    def test_furniture_commands_by_voice(self):
        d = self.d
        d._spatial = mock.MagicMock(mode="idle")
        d._spatial.chat_try_handle.side_effect = lambda text, lang: {"handled": True, "lang": lang}
        d._spatial.get_summary.return_value = {}
        ask = lambda text: d._try_handle_spatial_utterance(text, text)
        d._spatial.furniture.return_value = []
        self.assertEqual(ask("Du-te la canapea!")["lang"], "ro")
        self.assertEqual(ask("Where is the bed?")["lang"], "en")
        self.assertIsNone(ask("Vino la masă!"))  # dinner is ready
        d._spatial.furniture.return_value = [{"label": "dining table"}]
        self.assertIsNotNone(ask("Vino la masă!"))

    def test_an_unforced_scan_still_waits_for_a_safe_moment(self):
        self.st.charge_type = 2
        self.assertIsNone(self.d.run_object_curiosity_tick(force=False))
        self.d._perc.capture_snapshot.assert_not_called()

    def test_scan_settings_survive_a_restart(self):
        self.d._dispatch_ctl_rpc('{"id": 1, "cmd": "objects_config", "scan_interval_sec": 12, "min_conf": 0.55}')
        cfg = self._daemon()._obj_curiosity.cfg
        self.assertEqual((cfg.scan_interval_sec, cfg.min_conf), (12.0, 0.55))


class TestObjectCuriosityEngine(unittest.TestCase):
    def _scan(self, dets, dark=False, blur=False, luma=120.0, edge=20.0):
        return {
            "ok": True,
            "infer_ms": 510.0,
            "total_ms": 530.0,
            "luma": luma,
            "edge": edge,
            "dark": dark,
            "blur": blur,
            "detections": dets,
        }

    def test_ignores_person_dark_blur_and_full_frame_boxes(self):
        eng = ObjectCuriosityEngine(ObjectCuriosityConfig(seed=7))
        self.assertIsNone(
            eng.ingest_scan(
                self._scan([{"label": "person", "conf": 0.95, "cx": 0.5, "cy": 0.5, "area": 0.35}]),
                now_mono=100.0,
            )
        )
        self.assertIn("person", IGNORED_CLASSES)

        self.assertIsNone(
            eng.ingest_scan(
                self._scan([{"label": "cup", "conf": 0.90, "cx": 0.5, "cy": 0.5, "area": 0.1}], dark=True, luma=10.0),
                now_mono=105.0,
            )
        )
        self.assertTrue(eng.snapshot()["last_dark"])

        self.assertIsNone(
            eng.ingest_scan(
                self._scan([{"label": "cup", "conf": 0.90, "cx": 0.5, "cy": 0.5, "area": 0.1}], blur=True, edge=1.2),
                now_mono=110.0,
            )
        )
        self.assertTrue(eng.snapshot()["last_blur"])

        # Full-frame close-up blur (area=0.92 > max_area=0.85) must be ignored
        self.assertIsNone(
            eng.ingest_scan(
                self._scan([{"label": "couch", "conf": 0.90, "cx": 0.5, "cy": 0.5, "area": 0.92}]),
                now_mono=115.0,
            )
        )

    def test_strict_confirm_classes_require_two_frames_even_at_high_conf(self):
        eng = ObjectCuriosityEngine(ObjectCuriosityConfig(seed=3, voice_mode="animal"))
        # Scissors is strict_confirm=True -> MUST NOT trigger on a single glitch frame even at 0.88!
        d1 = eng.ingest_scan(
            self._scan([{"label": "scissors", "conf": 0.88, "cx": 0.5, "cy": 0.5, "area": 0.08}]),
            now_mono=100.0,
        )
        self.assertIsNone(d1)
        # Confirmed on second consecutive frame -> now triggers!
        d2 = eng.ingest_scan(
            self._scan([{"label": "scissors", "conf": 0.82, "cx": 0.5, "cy": 0.5, "area": 0.08}]),
            now_mono=104.0,
        )
        self.assertIsNotNone(d2)
        assert d2 is not None
        self.assertEqual(d2.label, "scissors")
        self.assertEqual(d2.stance, "startled")

    def test_priority_and_voice_modes_animal_rare_chatty(self):
        self.assertEqual(VALID_VOICE_MODES, ("animal", "rare", "chatty"))
        self.assertEqual(normalize_voice_mode(False), "animal")
        self.assertEqual(normalize_voice_mode(True), "rare")
        self.assertEqual(normalize_voice_mode("chatty"), "chatty")

        # "animal" mode -> NEVER speaks
        eng_a = ObjectCuriosityEngine(ObjectCuriosityConfig(voice_mode="animal", seed=1))
        dec_a = eng_a.ingest_scan(
            self._scan([{"label": "broccoli", "conf": 0.85, "cx": 0.5, "cy": 0.5, "area": 0.08}]),
            now_mono=100.0,
        )
        self.assertIsNotNone(dec_a)
        assert dec_a is not None
        self.assertEqual(dec_a.quip_ro, "")

        # "rare" mode -> NEVER speaks to priority 1 background furniture (chair) even when prob=1.0!
        eng_r = ObjectCuriosityEngine(
            ObjectCuriosityConfig(voice_mode="rare", voice_rare_prob=1.0, reaction_interval_sec=20.0, seed=1)
        )
        dec_ch = eng_r.ingest_scan(
            self._scan([{"label": "chair", "conf": 0.88, "cx": 0.5, "cy": 0.5, "area": 0.20}]),
            now_mono=100.0,
        )
        self.assertIsNotNone(dec_ch)
        assert dec_ch is not None
        self.assertEqual(dec_ch.label, "chair")
        self.assertEqual(dec_ch.quip_ro, "")

        # High-priority cup speaks once in rare mode, then obeys 180s voice cooldown!
        dec_cup = eng_r.ingest_scan(
            self._scan([{"label": "cup", "conf": 0.88, "cx": 0.25, "cy": 0.5, "area": 0.06}]),
            now_mono=125.0,
        )
        self.assertIsNotNone(dec_cup)
        assert dec_cup is not None
        self.assertTrue(dec_cup.quip_ro)

        dec_cat = eng_r.ingest_scan(
            self._scan([{"label": "cat", "conf": 0.90, "cx": 0.5, "cy": 0.5, "area": 0.12}]),
            now_mono=155.0,  # within 180s voice_cooldown_sec -> pure animal reaction, no speech!
        )
        self.assertIsNotNone(dec_cat)
        assert dec_cat is not None
        self.assertEqual(dec_cat.quip_ro, "")


class TestSafetyAndIdleStateGates(unittest.TestCase):
    def test_proactive_safety_and_idle_state_gates(self):
        arb = ProactiveArbitrator(ProactiveConfig(safety_cooldown_sec=15.0))
        ok, _ = arb.is_safe_for_object_curiosity(
            mode_id=MODE_GROUND, state_id=111, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertTrue(ok)

        # Must NOT interrupt active petting (161) or self-play (142) in GROUND mode!
        ok, why = arb.is_safe_for_object_curiosity(
            mode_id=MODE_GROUND, state_id=161, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertFalse(ok)
        self.assertEqual(why, "ground_busy_state_161")

        # Must NOT interrupt active petting/greeting (241) in FACE mode!
        ok, why = arb.is_safe_for_object_curiosity(
            mode_id=MODE_FACE, state_id=241, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertFalse(ok)
        self.assertEqual(why, "face_busy_state_241")

        # Idle FACE state 211 is allowed
        ok, _ = arb.is_safe_for_object_curiosity(
            mode_id=MODE_FACE, state_id=211, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertTrue(ok)

        # Charging / Sleep / Pickup / Touch all block strictly
        for kwargs in (
            dict(mode_id=MODE_GROUND, state_id=111, battery_pct=80, charge_type=1),
            dict(mode_id=MODE_GROUND, state_id=111, battery_pct=19, charge_type=0),
            dict(mode_id=MODE_SLEEP, state_id=0, battery_pct=80, charge_type=0),
            dict(mode_id=MODE_GROUND, state_id=111, battery_pct=80, charge_type=0, posture=3),
        ):
            ok, _ = arb.is_safe_for_object_curiosity(
                busy=False, tts_playing=False, capturing=False, **kwargs
            )
            self.assertFalse(ok)

        arb.on_hald_event({"event": "sensor_event", "code": EV_TOUCH, "mode_id": MODE_FACE})
        ok, why = arb.is_safe_for_object_curiosity(
            mode_id=MODE_GROUND, state_id=111, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertFalse(ok)
        self.assertEqual(why, "safety_cooldown")

        arb.on_hald_event({"event": "sensor_event", "code": EV_PICK_UP, "mode_id": MODE_GROUND})
        ok, _ = arb.is_safe_for_object_curiosity(
            mode_id=MODE_FACE, state_id=211, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertFalse(ok)

    def test_mini_obstacle_does_not_poison_object_curiosity_and_1110_is_idle(self):
        arb = ProactiveArbitrator(ProactiveConfig(safety_cooldown_sec=15.0))
        # State 1110 (ground idle 10) is valid idle
        ok, _ = arb.is_safe_for_object_curiosity(
            mode_id=MODE_GROUND, state_id=1110, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertTrue(ok)

        # EV_MINI_OBSTACLE must NOT trigger 15s safety_cooldown for floor object inspection
        arb.on_hald_event({"event": "sensor_event", "code": EV_MINI_OBSTACLE, "mode_id": MODE_GROUND, "handled": True})
        ok, why = arb.is_safe_for_object_curiosity(
            mode_id=MODE_GROUND, state_id=171, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
            obstacle_inspect=True,
        )
        self.assertTrue(ok, why)
        # Without obstacle_inspect=True, state 171 stays gated
        ok2, why2 = arb.is_safe_for_object_curiosity(
            mode_id=MODE_GROUND, state_id=171, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
            obstacle_inspect=False,
        )
        self.assertFalse(ok2)
        self.assertEqual(why2, "ground_busy_state_171")

        # Hard cliff safety MUST still block even when obstacle_inspect=True
        arb.on_hald_event({"event": "sensor_event", "code": EV_EDGE_CLIFF, "mode_id": MODE_GROUND, "handled": True})
        ok3, why3 = arb.is_safe_for_object_curiosity(
            mode_id=MODE_GROUND, state_id=171, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
            obstacle_inspect=True,
        )
        self.assertFalse(ok3)
        self.assertEqual(why3, "safety_cooldown")


class TestFloorObjectsAndLoopIntegration(unittest.TestCase):
    def test_floor_profiles_and_obstacle_triggered_single_frame(self):
        for cls_name in ("shoe", "sock", "toy", "cable", "ball", "pet_mess", "bag", "box", "pillow", "trash_can"):
            self.assertIn(cls_name, OBJECT_PROFILES)
        self.assertIn("rug", IGNORED_CLASSES)
        self.assertIn("cable", FLOOR_HAZARD_CLASSES)
        self.assertIn("pet_mess", FLOOR_HAZARD_CLASSES)

        eng = ObjectCuriosityEngine(ObjectCuriosityConfig(seed=2, voice_mode="chatty"))
        # Moderate-confidence shoe (0.45) on a single scan:
        # - regular periodic scan waits for 2-frame confirm
        d_norm = eng.ingest_scan(
            {"ok": True, "detections": [{"label": "shoe", "conf": 0.45, "cx": 0.5, "cy": 0.6, "area": 0.04}]},
            now_mono=100.0,
            obstacle_triggered=False,
        )
        self.assertIsNone(d_norm)
        # - obstacle_triggered scan on a fresh engine reacts immediately on frame 1!
        eng2 = ObjectCuriosityEngine(ObjectCuriosityConfig(seed=2, voice_mode="chatty"))
        d_obs = eng2.ingest_scan(
            {"ok": True, "detections": [{"label": "shoe", "conf": 0.45, "cx": 0.5, "cy": 0.6, "area": 0.04}]},
            now_mono=100.0,
            obstacle_triggered=True,
        )
        self.assertIsNotNone(d_obs)
        assert d_obs is not None
        self.assertEqual(d_obs.label, "shoe")
        self.assertTrue(d_obs.quip_ro)

        # Strict-confirm hazard (pet_mess) still requires 2 frames even on obstacle_triggered!
        d_pm1 = eng2.ingest_scan(
            {"ok": True, "detections": [{"label": "pet_mess", "conf": 0.70, "cx": 0.5, "cy": 0.7, "area": 0.05}]},
            now_mono=200.0,
            obstacle_triggered=True,
        )
        self.assertIsNone(d_pm1)

    def test_scene_memory_feeds_chat_and_live_voice_and_proactive_drives(self):
        eng = ObjectCuriosityEngine(ObjectCuriosityConfig(seed=1))
        eng.note_external_detections(
            [
                {"label": "shoe", "conf": 0.82, "cx": 0.5, "cy": 0.6, "area": 0.08},
                {"label": "cable", "conf": 0.77, "cx": 0.4, "cy": 0.7, "area": 0.05},
                {"label": "rug", "conf": 0.90, "cx": 0.5, "cy": 0.8, "area": 0.40},
            ],
            tof_snap={"valid": True, "distances_mm": [600] * 64, "statuses": [5] * 64},
            now_mono=500.0,
        )
        ro_ctx = eng.format_for_prompt(lang="ro", max_age_sec=90.0, now_mono=510.0)
        en_ctx = eng.format_for_prompt(lang="en", max_age_sec=90.0, now_mono=510.0)
        self.assertIn("papuc", ro_ctx)
        self.assertIn("cablu", ro_ctx)
        self.assertNotIn("covor", ro_ctx)
        self.assertIn("shoe", en_ctx)
        self.assertIn("cable", en_ctx)
        haz = eng.nearby_hazard(max_age_sec=20.0, now_mono=510.0)
        self.assertIsNotNone(haz)
        assert haz is not None
        self.assertEqual(haz["label"], "cable")

        # Low-confidence / tiny glitch hazards MUST NOT poison ProactiveArbitrator!
        arb_noise = ProactiveArbitrator(ProactiveConfig(enabled=True, min_interval_sec=0.0, safety_cooldown_sec=0.0, seed=4))
        arb_noise.observe_scene([
            {"label": "cable", "conf": 0.42, "area": 0.05},   # below 0.55 hazard conf gate
            {"label": "scissors", "conf": 0.90, "area": 0.005},  # below 0.015 min area
        ])
        self.assertEqual(arb_noise.snapshot()["scene_bias"], "")

        # ProactiveArbitrator receives visual scene bias -> turns away on floor hazard!
        arb = ProactiveArbitrator(ProactiveConfig(enabled=True, min_interval_sec=0.0, safety_cooldown_sec=0.0, seed=4))
        arb.observe_scene([{"label": "cable", "conf": 0.8, "area": 0.06}])
        dec_haz = arb.evaluate(
            mode_id=MODE_GROUND, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertIsNotNone(dec_haz)
        assert dec_haz is not None
        self.assertEqual(dec_haz.reason, "scene_hazard_avoid:cable")
        self.assertIn(dec_haz.intent_name, ("TurnLeft", "TurnRight", "TurnBack"))

        # Play object seen in MODE_FACE accelerates wandering off to explore after 1 trick!
        arb2 = ProactiveArbitrator(ProactiveConfig(enabled=True, min_interval_sec=0.0, safety_cooldown_sec=0.0, seed=4))
        arb2._drives.curiosity = 0.60
        arb2._unanswered_face_tricks = 1
        arb2.observe_scene([{"label": "toy", "conf": 0.85}])
        dec_roam = arb2.evaluate(
            mode_id=MODE_FACE, battery_pct=80, charge_type=0,
            busy=False, tts_playing=False, capturing=False, posture=0,
        )
        self.assertIsNotNone(dec_roam)
        assert dec_roam is not None
        self.assertEqual(dec_roam.action_kind, "roam_ground")
        self.assertEqual(dec_roam.reason, "scene_explore:toy")

    def test_yolo_worker_auto_discovers_sidecar_labels_file(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            model = root / "loona_floor_320.onnx"
            labels = root / "loona_floor_320.labels.txt"
            model.touch()
            labels.write_text("shoe\nsock\ntoy\n", encoding="utf-8")
            cli = YoloWorkerClient(worker_bin="/bin/true", model_path=str(model))
            self.assertEqual(cli._resolved_labels_path(), str(labels))
            self.assertEqual(cli.status()["labels"], "loona_floor_320.labels.txt")

    def test_daemon_injects_scene_context_into_chat_and_live_voice(self):
        with tempfile.TemporaryDirectory() as td:
            r = pathlib.Path(td)
            d = LoonaIntentDaemon(
                hald_socket=str(r / "h.sock"), perc_socket=str(r / "p.sock"), ctl_socket=str(r / "i.sock"),
                state_dir=str(r / "state"), log_dir=str(r / "logs"), mock_providers=True,
            )
            d._obj_curiosity.note_external_detections(
                [{"label": "toy", "conf": 0.88, "cx": 0.5, "cy": 0.5, "area": 0.1}],
                tof_snap={"valid": True, "distances_mm": [500] * 64, "statuses": [5] * 64},
            )
            msgs = d._build_chat_messages("Ce vezi pe jos?")
            self.assertIn("o jucărie", msgs[0]["content"])
            live_dyn = d._live_voice._build_dynamic_context()
            self.assertIn("o jucărie", live_dyn)


if __name__ == "__main__":
    unittest.main()
