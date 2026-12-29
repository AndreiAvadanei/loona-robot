# 06 — Exploration and Navigation Task Modes (Verified Review)

**Evidence:** task-library symbols (`libexploration*.so`, `libfollow_*.so`, `libapproach_*.so`, `libinteraction*.so`, `libteleoperation.so`), decompiled `nav_exploration_task/functions/` and `nav_exploration_direction/functions/`, `libNavigation_algorithm.so` symbols/strings, and `var/volatile/tmp/navigation.log`.

## 1. Task framework

Base class `navi_task::exploration` has a common template shared by specialized tasks:

- Threads/entry points: `start_explore`, `start_plan`, `start_detect`, `start_control`, `control_wheel`, `control_waist`, `control_ear`, `plan`, `plan_waist`, `detect`, `pause`, `resume`, `pause_mcu`, `resume_mcu`, `stop`.
- Motion helpers: `Fwd_wheel`, `stay_wheel`, `survive_wheel`, `reset_motion`.
- `start_explore()` (`0x141a18.c`) calls `start_plan()` and `start_detect()`; `teleoperation::start_explore()` additionally calls `start_control` / `start_control_ear` and starts control/plan/detect (VERIFIED-CODE).
- `pause`/`resume` toggle a flag at object `+0x3c0` under mutex `+0x3c8`; `reset_motion` resets `FakeControl` write flags (`SetWriteInWheelAgain/Begin`, `SetWriteInWaistAgain/Begin`); `stop` sets a stop flag (`+0x210`) and joins plan/wheel/waist/detect threads.

### Base exploration loop (`navi_task::exploration::plan` / `detect`)

Decompiled calls in `exploration::plan` (`0x1472b8.c`):
- `Costmap_2d::Costmap_2d`, `UpdateMap`, `GetMap`, `GetSizeX/Y`, `IsMapSizeValid`
- `AStar::AStar`, `PathGenerate`, `GetPathSign`, `SetThreshCollision`, `VisualizeMap`
- `DijkstraSearch::DijkstraSearch`, `SetInvalidRangeLethal`, `SetThreshCollision`, `GetValidGoal`, `GetSurviveDirection`, `PathGenerate`
- `BSplineTraj::BSplineTraj`, `BSplineGenerate`, `GetControl`, `SetThreshCollision`, `VisualizeMap`
- `MotionCheck::MotionCheck`, `MotionUpdate`, `ObsUpdate`, `VisualizeMap`
- `ObjectDetect::ObjectDetect`, `Update`, `GetSmallObs`, `GetSmallCoverObs`
- `Tof::GetIsReady`, `GetLandMode`, `GetPlayMode`, `GetStuckMode`, `GetSuddenObs`, `GetTofCartData`, `GetTofCliffData`, `GetTofFliterData`, `GetTofRawData`, `GetTrapYaw`, `ResetPlayMode`, `ResetTrapYaw`, `GetTofHeight`
- `motionGenerate::getControl`, `motionStraight...`, `motionBack...`, `motionStay`; `FakeControl`/`Motor` read/write; `Utils::sleep_until`

`exploration::plan` therefore continuously:
1. updates the local costmap from ToF/vision,
2. checks mode flags from ToF (land/play/stuck/sudden/trap/cliff) and ObjectDetect,
3. plans a grid path with A* or Dijkstra and converts it to a path-sign list,
4. generates a B-spline trajectory and validates it with `MotionCheck`,
5. converts it to wheel/waist commands (`FakeControl`, `Motor`), and
6. inserts timing/sleep control.

Decompiled calls in `exploration::detect` (`0x145808.c`): `Motor::ReadMCU_waist_data`, `Motor::WriteInX3M_int16_data`, `ObjectDetect::GetSmallObs`, `GetSmallCoverObs`, `ObjectDetect::UpdateConstrain`, `Tof::GetIsReady`, `Tof::GetPitch`, `Tof::GetTofFliterData`, `Tof::GetTofRawData`, `Tof::GetTofHeight`, object detect constructor. This is the sensor/fusion thread feeding the planner.

