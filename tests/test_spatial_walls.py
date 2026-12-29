"""Tests for mapping with walls as landmarks, the choice of method in the app and the comparison of recordings.
Run with ``python3 tests/test_spatial_walls.py``.
"""
from __future__ import annotations

import base64
import json
import math
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "tools"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import loona_hw_sim as hw  # noqa: E402
from intent.native_spatial_bridge import CAMERA_HFOV_RAD, objects_from_detections  # noqa: E402
from loona_core.spatial import replay as replay_mod  # noqa: E402
from loona_core.spatial.bridges import SimulatedLoonaBridge  # noqa: E402
from loona_core.spatial.manager import SpatialManager  # noqa: E402
from loona_core.spatial.models import Pose2D, angle_diff  # noqa: E402
from loona_core.spatial.occupancy_map import OccupancyMap2D  # noqa: E402
from loona_core.spatial.pose_guard import PoseGuard  # noqa: E402
from loona_core.spatial.spatial_chat import furniture_asked, normalize_text  # noqa: E402


def drive(seconds: float, algorithm: str = "walls", objects: bool = False, record: bool = False, seed: int = 7):
    """Map the simulated flat with the robot's own bridge; a sofa is "seen" every few seconds."""
    kept = {}

    def setup(mgr, bridge, world) -> None:
        kept["mgr"] = mgr
        kept["asked"] = []
        mgr.set_slam_options(algorithm=algorithm, objects=objects)
        if record:
            mgr.start_recording("test")
        calls = [0]

        def sightings():
            calls[0] += 1
            return [(bridge.odom_pose.copy(), [("couch", 0.8, 0.1, 0.5)])] if objects and calls[0] % 25 == 0 else []

        bridge.watch_objects = kept["asked"].append
        bridge.consume_object_sightings = sightings

    kept["metrics"] = hw.run_scenario("parquet", seconds=seconds, seed=seed, verbose=False, setup_hook=setup)
    return kept


