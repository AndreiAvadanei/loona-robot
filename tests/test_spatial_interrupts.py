#!/usr/bin/env python3
"""How mapping and navigation react when the robot's own safety layer takes the wheels away.

Runs the real SpatialManager and NativeHalBridge against a scripted loona-hald / loona-perceptiond.
"""
from __future__ import annotations

import pathlib
import sys
import tempfile
import time
import unittest
from typing import Any, Dict, List, Tuple

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL_DIR))

from intent.native_spatial_bridge import NativeHalBridge  # noqa: E402
from loona_core.spatial.manager import SpatialManager  # noqa: E402
from loona_core.spatial.models import Pose2D  # noqa: E402

GROUND = 1


class FakeHald:
    """Answers like loona-hald; wheels turn exactly as commanded, one tick (0.1 s) per spatial_odom call."""

    def __init__(self) -> None:
        self.active = False
        self.refuse = ""
        self.foreign = 0
        self.charge = 0
        self.yaw = 0.0
        self.imu_valid = True
        self.v = 0.0
        self.turn = 0.0
        self.turn_seq = 0
        self.preempt_reason = ""
        self.calls: List[Tuple[str, Any]] = []

    def _base(self) -> Dict[str, Any]:
        return {
            "ok": True, "battery_pct": 80, "charge_type": self.charge, "waist_deg": 30.0, "imu_yaw_deg": self.yaw,
            "imu_valid": self.imu_valid, "foreign_moves": self.foreign, "mode_id": 1000 if self.active else GROUND,
        }

    def spatial_acquire(self, **_kw: Any) -> Dict[str, Any]:
        self.calls.append(("acquire", None))
        if self.refuse:
            return {"ok": False, "err": self.refuse}
        self.active, self.preempt_reason = True, ""
        return self._base()

    def spatial_release(self, return_mode: int = 0) -> Dict[str, Any]:
        self.calls.append(("release", return_mode))
        self.active, self.v = False, 0.0
        return self._base()

    def spatial_drive(self, v_mps: float, w_radps: float, *_a: Any, **_kw: Any) -> Dict[str, Any]:
        self.calls.append(("drive", (v_mps, w_radps)))
        if self.active:
            self.v = v_mps
        return {"ok": self.active, "active": self.active}

    def spatial_turn(self, angle_deg: float) -> Dict[str, Any]:
        self.calls.append(("turn", angle_deg))
        self.turn_seq += 1
        self.turn = angle_deg
        return {"ok": True, "turn_seq": self.turn_seq}

    def spatial_odom(self) -> Dict[str, Any]:
        turned, self.turn = self.turn, 0.0
        self.yaw += turned
        return dict(
            self._base(), active=self.active, preempt_reason=self.preempt_reason, ds_m=self.v * 0.1,
            imu_dtheta_rad=turned * 3.141592653589793 / 180.0, turn_seq=self.turn_seq, turn_done=True,
            turn_actual_deg=turned, turn_enc_arc_m=0.0, wheel_l_mps=self.v, wheel_r_mps=self.v, posture=0,
        )

    def take_wheels(self, bridge: NativeHalBridge, reason: str) -> None:
        self.active, self.v, self.preempt_reason = False, 0.0, reason
        bridge.on_hald_event({"event": "spatial_preempt", "reason": reason})

    def count(self, name: str) -> int:
        return sum(1 for c, _ in self.calls if c == name)


class FakePerception:
    """A wall 1.2 m away wherever the robot looks."""

    def __init__(self) -> None:
        self.sc = 0
        self.blind = 0  # that many next readings are missing

    def get_tof(self) -> Dict[str, Any]:
        if self.blind > 0:
            self.blind -= 1
            return {"ok": True, "valid": False, "d": [0] * 64, "s": [0] * 64, "sc": 0, "ts_ms": int(time.time() * 1000)}
        self.sc += 1
        rows = [[0] * 8] * 2 + [[1200] * 8] * 4 + [[450] * 8] * 2
        return {
            "ok": True, "valid": True, "d": [d for row in rows for d in row], "s": [5 if d else 0 for row in rows for d in row],
            "sc": self.sc % 256, "age_ms": 10, "ts_ms": int(time.time() * 1000),
        }


class InterruptCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.hald = FakeHald()
        self.eyes = FakePerception()
        self.m = self.manager()
        self.br: Any = self.m.bridge

    def manager(self) -> SpatialManager:
        return SpatialManager(
            state_dir=pathlib.Path(self.tmp.name), auto_load_latest=True,
            live_bridge_factory=lambda calib: NativeHalBridge(
                self.hald, self.eyes, calibration=calib, enable_camera_vision=False
            ),
        )

    def steps(self, n: int = 1) -> None:
        for _ in range(n):
            self.m.step_once(0.1)

    def end_pause(self) -> None:
        assert self.m._paused is not None
        self.m._paused["until"] = 0.0
        self.steps()

    def kinds(self) -> List[str]:
        return [e["kind"] for e in self.m.events]


