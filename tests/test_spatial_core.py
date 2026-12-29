"""Unit tests for ``loona_core.spatial``: ToF projection, SLAM, planner, explorer, recorder, simulator."""
from __future__ import annotations

import ast
import math
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from loona_core.spatial.bridges import SimulatedLoonaBridge
from loona_core.spatial.manager import SpatialManager
from loona_core.spatial.models import Keyframe, Pose2D, PoseEdge, ToFFrame
from loona_core.spatial.occupancy_map import OccupancyMap2D
from loona_core.spatial.planner import plan_global_path
from loona_core.spatial.pose_graph import optimize_pose_graph
from loona_core.spatial.slam_engine import correlative_scan_match
from loona_core.spatial.tof_3d import project_tof_frame


class TestIntegratedSpatial(unittest.TestCase):
    def test_01_tof_3d_projection_and_cliff(self) -> None:
        frame = ToFFrame(distances_mm=[1000] * 64, statuses=[5] * 64)
        proj = project_tof_frame(frame)
        self.assertEqual(len(proj.obstacles_2d), 8)
        self.assertGreater(len(proj.points_3d), 16)
        self.assertFalse(proj.cliff_detected)
        self.assertAlmostEqual(proj.min_front_obstacle_m, 1.08, delta=0.12)

        cliff_dists = [1500] * 48 + [0] * 16
        cliff_states = [5] * 48 + [0] * 16
        proj_cliff = project_tof_frame(ToFFrame(distances_mm=cliff_dists, statuses=cliff_states))
        self.assertTrue(proj_cliff.cliff_detected)

    def test_02_correlative_scan_matching_fixes_drift(self) -> None:
        bridge = SimulatedLoonaBridge(
            start_pose=Pose2D(1.2, 0.9, 0.0), odom_drift_xy=0.0, odom_drift_theta=0.0, tof_noise_mm=4.0
        )
        grid = OccupancyMap2D(resolution=0.05)
        for _ in range(36):
            obs = bridge.read_observation()
            proj = project_tof_frame(obs.tof)
            grid.integrate_scan(bridge.true_pose, proj.obstacles_2d, proj.free_rays_2d)
            bridge.set_velocity(0.0, 1.0)
            bridge.step_physics(math.radians(10.0))

        bridge.true_pose = Pose2D(1.2, 0.9, math.pi * 0.5)
        obs = bridge.read_observation()
        proj = project_tof_frame(obs.tof)
        noisy_prior = Pose2D(1.2 + 0.11, 0.9 - 0.09, math.pi * 0.5 + 0.14)
        matched, score = correlative_scan_match(grid, noisy_prior, proj.obstacles_2d, proj.free_rays_2d)
        self.assertGreater(score, 0.4)
        self.assertLess(matched.distance_to(bridge.true_pose), noisy_prior.distance_to(bridge.true_pose))

    def test_03_pose_graph_loop_closure_reduces_drift(self) -> None:
        true_poses = [
            Pose2D(0.0, 0.0, 0.0),
            Pose2D(1.0, 0.0, 0.0),
            Pose2D(2.0, 0.0, math.pi / 2),
            Pose2D(2.0, 1.0, math.pi / 2),
            Pose2D(2.0, 2.0, math.pi),
            Pose2D(1.0, 2.0, math.pi),
            Pose2D(0.0, 2.0, -math.pi / 2),
            Pose2D(0.0, 1.0, -math.pi / 2),
        ]
        kfs, edges = [], []
        cur = Pose2D()
        for i, tp in enumerate(true_poses):
            if i > 0:
                td = tp.relative_to(true_poses[i - 1])
                dd = Pose2D(td.x + 0.03, td.y - 0.02, td.theta + 0.05)
                cur = cur.compose(dd)
                edges.append(PoseEdge(i - 1, i, dd, info_xy=40.0, info_theta=60.0, kind="odom"))
            kfs.append(Keyframe(kf_id=i, session_id="s1", pose=cur.copy(), raw_odom=cur.copy(), scan_2d=[], free_rays_2d=[], points_3d=[]))
        edges.append(PoseEdge(7, 0, true_poses[0].relative_to(true_poses[-1]), info_xy=200.0, info_theta=300.0, kind="loop"))
        before = kfs[-1].pose.distance_to(true_poses[-1])
        stats = optimize_pose_graph(kfs, edges, iterations=18)
        after = kfs[-1].pose.distance_to(true_poses[-1])
        self.assertLess(stats["chi2_after"], stats["chi2_before"] * 0.25)
        self.assertLess(after, before * 0.45)

    def test_04_autonomous_exploration_rooms_and_3d_voxels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge = SimulatedLoonaBridge(start_pose=Pose2D(1.1, 0.7, 0.0), seed=7)
            mgr = SpatialManager(state_dir=pathlib.Path(tmp), bridge=bridge)
            mgr.start_learning(auto_explore=True, additive=False, map_name="Apartament Test")
            for _ in range(900):
                mgr.step_once(dt=0.1)
                if mgr.mode == "idle":
                    break
            rooms = mgr.auto_segment_rooms()
            summary = mgr.get_summary()
            self.assertGreaterEqual(summary["stats"]["area_m2"], 12.0)
            self.assertGreaterEqual(summary["slam"]["voxels_3d"], 200)
            self.assertGreaterEqual(len(rooms), 2)
            self.assertTrue(any(lm["kind"] == "dock" for lm in summary["landmarks"]))

    def test_05_partial_additive_learning_and_relocalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            b1 = SimulatedLoonaBridge(start_pose=Pose2D(1.2, 0.75, 0.0), seed=11)
            m1 = SpatialManager(state_dir=pathlib.Path(tmp), bridge=b1)
            m1.start_learning(auto_explore=True, additive=False, map_name="Partial Home")
            for _ in range(160):
                m1.step_once(dt=0.1)
            m1.stop_all()
            rooms1 = m1.auto_segment_rooms()
            first_rid = rooms1[0]["room_id"]
            m1.rename_room(first_rid, "Sufragerie", color="#38bdf8", icon="🛋️")
            m1.add_nogo_zone("rect", 1.5, 1.4, 2.3, 2.1, label="Măsuță interzisă")
            area1 = m1.get_summary()["stats"]["area_m2"]
            vox1 = m1.get_summary()["slam"]["voxels_3d"]
            saved = m1.save_map("Partial Home")

            b2 = SimulatedLoonaBridge(start_pose=Pose2D(0.95, 0.65, 0.0), seed=22)
            b2.teleport_true_pose(Pose2D(1.35, 0.85, 0.6), reset_odom=True)
            m2 = SpatialManager(state_dir=pathlib.Path(tmp), bridge=b2)
            m2.load_map(saved["map_id"])
            res = m2.start_learning(auto_explore=True, additive=True, pose_hint=Pose2D(0.35, 0.15, 0.4))
            self.assertTrue(res["relocalizing"])

            converged, reloc_err = False, 999.0
            for _ in range(600):
                st = m2.step_once(dt=0.1)
                if st.get("converged"):
                    converged = True
                    tp = Pose2D(b2.true_pose.x - 0.95, b2.true_pose.y - 0.65, b2.true_pose.theta)
                    reloc_err = m2.slam.pose.distance_to(tp)
                if m2.mode == "idle":
                    break
            self.assertTrue(converged)
            self.assertLess(reloc_err, 0.45)
            m2.auto_segment_rooms()
            s2 = m2.get_summary()
            self.assertIn("Sufragerie", [r["name"] for r in s2["rooms"]])
            self.assertEqual(len(s2["no_go_zones"]), 1)
            self.assertGreater(s2["stats"]["area_m2"], area1 + 3.5)
            self.assertGreater(s2["slam"]["voxels_3d"], vox1 + 40)

    def test_06_split_merge_nogo_astar_and_navigation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bridge = SimulatedLoonaBridge(start_pose=Pose2D(1.2, 0.7, 0.0), seed=3)
            mgr = SpatialManager(state_dir=pathlib.Path(tmp), bridge=bridge)
            mgr.start_learning(auto_explore=True, additive=False)
            for _ in range(420):
                mgr.step_once(dt=0.1)
            mgr.stop_all()
            rooms = mgr.auto_segment_rooms()
            biggest = max(rooms, key=lambda r: r["area_m2"])
            bx0, by0, bx1, by1 = biggest["bbox"]
            if (bx1 - bx0) >= (by1 - by0):
                mid_x = 0.5 * (bx0 + bx1)
                after_split = mgr.split_room(mid_x, by0 - 0.2, mid_x, by1 + 0.2)
            else:
                mid_y = 0.5 * (by0 + by1)
                after_split = mgr.split_room(bx0 - 0.2, mid_y, bx1 + 0.2, mid_y)
            self.assertGreater(len(after_split), len(rooms))
            merged = mgr.merge_two_rooms(after_split[0]["room_id"], after_split[1]["room_id"], new_name="Zona Unită")
            self.assertEqual(merged["name"], "Zona Unită")

            goal = (biggest["anchor"][0], biggest["anchor"][1])
            mgr.add_nogo_zone("rect", goal[0] - 0.18, goal[1] - 0.18, goal[0] + 0.18, goal[1] + 0.18, label="Blocaj")
            path = plan_global_path(mgr.slam.grid_2d, mgr.slam.pose, goal, no_go_zones=mgr.slam.no_go_zones)
            if path:
                gx, gy = path[-1]
                self.assertFalse((goal[0] - 0.15 < gx < goal[0] + 0.15) and (goal[1] - 0.15 < gy < goal[1] + 0.15))

            mgr.slam.no_go_zones.clear()
            nav = mgr.navigate_to_room(mgr.get_summary()["rooms"][0]["room_id"])
            self.assertTrue(nav["ok"])
            for _ in range(250):
                mgr.step_once(dt=0.1)
                if mgr.mode == "idle":
                    break
            self.assertEqual(mgr.mode, "idle")

    def test_09_python38_syntax_compatibility(self) -> None:
        root = pathlib.Path(__file__).resolve().parents[1] / "loona_core" / "spatial"
        py_files = [p for p in root.glob("*.py") if not p.name.startswith(".")]
        self.assertGreaterEqual(len(py_files), 10)
        for p in py_files:
            ast.parse(p.read_text(encoding="utf-8"), filename=str(p), feature_version=(3, 8))

    def test_10_live_loona_vl53l5cx_hardware_frames(self) -> None:
        # Real VL53L5CX frame captured live on Loona at waist=300 facing wall (~1.2-1.6m) on flat floor
        wall_d = [
            1125, 1553, 1637, 1662,  925, 2159, 2063, 1035,
            1245, 1535, 1581, 1662, 1495, 1914, 1035,  961,
            1267, 1551, 1610, 1626, 1359, 2145, 1040, 1976,
            1237, 1545, 1580, 1654, 2159, 1111, 1930,  994,
            1202, 1189, 1505, 1169, 1485, 1140, 1026, 3773,
             440,  481,  476,  413,  414,  408,  432,  461,
             329,  332,  336,  345,  362,  368,  339,  330,
             260,  258,  266,  265,  268,  268,  258,  253,
        ]
        p_wall = project_tof_frame(ToFFrame(distances_mm=wall_d, statuses=[5] * 64, mount_pitch_deg=7.0))
        self.assertFalse(p_wall.cliff_detected)
        self.assertEqual(len(p_wall.obstacles_2d), 8)
        self.assertGreater(p_wall.min_front_obstacle_m, 0.90)  # floor r5 must NOT be a false 0.44m wall!

        # Real VL53L5CX frame captured live on Loona at waist=300 facing open room (>2.5m, r0..r4 status=255)
        open_d = [1500] * 40 + [440] * 8 + [340] * 8 + [260] * 8
        open_s = [255] * 40 + [10] * 8 + [5] * 8 + [5] * 8
        p_open = project_tof_frame(ToFFrame(distances_mm=open_d, statuses=open_s, mount_pitch_deg=7.0))
        self.assertFalse(p_open.cliff_detected)
        self.assertEqual(len(p_open.obstacles_2d), 0)
        self.assertEqual(len(p_open.free_rays_2d), 8)
        self.assertGreater(min(math.hypot(x, y) for x, y in p_open.free_rays_2d), 0.85)

        # Real VL53L5CX frame at head-up waist=400 (head_pitch_deg=+5.0 relative to 30): cliff disabled!
        up_s = [255] * 56 + [5, 5, 0, 5, 0, 10, 5, 5]
        up_d = [1500] * 56 + [365, 423, 430, 434, 455, 445, 390, 379]
        p_up = project_tof_frame(ToFFrame(distances_mm=up_d, statuses=up_s, mount_pitch_deg=7.0, head_pitch_deg=5.0))
        self.assertFalse(p_up.cliff_detected)

    def test_11_manual_joystick_preempts_autonomous_learning(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge())
            mgr.start_learning(auto_explore=True, additive=False)
            self.assertEqual(mgr.mode, "learning_auto")
            self.assertGreater(mgr._sweep_remaining_rad, 0.0)
            # Touching joystick forward must IMMEDIATELY yield autonomous mode & cancel sweep!
            res = mgr.set_manual_drive(0.30, 0.0, duration_s=0.45, record_to_map=True)
            self.assertEqual(res["mode"], "learning_guided")
            self.assertEqual(mgr.mode, "learning_guided")
            self.assertEqual(mgr._sweep_remaining_rad, 0.0)
            self.assertEqual(mgr.active_path, [])

    def test_12_guided_continue_trusted_pose_and_64zone_corner_stall(self) -> None:
        from loona_core.spatial.tof_odometry import ToFScanOdometry

        # 1. Guided Continue with trusted_pose=True MUST NOT trap user in 360° relocalizing!
        with tempfile.TemporaryDirectory() as td:
            mgr = SpatialManager(state_dir=pathlib.Path(td), bridge=SimulatedLoonaBridge())
            mgr.start_learning(auto_explore=False, additive=False)
            for _ in range(5):
                mgr.step_once(dt=0.1)
            mgr.stop_all(release_control=False)
            res = mgr.start_learning(auto_explore=False, additive=True, trusted_pose=True)
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "learning_guided")
            self.assertFalse(res.get("relocalizing"))

        # 2. 64-zone raw ToF corner-stall detection fires even with < 4 filtered obstacles_2d!
        odom = ToFScanOdometry()
        pinned_d = [180] * 40 + [260] * 24
        pinned_s = [5] * 64
        stalled = False
        for k in range(8):
            est = odom.estimate_step(
                timestamp=100.0 + k * 0.1,
                obstacles_2d=[],  # simulate nose-too-close / < 4 filtered obstacles!
                cmd_ds=0.025,
                cmd_dth=0.0,
                raw_dists_mm=pinned_d,
                raw_statuses=pinned_s,
            )
            if est.stalled:
                stalled = True
                break
        self.assertTrue(stalled, "64-zone raw ToF stall detector failed on pinned nose!")

    def test_13_real_loona_floor_arc_multipath_2hit_and_despeckle(self) -> None:
        from loona_core.spatial.occupancy_map import CELL_OCCUPIED, CELL_UNKNOWN, OccupancyMap2D
        from loona_core.spatial.planner import plan_global_path

        # 1. Pitched-up (+2.5 deg chassis squat) open room: row 5 (379..440 mm) MUST NOT stamp a 40 cm arc!
        squat_d = [1500] * 40 + [379, 408, 404, 379, 385, 412, 357, 393] + [305] * 8 + [245] * 8
        squat_s = [255] * 40 + [5] * 24
        p_squat = project_tof_frame(
            ToFFrame(distances_mm=squat_d, statuses=squat_s, mount_pitch_deg=7.0, head_pitch_deg=2.5)
        )
        self.assertEqual(len(p_squat.obstacles_2d), 0, f"Phantom floor arc stamped: {p_squat.obstacles_2d}")
        self.assertGreater(p_squat.min_front_obstacle_m, 1.5)

        # 2. Row 4 floor-grazing mixed pixels (566..661 mm) while row 3 sees real wall at 1317..1741 mm -> REJECTED!
        graze_d = (
            [1350] * 16
            + [1400, 1410, 1420, 1400, 1380, 1390, 1410, 1420]  # row 2 real wall ~1.4m
            + [1380, 1741, 1323, 1317, 1350, 1370, 1390, 1400]  # row 3 real wall ~1.35m
            + [1248, 599, 1740, 566, 661, 1312, 1331, 1434]     # row 4 grazing floor hits!
            + [410] * 8
            + [315] * 8
            + [250] * 8
        )
        p_graze = project_tof_frame(ToFFrame(distances_mm=graze_d, statuses=[5] * 64, mount_pitch_deg=7.0))
        self.assertGreater(p_graze.min_front_obstacle_m, 1.15, f"Row 4 grazing leaked: {p_graze.obstacles_2d}")

        # 3. Status=9 multipath spikes (>2.2m) & single-column flying pixel rejected on real Loona!
        spike_d = [1200] * 32 + [1200] * 8 + [410] * 8 + [315] * 8 + [250] * 8
        spike_s = [5] * 64
        # Inject status=9 multipath ghost on col 0 at 2600mm + flying-pixel spike on col 3 at 1950mm
        for rr in range(5):
            spike_d[rr * 8 + 0] = 2600
            spike_s[rr * 8 + 0] = 9
            spike_d[rr * 8 + 3] = 1950
        p_spike = project_tof_frame(ToFFrame(distances_mm=spike_d, statuses=spike_s, mount_pitch_deg=7.0))
        # Col 0 (status=9) and Col 3 (flying pixel +0.75m jump) both dropped -> 6 crisp wall cols at ~1.2m!
        self.assertEqual(len(p_spike.obstacles_2d), 6)
        self.assertTrue(all(0.9 < math.hypot(x, y) < 1.5 for x, y in p_spike.obstacles_2d))

        # 4. 2-hit confirmation (occ_lo=0.42): 1 hit stays UNKNOWN, 2 hits becomes OCCUPIED!
        g = OccupancyMap2D(resolution=0.05)
        g.integrate_scan(Pose2D(0.0, 0.0, 0.0), [(1.0, 0.0)], [], occ_lo=0.42)
        gx, gy = g.world_to_grid(1.0, 0.0)
        self.assertEqual(g.get_state(gx, gy), CELL_UNKNOWN)
        g.integrate_scan(Pose2D(0.0, 0.0, 0.0), [(1.0, 0.0)], [], occ_lo=0.42)
        self.assertEqual(g.get_state(gx, gy), CELL_OCCUPIED)

        # 5. Morphological costmap despeckling: isolated 1-cell white speck in open room NEVER blocks A*!
        g2 = OccupancyMap2D(resolution=0.05)
        for ix in range(-20, 21):
            for iy in range(-20, 21):
                g2.update_cell(ix, iy, -2.0)
        # Drop 2 isolated 1-cell low-confidence noise specks right across the center line
        g2.update_cell(0, 0, 2.85)  # -2.0 + 2.85 = +0.85 (>= 0.55 occupied, < 2.0 isolated speck!)
        g2.update_cell(0, 4, 2.85)
        self.assertEqual(g2.get_state(0, 0), CELL_OCCUPIED)
        self.assertNotIn((0, 0), g2.despeckled_occ_cells())
        path = plan_global_path(g2, Pose2D(-0.7, 0.0, 0.0), (0.7, 0.0), robot_radius_m=0.22, soft_margin_m=0.48)
        self.assertIsNotNone(path, "Isolated 1-cell noise speck falsely blocked A* path!")

    def test_16_p0_2_wide_field_post_turn_heading_snap_and_p0_5_stale_tof(self) -> None:
        from loona_core.spatial.models import SensorObservation
        from loona_core.spatial.slam_engine import HomeSLAMEngine
        from loona_core.spatial.tof_3d import ToFProjection

        # 1. P0-2: Build a crisp L-shaped room corner, perturb heading by +4.5 deg (11.8 cm at 1.5 m,
        # outside old +/-7.5 cm scan_field!), verify refine_post_turn_heading snaps within < 1.5 deg!
        eng = HomeSLAMEngine()
        corner_scan = [
            (1.50, -0.50), (1.50, -0.35), (1.50, -0.20), (1.50, -0.05),
            (1.50, 0.10), (1.45, 0.35), (1.20, 0.55), (0.95, 0.65),
        ]
        for _ in range(3):
            eng.grid_2d.integrate_scan(Pose2D(0.0, 0.0, 0.0), corner_scan, [], occ_lo=0.95, min_hits=1)
        # Robot physically at theta=0.0, but odometry thinks theta=+4.5 deg (+0.0785 rad)
        eng.pose = Pose2D(0.0, 0.0, math.radians(4.5))
        proj = ToFProjection(obstacles_2d=corner_scan, free_rays_2d=[], points_3d=[], valid=True)
        corr, accepted = eng.refine_post_turn_heading(proj, sigma_rad=math.radians(5.0))
        self.assertTrue(accepted, "Wide-field post-turn heading refinement did not accept clear 4.5 deg error!")
        self.assertLess(abs(math.degrees(eng.pose.theta)), 1.5, f"Residual heading error too large: {math.degrees(eng.pose.theta):.2f} deg")

        # 2. P0-5: Stale/missing ToF returns valid=False and NEVER erases occupied walls!
        stale_frame, src = ToFFrame(distances_mm=[0] * 64, statuses=[255] * 64, valid=False), "stale_invalid"
        occ_before = len(eng.grid_2d.occ_cells)
        res = eng.step(
            SensorObservation(timestamp=100.0, odom_pose=Pose2D(), tof=stale_frame, tof_source=src),
            mapping_enabled=True,
        )
        self.assertFalse(res["valid_tof"])
        self.assertEqual(res["min_front_m"], 0.0)
        self.assertEqual(len(eng.grid_2d.occ_cells), occ_before)

    def test_17_p0_6_low_obstacle_p1_4_mixed_pixel_and_p1_13_voxel_filter(self) -> None:
        from loona_core.spatial.occupancy_map import VoxelMap3D

        # 1. P0-6: Low obstacle (shoe/cable) on rows 6 & 7 significantly shorter than floor ref -> detected!
        low_d = [1800] * 40 + [390] * 8 + [305, 305, 195, 190, 200, 305, 305, 305] + [250, 250, 165, 160, 168, 250, 250, 250]
        low_s = [255] * 40 + [5] * 24
        p_low = project_tof_frame(ToFFrame(distances_mm=low_d, statuses=low_s, mount_pitch_deg=7.0))
        self.assertGreaterEqual(len(p_low.obstacles_2d), 2, "Low shoe/cable obstacle was misclassified as free floor!")
        self.assertLess(p_low.min_front_obstacle_m, 0.35)

        # 2. P1-4: Mixed foreground/background flying pixel (left=1.0m, mid=1.5m single-row, right=2.0m) rejected!
        mix_d = [1000, 1000, 1000, 1500, 2000, 2000, 2000, 2000] * 5 + [390] * 8 + [305] * 8 + [250] * 8
        mix_s = [5] * 64
        # Make col 3 single-row only (rows 0,1,2,4 invalid, only row 3 at 1500mm -> classic mixed pixel!)
        for rr in (0, 1, 2, 4):
            mix_s[rr * 8 + 3] = 255
        p_mix = project_tof_frame(ToFFrame(distances_mm=mix_d, statuses=mix_s, mount_pitch_deg=7.0))
        # No obstacle should land around x ~ 1.50 m
        mid_hits = [pt for pt in p_mix.obstacles_2d if 1.35 <= pt[0] <= 1.75]
        self.assertEqual(len(mid_hits), 0, f"Mixed foreground/background flying pixel leaked: {mid_hits}")

        # 3. P1-13: 3D voxel export filtered against despeckled 2D walls drops cleared open-room ghosts!
        vox = VoxelMap3D(voxel_size=0.08)
        for _ in range(3):
            vox.integrate_points(Pose2D(), [(1.0, 0.0, 0.3, 150, 160, 170), (0.3, 0.0, 0.3, 150, 160, 170)])
        wall_only = {(20, 0)}  # 1.0 m at 5 cm res; (0.3, 0.0) = (6, 0) is NOT in 2D walls!
        pts = vox.export_list(min_hits=2, valid_occ_2d=wall_only, grid_res=0.05)
        self.assertEqual(len(pts), 1)
        self.assertGreater(pts[0][0], 0.8)

    def test_18_p1_2_parallel_corridor_no_false_stall(self) -> None:
        from loona_core.spatial.tof_odometry import ToFScanOdometry

        # Acceptance test: 3.0 m straight travel in a 1.2 m corridor (outer cols see constant side walls,
        # front-center cols 2..5 see open corridor > 3.1 m / status 255) -> ZERO false stalls!
        odom = ToFScanOdometry()
        corridor_row = [680, 920, 3500, 3500, 3500, 3500, 920, 680]
        corridor_srow = [5, 5, 255, 255, 255, 255, 5, 5]
        dists = corridor_row * 5 + [390] * 8 + [305] * 8 + [250] * 8
        states = corridor_srow * 5 + [5] * 24

        total_ds = 0.0
        stalls = 0
        for k in range(150):  # 150 * 0.02 m = 3.00 m
            est = odom.check_stall_only(
                timestamp=10.0 + k * 0.1,
                cmd_ds=0.02,
                cmd_dth=0.0,
                raw_dists_mm=dists,
                raw_statuses=states,
                is_fresh_tof=True,
            )
            if est.stalled:
                stalls += 1
            total_ds += est.ds_m
        self.assertEqual(stalls, 0, "Parallel corridor falsely triggered linear stall!")
        self.assertAlmostEqual(total_ds, 3.00, delta=0.03)

    def test_19_p0_7_8_9_10_explorer_escape_blacklist_dijkstra_and_straight_vertices(self) -> None:
        from loona_core.spatial.explorer import best_unseen_heading_rad, detect_frontiers, select_next_exploration_goal
        from loona_core.spatial.occupancy_map import OccupancyMap2D
        from loona_core.spatial.planner import GlobalCostmap

        # 1. P0-8: 1-hit tentative obstacle (lo=0.42) is NOT a frontier; large ring splits <= 0.65 m!
        g = OccupancyMap2D(resolution=0.05)
        for gx in range(-18, 19):
            for gy in range(-18, 19):
                g.update_cell(gx, gy, -2.0)
        # Put a 1-hit tentative cell inside the open room (in log_odds with lo=0.42)
        g.log_odds[(0, 0)] = 0.42
        frontiers = detect_frontiers(g, Pose2D(0.0, 0.0, 0.0))
        # Large ring around (-18..18) MUST split into multiple compact clusters (<= 18 cells span)!
        self.assertGreaterEqual(len(frontiers), 4, "Surrounding frontier ring was not split!")
        for cl in frontiers:
            xs = [c[0] for c in cl.cells]
            ys = [c[1] for c in cl.cells]
            self.assertLessEqual(max(max(xs) - min(xs), max(ys) - min(ys)), 19)

        # 2. P0-8: best_unseen_heading_rad aims toward the open unknown side (+X) when -X/+Y/-Y are walled!
        g_dir = OccupancyMap2D(resolution=0.05)
        for gx in range(-8, 10):
            for gy in range(-8, 9):
                g_dir.update_cell(gx, gy, -2.0)
        for gy in range(-8, 9):
            g_dir.update_cell(-8, gy, 3.0)
        for gx in range(-8, 10):
            g_dir.update_cell(gx, -8, 3.0)
            g_dir.update_cell(gx, 8, 3.0)
        th_best, gain = best_unseen_heading_rad(g_dir, Pose2D(0.0, 0.0, math.pi))
        self.assertGreaterEqual(gain, 12)
        self.assertLess(abs(th_best), math.radians(35.0), f"Unseen heading did not face +X open side: {math.degrees(th_best):.1f} deg")

        # 3. P0-9: Expiring blacklist skips bucket before retry_after and re-enables after expiry!
        winner1, path1, _ = select_next_exploration_goal(g_dir, Pose2D(0.0, 0.0, 0.0), smooth_corners=False)
        self.assertIsNotNone(winner1)
        self.assertIsNotNone(path1)
        # Straight-segment mode (P0-10) produces crisp vertices (not dense 0.22 m resampled points)
        self.assertLessEqual(len(path1), 4)
        gx_w, gy_w = g_dir.world_to_grid(winner1.centroid_xy[0], winner1.centroid_xy[1])
        bkt = (gx_w // 7, gy_w // 7)
        bl_active = {bkt: (1, 1000.0)}
        bl_expired = {bkt: (1, 900.0)}
        # At now=950 -> active; at now=1050 -> expired!
        f_exp = detect_frontiers(g_dir, Pose2D(0.0, 0.0, 0.0), blacklist=bl_expired, now_ts=1050.0)
        self.assertTrue(any((c[0] // 7, c[1] // 7) == bkt for cl in f_exp for c in cl.cells))
        f_act = detect_frontiers(g_dir, Pose2D(0.0, 0.0, 0.0), blacklist=bl_active, now_ts=950.0)
        self.assertFalse(any((c[0] // 7, c[1] // 7) == bkt for cl in f_act for c in cl.cells))

        # 4. P1-6: Connected BFS snap_to_traversable NEVER jumps across a dividing wall into the next room!
        g_wall = OccupancyMap2D(resolution=0.05)
        for gx in range(0, 30):
            for gy in range(0, 20):
                g_wall.update_cell(gx, gy, -2.0)
        for gy in range(0, 20):
            g_wall.update_cell(10, gy, 3.0)  # solid dividing wall at gx=10
        # Narrow blocked pocket on left side (gx=8, gy=10 -> inside lethal inflation of gx=10 wall)
        # If we seal gx=0..8 with wall at gx=7, (8, 10) has NO traversable cell on the left side -> MUST return None (not jump across gx=10 to gx=14!)
        for gy in range(0, 20):
            g_wall.update_cell(7, gy, 3.0)
        cm = GlobalCostmap(g_wall, robot_radius_m=0.14)
        snapped = cm.snap_to_traversable(8, 10, max_radius=12)
        self.assertIsNone(snapped, f"snap_to_traversable jumped across a solid wall to {snapped}!")

    def test_20_carpet_uniform_floor_is_never_a_wall(self) -> None:
        # Thick carpet (~15 mm pile) at waist 28 deg shortens ALL bottom-row floor returns uniformly
        # (r5 ~285, r6 ~223, r7 ~183 mm). Previously this stamped phantom walls ~20 cm in front everywhere.
        d = [1500] * 40 + [285] * 8 + [223] * 8 + [183] * 8
        s = [255] * 40 + [5] * 24
        p = project_tof_frame(ToFFrame(distances_mm=d, statuses=s, mount_pitch_deg=7.0, head_pitch_deg=-1.0))
        self.assertEqual(len(p.obstacles_2d), 0, f"Carpet floor misclassified as obstacles: {p.obstacles_2d}")
        self.assertGreater(p.min_front_obstacle_m, 1.0)
        # A real shoe on that same carpet (local, 3 columns much shorter) MUST still be detected
        d2 = list(d)
        for col in (2, 3, 4):
            d2[48 + col] = 150
            d2[56 + col] = 125
        p2 = project_tof_frame(ToFFrame(distances_mm=d2, statuses=s, mount_pitch_deg=7.0, head_pitch_deg=-1.0))
        self.assertGreaterEqual(len(p2.obstacles_2d), 2)
        self.assertLess(p2.min_front_obstacle_m, 0.35)

    def test_21_flight_recorder_zip_and_offline_replay(self) -> None:
        import importlib.util
        import io as _io
        import zipfile as _zip

        with tempfile.TemporaryDirectory() as td:
            tdir = pathlib.Path(td)
            mgr = SpatialManager(state_dir=tdir / "state", bridge=SimulatedLoonaBridge())
            st = mgr.start_recording(label="unit test")
            self.assertTrue(st["ok"])
            self.assertTrue(mgr.recorder.active)
            mgr.start_learning(auto_explore=True, additive=False)
            for _ in range(160):
                mgr.step_once(dt=0.1)
            ui = mgr.get_full_ui_state(include_3d=False)
            self.assertTrue(ui["recording"]["active"])
            self.assertGreaterEqual(ui["recording"]["ticks"], 150)
            res = mgr.stop_recording()
            self.assertFalse(res["active"])
            sessions = mgr.list_recordings()
            self.assertEqual(len(sessions), 1)
            sid = sessions[0]["session_id"]
            data = mgr.recording_zip(sid)
            self.assertIsNotNone(data)
            names = _zip.ZipFile(_io.BytesIO(data)).namelist()
            for must in ("ticks.jsonl", "events.jsonl", "map_snapshots.jsonl", "meta.json", "final_map.json"):
                self.assertTrue(any(n.endswith(must) for n in names), f"{must} missing from ZIP: {names}")
            zpath = tdir / "rec.zip"
            zpath.write_bytes(data)

            spec = importlib.util.spec_from_file_location(
                "spatial_replay", str(pathlib.Path(__file__).resolve().parents[1] / "tools" / "spatial_replay.py")
            )
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            out = tdir / "replay"
            out.mkdir()
            rec = mod.Recording(zpath)
            m_cur = mod.replay(rec, "current", out, frames_every=4.0)
            m_odo = mod.replay(rec, "odom", out)
            self.assertGreaterEqual(m_cur["ticks"], 150)
            self.assertTrue((out / "map_current.png").read_bytes().startswith(b"\x89PNG"))
            self.assertTrue((out / "map_odom.png").exists())
            self.assertTrue(any((out / "frames_current").iterdir()))
            # Replay through the SAME ingest path must reproduce the live trajectory (deterministic)
            self.assertLess(m_cur["live_vs_replay_max_xy_m"], 0.10, m_cur["live_vs_replay_max_xy_m"])
            self.assertEqual(m_odo["accepted_corrections"], 0)
            self.assertTrue(mgr.delete_recording(sid))


    def test_23_hardware_realistic_sim_carpet_turns_and_wall_heading(self) -> None:
        import importlib.util
        import time as _t
        spec = importlib.util.spec_from_file_location(
            "loona_hw_sim", str(pathlib.Path(__file__).resolve().parents[1] / "tools" / "loona_hw_sim.py")
        )
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        m = mod.run_scenario("carpet", 60.0, seed=3, verbose=False)
        # Real clock must be restored for every other test
        from loona_core.spatial import bridges as _b, manager as _m
        self.assertIs(_b.time, _t)
        self.assertIs(_m.time, _t)
        self.assertGreater(m["ticks"], 350)
        self.assertEqual(m["false_cliff_ticks"], 0)
        self.assertLess(m["mean_heading_err_deg"], 6.0, m)
        self.assertLess(m["final_pos_err_m"], 0.45, m)
        self.assertGreater(m["map_precision_10cm"], 0.55, m)

    def test_24_carpet_edge_vs_shoe_pocket_escape_and_manhattan_guards(self) -> None:
        from loona_core.spatial.explorer import select_next_exploration_goal
        from loona_core.spatial.occupancy_map import OccupancyMap2D
        from loona_core.spatial.slam_engine import ManhattanHeadingEstimator, fit_wall_line_geom

        # 1. Scale-invariant carpet edge (22 mm thick rug on cols 0..3, parquet on cols 4..7):
        #    NEVER misclassified as a wall, even with row-6 status=255 quirk!
        d_edge = [1500] * 40 + [242, 242, 242, 242, 390, 390, 390, 390] + [189, 189, 189, 189, 305, 305, 305, 305] + [155, 155, 155, 155, 250, 250, 250, 250]
        s_edge = [255] * 40 + [5] * 8 + [255, 5, 255, 5, 5, 5, 5, 5] + [5] * 8
        p_edge = project_tof_frame(ToFFrame(distances_mm=d_edge, statuses=s_edge, mount_pitch_deg=7.0, head_pitch_deg=-1.0))
        self.assertEqual(len(p_edge.obstacles_2d), 0, f"22 mm carpet edge flagged as wall: {p_edge.obstacles_2d}")
        self.assertFalse(p_edge.cliff_detected)

        # 2. Local 8 cm shoe on parquet (row 5 shoots OVER shoe to 390 mm floor, row 6 has status=255 quirk,
        #    row 7 hits shoe at 175 mm on cols 3..5): MUST still be detected as obstacle!
        d_shoe = [1500] * 40 + [390] * 8 + [305] * 8 + [250, 250, 250, 175, 175, 175, 250, 250]
        s_shoe = [255] * 40 + [5] * 8 + [5, 5, 5, 255, 255, 255, 5, 5] + [5] * 8
        p_shoe = project_tof_frame(ToFFrame(distances_mm=d_shoe, statuses=s_shoe, mount_pitch_deg=7.0, head_pitch_deg=-1.0))
        self.assertGreaterEqual(len(p_shoe.obstacles_2d), 2, "Shoe hidden by row-6 quirk was missed!")
        self.assertLess(p_shoe.min_front_obstacle_m, 0.34)

        # 3. Pocket escape (rec3.zip fix): robot standing in a tiny isolated traversable pocket separated
        #    from the main room by a 1-cell inflation pinch MUST still find the room's frontiers!
        g = OccupancyMap2D(resolution=0.05)
        for gx in range(-20, 25):
            for gy in range(-20, 20):
                g.update_cell(gx, gy, -2.0)
        # Create an inflation pinch at gx=4 leaving a single isolated pocket at (0, 0) while leaving walls non-solid
        # across the gap (two chair legs at (4, -4) and (4, 4) -> 8 cells = 40 cm gap, blocked by 0.20 m radius!)
        g.update_cell(4, -4, 3.0)
        g.update_cell(4, -3, 3.0)
        g.update_cell(4, 4, 3.0)
        g.update_cell(4, 3, 3.0)
        g.update_cell(-4, 0, 3.0)
        g.update_cell(-4, 1, 3.0)
        g.update_cell(0, -5, 3.0)
        g.update_cell(0, 5, 3.0)
        w_cl, path, fronts = select_next_exploration_goal(
            g, Pose2D(0.0, 0.0, 0.0), robot_radius_m=0.17, soft_margin_m=0.35, smooth_corners=False, prefer_low_turns=True
        )
        self.assertGreater(len(fronts), 0)
        self.assertIsNotNone(w_cl, "Isolated inflation pocket caused premature exploration exit!")
        self.assertIsNotNone(path)

        # 4. fit_wall_line_geom returns unit outward normal (nx, ny) pointing away from robot
        pts_w = [(1.2 - 0.5 * y, y) for y in (-0.30, -0.20, -0.10, 0.0, 0.10, 0.20, 0.30)]
        fg = fit_wall_line_geom(pts_w)
        self.assertIsNotNone(fg)
        _ang, _rms, ninl, nx, ny, mx, my = fg  # type: ignore[misc]
        self.assertEqual(ninl, 7)
        self.assertAlmostEqual(math.hypot(nx, ny), 1.0, places=4)
        self.assertGreater(mx * nx + my * ny, 0.9)

        # 5. ManhattanHeadingEstimator: never re-locks from 6 frames at ONE heading (oblique object),
        #    but DOES re-lock once walls from >= 2 distinct headings (>= 25 deg apart) agree!
        mh = ManhattanHeadingEstimator()
        for _ in range(3):
            mh.observe(0.0, math.radians(0.5), 0.0, n_inliers=7)
        self.assertIsNotNone(mh.alpha)
        # 6 out-of-gate walls all at theta=0.0 (same heading) -> must NOT re-lock!
        for _ in range(7):
            res = mh.observe(0.0, math.radians(1.0), math.radians(18.0), n_inliers=7)
            self.assertIsNone(res)
        self.assertEqual(mh.relocks, 0)
        # Now observe matching +18 deg offset after turning to theta=90 deg -> MUST re-lock!
        relocked = mh.observe(math.radians(90.0), math.radians(1.0), math.radians(18.0), n_inliers=7)
        self.assertIsNotNone(relocked)
        self.assertEqual(mh.relocks, 1)


if __name__ == "__main__":
    unittest.main()
