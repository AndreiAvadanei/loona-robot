# 01 — Navigation Architecture and Integration (Verified Review)

**Scope:** on-board navigation stack shipped with Loona firmware `1.0.72.MII.image` / app `1.5.22.MII` / `1.2.82.MII_app`. **Analysis only; no robot, firmware, or code changes.**
**Evidence labels:** `VERIFIED-CODE` (decompiled pseudocode under `mii_app_re/raw/decompiled/verified/`), `VERIFIED-STRING` (`.rodata` strings / symbols), `VERIFIED-FILE` (local dump config/script/log), `VERIFIED-BIN` (`readelf`/`nm`/`strings` on dumped binary), `NOT VERIFIED` (not established).

## 1. Where navigation lives

Navigation is a set of local shared libraries loaded by `1.2.82.MII_app`; no cloud navigation service was found.

`readelf -d` on `MII_app` shows these navigation-related `NEEDED` libraries:

- `libvision_control.so`
- `libtof_manager.so`
- `libTof_algorithm.so`
- `libNavigation_algorithm.so`
- `libIMUCorrection.so`

`readelf -d` on `libNavigation_algorithm.so` shows it links the task/algorithm libraries:

- `libexploration.so`, `libexploration_direction.so`, `libexploration_tracking.so`, `libexploration_edge_left.so`, `libexploration_edge_right.so`
- `libteleoperation.so`, `libself_charging.so`
- `libdetect_cliff.so`, `libdetect_obs.so`, `libdetect_tiny_obs.so`, `libdetect_sudden_obs.so`, `libdetect_hand.so`, `libdetect_foot.so`, `libdetect_vision_*.so`, `libdetect_station_charge.so`, `libdetect_script_yaw.so`
- `libfollow_*.so`, `libapproach_*.so`, `libinteraction*.so`
- `libvision_control.so`, `libalgorithm_fastdds.so`, `libopencv_world.so.3.4`, `libnlopt.so.0`

All inspected navigation code is local C++/Eigen/OpenCV/NLopt code with FastDDS communication topics. No HTTP/cloud client is linked by the navigation libraries.

## 2. Top-level manager (`navi_algo::navi_algo_manager`)

`libNavigation_algorithm.so` exports `navi_algo::navi_algo_manager` with 37 methods (VERIFIED-CODE, `raw/decompiled/verified/nav_algorithm_manager/`):

- Lifecycle: `init()`, `deinit()`
- ToF: `init_tof()`, `deinit_tof()`, `start_process_tof()`, `stop_process_tof()`, `pause_tof_process()`, `resume_tof_process()`, `sleep_tof_sensor()`, `wakeUp_tof_sensor()`, `get_tof_data()`
- Vision: `start_process_vision()`, `stop_process_vision()`, `write_vision_data()`, `get_frame_feature_data()`
- Communication: `start_comm()`, `stop_comm()`, `start_all_comm()`, `stop_all_comm()`, `pause_subscribe()`, `resume_subscribe()`
- Tasks: `start_exploration()`, `stop_exploration()`, `start_pattern()`, `stop_pattern()`
- Perception/detection: `start_perception()`, `stop_perception()`, `start_detection()`, `stop_detection()`, `run_function()`
- Helper algorithms: `detect_common_obs()`, `detect_tiny_obs()`, `detect_code_ball()`, `convert_wheel_dev2real()`, `convert_wheel_real2dev()`

Observed log messages in `libNavigation_algorithm.so` strings describe the same manager: `navigation manager: start exploration {:#d}`, `start pattern {:#d}`, `start perception {:#d}`, `start detection(resume) {:#d}`, `map_detect_.erase(it_detect); perception over {:#d}`, `start process tof`, `sleep tof sensor`, `wake up tof sensor`, `init tof`, etc. (VERIFIED-STRING).

### 2.1 Communication topics

`navi_comm::communication` and topic classes:
- `navi_comm::communication` — `start`, `stop`, `pause`, `resume`
- `navi_comm::communication_tof`
- `navi_comm::communication_vision_charge`
- `navi_comm::communication_vision_icon`
- `navi_comm::communication_vision_object`
- `navi_comm::communication_vision_person`

Each topic class exports `subscribe_or_publish()` and uses `libalgorithm_fastdds.so`/`libfastrtps` for local process communication (VERIFIED-BIN/VERIFIED-STRING). This transports ToF and vision results between perception and navigation tasks without a cloud connection.

### 2.2 Task lifecycle and observed manager behavior

`navi_algo_manager::start_pattern(EXPLORATION_TYPE, EXPLORATION_VEL_TYPE)` locks an internal mutex and switches on the exploration type; decompiled cases create `navi_task::exploration::exploration` objects of different sizes (for example 0x558, 0x590, 0x598, 0x620, 0x648, 0x6b0, 0x6b8, 0x6c8, 0x6d8, 0x700, 0x8f0, 0x958 in different branches) and install derived `vtable` pointers for specialized task classes (VERIFIED-CODE, `0x145f50.c`/`0x141e10.c`). `start_exploration` also checks existing task instances, calls `reset_motion`, `resume`, `resume_mcu`, and resets vision data caches (`Vision::reset_*_data`).

`start_perception(DETECTION_TYPE)` switches on numeric detection types; decompiled cases construct task objects (for example `detect_cliff::detect_cliff` and derived detect vtables) and call `Vision::reset_body_data`, `reset_cat_data`, `reset_code_ball_data`, `reset_dog_data`, `reset_face_data`, `reset_foot_data`, `reset_hand_data`, `reset_icon_bone_data`, `reset_loona_data`, `reset_station_data` (VERIFIED-CODE, `0x148370.c`). `stop_perception` removes the object from `map_detect_` (log string `map_detect_.erase(it_detect); perception over {:#d}`).

