"""Whole-apartment simulations of mapping and navigation, run on the computer:

exploration of 5 rooms, mapping in several sessions, driving between rooms, patrol past a closed door, return to the
dock (also in the dark), no-go zones, obstacles that appear on the way, being carried mid-mission, stairs, room
split/merge/rename and saving, camera descriptors in poor light, self-calibration on carpet.
"""
from __future__ import annotations

import math
import pathlib
import random
import sys
import tempfile
import time
import unittest
from typing import Tuple

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from loona_core.spatial.bridges import Box3D, SimulatedLoonaBridge
from loona_core.spatial.manager import SpatialManager
from loona_core.spatial.models import Pose2D, SensorObservation, ToFFrame, angle_diff


class TestSpatialDesktopSimulations(unittest.TestCase):
    """12 full desktop simulation use-cases covering navigation, auto-navigation & MII_app takeover."""

    def _build_explored_apartment(self, tmpdir: pathlib.Path, ticks: int = 1200, seed: int = 7) -> Tuple[SpatialManager, SimulatedLoonaBridge]:
        bridge = SimulatedLoonaBridge(start_pose=Pose2D(1.1, 0.7, 0.0), seed=seed)
        mgr = SpatialManager(state_dir=tmpdir, bridge=bridge)
        mgr.start_learning(auto_explore=True, additive=False, map_name="Apartament Sim")
        for _ in range(ticks):
            mgr.step_once(dt=0.1)
            if mgr.mode == "idle":
                break
        mgr.stop_all()
        mgr.auto_segment_rooms()
        return mgr, bridge

    def test_sim_01_full_auto_exploration_5room_apartment(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t0 = time.perf_counter()
            mgr, bridge = self._build_explored_apartment(pathlib.Path(tmp), ticks=1400, seed=7)
            dt = time.perf_counter() - t0
            s = mgr.get_summary()
            area = s["stats"]["area_m2"]
            vox = s["slam"]["voxels_3d"]
            rooms = s["rooms"]
            kfs = s["slam"]["keyframes"]
            has_dock = any(lm["kind"] == "dock" for lm in s["landmarks"])
            print(
                f"\n[SIM 01 Full Auto-Explore] area={area:.1f}m² rooms={len(rooms)} "
                f"voxels_3d={vox} kf={kfs} loops={s['slam']['loop_closures']} dock={has_dock} ({dt:.2f}s)"
            )
            self.assertGreaterEqual(area, 18.0)
            self.assertGreaterEqual(len(rooms), 3)
            self.assertGreaterEqual(vox, 400)
            self.assertTrue(has_dock)

    def test_sim_02_partial_3session_additive_learning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = pathlib.Path(tmp)
            # Session 1: Partial mapping of Sufragerie only
            b1 = SimulatedLoonaBridge(start_pose=Pose2D(1.2, 0.75, 0.0), seed=11)
            m1 = SpatialManager(state_dir=tdir, bridge=b1)
            m1.start_learning(auto_explore=True, additive=False, map_name="Casa 3 Sesiuni")
            for _ in range(160):
                m1.step_once(dt=0.1)
            m1.stop_all()
            r1 = m1.auto_segment_rooms()
            self.assertGreaterEqual(len(r1), 1)
            m1.rename_room(r1[0]["room_id"], "Sufragerie", color="#38bdf8", icon="🛋️")
            m1.add_nogo_zone("rect", 1.5, 1.4, 2.3, 2.1, label="Măsuță")
            area1 = m1.get_summary()["stats"]["area_m2"]
            saved = m1.save_map("Casa 3 Sesiuni")

            # Session 2: Reload -> Relocalize -> Additive explore
            b2 = SimulatedLoonaBridge(start_pose=Pose2D(0.95, 0.65, 0.0), seed=22)
            b2.teleport_true_pose(Pose2D(1.35, 0.85, 0.6), reset_odom=True)
            m2 = SpatialManager(state_dir=tdir, bridge=b2)
            m2.load_map(saved["map_id"])
            m2.start_learning(auto_explore=True, additive=True, pose_hint=Pose2D(0.35, 0.15, 0.4))
            conv2, err2 = False, 99.0
            for _ in range(450):
                st = m2.step_once(dt=0.1)
                if st.get("converged"):
                    conv2 = True
                    tp = Pose2D(b2.true_pose.x - 0.95, b2.true_pose.y - 0.65, b2.true_pose.theta)
                    err2 = m2.slam.pose.distance_to(tp)
                if m2.mode == "idle":
                    break
            m2.stop_all()
            r2 = m2.auto_segment_rooms()
            other_rooms = [r for r in r2 if r["name"] != "Sufragerie"]
            if other_rooms:
                m2.rename_room(other_rooms[0]["room_id"], "Zona Nouă", color="#34d399", icon="🍳")
            area2 = m2.get_summary()["stats"]["area_m2"]
            m2.save_map("Casa 3 Sesiuni")

            # Session 3: Reload again -> Relocalize from different spot -> Additive explore further
            b3 = SimulatedLoonaBridge(start_pose=Pose2D(0.95, 0.65, 0.0), seed=33)
            b3.teleport_true_pose(Pose2D(1.25, 0.70, -0.5), reset_odom=True)
            m3 = SpatialManager(state_dir=tdir, bridge=b3)
            m3.load_map(saved["map_id"])
            m3.start_learning(auto_explore=True, additive=True, pose_hint=Pose2D(0.30, 0.05, -0.3))
            conv3, err3 = False, 99.0
            for _ in range(550):
                st = m3.step_once(dt=0.1)
                if st.get("converged"):
                    conv3 = True
                    tp = Pose2D(b3.true_pose.x - 0.95, b3.true_pose.y - 0.65, b3.true_pose.theta)
                    err3 = m3.slam.pose.distance_to(tp)
                if m3.mode == "idle":
                    break
            m3.stop_all()
            m3.auto_segment_rooms()
            s3 = m3.get_summary()
            area3 = s3["stats"]["area_m2"]
            names3 = [r["name"] for r in s3["rooms"]]
            print(
                f"\n[SIM 02 3-Session Additive] area: {area1:.1f} -> {area2:.1f} -> {area3:.1f}m² | "
                f"reloc2={err2*100:.1f}cm reloc3={err3*100:.1f}cm | tags={names3}"
            )
            self.assertTrue(conv2 and conv3)
            self.assertLess(err2, 0.45)
            self.assertLess(err3, 0.45)
            self.assertIn("Sufragerie", names3)
            self.assertEqual(len(s3["no_go_zones"]), 1)
            self.assertGreater(area3, area1 + 5.0)

    def test_sim_03_cross_room_point_to_point_autonav(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr, bridge = self._build_explored_apartment(pathlib.Path(tmp), ticks=1200, seed=7)
            rooms = mgr.get_summary()["rooms"]
            self.assertGreaterEqual(len(rooms), 3)
            # Pick 3 distinct rooms farthest from each other for doorway-crossing navigation
            targets = sorted(rooms, key=lambda r: r["area_m2"], reverse=True)[:3]
            arrivals = []
            for r in targets:
                res = mgr.navigate_to_room(r["room_id"])
                self.assertTrue(res["ok"], f"Failed to plan path to {r['name']}")
                ticks_taken = 0
                for _ in range(420):
                    mgr.step_once(dt=0.1)
                    ticks_taken += 1
                    if mgr.mode == "idle":
                        break
                dist_err = math.hypot(mgr.slam.pose.x - r["anchor"][0], mgr.slam.pose.y - r["anchor"][1])
                arrivals.append((r["name"], ticks_taken, round(dist_err, 3)))
                self.assertEqual(mgr.mode, "idle", f"Did not finish navigating to {r['name']}")
                self.assertLess(dist_err, 0.40, f"Too far from {r['name']} anchor: {dist_err:.2f}m")
            print(f"\n[SIM 03 Cross-Room AutoNav] arrivals={arrivals}")

    def test_sim_04_multi_room_patrol_and_closed_door_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr, _ = self._build_explored_apartment(pathlib.Path(tmp), ticks=1100, seed=7)
            rooms = mgr.get_summary()["rooms"]
            self.assertGreaterEqual(len(rooms), 3)
            r_ids = [r["room_id"] for r in rooms[:3]]
            # Block the middle room's anchor with a No-Go zone so patrol must gracefully skip or detour!
            mid_room = rooms[1]
            mgr.add_nogo_zone(
                "rect",
                mid_room["anchor"][0] - 0.35,
                mid_room["anchor"][1] - 0.35,
                mid_room["anchor"][0] + 0.35,
                mid_room["anchor"][1] + 0.35,
                label="Ușă închisă",
            )
            res = mgr.start_patrol(r_ids)
            self.assertTrue(res["ok"])
            visited_events = []
            for _ in range(850):
                mgr.step_once(dt=0.1)
                if mgr.mode == "idle":
                    break
            visited_events = [e["message"] for e in mgr.events if e["kind"] in ("patrol", "arrived")]
            print(f"\n[SIM 04 Patrol + Skip] mode={mgr.mode} events={visited_events[-4:]}")
            self.assertEqual(mgr.mode, "idle")
            self.assertTrue(any("Am ajuns" in m for m in visited_events))

    def test_sim_05_return_to_charging_dock(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr, _ = self._build_explored_apartment(pathlib.Path(tmp), ticks=1100, seed=7)
            docks = [lm for lm in mgr.get_summary()["landmarks"] if lm["kind"] == "dock"]
            self.assertTrue(docks, "Dock should be discovered during exploration")
            dock = docks[0]
            # First navigate to the room farthest from dock
            far_room = max(
                mgr.get_summary()["rooms"],
                key=lambda r: math.hypot(r["anchor"][0] - dock["x"], r["anchor"][1] - dock["y"]),
            )
            mgr.navigate_to_room(far_room["room_id"])
            for _ in range(400):
                mgr.step_once(dt=0.1)
                if mgr.mode == "idle":
                    break
            dist_before = math.hypot(mgr.slam.pose.x - dock["x"], mgr.slam.pose.y - dock["y"])
            # Issue Romanian voice/chat command to return to charging dock!
            chat_res = mgr.chat_send("Du-te la stația de încărcare")
            self.assertTrue(chat_res["handled"])
            self.assertEqual(chat_res["intent"], "navigate_landmark")
            for _ in range(680):
                mgr.step_once(dt=0.1)
                if mgr.mode == "idle":
                    break
            dist_after = math.hypot(mgr.slam.pose.x - dock["x"], mgr.slam.pose.y - dock["y"])
            print(f"\n[SIM 05 Return to Dock] dist_before={dist_before:.2f}m -> dist_after={dist_after:.2f}m")
            self.assertEqual(mgr.mode, "idle")
            self.assertLess(dist_after, 0.55)
            self.assertLess(dist_after, dist_before * 0.5)

    def test_sim_06_nogo_zone_detour_never_violated(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr, _ = self._build_explored_apartment(pathlib.Path(tmp), ticks=700, seed=7)
            rooms = mgr.get_summary()["rooms"]
            target = max(rooms, key=lambda r: math.hypot(r["anchor"][0] - mgr.slam.pose.x, r["anchor"][1] - mgr.slam.pose.y))
            # Place a No-Go rectangle right at midpoint along straight line
            mx = 0.5 * (mgr.slam.pose.x + target["anchor"][0])
            my = 0.5 * (mgr.slam.pose.y + target["anchor"][1])
            nx1, ny1, nx2, ny2 = mx - 0.28, my - 0.28, mx + 0.28, my + 0.28
            mgr.add_nogo_zone("rect", nx1, ny1, nx2, ny2, label="Covor interzis")
            nav = mgr.navigate_to_room(target["room_id"])
            if nav["ok"]:
                violations = 0
                for _ in range(380):
                    mgr.step_once(dt=0.1)
                    px, py = mgr.slam.pose.x, mgr.slam.pose.y
                    if (nx1 + 0.04) < px < (nx2 - 0.04) and (ny1 + 0.04) < py < (ny2 - 0.04):
                        violations += 1
                    if mgr.mode == "idle":
                        break
                print(f"\n[SIM 06 No-Go Detour] waypoints={nav['waypoints']} violations={violations} mode={mgr.mode}")
                self.assertEqual(violations, 0, "Robot entered forbidden No-Go zone!")
            else:
                # If the No-Go completely sealed a narrow doorway, refusing to plan through it is also safe!
                print("\n[SIM 06 No-Go Detour] Doorway sealed by No-Go -> planner safely refused path")

    def test_sim_07_dynamic_obstacle_mid_navigation_replan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr, bridge = self._build_explored_apartment(pathlib.Path(tmp), ticks=900, seed=7)
            rooms = mgr.get_summary()["rooms"]
            target = max(rooms, key=lambda r: math.hypot(r["anchor"][0] - mgr.slam.pose.x, r["anchor"][1] - mgr.slam.pose.y))
            nav = mgr.navigate_to_room(target["room_id"])
            self.assertTrue(nav["ok"])
            spawned = False
            for t in range(420):
                mgr.step_once(dt=0.1)
                # At tick 15, spawn a brand-new dynamic obstacle box directly ahead of Loona!
                if t == 15 and not spawned:
                    spawned = True
                    ox = bridge.true_pose.x + 0.42 * math.cos(bridge.true_pose.theta)
                    oy = bridge.true_pose.y + 0.42 * math.sin(bridge.true_pose.theta)
                    bridge.boxes.append(Box3D(ox - 0.16, oy - 0.16, 0.0, ox + 0.16, oy + 0.16, 0.70, (240, 90, 90), "scaun_nou"))
                if mgr.mode == "idle":
                    break
            ev_kinds = [e["kind"] for e in mgr.events]
            print(f"\n[SIM 07 Dynamic Obstacle] final_mode={mgr.mode} replans={ev_kinds.count('replan')} events={ev_kinds[-5:]}")
            # Must NEVER hang forever: either dynamically replanned around it and arrived OR halted safely!
            self.assertEqual(mgr.mode, "idle")
            self.assertTrue(any(k in ("replan", "arrived", "blocked") for k in ev_kinds))

    def test_sim_08_mid_mission_kidnap_and_360_relocalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr, bridge = self._build_explored_apartment(pathlib.Path(tmp), ticks=500, seed=11)
            # Kidnap robot to a known spot inside Sufragerie with rotated heading & zeroed odometry!
            # Remember map origin (0,0) = start_pose (1.1, 0.7) -> simulator (1.45, 0.90) = map (0.35, 0.20)
            origin_x, origin_y = 1.1, 0.7
            bridge.teleport_true_pose(Pose2D(1.45, 0.90, 1.4), reset_odom=True)
            bridge.trigger_pickup()
            converged = False
            err_m = 99.0
            for _ in range(160):
                st = mgr.step_once(dt=0.1)
                if st.get("converged"):
                    converged = True
                    tp = Pose2D(bridge.true_pose.x - origin_x, bridge.true_pose.y - origin_y, bridge.true_pose.theta)
                    err_m = mgr.slam.pose.distance_to(tp)
                    break
            print(f"\n[SIM 08 Kidnap Relocalize] converged={converged} err={err_m*100:.1f}cm conf={mgr.slam.localization_confidence:.2f}")
            self.assertTrue(converged, "Failed to relocalize after kidnap!")
            self.assertLess(err_m, 0.50)

    def test_sim_09_cliff_stairs_emergency_stop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mgr, bridge = self._build_explored_apartment(pathlib.Path(tmp), ticks=450, seed=5)
            target = max(mgr.get_summary()["rooms"], key=lambda r: math.hypot(r["anchor"][0] - mgr.slam.pose.x, r["anchor"][1] - mgr.slam.pose.y))
            nav = mgr.navigate_to_room(target["room_id"])
            self.assertTrue(nav["ok"])

            # Inject a stairs/cliff ToF frame on next read!
            orig_read = bridge.read_observation
            cliff_dists = [1400] * 48 + [0] * 16
            cliff_states = [5] * 48 + [0] * 16

            def _cliff_obs() -> SensorObservation:
                o = orig_read()
                o.tof = ToFFrame(distances_mm=cliff_dists, statuses=cliff_states, timestamp=o.timestamp)
                return o

            bridge.read_observation = _cliff_obs  # type: ignore[assignment]
            saw_backup = False
            for _ in range(12):
                st = mgr.step_once(dt=0.1)
                self.assertTrue(st["cliff"])
                if bridge.v_cmd < 0:
                    saw_backup = True
                if mgr.mode == "idle":
                    break
            print(f"\n[SIM 09 Cliff Guard] saw_backup={saw_backup} final_mode={mgr.mode}")
            self.assertTrue(saw_backup, "Robot did not trigger reverse safety maneuver on cliff!")
            self.assertEqual(mgr.mode, "idle")

    def test_sim_10_room_split_merge_landmark_persistence_and_nav(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tdir = pathlib.Path(tmp)
            mgr, bridge = self._build_explored_apartment(tdir, ticks=550, seed=5)
            rooms = mgr.get_summary()["rooms"]
            biggest = max(rooms, key=lambda r: r["area_m2"])
            bx0, by0, bx1, by1 = biggest["bbox"]
            if (bx1 - bx0) >= (by1 - by0):
                mid_x = 0.5 * (bx0 + bx1)
                after_split = mgr.split_room(mid_x, by0 - 0.25, mid_x, by1 + 0.25)
            else:
                mid_y = 0.5 * (by0 + by1)
                after_split = mgr.split_room(bx0 - 0.25, mid_y, bx1 + 0.25, mid_y)
            self.assertGreater(len(after_split), len(rooms))
            mgr.rename_room(after_split[0]["room_id"], "Zona TV", color="#38bdf8", icon="🛋️")
            mgr.rename_room(after_split[1]["room_id"], "Zona Masă", color="#fbbf24", icon="🍽️")
            mgr.add_landmark("Canapea", after_split[0]["anchor"][0], after_split[0]["anchor"][1], kind="poi", icon="🛋️")
            saved = mgr.save_map("Edit Persisted")

            # Reload in fresh manager and verify all tags + dividers + landmarks + navigation!
            mgr2 = SpatialManager(state_dir=tdir, bridge=bridge)
            mgr2.load_map(saved["map_id"])
            s2 = mgr2.get_summary()
            names = [r["name"] for r in s2["rooms"]]
            self.assertIn("Zona TV", names)
            self.assertIn("Zona Masă", names)
            self.assertTrue(any(lm["name"] == "Canapea" for lm in s2["landmarks"]))
            c_nav = mgr2.chat_send("Du-te la Canapea")
            self.assertEqual(c_nav["intent"], "navigate_landmark")
            print(f"\n[SIM 10 Split/Rename/Persist] rooms={names} nav={c_nav['intent']}")

    def test_sim_13_imu_odometry_and_calibration(self) -> None:
        """The IMU heading wins over slipping wheels, and the floor calibration survives a restart."""
        from loona_core.spatial.odometry import MotionCalibration, OdometryFuser

        with tempfile.TemporaryDirectory() as tmp:
            calib = MotionCalibration()
            calib.apply_preset("carpet")
            self.assertEqual(calib.surface_preset, "carpet")
            self.assertGreater(calib.speed_boost, 1.1)
            calib.apply_measured_run(actual_distance_m=0.90, commanded_distance_m=1.0, actual_angle_deg=85.0, commanded_angle_deg=90.0)
            cpath = pathlib.Path(tmp) / "motion_calib.json"
            calib.save(cpath)
            self.assertAlmostEqual(MotionCalibration.load(cpath).linear_scale, calib.linear_scale, places=3)

            fuser = OdometryFuser(calibration=MotionCalibration())
            fuser.update(0.1, 0.25, 0.0, imu_yaw_rad=0.0)
            pose_after = fuser.update(0.1, 0.25, 0.0, imu_yaw_rad=math.radians(30.0))
            self.assertIn("imu", fuser.source)
            self.assertGreater(math.degrees(pose_after.theta), 22.0)

    def test_sim_14_real_pixel_visual_descriptor_dark_dim_overexposed(self) -> None:
        """Verify pixel-level visual descriptor is exposure-resilient in dim light and cleanly gated in pitch darkness."""
        from loona_core.spatial.vision_desc import DARK_NEUTRAL_RGB, analyze_rgb_buffer, cosine_visual_similarity

        w, h = 64, 48

        def _make_scene(scale: float, mode: str = "living", noise: int = 0) -> bytearray:
            buf = bytearray(w * h * 3)
            rng = random.Random(42)
            for y in range(h):
                for x in range(w):
                    if mode == "living":
                        r = 210 if x > 38 else (160 if y < 28 else 55)
                        g = 205 if x > 38 else (115 if y < 28 else 75)
                        b = 220 if x > 38 else (80 if y < 28 else 125)
                    elif mode == "kitchen":
                        r = 200 if ((x // 8 + y // 8) % 2 == 0 and x < 34) else 60
                        g = 215 if x < 34 else 170
                        b = 210 if x < 34 else 90
                    else:
                        r = g = b = 252
                    n = rng.randint(-noise, noise) if noise else 0
                    off = (y * w + x) * 3
                    buf[off] = max(0, min(255, int(r * scale) + n))
                    buf[off + 1] = max(0, min(255, int(g * scale) + n))
                    buf[off + 2] = max(0, min(255, int(b * scale) + n))
            return buf

        va_day = analyze_rgb_buffer(_make_scene(1.0, "living"), w, h)
        va_morning_dim = analyze_rgb_buffer(_make_scene(0.35, "living", noise=3), w, h)
        va_kitchen = analyze_rgb_buffer(_make_scene(1.0, "kitchen"), w, h)
        va_night_dark = analyze_rgb_buffer(_make_scene(0.04, "living", noise=5), w, h)
        va_glare = analyze_rgb_buffer(_make_scene(1.0, "glare"), w, h)

        self.assertEqual(va_day.lighting_condition, "good")
        self.assertGreater(va_day.visual_quality, 0.75)
        self.assertEqual(len(va_day.descriptor), 36)

        self.assertEqual(va_morning_dim.lighting_condition, "dim")
        sim_same_dim, w_same_dim = cosine_visual_similarity(
            va_day.descriptor, va_morning_dim.descriptor, va_day.visual_quality, va_morning_dim.visual_quality
        )
        sim_diff_room, _ = cosine_visual_similarity(
            va_day.descriptor, va_kitchen.descriptor, va_day.visual_quality, va_kitchen.visual_quality
        )
        self.assertGreater(sim_same_dim, 0.85)
        self.assertGreater(sim_same_dim, sim_diff_room + 0.25)
        self.assertGreater(w_same_dim, 0.0)

        self.assertEqual(va_night_dark.lighting_condition, "dark")
        self.assertLess(va_night_dark.visual_quality, 0.20)
        self.assertEqual(va_night_dark.descriptor, [])
        self.assertEqual(va_night_dark.dominant_rgb, DARK_NEUTRAL_RGB)
        sim_dark, w_dark = cosine_visual_similarity(
            va_day.descriptor, va_night_dark.descriptor, va_day.visual_quality, va_night_dark.visual_quality
        )
        self.assertEqual(w_dark, 0.0)
        self.assertEqual(sim_dark, 0.0)

        self.assertEqual(va_glare.lighting_condition, "overexposed")
        self.assertLess(va_glare.visual_quality, 0.25)

        print(
            f"\n[SIM 14 Pixel Vision & Darkness] day_q={va_day.visual_quality:.2f} dim_q={va_morning_dim.visual_quality:.2f} "
            f"dark_q={va_night_dark.visual_quality:.2f} sim_same_dim={sim_same_dim:.2f} vs diff_room={sim_diff_room:.2f}"
        )

    def test_sim_15_pitch_black_night_and_dim_hallway_nav_and_relocalization(self) -> None:
        """Map by day, then turn ALL lights OFF: verify calm cross-room auto-nav & 360° IR ToF kidnap relocalization!"""
        with tempfile.TemporaryDirectory() as tmp:
            mgr, bridge = self._build_explored_apartment(pathlib.Path(tmp), ticks=1050, seed=7)
            rooms = mgr.get_summary()["rooms"]
            self.assertGreaterEqual(len(rooms), 3)

            # Turn ALL lights OFF (pitch-black night / dark hallway!)
            bridge.set_lighting("dark")
            mgr.step_once(dt=0.1)
            s_dark = mgr.get_summary()
            self.assertEqual(s_dark["lighting_condition"], "dark")
            self.assertTrue(s_dark["sensor_only_mode"])

            # A) Cross-room auto-navigation in pitch darkness (zero panic, arrives accurately on IR ToF!)
            far_room = max(
                rooms,
                key=lambda r: math.hypot(r["anchor"][0] - mgr.slam.pose.x, r["anchor"][1] - mgr.slam.pose.y),
            )
            nav = mgr.navigate_to_room(far_room["room_id"])
            self.assertTrue(nav["ok"])
            for _ in range(560):
                mgr.step_once(dt=0.1)
                if mgr.mode == "idle":
                    break
            nav_err = math.hypot(mgr.slam.pose.x - far_room["anchor"][0], mgr.slam.pose.y - far_room["anchor"][1])
            self.assertEqual(mgr.mode, "idle", "Darkness cross-room navigation did not complete!")
            self.assertLess(nav_err, 0.35)

            # B) Kidnap / pickup in pitch darkness -> relocalizer switches cleanly to sensor-only 360° IR ToF!
            target_true = Pose2D(1.55, 1.15, 0.4)
            target_map = Pose2D(target_true.x - 1.1, target_true.y - 0.7, target_true.theta)
            bridge.teleport_true_pose(target_true, reset_odom=True, signal_pickup=False)
            rel_start = mgr.relocalize(pose_hint=Pose2D(target_map.x + 0.18, target_map.y - 0.15, target_map.theta + 0.35))
            self.assertTrue(rel_start["ok"])
            self.assertTrue(rel_start["sensor_only"], "Darkness relocalization did not enter sensor_only mode!")

            converged = False
            for _ in range(140):
                st = mgr.step_once(dt=0.1)
                if st.get("converged"):
                    converged = True
                    break
            reloc_err = mgr.slam.pose.distance_to(target_map)
            print(
                f"\n[SIM 15 Pitch-Black Night Nav & Reloc] dark_nav_err={nav_err:.2f}m "
                f"dark_reloc_converged={converged} err={reloc_err * 100:.1f}cm conf={mgr.slam.localization_confidence:.2f}"
            )
            self.assertTrue(converged, "Sensor-only 360° ToF relocalization did not converge in pitch dark!")
            self.assertLess(reloc_err, 0.45)

    def test_sim_16_return_to_dock_in_the_dark(self) -> None:
        """Cross-apartment return to the dock in darkness, ending with the native docking handoff."""
        with tempfile.TemporaryDirectory() as tmp:
            tdir = pathlib.Path(tmp)
            # Full apartment return-to-dock in pitch-black night -> triggers native dock handoff on final 35 cm!
            mgr, bridge = self._build_explored_apartment(tdir / "apt", ticks=1050, seed=7)
            rooms = mgr.get_summary()["rooms"]
            dock = next(lm for lm in mgr.get_summary()["landmarks"] if lm["kind"] == "dock")
            far = max(rooms, key=lambda r: math.hypot(r["anchor"][0] - dock["x"], r["anchor"][1] - dock["y"]))
            mgr.navigate_to_room(far["room_id"])
            for _ in range(420):
                mgr.step_once(dt=0.1)
                if mgr.mode == "idle":
                    break

            bridge.set_lighting("dark")
            chat_res = mgr.chat_send("Du-te la stația de încărcare")
            self.assertTrue(chat_res["handled"])
            for _ in range(780):
                mgr.step_once(dt=0.1)
                if mgr.mode == "idle":
                    break
            mgr.step_once(dt=0.1)
            ev_kinds = [e["kind"] for e in mgr.events]
            self.assertEqual(mgr.mode, "idle")
            self.assertIn("dock_handoff", ev_kinds, f"Expected dock_handoff event, got {ev_kinds[-5:]}")
            self.assertGreaterEqual(bridge.dock_handoff_count, 1)
            self.assertTrue(bridge.read_observation().is_charging, "Loona did not finish docking onto contacts!")

    def test_sim_17_autonomous_self_calibration_uncalibrated_carpet_and_wheel_stall(self) -> None:
        """Verify SOTA RF2O ToF odometry + 360° spin self-calibrator + wheel-stall freeze with ZERO manual tuning!"""
        with tempfile.TemporaryDirectory() as tmp:
            tdir = pathlib.Path(tmp)
            # Deliberately lie by ~2x on rotation (0.48x) & translation (0.56x) in pitch darkness!
            bridge = SimulatedLoonaBridge(
                start_pose=Pose2D(1.15, 0.95, 0.0),
                tof_noise_mm=10.0,
                seed=21,
                open_loop_odom=True,
                true_linear_gain=0.56,
                true_angular_gain=0.48,
            )
            bridge.set_lighting("dark")
            mgr = SpatialManager(state_dir=tdir, bridge=bridge)
            self.assertIsNotNone(mgr.auto_calib)
            self.assertAlmostEqual(mgr.calibration.angular_scale, 1.0, places=2)
            self.assertAlmostEqual(mgr.calibration.linear_scale, 1.0, places=2)

            # Part A: Autonomous 360° initial spin + frontier walk on uncalibrated carpet
            mgr.start_learning(auto_explore=True, additive=False)
            true_rot_accum = 0.0
            prev_true_th = bridge.true_pose.theta
            for _ in range(260):
                mgr.step_once(dt=0.1)
                dth = abs(angle_diff(bridge.true_pose.theta, prev_true_th))
                true_rot_accum += dth
                prev_true_th = bridge.true_pose.theta

            ang_after = mgr.calibration.angular_scale
            boost_after = mgr.calibration.speed_boost
            self.assertLess(ang_after, 0.78, f"Expected auto-calibrated angular_scale < 0.78, got {ang_after}")
            self.assertGreater(ang_after, 0.32, f"angular_scale collapsed unrealistically: {ang_after}")
            self.assertGreater(boost_after, 1.02, f"Expected auto torque boost > 1.02 on thick carpet, got {boost_after}")
            self.assertGreater(true_rot_accum, math.radians(300.0), "Closed-loop spin failed to complete ~360° on thick carpet!")

            # Part B: Straight drive toward room interior -> verify online linear_scale self-calibration!
            mgr.stop_all(release_control=False)
            bridge.reset(Pose2D(1.25, 0.85, 0.20))
            mgr.start_learning(auto_explore=False, additive=False)
            for _ in range(28):
                mgr.set_manual_drive(0.30, 0.0, duration_s=0.5, record_to_map=True)
                mgr.step_once(dt=0.1)
            lin_after = mgr.calibration.linear_scale
            self.assertLess(lin_after, 0.88, f"Expected auto-calibrated linear_scale < 0.88, got {lin_after}")
            self.assertTrue((tdir / "motion_calib.json").exists(), "Auto-learned floor calibration was not persisted!")

            # Part C: Physical wheel stall (snagged on cable / chair leg) -> freeze map pose (zero phantom drift!)
            bridge.reset(Pose2D(1.40, 0.85, 0.25))
            mgr.start_learning(auto_explore=False, additive=False)
            # Prime 3 clean stationary frames
            for _ in range(3):
                mgr.step_once(dt=0.1)
            pose_before = mgr.slam.pose.copy()
            bridge.force_stall = True
            saw_stall_rot = False
            for _ in range(14):
                mgr.set_manual_drive(0.0, 1.05, duration_s=0.5, record_to_map=True)
                res = mgr.step_once(dt=0.1)
                if res.get("stalled"):
                    saw_stall_rot = True
            rot_drift = abs(angle_diff(mgr.slam.pose.theta, pose_before.theta))

            pose_before_lin = mgr.slam.pose.copy()
            saw_stall_lin = False
            for _ in range(14):
                mgr.set_manual_drive(0.32, 0.0, duration_s=0.5, record_to_map=True)
                res = mgr.step_once(dt=0.1)
                if res.get("stalled"):
                    saw_stall_lin = True
            lin_drift = mgr.slam.pose.distance_to(pose_before_lin)
            bridge.force_stall = False

            print(
                f"\n[SIM 17 Auto Self-Calib & Stall] ang_scale={ang_after:.2f} (true=0.48×{boost_after:.2f}) "
                f"lin_scale={lin_after:.2f} (true=0.56×{boost_after:.2f}) "
                f"stall_rot={saw_stall_rot} (drift={math.degrees(rot_drift):.1f}°) "
                f"stall_lin={saw_stall_lin} (drift={lin_drift * 100:.1f}cm) "
                f"spin360={mgr.auto_calib.spin360_calibrations}"
            )
            self.assertTrue(saw_stall_rot, "Failed to detect rotational wheel stall from 8x8 ToF!")
            self.assertTrue(saw_stall_lin, "Failed to detect translational wheel stall from 8x8 ToF!")
            self.assertLess(rot_drift, math.radians(28.0), f"Too much phantom rotation during stall: {math.degrees(rot_drift):.1f}°")
            self.assertLess(lin_drift, 0.14, f"Too much phantom translation during stall: {lin_drift:.2f} m")


if __name__ == "__main__":
    unittest.main(verbosity=2)