class TestWallMaps(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.run_ = drive(70.0, objects=True, record=True)
        cls.mgr = cls.run_["mgr"]
        cls.live_pose = cls.mgr.slam.pose.copy()
        cls.sid = cls.mgr.recorder.session_id
        cls.mgr.stop_recording()

    def test_the_pose_and_the_map_stay_right(self) -> None:
        m = self.run_["metrics"]
        self.assertEqual(self.mgr.slam.algorithm, "walls")
        self.assertGreaterEqual(len(self.mgr.slam.walls.walls), 4)
        self.assertLess(m["final_pos_err_m"], 0.35)
        self.assertGreater(m["map_precision_10cm"], 0.75)

    def test_go_to_the_sofa_and_where_is_it(self) -> None:
        mgr = self.mgr
        sofas = mgr.furniture("couch")
        self.assertTrue(sofas)
        self.assertEqual(sofas, sorted(sofas, key=lambda f: f["distance_m"]))
        for f in sofas:  # she can stand there: free floor, not the sofa itself
            self.assertIn(mgr.slam.grid_2d.world_to_grid(f["x"], f["y"]), mgr.slam.grid_2d.free_cells)
        with mock.patch.object(mgr, "navigate_to_xy", return_value={"ok": True}) as go:
            for text, lang, reply in (("Du-te la canapea!", "ro", "Pornesc spre **canapea**."), ("go to the sofa", "en", "On my way to **the sofa**.")):
                res = mgr.chat_send(text, lang=lang)
                self.assertEqual((res["intent"], res["reply"]), ("navigate_landmark", reply))
                self.assertEqual(go.call_args.args, (sofas[0]["x"], sofas[0]["y"]))
            go.reset_mock()
            self.assertTrue(mgr.chat_send("Unde e canapeaua?")["reply"].startswith("Canapeaua e "))
            self.assertIn("Nu știu încă unde e patul", mgr.chat_send("du-te la pat")["reply"])
            mgr.slam.use_objects = False
            try:
                self.assertEqual(mgr.furniture("couch"), [])
            finally:
                mgr.slam.use_objects = True
            go.assert_not_called()

    def test_only_furniture_requests_are_taken_for_one(self) -> None:
        for text, want in {
            "du-te lângă frigider": ("go", "refrigerator"), "mergi spre canapeaua din sufragerie": ("go", "couch"),
            "go to the TV": ("go", "tv"), "Loona, unde e patul?": ("where", "bed"), "where's the fridge": ("where", "refrigerator"),
            "go to bed": None, "unde e telecomanda de la televizor": None, "ce e la televizor": None, "du-te în bucătărie": None,
            "hai la masă": None, "mergi la mașină": None,
        }.items():
            self.assertEqual(furniture_asked(normalize_text(text)), want, text)

    def test_a_recording_replays_to_the_same_map(self) -> None:
        folder = self.mgr.recorder.session_path(self.sid)
        live = json.loads((folder / "final_map.json").read_text(encoding="utf-8"))
        self.assertTrue(live["objects"])
        with tempfile.TemporaryDirectory() as td:
            res = replay_mod.replay(replay_mod.Recording(folder), "current", pathlib.Path(td))
        self.assertLess(res["live_vs_replay_max_xy_m"], 1e-4)
        self.assertEqual(res["keyframes"], len(live["keyframes"]))

    def test_a_saved_map_comes_back_with_its_walls_and_furniture(self) -> None:
        saved = self.mgr.save_map("walls")
        again = SpatialManager(state_dir=self.mgr.state_dir, bridge=SimulatedLoonaBridge(seed=1))
        again.set_slam_options(algorithm="classic")
        again.load_map(saved["map_id"])
        self.assertEqual(again.get_slam_options()["map_algorithm"], "walls")  # followed the way it was drawn
        before = {w.wall_id: w for w in self.mgr.slam.walls.walls}
        after = again.slam.walls.walls
        self.assertGreaterEqual(len(after), 4)  # walls seen only once or twice are not kept
        for w in after:
            self.assertLess(abs(w.d - before[w.wall_id].d) + abs(angle_diff(w.a, before[w.wall_id].a)), 1e-3)
        self.assertEqual(len(self.mgr.slam.objects.sightings), len(again.slam.objects.sightings))
        self.assertTrue(again.slam.new_map_walls is False)

    def test_an_older_map_file_stays_classic(self) -> None:
        saved = self.mgr.save_map("old")
        path = next(p for p in pathlib.Path(self.mgr.state_dir).rglob("*.json") if saved["map_id"] in p.name)
        data = json.loads(path.read_text(encoding="utf-8"))
        target = data.get("slam") if isinstance(data.get("slam"), dict) else data
        for k in ("algorithm", "walls", "wall_links", "objects"):
            self.assertIn(k, target)
            del target[k]
        path.write_text(json.dumps(data), encoding="utf-8")
        again = SpatialManager(state_dir=self.mgr.state_dir, bridge=SimulatedLoonaBridge(seed=1))
        again.set_slam_options(algorithm="walls")
        again.load_map(saved["map_id"])
        self.assertEqual(again.get_slam_options()["map_algorithm"], "classic")
        self.assertEqual(again.get_slam_options()["algorithm"], "walls")

    def test_the_camera_is_only_asked_when_switched_on(self) -> None:
        self.assertGreater(max(self.run_["asked"]), 0.0)
        off = drive(6.0, objects=False)
        self.assertEqual(max(off["asked"]), 0.0)
        self.assertFalse(off["mgr"].slam.objects.sightings)

    def test_both_methods_side_by_side(self) -> None:
        self.mgr.stop_all(release_control=False)
        self.assertEqual(self.mgr.compare_recording("../state")["reason"], "recording_not_found")
        r = self.mgr.compare_recording(self.sid, start=True)
        self.assertEqual((r["ok"], r["status"]), (True, "running"))
        other = self.mgr.start_recording("second")["session_id"]
        self.mgr.stop_recording()
        self.assertEqual(self.mgr.compare_recording(other, start=True)["reason"], "compare_busy")
        until = time.time() + 90
        while r.get("status") == "running" and time.time() < until:
            time.sleep(0.2)
            r = self.mgr.compare_recording(self.sid)
        self.assertEqual(r.get("status"), "done", r)
        self.assertEqual([m["algorithm"] for m in r["maps"]], ["classic", "walls"])
        for m in r["maps"]:
            self.assertTrue(base64.b64decode(m["png"]).startswith(b"\x89PNG"))
            self.assertGreater(m["area_m2"], 1.0)
        self.assertFalse(r["continued"])

    def test_a_broken_recording_is_reported_and_can_be_tried_again(self) -> None:
        self.mgr.stop_all(release_control=False)
        sid = self.mgr.start_recording("empty")["session_id"]
        self.mgr.stop_recording()
        (self.mgr.recorder.session_path(sid) / "ticks.jsonl").unlink()
        until = time.time() + 60
        r = self.mgr.compare_recording(sid, start=True)
        while r.get("reason") == "compare_busy" and time.time() < until:  # the other test's comparison
            time.sleep(0.2)
            r = self.mgr.compare_recording(sid, start=True)
        while r.get("status") == "running" and time.time() < until:
            time.sleep(0.2)
            r = self.mgr.compare_recording(sid)
        self.assertEqual(r.get("reason"), "compare_failed")
        self.assertEqual(self.mgr.compare_recording(sid, start=True).get("status"), "running")


class TestOptions(unittest.TestCase):
    def test_the_choice_is_kept_and_checked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge(seed=1))
            self.assertEqual(mgr.get_slam_options(), {"algorithm": "walls", "objects": False, "map_algorithm": None})
            for bad in ({"algorithm": "best"}, {"objects": 1}, {"objects": "yes"}):
                self.assertFalse(mgr.set_slam_options(**bad)["ok"])
            self.assertTrue(mgr.set_slam_options(algorithm="classic")["ok"])
            self.assertTrue(mgr.set_slam_options(objects=True)["ok"])
            again = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge(seed=1))
            self.assertEqual((again.slam_options, again.slam.new_map_walls, again.slam.use_objects), ({"algorithm": "classic", "objects": True}, False, True))
            again._options_path.write_text("[broken", encoding="utf-8")
            broken = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge(seed=1))
            self.assertEqual(broken.slam_options, {"algorithm": "walls", "objects": False})

    def test_classic_is_still_the_old_method(self) -> None:
        mgr = drive(12.0, algorithm="classic")["mgr"]
        self.assertEqual((mgr.slam.algorithm, mgr.slam.walls.walls), ("classic", []))