### Motion profile helpers (`VERIFIED-CODE`)

- `Fwd_wheel` (`0x144f90.c`): computes a step count from a distance field divided by a time/step field (`(int)(field/step + 1.0)`), appends a forward velocity value to wheel lists for each step, with corresponding time values.
- `stay_wheel` (`0x145458.c`): same pattern with a stay/zero velocity profile.
- `survive_wheel` (`0x1451c8.c`): computes a survive duration/velocity from fields at `+0x278`/`+0x280`, stores at `+0x288`, and fills wheel lists with the survive profile; used by `DijkstraSearch::GetSurviveDirection`/`MotionCheck::CheckSurvive`.
- `control_wheel` (`0x1421d0.c`) uses `FakeControl::GetVLListWheel/GetVRListWheel`, write-in-wheel state/lock flags, and calls `Motor::WriteInMCU_wheel_data`/`WriteInMCU_wheel_lock_data`.
- `control_waist` (`0x1437c0.c`) uses `FakeControl` waist lists/keep-waist flags, `Motor::ReadMCU_waist_data`, `Motor::CubicHermiteSpline`, `Motor::InAngleCompute`, and `Motor::WriteInMCU_waist_data`.

## 2. Specialized exploration tasks

### `exploration_direction` (`libexploration_direction.so`)

Exports `navi_task::exploration_direction` with 27 methods (VERIFIED-CODE list in `nav_exploration_direction/decompile-index.json`):
- Relocalization helpers: `match`, `start_match`, `get_ts_image_odom_data`, `preload_ts_image_odom_data`, `preload_index_app_odom_data`, `get_index_app_odom_data`, `least_squares_fit`, `compute_fit_error`, `transform_truncated_ref_data`, `cal_yaw_from_ref_data`, `adjust_rotate_threshold`, `is_stable_index`, `get_key_points`, `get_compact_key_points`, `get_new_file_number`, `get_new_navi_file_number`, `recreate_frame_dir`, `ensure_dir_exists`.
- Threads/control: `detect`, `plan`, `match`, `control_wheel`, `control_waist`, `control_ear`, `start_control_ear`, `start_match`, `start_explore`, `stop`.

Verified `exploration_direction::plan` (`0x154bc8.c`) calls:
`Costmap_2d`, `AStar::PathGenerateTrack` + `GetPathSign`, `DijkstraSearch::GetValidGoalDirectFilter` + `PathGenerate` + `GetSurviveDirection`, `BSplineTraj::BSplineGenerateTrack`, `MotionCheck::MotionUpdateTrack`/`ObsUpdate`, `ObjectDetect`, `Tof` data/cliff/trap functions, `Odometry`, `FakeControl`/`Motor`, `motionGenerate` (including `motionBackSurvive`/`motionStraightSurvive`), and `navigation manager` logs `WRITE_EXPLORATION_DIRECTION_SUCCESS path_id:{}`.

`exploration_direction::match` (`0x14e798.c`) uses OpenCV `cv::Mat`, `Vision::read_frame_data`, `vmatch::loadFeatureFrameData`, `vmatch::findBestMatchWithSubset`, `vmatch::getGoodMatches`, `vmatch::getIntrinsicMatrix`, `vmatch::poseEstimate`, `vmatch::rotationMatrixToEulerAngles` (VERIFIED-CODE call list). Logs strings include `exploration direction: match thread: First match completed. Switching to controlled mode.`, `frames size`, `matching angle debug`, `record global_goal_x/y/yaw`, `local_goal_x/y/yaw`, `rel_odom_x/y/yaw`, `rematch goal yaw`, `go surviving path sign no.`, `WRITE_EXPLORATION_DIRECTION_SUCCESS`.

### `exploration_tracking` (`libexploration_tracking.so`)

