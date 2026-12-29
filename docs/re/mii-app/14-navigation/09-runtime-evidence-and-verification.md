# 09 — Runtime Evidence, Decompilation Artifacts, and Verification Status

**Scope:** what was actually observed in the dumped robot filesystem and decompiled binaries versus what remains unverified. Analysis only; no robot/firmware/code changes.

## 1. Local files inspected (`VERIFIED-FILE`)

- `/app/MII/1.5.22.MII/solution_configs/navigation/tof.json` — 1,898 bytes (only file in `solution_configs/navigation/`).
- `/app/MII/1.5.22.MII/lib/libNavigation_algorithm.so` — 972,496 bytes.
- `/app/MII/1.5.22.MII/lib/libTof_algorithm.so` — 1,138,976 bytes.
- `/app/MII/1.5.22.MII/lib/libexploration.so` — 1,807,440 bytes.
- `/app/MII/1.5.22.MII/lib/libexploration_direction.so` — 1,935,560 bytes.
- `/app/MII/1.5.22.MII/lib/libexploration_tracking.so` — 1,817,720 bytes.
- `/app/MII/1.5.22.MII/lib/libexploration_edge_left.so` — 1,808,976 bytes.
- `/app/MII/1.5.22.MII/lib/libexploration_edge_right.so` — 1,804,736 bytes.
- `/app/MII/1.5.22.MII/lib/libdetect_vision_relocalization.so` — 1,769,768 bytes.
- `/app/MII/1.5.22.MII/lib/libteleoperation.so` — present in app lib directory (readelf/nm/strings inspected).
- `/app/MII/1.5.22.MII/lib/libIMUCorrection.so` — 446,240 bytes; `/app/MII/1.5.22.MII/lib/libtof_manager.so` — 153,144 bytes.
- `/var/volatile/tmp/navigation.log` in local dump (`system/rootfs/var/volatile/tmp/navigation.log`) — 1,293,158 bytes, 12,311 lines.
- No `/userdata/MII/config/slam_data` directory or path files existed in the captured `/userdata/MII/config/` listing.

## 2. `readelf` linkage verified

`MII_app` NEEDED includes `libvision_control.so`, `libtof_manager.so`, `libTof_algorithm.so`, `libNavigation_algorithm.so`, `libIMUCorrection.so`.
`libNavigation_algorithm.so` NEEDED includes `libexploration.so`, `libexploration_direction.so`, `libexploration_tracking.so`, `libexploration_edge_left.so`, `libexploration_edge_right.so`, `libteleoperation.so`, `libself_charging.so`, all `libdetect_*`, `libfollow_*`, `libapproach_*`, `libinteraction*`, `libvision_control.so`, `libalgorithm_fastdds.so`, `libopencv_world.so.3.4`, `libnlopt.so.0`.

## 3. Runtime `navigation.log` observations (`VERIFIED-FILE`)

- ToF init: lines 5–19 and 158–162/345–349 show `tof algorithm: VL53L5CX comms init success`, `vl53l5cx_is_alive success`, `VL53L5CX ULD ready ! (Version : VL53L5CX_1.1.2)`, resolution/frequency/target-order/integration-time/sharpener settings, `vl53l5cx_get_xtalk_calibration`, `vl53l5cx_start_ranging success`, `navigation manager: start process tof`; stop/sleep/wake entries at lines 35–41, 334–340, 345–349.
- Task/perception events:
  - `navigation manager: start perception` with numeric types `1,4,5,7,9,14,15,21,22` (lines 163–175, 350–373)
  - `navigation manager: start pattern 1` (lines 170, 364)
  - `navigation manager: start exploration(resume) 16` repeated 9 times at ~15-second intervals (lines 539, 2574, 4020, 6108, 7323, 8636, 9806, 11004, 12282)
  - `detect cliff: detect thread: start/pause/resume/stop`, `WRITE_CLIFF 0` (line 404)
  - `detect tiny obs`, `detect vision code ball`, `detect vision face`, `detect vision pet` lifecycle entries
  - `exploration tracking: control wheel/ear/waist/detect/plan thread` start/pause/resume/stop; `exploration tracking: plan thread: HUMAN_FOLLOW_STAY_MODE`, `HUMAN_FOLLOW_GO_MODE`, `WRITE_BODY_APPEAR/AWAY/STAY/DISAPPEAR`, `WRITE_HUMAN_DIS`, `touch debug` messages
  - `exploration tracking: control ear thread: there is no txt file` (lines 320, 508)