class TestShortInterruptions(InterruptCase):
    def test_touch_pauses_mapping_and_goes_on_by_itself(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.steps(3)
        keyframes = len(self.m.slam.keyframes)
        self.hald.take_wheels(self.br, "touch")
        self.steps(3)
        s = self.m.get_summary()
        self.assertEqual((s["mode"], s["paused"]["reason"]), ("learning_auto", "touch"))
        self.assertGreater(s["paused"]["resume_in_s"], 3.0)
        self.assertEqual(self.hald.count("acquire"), 1, "nothing may take the wheels back during the pause")
        self.assertGreaterEqual(len(self.m.slam.keyframes), keyframes)
        self.end_pause()
        self.assertEqual((self.m.mode, self.m._paused, self.hald.active), ("learning_auto", None, True))
        self.assertTrue(self.m._pose_trusted)

    def test_more_petting_makes_the_pause_longer(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.hald.take_wheels(self.br, "touch")
        self.steps()
        self.m._paused["until"] = time.time() + 0.05
        self.br.on_hald_event({"event": "sensor_event", "code": 12004})
        self.steps()
        self.assertGreater(self.m._paused["until"], time.time() + 3.0)
        self.assertEqual(self.kinds().count("pause"), 1)

    def test_a_busy_robot_resumes_later_and_gives_up_in_the_end(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.m.resume_guard = lambda: False
        self.hald.take_wheels(self.br, "touch")
        self.steps()
        self.end_pause()
        self.assertIsNotNone(self.m._paused)
        self.assertEqual(self.hald.count("acquire"), 1)
        self.m._paused["give_up"] = 0.0
        self.end_pause()
        self.assertEqual((self.m.mode, self.m._paused), ("idle", None))
        self.assertIn("interrupted", self.kinds())

    def test_edge_is_remembered_backed_away_from_and_not_retried_forever(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.steps(2)
        for i in range(3):
            self.hald.take_wheels(self.br, "edge_cliff")
            self.steps()
            p = self.m.slam.pose
            ahead = p.compose(Pose2D(0.32, 0.0, 0.0))
            self.assertIn(self.m.slam.grid_2d.world_to_grid(ahead.x, ahead.y), self.m.slam.grid_2d.occ_cells)
            self.end_pause()
            self.assertEqual(self.m.mode, "learning_auto", f"edge {i + 1}")
            self.assertTrue(self.m._escape_ticks > 0 or self.m._escape_turning_phase)
            self.assertLess(self.hald.v, -0.10, "reverse escape must drive immediately on resume without a 1-tick stall")
            self.steps()
            self.assertFalse(self.m._last_mapping_now, "SLAM mapping/loop-closure must stay suppressed during cliff escape")
        self.hald.take_wheels(self.br, "edge_cliff")
        self.steps()
        self.assertEqual(self.m.mode, "idle")
        self.assertEqual(self.hald.calls[-1], ("release", GROUND))


class TestFinalInterruptions(InterruptCase):
    def test_lifting_stops_forgets_the_position_and_frees_the_robot(self) -> None:
        for reason in ("pick_up", "fall", "posture_2"):
            with self.subTest(reason):
                self.m.start_learning(auto_explore=True)
                self.steps(2)
                self.hald.take_wheels(self.br, reason)
                self.steps()
                self.assertEqual(self.m.mode, "idle")
                self.assertFalse(self.m._pose_trusted)
                self.assertEqual(self.hald.calls[-1], ("release", GROUND))

    def test_i_have_not_moved_her_counts_only_while_she_knows_it_too(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.steps(8)
        self.m.stop_all()
        self.assertFalse(self.m.start_learning(auto_explore=True, additive=True, trusted_pose=True)["relocalizing"])
        self.steps(2)
        self.hald.take_wheels(self.br, "pick_up")
        self.steps()
        # The page still says "continue from here", but somebody carried her in the meantime
        self.assertTrue(self.m.start_learning(auto_explore=True, additive=True, trusted_pose=True)["relocalizing"])

    def test_a_map_just_opened_is_not_a_known_position(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.steps(8)
        map_id = self.m.save_map("Home")["map_id"]
        self.m.stop_all()
        self.m.load_map(map_id)
        self.assertTrue(self.m.start_learning(auto_explore=False, additive=True, trusted_pose=True)["relocalizing"])

    def test_lifted_during_the_pause_after_a_touch(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.steps(2)
        self.hald.take_wheels(self.br, "touch")
        self.steps()
        self.br.on_hald_event({"event": "sensor_event", "code": 10002})
        self.steps()
        self.assertEqual((self.m.mode, self.m._pose_trusted), ("idle", False))
        self.assertEqual(self.hald.count("acquire"), 1, "it must not drive or turn while somebody holds it")

    def test_name_called_stop_button_and_charging(self) -> None:
        for reason, told in (("kws_wakeup", True), ("line_charge", True), ("stop_cmd", False), ("mode_changed", False)):
            with self.subTest(reason):
                self.m.events.clear()
                self.m.start_learning(auto_explore=True)
                self.hald.take_wheels(self.br, reason)
                self.steps()
                self.assertEqual(self.m.mode, "idle")
                self.assertEqual("interrupted" in self.kinds(), told)
                for e in self.m.events:
                    self.assertTrue(e.get("message_en"), e)

    def test_an_edge_right_at_the_start_is_not_lost(self) -> None:
        """The idle look waits for the lock while mapping starts; it must not swallow what happens meanwhile."""
        self.m.start_learning(auto_explore=True)
        self.hald.take_wheels(self.br, "edge_cliff")
        self.m._idle_tick()
        self.steps()
        self.assertIsNotNone(self.m._paused, "the edge must pause the run, so that the wheels are taken back")

    def test_name_called_during_the_pause(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.hald.take_wheels(self.br, "touch")
        self.steps()
        self.m.interrupted("kws_wakeup")
        self.assertEqual((self.m.mode, self.m._paused), ("idle", None))


class TestRecording(InterruptCase):
    def test_a_recording_started_with_mapping_ends_with_it(self) -> None:
        self.m.start_recording("auto", with_mapping=True)
        self.steps(2)
        self.assertTrue(self.m.recorder.active, "it starts a moment before the mapping does")
        self.m.start_learning(auto_explore=True)
        self.steps(2)
        self.hald.take_wheels(self.br, "touch")
        self.steps()
        self.m._rec_idle_since -= 60.0
        self.steps()
        self.assertTrue(self.m.recorder.active, "a short pause is still mapping")
        self.m.stop_all()
        self.steps()
        self.assertTrue(self.m.recorder.active)
        self.m._rec_idle_since -= 5.0
        self.m._idle_tick()  # standing still, the control loop runs this instead of full steps
        self.assertFalse(self.m.recorder.active)

    def test_a_recording_started_by_hand_goes_on(self) -> None:
        self.m.start_recording("by hand")
        self.m._rec_idle_since -= 600.0
        self.steps(2)
        self.assertTrue(self.m.recorder.active)
        self.m.stop_recording()


class TestWhoOwnsTheWheels(InterruptCase):
    def test_starting_up_and_loading_a_map_leave_the_robot_alone(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.steps(3)
        map_id = self.m.save_map("Home")["map_id"]
        self.m.stop_all()
        self.hald.calls.clear()
        self.m = self.manager()
        self.m.load_map(map_id)
        self.steps(3)
        self.assertEqual([c for c, _ in self.hald.calls if c != "odom"], [])

    def test_a_command_in_flight_does_not_take_the_wheels_back(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.hald.take_wheels(self.br, "edge_cliff")
        self.br.set_velocity(0.2, 0.0)
        self.assertFalse(self.br.request_imu_turn(45.0))
        self.assertEqual((self.hald.count("acquire"), self.hald.active), (1, False))

    def test_a_dance_makes_the_position_unknown(self) -> None:
        self.m.start_learning(auto_explore=True)
        self.steps(3)
        self.m.stop_all()
        self.assertTrue(self.m._pose_trusted)
        self.hald.foreign += 1
        res = self.m.navigate_to_xy(0.3, 0.0)
        self.assertTrue(res.get("relocalizing"), res)
        self.assertFalse(self.m._pose_trusted)

    def test_refused_wheels_are_explained_in_both_languages(self) -> None:
        self.hald.refuse = "charging_on_dock"
        res = self.m.start_learning(auto_explore=True)
        self.assertFalse(res["ok"])
        self.assertIn("charging", res["error_en"])
        self.assertIn("încărcat", res["error"])
        self.assertEqual(self.m.mode, "idle")

    def test_cable_is_not_the_dock(self) -> None:
        for charge, dock in ((0, False), (1, False), (2, True)):
            self.hald.charge = charge
            self.br._last_idle_poll_ts = 0.0  # an idle robot is asked only now and then
            self.br.step_physics(0.1)
            obs = self.br.read_observation()
            self.assertEqual((obs.is_charging, obs.on_dock), (charge > 0, dock))

    def test_a_missing_reading_is_not_a_wall(self) -> None:
        """The sensor skips a reading about twice a second; every one of them used to end in backing off and turning away."""
        self.m.start_learning(auto_explore=True)
        for _ in range(400):
            self.steps()
            if self.hald.v > 0:
                break
        self.assertGreater(self.hald.v, 0, "she drives")
        for missing in (1, 2):
            path = list(self.m.active_path)
            self.eyes.blind = missing
            self.steps(missing)
            self.assertGreater(self.hald.v, 0, "still driving")
            self.assertEqual((self.m._escape_ticks, self.m.active_path), (0, path))
            self.steps()
        self.eyes.blind = 3
        self.steps(3)
        self.assertEqual(self.hald.v, 0, "really blind: stand still")

    def test_no_walls_are_drawn_without_the_gyro(self) -> None:
        self.br.acquire_control()
        self.br.step_physics(0.1)
        self.assertTrue(self.br.read_observation().tof.valid)
        self.hald.imu_valid = False
        self.br.step_physics(0.1)
        obs = self.br.read_observation()
        self.assertEqual((obs.tof.valid, obs.tof_source), (False, "imu_lost"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