class TestCameraGeometry(unittest.TestCase):
    def test_left_is_positive_and_the_edges_match_the_lens(self) -> None:
        mid, left, wide = objects_from_detections([
            {"label": "Couch", "conf": 0.8, "cx": 0.5, "w": 0.2}, {"label": "bed", "conf": 0.7, "cx": 0.2, "w": 0.2},
            {"label": "tv", "conf": 0.6, "cx": 0.5, "w": 1.4},
        ])
        self.assertEqual((mid[0], mid[2]), ("couch", 0.0))
        self.assertGreater(left[2], 0.2)
        self.assertAlmostEqual(wide[3], CAMERA_HFOV_RAD, places=3)
        self.assertEqual(objects_from_detections([]), [])


class TestPoseGuard(unittest.TestCase):
    """The second opinion moves the robot only when the drawn floor plan clearly says so."""

    def setUp(self) -> None:
        self.grid = OccupancyMap2D()
        g = self.grid
        for i in range(0, 81):  # a 4 x 3 m room with a cupboard in one corner
            for x, y in ((i * 0.05, 0.0), (i * 0.05, 3.0)):
                g.update_cell(*g.world_to_grid(x, y), 2.6)
        for i in range(0, 61):
            for x, y in ((0.0, i * 0.05), (4.0, i * 0.05)):
                g.update_cell(*g.world_to_grid(x, y), 2.6)
        for i in range(0, 17):
            g.update_cell(*g.world_to_grid(0.8, i * 0.05), 2.6)
            g.update_cell(*g.world_to_grid(i * 0.05, 0.8), 2.6)

    @staticmethod
    def scan(p: Pose2D, only_wall: bool = False):
        pts = []
        for k in range(-11, 12, 2):
            a = p.theta + math.radians(2.0 * k)
            c, s = math.cos(a), math.sin(a)
            hits = [(4.0 - p.x) / c if c > 1e-6 else 9.0]
            if not only_wall:
                hits += [(3.0 - p.y) / s if s > 1e-6 else 9.0, -p.y / s if s < -1e-6 else 9.0, -p.x / c if c < -1e-6 else 9.0]
                if c < -1e-6:
                    t = (0.8 - p.x) / c
                    hits += [t] if t > 0 and 0.0 <= p.y + t * s <= 0.8 else []
                if s < -1e-6:
                    t = (0.8 - p.y) / s
                    hits += [t] if t > 0 and 0.0 <= p.x + t * c <= 0.8 else []
            r = min(hits)
            if r < 3.0:
                pts.append((r * math.cos(a - p.theta), r * math.sin(a - p.theta)))
        return pts

    def look(self, truth_from, wrong: Pose2D, only_wall: bool = False):
        """Feed views along a path whose odometry is exact; the assumed pose is off by ``wrong``."""
        guard, last = PoseGuard(), None
        for truth in truth_from:
            guard.add(truth, self.scan(truth, only_wall))
        truth = truth_from[-1]
        for _ in range(40):
            last = guard.check(self.grid, truth.compose(wrong), truth) or last
            if last is not None:
                break
        return guard, last, truth

    def around(self):
        return [Pose2D(2.0, 1.5, math.radians(a)) for a in range(0, 360, 30)]

    def test_a_right_pose_is_left_alone(self) -> None:
        guard, better, _ = self.look(self.around(), Pose2D())
        self.assertIsNone(better)
        self.assertGreater(guard.fit, guard.FITS)

    def test_a_slipped_heading_is_found_again(self) -> None:
        _, better, truth = self.look(self.around(), Pose2D(0.15, -0.10, math.radians(18.0)))
        self.assertIsNotNone(better)
        self.assertLess(better.distance_to(truth), 0.08)
        self.assertLess(abs(math.degrees(angle_diff(better.theta, truth.theta))), 3.0)

    def test_one_flat_wall_is_not_enough(self) -> None:
        views = [Pose2D(2.0, 1.0 + 0.15 * i, 0.0) for i in range(8)]
        _, better, _ = self.look(views, Pose2D(0.0, 0.0, math.radians(18.0)), only_wall=True)
        self.assertIsNone(better)


if __name__ == "__main__":
    unittest.main(verbosity=1)