`navi_task::exploration_tracking` has `control_ear`, `control_waist`, `control_wheel`, `detect`, `plan`, `start_control_ear`, `start_explore`, `stop`. It shares the same base and includes `Odometry` and `interaction`-style tracking. Logs in `navigation.log` show `exploration tracking: control wheel/ear/waist/detect/plan thread` start/pause/resume/stop and `exploration tracking: plan thread: HUMAN_FOLLOW_STAY_MODE`, `HUMAN_FOLLOW_GO_MODE`, `WRITE_BODY_STAY/APPEAR/AWAY`, `WRITE_HUMAN_DIS`, `touch debug`.

### `exploration_edge_left` / `exploration_edge_right` (`libexploration_edge_left.so`, `libexploration_edge_right.so`)

Each exports `control_ear`, `control_waist`, `control_wheel`, `detect`, `plan`, `start_control_ear`, `start_explore`, `stop`; used for edge-following exploration patterns (log strings `start exploration(EXPLORATION_EDGE_LEFT/RIGHT)`, `failed to start pattern! EXPLORATION_EDGE_LEFT/RIGHT, EXPLORATION_VEL_MID`).

### Follow / approach / interaction task families

The same base-derived pattern is present in:
- `libfollow_yaw.so`: `navi_task::follow_yaw` (`control_ear`, `control_waist`, `control_wheel`, `detect`, `plan`, `follow_angular_speed_ball`, `predict_body_direction_ball`, `start_control_ear`, `start_explore`, `stop`).
- `libapproach_station.so`: `navi_task::approach_station` (`control_ear/waist/wheel`, `detect`, `plan`, `follow_linear_speed_mean/min`, `start_control_ear`, `start_explore`, `stop`).
- Other `libfollow_*`/`libapproach_*` libraries for body, face, loona, code ball, icon, small obstacle, foot, common/tiny/cliff obstacles; `libinteraction*.so` for face/body/loona/code-ball tracking; `libself_charging.so` for charging.
- `libdetect_cliff.so`, `libdetect_sudden_obs.so`, `libdetect_tiny_obs.so`, `libdetect_obs.so`: detection tasks (`detect`, `start_detect`, `pause`, `resume`, `stop`; cliff has `detect_cliff`).
- `libdetect_vision_relocalization.so`: `detect`, `preload_ts_image_odom_data`, `get_ts_image_odom_data` (see `07-path-recording-relocalization-storage.md`).

## 3. Runtime task observations (`VERIFIED-FILE`, `navigation.log`)

`system/rootfs/var/volatile/tmp/navigation.log` is 12,311 lines; top message templates include:
- `detect vision code ball: detect thread: WRITE_CODE_BALL_APPEAR N ...` (3,338), `interaction tracking: plan thread: body_tof_box.dis_mid N` (2,566), human-follow mode strings
- `navigation manager: start perception N` (types 1,4,5,7,9,14,15,21,22 observed), `start pattern 1`, `start exploration(resume) 16` (9 occurrences at 15-second intervals around 14:10–14:12)
- `detect cliff: detect thread: start/pause/resume/stop`, including `WRITE_CLIFF 0` at 14:10:20.540
- `detect tiny obs`, `detect vision code ball`, `detect vision face`, `detect vision pet` thread lifecycle
- `exploration tracking` control wheel/ear/waist/detect/plan thread start/pause/resume/stop; error `control ear thread: there is no txt file`
- `interaction tracking` plan thread messages (`HUMAN_FOLLOW_*`, `WRITE_BODY_*`, `touch debug`)

No `astar`, `dijkstra`, `costmap`, `relocal`, `slam`, `frame_debug`, `app_odom`, `image_odom`, `key_odom`, `pathSign`, `Path Planning`, or `exploration direction` lines were present in the captured navigation log (0 occurrences for each grep), so the captured device state did not show an active path-planning/relocalization run; this is a runtime observation limit, not proof those code paths cannot run.

## 4. NOT VERIFIED

- Exact runtime trigger for each task (which app/voice/controller mode selects `EXPLORATION_DIRECTION`, `EXPLORATION_TRACKING`, edge-left/right, follow/approach variants).
- Complete behavior of `follow_*`/`approach_*`/`interaction_*` libraries beyond exported method names, shared base calls, and logs.
- Full `EXPLORATION_TYPE` numeric mapping; only names and observed numeric log values are documented.