`start_detection`/`stop_detection` resume/pause existing detection objects; `start_process_vision` calls `Vision::write_body_data_`, `Vision::write_code_ball_data_`, `Vision::write_face_data_`; `get_frame_feature_data` calls `Vision::update_frame_data` (VERIFIED-CODE, `0x13ec30.c`, `0x13d058.c`).

## 3. Runtime tasks and threads

The base `navi_task::exploration` class has 20 methods (VERIFIED-BIN, `libexploration.so`):

- `exploration`, `start_explore`, `stop`
- `start_detect`, `detect`
- `start_plan`, `plan`, `plan_waist`
- `start_control`, `control_wheel`, `control_waist`
- `pause`, `resume`, `pause_mcu`, `resume_mcu`, `reset_motion`
- `Fwd_wheel`, `stay_wheel`, `survive_wheel`

Specializations share this thread pattern (`detect`, `plan`, `control_wheel`, `control_waist`, `control_ear`): `exploration_direction`, `exploration_tracking`, `exploration_edge_left`, `exploration_edge_right`, `follow_yaw`, `approach_station`, `teleoperation`, etc. Runtime logs in `navigation.log` show these threads starting, pausing, resuming, and stopping independently.

## 4. Controller/task families exposed in logs and symbols

`MII_app` registers algorithm nodes / task types with `EXPLORATION_TYPE` names visible in strings and `navi_algo_manager` errors, including:

- `EXPLORATION`, `EXPLORATION_DIRECTION`, `EXPLORATION_TRACKING`, `EXPLORATION_EDGE_LEFT`, `EXPLORATION_EDGE_RIGHT`
- `FOLLOW_YAW`, `FOLLOW_LOONA`, `FOLLOW_BODY`, `FOLLOW_STATION`, `FOLLOW_CODE_BALL`, `FOLLOW_SMALL_OBS`, `FOLLOW_FACE_BEGINNER_GUIDE`, `FOLLOW_FACE_GROUND`, `FOLLOW_ICON`
- `APPROACH_BODY`, `APPROACH_FOOT`, `APPROACH_LOONA`, `APPROACH_STATION`, `APPROACH_TINY_OBS`, `APPROACH_COMMON_OBS`, `APPROACH_CODE_BALL`, `APPROACH_CODE_BALL_AIR`, `APPROACH_KEEP_BODY`, `APPROACH_CLIFF_OBS`
- `INTERACTION`, `INTERACTION_FACE`, `INTERACTION_FACE_KEEP`, `INTERACTION_FACE_SHOW`, `INTERACTION_LOONA_TRACKING`, `INTERACTION_CODE_BALL_TRACKING`
- `SELF_CHARGING`

The manager log strings explicitly mention `start_exploration(EXPLORATION)`, `start pattern! EXPLORATION, EXPLORATION_VEL_MID`, `FOLLOW_YAW`, `FOLLOW_LOONA`, `INTERACTION`, `APPROACH_BODY`, `APPROACH_STATION`, `SELF_CHARGING`, `EXPLORATION_EDGE_LEFT/RIGHT`, `EXPLORATION_DIRECTION`, etc. Numeric enum values for `EXPLORATION_TYPE` are not fully mapped in this pass (NOT VERIFIED); logs show numeric types such as `start exploration(resume) 16` and `start pattern 1`.

## 5. Path-configuration and app integration

`MII_app` symbols include `NaviPathCfg` (path metadata, waypoints, odometry, delete/rename/save) and `ControllerAddPath` (mode `19000`); `TcpAddPath` (command `102900`) dispatches `ADD_PATH_CMD` subcommands:
`ADD_PATH_CMD_LAN_KVS`, `ADD_PATH_CMD_LAN_SDP`, `ADD_PATH_CMD_CLICK_COORDINATES`, `ADD_PATH_CMD_SAVE_PATH`, `ADD_PATH_CMD_ROTATE_IN_PLACE`, `ADD_PATH_CMD_DELETE_PATH`, `ADD_PATH_CMD_RENAME_PATH` (VERIFIED-STRING, `raw/decompiled/process_msg/functions/0xf05350.c` and `mii_app_re/docs/09`).
`ControllerAddPath` strings include `EVENT_INNER_KVS_SDP_PATH`, `EVENT_INNER_TELEOPER_SUCCESS`, `EVENT_INNER_CONTRAL_COORDINATES`, `EVENT_INNER_SAVE_PATH`, `EVENT_INNER_OBSTACLE_AVOIDANCE`; `start_algs`/`stop_algs` call navigation start/stop exploration (VERIFIED-STRING).

App-side documentation in `docs/loona-api/08-control-remote.md` associates `102900` with path-planning WebRTC and auto-recharge (`RunPathPlanningWebRtc`, `AutoRechargeViewModel`, `jumpRunPath`).

## 6. Configuration

Only one navigation config file exists in `solution_configs/navigation/`: `tof.json` (1,898 bytes). No navigation YAML/PGM/global map config is present locally. Details are in `02-tof-sensor-and-perception.md`.

## 7. NOT VERIFIED

- Exact `EXPLORATION_TYPE`/`DETECTION_TYPE`/`COMMUNICATION_TYPE` numeric enum-name mapping.
- Runtime network/cloud involvement of navigation (none found in symbols/strings; no network strings observed in nav libs).
- Full dynamic behavior of every follow/approach task; this review decompiled the core exploration/planning/control/relocalization classes and inspected symbols/strings/logs for the rest.