- Absence checks in `navigation.log` (case-insensitive grep counts): `astar` 0, `dijkstra` 0, `costmap` 0, `relocal` 0, `slam` 0, `frame_debug` 0, `app_odom` 0, `image_odom` 0, `key_odom` 0, `pathSign` 0, `Path Planning` 0, `exploration direction` 0, `detect sudden` 0, `survive` 0. Therefore the captured session did not show an active A*/Dijkstra/relocalization/route-recording run; this does not prove those functions are unreachable.
- Template counts (top): `detect vision code ball: detect thread: WRITE_CODE_BALL_APPEAR ...` 3,338; `interaction tracking: plan thread: body_tof_box.dis_mid ...` 2,566; human-follow mode strings; `interaction tracking: plan thread: body_vision_box.dis_mid` 498; `touch debug: no face` 245; etc.

## 4. Decompiled artifacts (`VERIFIED-CODE`)

All under `mii_app_re/raw/decompiled/verified/`:

- `nav_algorithm_manager/` — 47 functions incl. `navi_algo_manager::init/start_exploration/start_pattern/start_perception/start_detection/start_process_tof/start_process_vision/detect_*`.
- `nav_exploration_costmap/` — `Costmap_2d` methods (`0x19d...`–`0x1a0...`).
- `nav_exploration_astar/` — 17 `AStar` methods.
- `nav_exploration_dijkstra/` — 15 `DijkstraSearch` methods.
- `nav_exploration_bspline/` — 51 `BSplineTraj` methods.
- `nav_exploration_mpc/` — 6 `MpcTrack` methods.
- `nav_exploration_task/` — `navi_task::exploration` methods.
- `nav_exploration_direction/` — `navi_task::exploration_direction` methods incl. `match`/`plan`/`detect`/`get_key_points`/fit helpers.
- `nav_teleoperation/` — `navi_task::teleoperation` methods incl. `detect`/`plan`/`copy_dir`/`recreate_frame_dir`/`ensure_dir_exists`/`get_new_file_number`.
- `nav_relocalization/` — `detect_vision_relocalization` methods.
- `nav_tof_base/` — `tof_base` methods incl. `convert_dis_to_img`/`convert_dis_to_xyz`/`filter_tof_data_by_state`/`check_land_mode`/land-segment filters/driver checks.
- `nav_mii_pathcfg/` — 25 functions incl. `NaviPathCfg` constructor, path JSON read/save/delete/rename, waypoint/odom path builders, `PathInfo::to_json/from_json`.

## 5. What is firmly supported

1. Navigation is completely local and linked into `MII_app`.
2. ToF is a VL53L5CX 64-zone array (8x8, 30 Hz) with configured FOV 45°, height 58 mm, calibration/benchmark thresholds; ToF data is converted to image/XYZ and filtered by state and land segments.
3. Local costmap is a 2D grid with cell fields, obstacle add/remove lists, ray tracing/Bresenham, visit seeding, and priority-queue Euclidean distance propagation.
4. A* and DijkstraSearch operate on the grid with weighted/Euclidean heuristics, collision thresholds (default 300, Dijkstra invalid-range lethal 500), neighbor offset tables, goal filters, survive-direction lookup, and path-sign extraction.
5. B-spline trajectory generation/optimization (with NLopt) and MPC tracking (Eigen-based closed form) produce wheel/waist/ear commands; motion primitives include straight/backward/survive/stay/cubic/sigmoid.
6. MotionCheck validates goals, obstacles, trajectories and survival; task threads include detect/plan/wheel/waist/ear across exploration/exploration-direction/tracking/edge-left/right/follow/approach/teleoperation families.
7. Teleoperation records frames and odometry under `/userdata/MII/config/slam_data/`; `NaviPathCfg` persists path metadata/waypoints/associated odometry; `detect_vision_relocalization` and `exploration_direction` perform visual feature matching/pose estimation against saved frame data and odometry.
8. `TcpAddPath` 102900 and `ControllerAddPath` mode 19000 integrate app path editing/recording and auto-recharge with navigation.

## 6. NOT VERIFIED / limits

- Full enum-name mapping for `EXPLORATION_TYPE`/`DETECTION_TYPE`/`COMMUNICATION_TYPE`.
- Exact file serialization formats and thresholds for recorded odom/frame files.
- Full behavior of `follow_*`/`approach_*`/`interaction_*` and `libself_charging.so` beyond exported methods/shared base calls/logs.
- Exact `NaviPathCfg` JSON key names and complete field mapping (structure verified in decompiled code).
- Dynamic runtime testing of navigation (robot was not driven for these observations; no live navigation test in this pass).
