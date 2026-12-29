# 14 — Navigation Component: Full Verified Review (Index)

**Scope:** full review of Loona on-board navigation, path planning, trajectory/control, ToF/vision perception, exploration tasks, path recording/relocalization, and app API integration. **Analysis only; no robot, firmware, or code changes.**

**Evidence conventions:** `VERIFIED-CODE` (decompiled pseudocode), `VERIFIED-STRING` (binary strings/symbols), `VERIFIED-FILE` (local dump configs/logs), `VERIFIED-BIN` (`readelf`/`nm`/`strings`), `NOT VERIFIED` (not established in this pass).

## Documents

| File | Topic |
|---|---|
| [01-architecture-and-integration.md](01-architecture-and-integration.md) | Library linkage, `navi_algo_manager`, communication topics, task lifecycle, controller modes |
| [02-tof-sensor-and-perception.md](02-tof-sensor-and-perception.md) | VL53L5CX ToF configuration, `libTof_algorithm`, `Tof` checks, vision/ObjectDetect fusion, odometry/motor feedback |
| [03-local-costmap.md](03-local-costmap.md) | `Costmap_2d` fields, sizing, obstacles, ray tracing/Bresenham, visit seeding, Euclidean distance propagation |
| [04-global-path-planning.md](04-global-path-planning.md) | `AStar` and `DijkstraSearch` implementation, heuristics, thresholds, goal/survive logic, path signs |
| [05-trajectory-and-control.md](05-trajectory-and-control.md) | `BSplineTraj`, `MpcTrack`, `motionGenerate`, `MotionCheck`, `Motor`, `FakeControl` |
| [06-exploration-and-task-modes.md](06-exploration-and-task-modes.md) | Base `exploration` loop, direction/tracking/edge tasks, follow/approach/interaction families, runtime logs |
| [07-path-recording-relocalization-storage.md](07-path-recording-relocalization-storage.md) | `teleoperation` recording, `slam_data`, `NaviPathCfg`, visual relocalization, route replay |
| [08-api-and-app-workflows.md](08-api-and-app-workflows.md) | `TcpAddPath` 102900, `ControllerAddPath` 19000, `100900`, auto-recharge, graphical APIs |
| [09-runtime-evidence-and-verification.md](09-runtime-evidence-and-verification.md) | Local files, log observations, decompile artifacts, firmly supported claims, unknowns |

## Key conclusions

- Navigation is **fully local**; `MII_app` links `libNavigation_algorithm.so`, `libTof_algorithm.so`, `libIMUCorrection.so`, `libvision_control.so`, and the exploration/detect/follow/approach/teleoperation libraries. No cloud navigation client was found.
- ToF is an 8x8 VL53L5CX (64 zones, 30 Hz, 45° view, 58 mm base height), configured in `solution_configs/navigation/tof.json`; it feeds floor/cliff/stuck/sudden/space checks and a local obstacle/distance grid.
- Planning uses `Costmap_2d` + `AStar`/`DijkstraSearch`; trajectory/control uses `BSplineTraj` (including NLopt optimization), `MpcTrack`, `motionGenerate`, `MotionCheck`, `Motor`, and `FakeControl`.
- The robot can **record and replay paths** with odometry/frames under `/userdata/MII/config/slam_data/`; `NaviPathCfg` persists path metadata/waypoints; `detect_vision_relocalization` and `exploration_direction` perform feature-frame visual relocalization/pose estimation and route replay.
- No persistent whole-house occupancy-grid map or global SLAM map was found: storage is route/path + odometry + camera feature frames; `Costmap_2d` is a local task grid. Captured `navigation.log` did not show active A*/Dijkstra/relocalization/route-recording activity.

## Decompilation artifacts

`mii_app_re/raw/decompiled/verified/`: `nav_algorithm_manager/`, `nav_exploration_costmap/`, `nav_exploration_astar/`, `nav_exploration_dijkstra/`, `nav_exploration_bspline/`, `nav_exploration_mpc/`, `nav_exploration_task/`, `nav_exploration_direction/`, `nav_teleoperation/`, `nav_relocalization/`, `nav_tof_base/`, `nav_mii_pathcfg/` (`NaviPathCfg` and `PathInfo`).
