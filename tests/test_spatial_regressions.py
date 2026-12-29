"""Regression tests for the SLAM / navigation audit: every test here reproduces a defect that the
older suites did not catch. Run with ``python3 tests/test_spatial_regressions.py``.
"""
from __future__ import annotations

import importlib.util
import io
import json
import math
import pathlib
import random
import sys
import tempfile
import time
import types
import unittest
import zipfile
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from loona_core.spatial import recorder as recorder_mod  # noqa: E402
from loona_core.spatial.bridges import SimulatedLoonaBridge  # noqa: E402
from loona_core.spatial.explorer import select_next_exploration_goal  # noqa: E402
from loona_core.spatial.manager import SpatialManager  # noqa: E402
from loona_core.spatial.models import (  # noqa: E402
    Keyframe,
    Landmark,
    Pose2D,
    PoseEdge,
    Room,
    SensorObservation,
    ToFFrame,
    wrap_angle,
)
from loona_core.spatial.occupancy_map import OccupancyMap2D  # noqa: E402
from loona_core.spatial.planner import plan_global_path  # noqa: E402
from loona_core.spatial.pose_graph import optimize_pose_graph  # noqa: E402
from loona_core.spatial.recorder import SpatialRecorder  # noqa: E402
from loona_core.spatial.room_segmenter import segment_rooms  # noqa: E402
from loona_core.spatial.slam_engine import HomeSLAMEngine  # noqa: E402


def paint_room(grid: OccupancyMap2D, x0: float, y0: float, x1: float, y1: float) -> None:
    """Stamp a confirmed free rectangle surrounded by confirmed walls."""
    gx0, gy0 = grid.world_to_grid(x0, y0)
    gx1, gy1 = grid.world_to_grid(x1, y1)
    for gx in range(gx0, gx1 + 1):
        for gy in range(gy0, gy1 + 1):
            edge = gx in (gx0, gx1) or gy in (gy0, gy1)
            grid.update_cell(gx, gy, 2.6 if edge else -2.0)


def carve(grid: OccupancyMap2D, x0: float, y0: float, x1: float, y1: float) -> None:
    gx0, gy0 = grid.world_to_grid(x0, y0)
    gx1, gy1 = grid.world_to_grid(x1, y1)
    for gx in range(gx0, gx1 + 1):
        for gy in range(gy0, gy1 + 1):
            grid.update_cell(gx, gy, -6.0)


def bare_keyframe(kf_id: int, pose: Pose2D, scan: list = ()) -> Keyframe:  # type: ignore[assignment]
    return Keyframe(
        kf_id=kf_id, session_id="s1", pose=pose, raw_odom=Pose2D(), scan_2d=list(scan), free_rays_2d=[], points_3d=[]
    )


def blind_tof() -> ToFFrame:
    return ToFFrame(distances_mm=[0] * 64, statuses=[0] * 64, valid=False)


def three_room_manager(tmp: str) -> SpatialManager:
    """Three 2.4 m rooms in a row with 0.9 m doors; robot stands in the first one."""
    mgr = SpatialManager(state_dir=pathlib.Path(tmp), bridge=SimulatedLoonaBridge())
    g = mgr.slam.grid_2d
    g.clear()
    for i in range(3):
        paint_room(g, i * 2.4, 0.0, (i + 1) * 2.4, 2.4)
    for i in range(1, 3):
        carve(g, i * 2.4 - 0.10, 0.75, i * 2.4 + 0.10, 1.65)
    mgr.slam.pose = Pose2D(1.2, 1.2, 0.0)
    mgr.slam.rooms = {
        i + 1: Room(room_id=i + 1, name=f"R{i + 1}", color="#3366ff", icon="", anchor=(i * 2.4 + 1.2, 1.2), centroid=(i * 2.4 + 1.2, 1.2))
        for i in range(3)
    }
    mgr.slam.room_cell_map = {
        k: min(3, max(1, int((k[0] + 0.5) * g.resolution // 2.4) + 1)) for k in g.free_cells
    }
    return mgr


class TestDestructivePaths(unittest.TestCase):
    def test_recorder_only_ever_targets_a_plain_session_folder(self) -> None:
        """No file is removed here: the delete primitive is replaced by one that only notes its target."""
        with tempfile.TemporaryDirectory() as td:
            state = pathlib.Path(td)
            rec = SpatialRecorder(state / "recordings")
            rec.start(label="a")
            rec.stop()
            sid = str(rec.session_id)
            targets = []
            fake = types.SimpleNamespace(rmtree=lambda p, ignore_errors=False: targets.append(pathlib.Path(p)))
            with mock.patch.object(recorder_mod, "shutil", fake):
                for bad in ("", ".", "..", "/", "../maps", "../..", "a/../..", sid + "/..", None, 5, "missing"):
                    self.assertFalse(rec.delete(bad), bad)  # type: ignore[arg-type]
                    self.assertIsNone(rec.build_zip(bad), bad)  # type: ignore[arg-type]
                self.assertEqual(targets, [])
                rec.delete(sid)
            self.assertEqual(targets, [state / "recordings" / sid])

    def test_failed_import_keeps_the_current_map(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            before = json.dumps(mgr.slam.to_dict(), sort_keys=True)
            for bad in ({}, {"keyframes": [{"nope": 1}]}, {"grid_2d": {"cells": [["x"]]}}, [], "x"):
                with self.assertRaises(ValueError):
                    mgr.import_map(bad)  # type: ignore[arg-type]
            self.assertEqual(json.dumps(mgr.slam.to_dict(), sort_keys=True), before)

    def test_corrupt_map_file_does_not_destroy_the_loaded_one(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            mgr.save_map("Good")
            before = json.dumps(mgr.slam.to_dict(), sort_keys=True)
            (mgr.maps_dir / "broken.json").write_text('{"map_id":"broken","grid_2d":{"cells":[[1', encoding="utf-8")
            (mgr.maps_dir / "half.json").write_text(
                json.dumps({"map_id": "half", "grid_2d": {"cells": []}, "keyframes": [{"kf_id": 1}]}), encoding="utf-8"
            )
            for name in ("broken", "half"):
                with self.assertRaises(Exception):
                    mgr.load_map(name)
            self.assertEqual(json.dumps(mgr.slam.to_dict(), sort_keys=True), before)


class TestMapLifecycle(unittest.TestCase):
    def test_optimize_now_exists_and_reports_correction(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            res = mgr.optimize_now()
            self.assertTrue(res["ok"])
            self.assertIn("max_correction_m", res["opt"])

    def test_autoload_picks_the_newest_map(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            for mid, name, ts in (("aaa", "Old", 1000.0), ("zzz", "New", 3000.0), ("mmm", "Mid", 2000.0)):
                mgr.slam.map_id = mid
                mgr.slam.map_name = name
                mgr.slam.updated_at = ts
                mgr.slam.save_to_file(mgr.maps_dir / f"{mid}.json")
            again = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge(), auto_load_latest=True)
            self.assertEqual(again.slam.map_name, "New")

    def test_merged_rooms_survive_save_and_load(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            mgr.auto_segment_rooms()
            self.assertEqual(len(mgr.slam.rooms), 3)
            ids = sorted(mgr.slam.rooms, key=lambda r: mgr.slam.rooms[r].centroid[0])
            mgr.merge_two_rooms(ids[0], ids[1])
            self.assertEqual(len(mgr.slam.rooms), 2)
            mid = mgr.save_map("Merged")["map_id"]
            again = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge())
            again.load_map(mid)
            again.auto_segment_rooms()
            self.assertEqual(len(again.slam.rooms), 2)

    def test_new_learning_never_silently_drops_an_unsaved_map(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            mgr.slam.keyframes = [bare_keyframe(i, Pose2D(0.4 * i, 1.2, 0.0)) for i in range(6)]
            mgr.slam.map_name = "Unsaved"
            mgr.start_learning(auto_explore=True, additive=False)
            names = [m["map_name"] for m in mgr.list_saved_maps(force_refresh=True)]
            self.assertIn("Unsaved", names)

    def test_additive_session_keeps_the_pose_graph_connected(self) -> None:
        bridge = SimulatedLoonaBridge()
        slam = HomeSLAMEngine()

        def spin(ticks: int) -> None:
            for _ in range(ticks):
                bridge.set_velocity(0.0, 1.0)
                bridge.step_physics(0.1)
                slam.step(bridge.read_observation())

        spin(60)
        slam.begin_additive_session(pose_hint=slam.pose.copy(), trusted_pose=True)
        spin(60)
        ids = {k.kf_id for k in slam.keyframes}
        adj = {i: set() for i in ids}
        for e in slam.edges:
            adj[e.from_id].add(e.to_id)
            adj[e.to_id].add(e.from_id)
        seen, todo = set(), [slam.keyframes[0].kf_id]
        while todo:
            n = todo.pop()
            if n not in seen:
                seen.add(n)
                todo.extend(adj[n])
        self.assertEqual(seen, ids)

    def test_relocalizing_without_mapping_does_not_edit_the_map(self) -> None:
        bridge = SimulatedLoonaBridge()
        slam = HomeSLAMEngine()
        for _ in range(70):
            bridge.set_velocity(0.0, 1.0)
            bridge.step_physics(0.1)
            slam.step(bridge.read_observation())
        n_kf, n_e = len(slam.keyframes), len(slam.edges)
        slam.trigger_relocalization(pose_hint=slam.pose.copy())
        for _ in range(140):
            bridge.set_velocity(0.0, 1.0)
            bridge.step_physics(0.1)
            if slam.step(bridge.read_observation(), mapping_enabled=False).get("converged"):
                break
        self.assertFalse(slam.relocalizer.active, "did not converge")
        self.assertEqual((len(slam.keyframes), len(slam.edges)), (n_kf, n_e))


class TestNavigationState(unittest.TestCase):
    def test_patrol_visits_every_room(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            res = mgr.start_patrol([2, 3, 1])
            self.assertTrue(res["ok"])
            self.assertEqual(res["room_ids"], [2, 3, 1])
            self.assertEqual(mgr.patrol_queue, [3, 1])
            self.assertEqual(mgr.mode, "patrolling")

    def test_navigation_during_learning_stops_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            mgr.mode = "learning_guided"
            mgr._mapping_active = True
            self.assertTrue(mgr.navigate_to_room(2)["ok"])
            self.assertFalse(mgr._mapping_active, "navigation must not keep editing the map")

    def test_failed_relocalization_stops_mapping(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            mgr.slam.keyframes = [bare_keyframe(0, Pose2D(1.2, 1.2, 0.0))]
            mgr.start_learning(auto_explore=True, additive=True)
            self.assertEqual(mgr.mode, "relocalizing")
            mgr.slam.relocalizer.update = lambda **kw: (Pose2D(1.2, 1.2, 0.0), 0.1, False)  # type: ignore[assignment]
            mgr._reloc_attempts = 2
            mgr._reloc_accum_rad = math.radians(399.9)
            for _ in range(6):
                mgr.step_once(0.1)
            self.assertEqual(mgr.mode, "idle")
            self.assertFalse(mgr._mapping_active)

    def test_loop_closure_while_navigating_is_not_an_arrival(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            self.assertTrue(mgr.navigate_to_room(3)["ok"])
            real = mgr.slam.process_tick

            def with_loop(*a, **k):
                r = real(*a, **k)
                r["loop_closed"] = True
                return r

            mgr.slam.process_tick = with_loop  # type: ignore[assignment]
            mgr.step_once(0.1)
            mgr.slam.process_tick = real  # type: ignore[assignment]
            mgr.step_once(0.1)
            self.assertNotIn("arrived", [e["kind"] for e in mgr.events])
            self.assertEqual(mgr.mode, "navigating")

    def test_blocked_navigation_clears_its_goal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            self.assertTrue(mgr.navigate_to_room(3)["ok"])
            mgr._nav_is_dock = True
            mgr._nav_replans = 99
            mgr._follow_active_path = lambda dt, res: (False, True)  # type: ignore[assignment]
            mgr.step_once(0.1)
            self.assertEqual(mgr.mode, "idle")
            self.assertEqual(mgr.nav_goal_label, "")
            self.assertFalse(mgr._nav_is_dock)

    def test_control_refused_is_reported_not_hidden(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            mgr.bridge.acquire_control = lambda reason="": {"ok": False, "error": "charging"}  # type: ignore[assignment]
            for call in (
                lambda: mgr.navigate_to_room(2),
                lambda: mgr.start_learning(auto_explore=True, additive=False),
                lambda: mgr.start_patrol([2]),
            ):
                res = call()
                self.assertFalse(res["ok"])
                self.assertEqual(res["reason"], "control_refused")
                self.assertEqual(mgr.mode, "idle")
                self.assertFalse(mgr._mapping_active)
            self.assertGreater(len(mgr.slam.grid_2d.free_cells), 1000, "refused learning must not wipe the map")

    def test_goal_inside_wall_next_to_robot_is_snapped(self) -> None:
        g = OccupancyMap2D()
        paint_room(g, 0.0, 0.0, 2.4, 2.4)
        path = plan_global_path(g, Pose2D(0.28, 1.2, 0.0), (0.02, 1.2), robot_radius_m=0.20, soft_margin_m=0.45)
        self.assertIsNotNone(path)
        self.assertGreater(path[-1][0], 0.15, "last waypoint must not sit inside the wall")

    def test_large_home_is_reachable_end_to_end(self) -> None:
        g = OccupancyMap2D()
        paint_room(g, 0.0, 0.0, 14.0, 10.0)
        path = plan_global_path(g, Pose2D(0.6, 0.6, 0.0), (13.4, 9.4), robot_radius_m=0.20, soft_margin_m=0.45)
        self.assertIsNotNone(path)

    def test_numbered_room_names_are_not_confused(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            for rid, r in mgr.slam.rooms.items():
                r.name = f"Camera {rid}"
            res = mgr.chat_send("du-te în camera 2")
            self.assertEqual(res["intent"], "navigate_room")
            self.assertEqual(res["action"]["room_id"], 2)

    def test_chat_never_claims_success_after_a_failure(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            mgr.bridge.acquire_control = lambda reason="": {"ok": False, "error": "charging"}  # type: ignore[assignment]
            for msg in ("patrulează casa", "explorează", "patrol the house", "start mapping"):
                res = mgr.chat_send(msg)
                self.assertTrue(res["intent"].endswith("_failed"), (msg, res["intent"], res["reply"]))


class TestEngineMath(unittest.TestCase):
    def test_wrap_angle_is_constant_time(self) -> None:
        t0 = time.perf_counter()
        for v in (1e6, -1e6, 1e7):
            self.assertLessEqual(abs(wrap_angle(v)), math.pi + 1e-9)
        self.assertLess(time.perf_counter() - t0, 0.02)
        self.assertAlmostEqual(wrap_angle(3.5 * math.pi), -0.5 * math.pi, places=9)

    def test_bad_odometry_never_poisons_the_pose(self) -> None:
        bridge = SimulatedLoonaBridge()
        slam = HomeSLAMEngine()
        slam.step(bridge.read_observation())
        obs = bridge.read_observation()
        obs.odom_pose = Pose2D(float("nan"), 0.0, 0.0)
        slam.step(obs)
        bridge.step_physics(0.1)
        slam.step(bridge.read_observation())
        self.assertTrue(all(math.isfinite(v) for v in (slam.pose.x, slam.pose.y, slam.pose.theta)))

    def test_relocalizer_keeps_odometry_when_tof_drops_out(self) -> None:
        slam = HomeSLAMEngine()
        slam.keyframes = [bare_keyframe(0, Pose2D())]
        slam.step(SensorObservation(timestamp=1.0, odom_pose=Pose2D(), tof=blind_tof()))
        slam.trigger_relocalization(pose_hint=Pose2D())
        slam.step(SensorObservation(timestamp=1.1, odom_pose=Pose2D(), tof=blind_tof()))
        slam.step(SensorObservation(timestamp=1.2, odom_pose=Pose2D(0.0, 0.0, 0.8), tof=blind_tof()))
        self.assertAlmostEqual(slam.relocalizer._reloc_odom.theta, 0.8, delta=0.02)

    def test_pickup_is_not_lost_when_tof_is_blocked(self) -> None:
        slam = HomeSLAMEngine()
        slam.keyframes = [bare_keyframe(0, Pose2D())]
        slam.step(SensorObservation(timestamp=1.0, odom_pose=Pose2D(), tof=blind_tof(), picked_up=True))
        self.assertTrue(slam.relocalizer.active)

    def test_uncertainty_grows_while_driving_blind(self) -> None:
        slam = HomeSLAMEngine()
        for i in range(30):
            slam.step(
                SensorObservation(
                    timestamp=1.0 + i * 0.1,
                    odom_pose=Pose2D(0.05 * i, 0.0, 0.0),
                    tof=blind_tof(),
                    odom_source="native_hal_imu_encoders",
                )
            )
        self.assertGreater(slam.sigma_xy, 0.0)
        self.assertGreater(slam.sigma_theta, 0.0)

    def test_annotations_rotate_with_the_map(self) -> None:
        slam = HomeSLAMEngine()
        slam.keyframes = [bare_keyframe(i, Pose2D(0.4 * i, 0.0, 0.0)) for i in range(4)]
        old = {k.kf_id: k.pose.copy() for k in slam.keyframes}
        slam.landmarks = [Landmark(landmark_id="dock", name="Dock", kind="dock", x=1.2, y=0.0, theta=0.0)]
        slam.keyframes[3].pose = Pose2D(1.2, 0.0, 0.5)
        slam._transform_annotations_with_keyframes(old)
        self.assertAlmostEqual(slam.landmarks[0].theta, 0.5, places=6)

    def test_pure_rotation_correction_rebuilds_the_map(self) -> None:
        """A heading-only correction moves walls 1.5 m away by >10 cm, so the grid must be rebuilt."""
        slam = HomeSLAMEngine()
        wall = [(1.5, -0.4 + 0.1 * i) for i in range(9)]
        slam.keyframes = [bare_keyframe(i, Pose2D(), wall) for i in range(3)]
        slam._next_kf_id = 3
        slam._last_kf_id = 2
        slam._rebuild_maps_from_keyframes()
        before = set(slam.grid_2d.occ_cells)
        slam.edges = [
            PoseEdge(0, 1, Pose2D(0.0, 0.0, math.radians(10.0)), 200.0, 400.0, "odom"),
            PoseEdge(1, 2, Pose2D(), 200.0, 400.0, "odom"),
        ]
        stats = slam.optimize_and_rebuild()
        self.assertLess(stats["max_correction_m"], 0.01)
        self.assertNotEqual(set(slam.grid_2d.occ_cells), before)

    def test_big_pose_graph_optimizes_quickly_and_correctly(self) -> None:
        n = 120
        truth = [
            Pose2D(
                3.0 * math.cos(2 * math.pi * i / n),
                3.0 * math.sin(2 * math.pi * i / n),
                wrap_angle(2 * math.pi * i / n + math.pi / 2),
            )
            for i in range(n)
        ]
        edges = []
        est = [truth[0].copy()]
        for i in range(n - 1):
            d = truth[i + 1].relative_to(truth[i])
            d = Pose2D(d.x * 1.02, d.y, d.theta + 0.0016)
            edges.append(PoseEdge(i, i + 1, d, 600.0, 900.0, "odom"))
            est.append(est[-1].compose(d))
        edges.append(PoseEdge(0, n - 1, truth[-1].relative_to(truth[0]), 110.0, 180.0, "loop"))
        kfs = [bare_keyframe(i, p) for i, p in enumerate(est)]
        err0 = max(k.pose.distance_to(t) for k, t in zip(kfs, truth))
        t0 = time.perf_counter()
        st = optimize_pose_graph(kfs, edges, iterations=12)
        dt = time.perf_counter() - t0
        err1 = max(k.pose.distance_to(t) for k, t in zip(kfs, truth))
        print(f"\n[pose graph] {n} keyframes: {dt:.2f} s, max error {err0:.3f} -> {err1:.3f} m, chi2 {st['chi2_before']} -> {st['chi2_after']}")
        self.assertLess(st["chi2_after"], st["chi2_before"] * 0.2)
        self.assertLess(err1, err0 * 0.6)
        self.assertLess(dt, 0.8)

    def test_tof_frame_round_trip_keeps_mount_pitch(self) -> None:
        f = ToFFrame(distances_mm=[1000] * 64, mount_pitch_deg=7.0)
        self.assertEqual(ToFFrame.from_dict(f.to_dict()).mount_pitch_deg, 7.0)

    def test_cleared_cell_needs_two_fresh_hits_again(self) -> None:
        g = OccupancyMap2D()
        p = Pose2D(0.0, 0.0, 0.0)
        for _ in range(4):
            g.integrate_scan(p, [(1.0, 0.0)], [], occ_lo=0.62, min_hits=2)
        key = g.world_to_grid(1.0, 0.0)
        self.assertIn(key, g.occ_cells)
        for _ in range(30):
            g.update_cell(key[0], key[1], -0.36)
        self.assertNotIn(key, g.occ_cells)
        g.integrate_scan(p, [(1.0, 0.0)], [], occ_lo=0.62, min_hits=2)
        self.assertEqual(g.occ_hits.get(key), 1)

    def test_saved_map_restores_learned_motion_corrections(self) -> None:
        a = HomeSLAMEngine()
        a.linear_scale_est, a.turn_bias_est = 0.93, 0.012
        b = HomeSLAMEngine()
        b.load_dict(json.loads(json.dumps(a.to_dict())))
        self.assertAlmostEqual(b.linear_scale_est, 0.93, places=4)
        self.assertAlmostEqual(b.turn_bias_est, 0.012, places=4)


def small_map_manager(td: str) -> SpatialManager:
    """A real, short autonomous mapping run in the simulated apartment."""
    mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge(start_pose=Pose2D(1.1, 0.7, 0.0), seed=11))
    mgr.start_learning(auto_explore=True, additive=False, map_name="Home")
    for _ in range(260):
        mgr.step_once(0.1)
        if mgr.mode == "idle":
            break
    return mgr


class TestLifecycleAudit(unittest.TestCase):
    """Second round of the audit: stop, trust in the pose, docking, saving."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        mgr = small_map_manager(cls.tmp.name)
        mgr.stop_all()
        cls.map_id = mgr.save_map("Home")["map_id"]
        cls.map_text = (mgr.maps_dir / f"{cls.map_id}.json").read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def fresh(self, td: str) -> SpatialManager:
        mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge(start_pose=Pose2D(1.1, 0.7, 0.0), seed=11))
        (mgr.maps_dir / f"{self.map_id}.json").write_text(self.map_text, encoding="utf-8")
        mgr.load_map(self.map_id)
        return mgr

    def test_stop_really_stops_a_relocalization(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            self.assertTrue(mgr.relocalize()["ok"])
            mgr.step_once(0.1)
            mgr.stop_all()
            for _ in range(5):
                mgr.step_once(0.1)
            self.assertEqual(mgr.mode, "idle", "the next tick must not start turning again")
            self.assertEqual(mgr.bridge.w_cmd, 0.0)

    def test_navigation_after_loading_first_finds_the_robot(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            self.assertFalse(mgr.get_summary()["pose_trusted"])
            mgr.bridge.teleport_true_pose(Pose2D(2.6, 1.0, 2.0), reset_odom=True)
            res = mgr.navigate_to_xy(0.0, 0.0, label="Start")
            self.assertTrue(res["ok"] and res["relocalizing"], res)
            for _ in range(700):
                mgr.step_once(0.1)
                if mgr.mode == "idle":
                    break
            self.assertIn("arrived", [e["kind"] for e in mgr.events], [e["message_en"] for e in mgr.events])
            true = mgr.bridge.true_pose
            self.assertLess(math.hypot(true.x - 1.1, true.y - 0.7), 0.5)

    def test_robot_carried_while_idle_is_noticed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            mgr._pose_trusted = True
            mgr.bridge.trigger_pickup()
            mgr._idle_tick()
            self.assertFalse(mgr._pose_trusted)
            self.assertEqual(mgr.mode, "idle", "a robot in somebody's hands must not start turning by itself")

    def test_dock_gives_the_exact_pose_but_a_usb_cable_does_not(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            obs = mgr.bridge.read_observation()
            before = [(lm.x, lm.y, lm.confirmed) for lm in mgr.slam.landmarks if lm.kind == "dock"]
            obs.is_charging, obs.on_dock = True, False
            mgr._watch_charging(obs)
            self.assertEqual([(lm.x, lm.y, lm.confirmed) for lm in mgr.slam.landmarks if lm.kind == "dock"], before)
            self.assertFalse(mgr._pose_trusted, "a USB cable says nothing about where the robot is")
            mgr.slam.landmarks = [Landmark(landmark_id="dock", name="Dock", kind="dock", x=0.4, y=0.3, theta=1.0, confirmed=True)]
            obs.on_dock = True
            mgr._watch_charging(obs)
            self.assertTrue(mgr._pose_trusted)
            self.assertLess(mgr.slam.pose.distance_to(Pose2D(0.4, 0.3, 1.0)), 1e-6)

    def test_dock_is_learned_when_mapping_starts_on_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge())
            real = mgr.bridge.read_observation

            def charging():
                o = real()
                o.is_charging = o.on_dock = True
                return o

            mgr.bridge.read_observation = charging  # type: ignore[assignment]
            mgr.start_learning(auto_explore=False)
            for _ in range(4):
                mgr.step_once(0.1)
            docks = [lm for lm in mgr.slam.landmarks if lm.kind == "dock"]
            self.assertEqual(len(docks), 1)
            self.assertTrue(docks[0].confirmed)

    def test_finished_and_stopped_maps_are_saved_by_themselves(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = small_map_manager(td)
            self.assertNotEqual(mgr.slam.keyframes, [])
            mgr.stop_all()
            self.assertEqual([m["map_id"] for m in mgr.list_saved_maps(force_refresh=True)], [mgr.slam.map_id])
            self.assertFalse(mgr.get_summary()["unsaved"])

    def test_loading_a_map_does_not_send_the_robot_wandering(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            calls = []
            mgr.bridge.release_control = lambda return_autonomous=False: calls.append(return_autonomous) or {"ok": True}  # type: ignore[assignment]
            mgr.load_map(self.map_id)
            self.assertNotIn(True, calls)

    def test_delete_map(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            self.assertEqual(mgr.delete_map("../" + self.map_id)["reason"], "map_not_found")
            self.assertTrue(mgr.delete_map(self.map_id)["ok"])
            self.assertEqual(mgr.list_saved_maps(force_refresh=True), [])
            mgr.stop_background_loop()
            self.assertEqual(mgr.list_saved_maps(force_refresh=True), [], "a deleted map must not come back at shutdown")

    def test_imported_map_cannot_choose_its_file_name(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            data = json.loads(self.map_text)
            data["map_id"] = "../../evil"
            self.assertTrue(mgr.import_map(data)["ok"])
            self.assertRegex(mgr.slam.map_id, r"^[A-Za-z0-9_-]+$")
            self.assertEqual({p.parent for p in pathlib.Path(td).rglob("*.json") if "evil" in p.name}, set())
            self.assertEqual(len(mgr.list_saved_maps(force_refresh=True)), 2, "the original saved map stays")

    def test_joystick_wakes_the_idle_loop_at_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge())
            moved = []
            real = mgr.bridge.set_velocity
            mgr.bridge.set_velocity = lambda v, w: (moved.append(time.perf_counter()) if v > 0.1 else None, real(v, w))[1]  # type: ignore[assignment]
            mgr.start_background_loop()
            try:
                time.sleep(0.15)  # the loop is now somewhere inside its 0.45 s nap
                t0 = time.perf_counter()
                mgr.set_manual_drive(0.3, 0.0)
                while not moved and time.perf_counter() - t0 < 1.0:
                    time.sleep(0.005)
            finally:
                mgr.stop_background_loop()
            self.assertTrue(moved)
            self.assertLess(moved[0] - t0, 0.12)

    def test_joystick_does_not_draw_on_the_map_from_an_unknown_pose(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            res = mgr.set_manual_drive(0.2, 0.0, record_to_map=True)
            self.assertTrue(res["ok"])
            self.assertFalse(res["recording"])

    def test_loop_errors_stop_the_wheels_and_are_reported_once(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge())
            mgr.bridge.set_velocity(0.3, 0.0)
            for _ in range(10):
                mgr._on_loop_error(RuntimeError("boom"))
            self.assertEqual(mgr.bridge.v_cmd, 0.0)
            self.assertEqual([e["kind"] for e in mgr.events].count("error"), 1)

    def test_every_event_has_an_english_text(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = self.fresh(td)
            mgr.slam.map_name = "Home"
            mgr.add_nogo_zone("rect", 0.5, 0.5, 0.8, 0.8, label="Rug")
            mgr.add_landmark("Sofa", 0.3, 0.3)
            mgr.optimize_now()
            mgr.relocalize()
            mgr._relocalization_attempt_failed()
            mgr._finish_blocked()
            mgr.save_map()
            for e in mgr.events:
                self.assertTrue(e["message_en"], e)
                self.assertNotEqual(e["message_en"], e["message"], e)
                self.assertNotRegex(e["message_en"], "[ăâîșțĂÂÎȘȚ]", e)


class TestRelocalizer(unittest.TestCase):
    def test_kidnapped_robot_is_never_confidently_wrong(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = small_map_manager(td)
            mgr.stop_all()
            mid = mgr.save_map()["map_id"]
            g = mgr.slam.grid_2d
            free = sorted(
                k for k in g.free_cells if all((k[0] + dx, k[1] + dy) in g.free_cells for dx in range(-5, 6) for dy in range(-5, 6))
            )
            rnd = random.Random(5)
            right = wrong = 0
            for _ in range(12):
                mgr.load_map(mid)
                x, y = g.grid_to_world(*rnd.choice(free))
                mgr.bridge.teleport_true_pose(Pose2D(x + 1.1, y + 0.7, rnd.uniform(-math.pi, math.pi)), reset_odom=True)
                mgr.relocalize()
                done = False
                for _ in range(900):
                    done = bool(mgr.step_once(0.1).get("converged"))
                    if done or mgr.mode == "idle":
                        break
                if done:
                    t = mgr.bridge.true_pose
                    if mgr.slam.pose.distance_to(Pose2D(t.x - 1.1, t.y - 0.7, 0.0)) < 0.35:
                        right += 1
                    else:
                        wrong += 1
            print(f"\n[kidnap] 12 drops: {right} right, {wrong} wrong, {12 - right - wrong} undecided")
            self.assertEqual(wrong, 0)
            self.assertGreaterEqual(right, 9)

    def test_moved_furniture_disappears_from_the_map(self) -> None:
        g = OccupancyMap2D()
        p = Pose2D(0.0, 0.0, 0.0)
        for _ in range(40):
            g.integrate_scan(p, [(1.0, 0.0)], [], occ_lo=0.62, min_hits=2)
        key = g.world_to_grid(1.0, 0.0)
        self.assertIn(key, g.occ_cells)
        for _ in range(40):
            g.integrate_scan(p, [(2.0, 0.0)], [], occ_lo=0.62, min_hits=2)
        self.assertNotIn(key, g.occ_cells)

    def test_exploration_reaches_the_far_end_of_a_large_home(self) -> None:
        g = OccupancyMap2D()
        paint_room(g, 0.0, 0.0, 14.0, 10.0)
        gx0, gy0 = g.world_to_grid(13.0, 9.0)
        for gx in range(gx0, gx0 + 25):  # only the far corner still has something to discover
            for gy in range(gy0, gy0 + 25):
                g.log_odds.pop((gx, gy), None)
                g.free_cells.discard((gx, gy))
                g.occ_cells.discard((gx, gy))
        winner, path, frontiers = select_next_exploration_goal(g, Pose2D(0.6, 0.6, 0.0), robot_radius_m=0.20, soft_margin_m=0.45)
        self.assertTrue(frontiers)
        self.assertIsNotNone(winner)
        self.assertGreater(path[-1][0], 11.0)


class TestVoxels(unittest.TestCase):
    def test_straightening_the_map_keeps_the_3d_view(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            slam = small_map_manager(td).slam
            before = len(slam.voxels_3d.voxels)
            slam._rebuild_maps_from_keyframes({kf.kf_id: kf.pose.copy() for kf in slam.keyframes})
            self.assertEqual(len(slam.voxels_3d.voxels), before)
            old = {kf.kf_id: kf.pose.copy() for kf in slam.keyframes}
            hits = {k: v[0] for k, v in slam.voxels_3d.voxels.items()}
            for kf in slam.keyframes:  # the whole map moves 0.8 m = 10 voxels to the right
                kf.pose.x += 0.8
            slam._rebuild_maps_from_keyframes(old)
            moved = {(k[0] - 10, k[1], k[2]): v[0] for k, v in slam.voxels_3d.voxels.items()}
            same = sum(1 for k, v in hits.items() if moved.get(k) == v)
            self.assertGreater(same, 0.97 * len(hits))


class TestRecorderAndCalibration(unittest.TestCase):
    def test_sessions_in_the_same_second_do_not_overwrite_each_other(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rec = SpatialRecorder(pathlib.Path(td), min_free_bytes=0)
            ids = []
            for i in range(3):
                ids.append(rec.start("x")["session_id"])
                rec.log_tick({"i": i})
                rec.stop()
            self.assertEqual(len(set(ids)), 3)

    def test_zip_can_be_streamed(self) -> None:
        class Pipe:  # like a socket: write only
            data = b""

            def write(self, b: bytes) -> int:
                self.data += bytes(b)
                return len(b)

            def flush(self) -> None:
                pass

        with tempfile.TemporaryDirectory() as td:
            rec = SpatialRecorder(pathlib.Path(td), min_free_bytes=0)
            sid = rec.start("x")["session_id"]
            for i in range(50):
                rec.log_tick({"i": i})
            rec.stop()
            pipe = Pipe()
            self.assertTrue(rec.write_zip(sid, pipe))
            with zipfile.ZipFile(io.BytesIO(pipe.data)) as zf:
                self.assertIsNone(zf.testzip())
                self.assertEqual(len(zf.read(f"{sid}/ticks.jsonl").splitlines()), 50)
            self.assertFalse(rec.write_zip("nope", Pipe()))

    def test_recording_stops_before_the_disk_is_full(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            rec = SpatialRecorder(pathlib.Path(td), min_free_bytes=0)
            rec.start("x")
            rec.min_free_bytes = 1 << 62
            for i in range(120):
                rec.log_tick({"i": i})
            self.assertEqual((rec.active, rec.status()["stop_reason"]), (False, "disk_full"))
            self.assertEqual(rec.start("y")["reason"], "disk_full")

    def test_calibration_never_becomes_unusable(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge(seed=1))
            mgr.update_calibration({"linear_scale": 99})
            self.assertEqual(mgr.calibration.linear_scale, 1.8)
            for bad in (float("nan"), float("inf"), "abc"):
                with self.assertRaises(ValueError):
                    mgr.update_calibration({"linear_scale": bad})
            self.assertEqual(mgr.calibration.linear_scale, 1.8)
            mgr._calib_path.write_text('{"linear_scale": NaN, "speed_to_mps": 0}', encoding="utf-8")
            again = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge(seed=1)).calibration
            self.assertEqual(again.linear_scale, 1.0)
            self.assertGreater(again.speed_to_mps, 0.0)


class TestNamedRooms(unittest.TestCase):
    def test_named_rooms_survive_looking_like_one_room_for_a_moment(self) -> None:
        g = OccupancyMap2D()
        paint_room(g, 0.0, 0.0, 3.0, 3.0)
        paint_room(g, 3.5, 0.0, 6.5, 3.0)
        rooms, cells = segment_rooms(g, {}, {}, [])
        self.assertEqual(len(rooms), 2)
        for r, name in zip(rooms.values(), ("Kitchen", "Office")):
            r.name, r.user_tagged = name, True
        for gx in range(*(g.world_to_grid(x, 0)[0] for x in (2.8, 3.7))):  # the wall between them vanishes
            for gy in range(*(g.world_to_grid(0, y)[1] for y in (0.1, 2.9))):
                g.log_odds[(gx, gy)] = -2.0
                g.occ_cells.discard((gx, gy))
                g.free_cells.add((gx, gy))
        for _ in range(3):
            rooms, cells = segment_rooms(g, rooms, cells, [])
        self.assertEqual(sorted(r.name for r in rooms.values()), ["Kitchen", "Office"])
        self.assertAlmostEqual(rooms[1].area_m2, rooms[2].area_m2, delta=1.0)
        self.assertEqual(set(cells.values()), {1, 2})

    def test_unnamed_room_numbers_stay_small(self) -> None:
        g = OccupancyMap2D()
        paint_room(g, 0.0, 0.0, 3.0, 3.0)
        old = {9: Room(room_id=9, name="Camera 9")}
        rooms, _cells = segment_rooms(g, old, {(500, 500): 9}, [])
        self.assertEqual(list(rooms), [1])


class TestSpatialChatAudit(unittest.TestCase):
    def test_small_talk_does_not_move_the_robot_or_rename_rooms(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            for rid, name in ((1, "Bucătărie"), (2, "Dormitor"), (3, "Birou")):
                mgr.slam.rooms[rid].name = name
            for msg in (
                "ce pot găti azi în bucătărie", "what can I cook in the kitchen today", "aici e frig", "this is nice",
                "oprește muzica", "stop the music",
            ):
                self.assertIsNone(mgr.chat_try_handle(msg), msg)
            self.assertEqual(mgr.mode, "idle")
            self.assertEqual([r.name for r in mgr.slam.rooms.values()], ["Bucătărie", "Dormitor", "Birou"])

    def test_commands_work_in_both_languages(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = three_room_manager(td)
            for rid, name in ((1, "Bucătărie"), (2, "Dormitor"), (3, "Camera 3")):
                mgr.slam.rooms[rid].name = name
            for msg, intent, rid in (
                ("du-te în dormitor", "navigate_room", 2), ("go to the bedroom", "navigate_room", 2), ("dormitor", "navigate_room", 2),
                ("go to room 3", "navigate_room", 3), ("mergi în camera 3", "navigate_room", 3),
            ):
                res = mgr.chat_send(msg, lang="en")
                self.assertEqual((res["intent"], res["action"].get("room_id")), (intent, rid), msg)
                self.assertNotRegex(res["reply"], "Pornesc|Nu pot", msg)
            res = mgr.chat_send("this is the office", lang="en")
            self.assertEqual((res["intent"], res["action"]["name"]), ("tag_room", "Office"))
            res = mgr.chat_send("aici este camera lui Ștefan")
            self.assertEqual(res["action"]["name"], "Camera lui Ștefan")


class TestReplayIsExact(unittest.TestCase):
    """A recording is only worth something if replaying it gives the very map the robot had."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)
        spec = importlib.util.spec_from_file_location(
            "spatial_replay", str(pathlib.Path(__file__).resolve().parents[1] / "tools" / "spatial_replay.py")
        )
        self.tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tool)
        self.m = SpatialManager(state_dir=self.dir / "state", bridge=SimulatedLoonaBridge(seed=7))

    def replayed(self) -> None:
        sid = self.m.recorder.session_id
        self.m.stop_recording()
        live = json.loads((self.m.recorder.root / sid / "final_map.json").read_text(encoding="utf-8"))
        res = self.tool.replay(self.tool.Recording(self.m.recorder.root / sid), "current", self.dir)
        self.assertLess(res["live_vs_replay_max_xy_m"], 1e-4)
        self.assertEqual(res["loop_closures"], live["loop_closures"])
        self.assertEqual(res["keyframes"], len(live["keyframes"]))

    def test_new_map_then_an_extension_of_it(self) -> None:
        self.m.start_recording("new")  # like the page: a moment before the mapping
        self.m.step_once(0.1)
        self.m.start_learning(auto_explore=True)
        for _ in range(420):
            self.m.step_once(0.1)
        self.m.optimize_now()
        for _ in range(60):
            self.m.step_once(0.1)
        self.assertFalse((self.m.recorder.root / self.m.recorder.session_id / "start_map.json").exists())
        self.replayed()

        self.m.stop_all()
        self.m.start_recording("extended")
        self.m.start_learning(auto_explore=True, additive=True, trusted_pose=True)
        for _ in range(250):
            self.m.step_once(0.1)
        self.assertTrue((self.m.recorder.root / self.m.recorder.session_id / "start_map.json").exists())
        self.replayed()


if __name__ == "__main__":
    unittest.main(verbosity=1)
