# 07 — Path Recording, Relocalization, and On-Disk Storage (Verified Review)

**Evidence:** symbols/strings in `MII_app`, `libteleoperation.so`, `libdetect_vision_relocalization.so`, `libexploration_direction.so`; decompiled under `mii_app_re/raw/decompiled/verified/nav_teleoperation/`, `nav_relocalization/`, `nav_exploration_direction/`; `NaviPathCfg` symbols/strings (decompilation recorded separately under `nav_mii_pathcfg/` when available).

## 1. Storage roots and file names (`VERIFIED-STRING`/`VERIFIED-FILE`)

`libteleoperation.so` creates/writes under `/userdata/MII/config/slam_data` (VERIFIED-CODE `0x150078.c`; strings in `libteleoperation.so` and `MII_app`):

- `/userdata/MII/config/slam_data/`
  - `app_odom_data/app_odom_data_<n>`
  - `image_odom_data/image_odom_data_<n>`
  - `key_odom_data/key_odom_data_<n>`
  - `frame_debug/frame_<n>` (directory created/recreated with `recreate_frame_dir`)
- `/userdata/MII/log/app_odom_data/app_odom_data_<n>` (teleoperation log copy; `0x150078.c` builds this path in addition)
- `navi_path_cfg` — path metadata/list config used by `NaviPathCfg` (strings `navi_path_cfg`, `path_list`, `quality`, `re_count`, `app_odom_data/app_odom_data_`, `key_odom_data/key_odom_data_`, `image_odom_data/image_odom_data_`, `frame_debug/frame_`).

No local `slam_data` directory or captured path files were present in the dumped `/userdata/MII/config/` (VERIFIED-FILE absence in this dump); files are created at runtime by teleoperation/path tasks.

## 2. Teleoperation recording (`navi_task::teleoperation`)

`libteleoperation.so` exports `navi_task::teleoperation` with methods (VERIFIED-BIN): `recreate_frame_dir`, `ensure_dir_exists`, `get_new_file_number`, `copy_dir`, `detect`, `plan`, `start_explore`, `start_control_ear`, `control_wheel`, `control_waist`, `control_ear`, `stop`.

Verified behavior from decompiled code:

- `ensure_dir_exists` (`0x149260.c`) checks/creates directories with `mkdir(..., 0755)` (`0x1ed`) and logs failures.
- `get_new_file_number` (`0x149910.c`) scans a directory with `opendir`/`readdir`, parses numeric suffixes from `image_odom_data_...`/related filenames, and returns the next number; error strings `Error parsing number from filename` and `Error parsing number from filename {:s}` exist.
- `recreate_frame_dir` (`0x14f3f8.c`) removes/creates the frame directory (`mkdir(..., 0755)`); `copy_dir` (`0x148bd0.c`) copies files and logs `Error copying files from {:s} to {:s}`.
- `teleoperation::detect` (`0x150078.c`) constructs the four paths above using `get_new_file_number`, opens `std::ofstream`s for `app_odom_data`, `image_odom_data`, `key_odom_data`, calls `recreate_frame_dir`, reads camera frames via `Vision::read_frame_data`, updates odometry (`Odometry::update`), and writes frame/feature data via `vmatch::dumpFeatureFrameData` and `vmatch::getGoodMatches`.
- `teleoperation::plan` (`0x14a010.c`) instantiates and uses `Costmap_2d`, `AStar`, `DijkstraSearch`, `BSplineTraj`, `MotionCheck`, `ObjectDetect`, `Tof`, `Odometry`, `motionGenerate`, `FakeControl`, and `Motor`; it logs `exploration tracking: plan thread: start` and drives wheel/waist commands.
- `teleoperation::start_explore` (`0x143578.c`) starts `exploration::start_control`, `start_control_ear`, `exploration::start_plan`, `exploration::start_detect`.

The task therefore records odometry and camera/feature frames for a newly driven route and writes them into `slam_data`; exact text/binary format of each odometry/frame file was not fully decoded (NOT VERIFIED).

## 3. Path metadata (`NaviPathCfg` in `MII_app`, decompiled under `nav_mii_pathcfg/functions/`)

`MII_app` exports `NaviPathCfg::PathInfo` and `NaviPathCfg` methods (VERIFIED-BIN):

- `PathInfo::from_json`, `PathInfo::to_json`
- `NaviPathCfg::read_path_info`, `read_all_path_info`, `save_path_info`, `delete_path`, `rename_path`, `read_waypoint`, `read_all_waypoint`, `read_all_failed_paths`, `delete_all_invalid_paths`, `get_app_odom_data`, `get_app_odom_data_path`, `get_key_odom_data`, `get_key_odom_data_path`, `read_points`, `update_recharge_count`, `is_exist_path_list`, `get_instance`

Verified decompiled behavior (`nav_mii_pathcfg/functions/0x1178d30.c`): constructor calls `WorkDirUtils::get_config_path_abi_cxx11_()` and builds two strings: config path + `navi_path_cfg`, and config path + `slam_data/` (strings at `0x127c088`/`0x127c098`). `get_app_odom_data_path(ushort)` (`0x1181410.c`) and `get_key_odom_data_path(ushort)` (`0x11816a0.c`) build the `slam_data` path + `app_odom_data/app_odom_data_%d` / `key_odom_data/key_odom_data_%d` plus suffix; `PathInfo::to_json`/`from_json` (`0x1181c60.c`/`0x1182510.c`) serialize/parse two strings and several ushort/short fields; `read_all_path_info`, `save_path_info`, `delete_path`, `rename_path`, `read_all_waypoint`, `read_all_failed_paths` are implemented in the same directory. Strings near this code (`raw/strings_rodata.txt` `0x127bf98–0x127c800`):

- `path_list`, `quality`, `re_count`, `navi_path_cfg`, `slam_data/`
- `app_odom_data/app_odom_data_`, `key_odom_data/key_odom_data_`, `image_odom_data/image_odom_data_`, `frame_debug/frame_`
- messages: `read path infos from file. path size:{} {}`, `failed to write json to navi path config file`, `delete path success. uuid:{}`, `rename path success. uuid:{} name:{}`, `save path info to file success. uuid:{}`, `read_all_waypoint. uuid:{} name:{} path_id:{}`, `read all waypoint from file success. path size:{}`, `no failed paths found`, `found failed paths. size:{}`, `{} write json to config file success. path_id:{} increment:{} quality:{} re_count:{}`, `failed to get app odom data. path_id:{} {}`, `failed to get key odom data. path_id:{} {}`.

Thus each saved path (`PathInfo`) carries a `uuid`, `name`, `path_id`, `quality`, `re_count`, waypoint data, and references to its per-path `app_odom_data`/`key_odom_data`; `NaviPathCfg` reads/writes JSON (`path_list`), supports deletion/renaming, failed-path tracking, and cleanup of invalid frame/odom files (`delete invalid file success`, `delete invalid directory success`, `frame_[0-9]*`).

## 4. Visual relocalization (`libdetect_vision_relocalization.so`)

Exports `navi_task::detect_vision_relocalization` with `detect`, `preload_ts_image_odom_data`, `get_ts_image_odom_data` (VERIFIED-CODE + VERIFIED-BIN).

`detect` (`0x1411c0.c`):

- Constructs the path `/userdata/MII/config/slam_data/frame_debug` and calls `vmatch::loadFeatureFrameData`; prints `loadFeatureFrameData from ./frame_debug, size:`.
- Reads current camera frame via `Vision::read_frame_data`, calls `preload_ts_image_odom_data()`, and in the loop calls `vmatch::getIntrinsicMatrix`, `vmatch::findBestMatchWithSubset`, `vmatch::getGoodMatches`, `vmatch::poseEstimate`, `vmatch::rotationMatrixToEulerAngles`.
- Logs `detect vision relocalization: detect thread: start`, `<matchCount: {:#d}>`, `frames size: {:#d}`, `matching_angle_: {:#d}`, `matching_timestamp_: {:#d}`, `n_matching_win < matching_win_size_, matching_deg_sum add {:#.2f}`, `running, matching_deg_sum add {:#.2f}`, `WRITE_VISION_RELOCALIZATION`.
- `preload_ts_image_odom_data` (`0x1401a0.c`) opens the stored directory (`opendir`), iterates entries, parses filenames/numbers, and fills the timestamp/image-odom map; `get_ts_image_odom_data` (`0x13ff80.c`) looks up an entry by timestamp/parameter and copies fields (`+0x1c`, `+0x14`).

This is visual pose relocalization against stored feature frames and odometry — not a cloud map lookup.

## 5. Direction/route replay task (`libexploration_direction.so`)

`navi_task::exploration_direction` extends the base exploration task with path/odometry matching (functions listed in `nav_exploration_direction/decompile-index.json`):

- `get_key_points` (`0x14acd8.c`), `get_compact_key_points` (`0x14b450.c`): select key reference points; error strings `[get_key_points] ref_data is empty. Exiting function.` and `[get_key_points] Not enough points after filtering. Exiting function.`
- `least_squares_fit`, `compute_fit_error`, `cal_yaw_from_ref_data`, `transform_truncated_ref_data`, `is_stable_index`, `adjust_rotate_threshold`: fit/align reference data and yaw; log strings `transform valid match < 1000`, `truncated valid match < 1000`, `something wrong with transform data size`/`truncated data size`, `matching angle debug`.
- `preload_index_app_odom_data`, `get_index_app_odom_data`, `preload_ts_image_odom_data`, `get_ts_image_odom_data`: load/lookup app odometry and timestamped image odometry; local `get_new_file_number`/`get_new_navi_file_number`, `recreate_frame_dir`, `ensure_dir_exists`.
- `match` (`0x14e798.c`): same `vmatch::loadFeatureFrameData` / `findBestMatchWithSubset` / `getGoodMatches` / `poseEstimate` / `rotationMatrixToEulerAngles` flow; logs `First match completed. Switching to controlled mode.`, `frames size`, `matching angle debug`.
- `plan` (`0x154bc8.c`): calls `AStar::PathGenerateTrack` and `GetPathSign`, `DijkstraSearch::GetValidGoalDirectFilter`/`PathGenerate`/`GetSurviveDirection`, `BSplineTraj::BSplineGenerateTrack`, `MotionCheck::MotionUpdateTrack`, `Costmap_2d`, `ObjectDetect`, `Tof`, `Odometry`, `motionGenerate` (including survive motions), `FakeControl`/`Motor`; logs `WRITE_EXPLORATION_DIRECTION_SUCCESS path_id:{}`.
- `localization`/`optimize`/`plan` log templates include `record global_goal_x/y/yaw`, `local_goal_x/y/yaw`, `rel_odom_x/y/yaw`, `record axis_x/y/yaw`, `go surviving path sign no.{:#d} success, go to no.{:#d}`, `go surviving localization success`, `rematch goal yaw`, `check 1..11` optimization checks, `go mode transit near/mid/far/plan update`.

This task replays a recorded route using A*/Dijkstra/B-spline/MotionCheck plus visual/odometry matching; `WRITE_EXPLORATION_DIRECTION_SUCCESS` reports the path ID.

## 6. Controller and app path-editing interface

- `ControllerAddPath` (mode `19000`) symbols: `start_algs`, `stop_algs`, `thread_start`, `thread_end`, `process_inner_event`, `pre_process_response_event`; strings include `ControllerAddPath. p_kvs_video_control.reset() start/over`, `EVENT_INNER_KVS_SDP_PATH`, `EVENT_INNER_TELEOPER_SUCCESS`, `EVENT_INNER_CONTRAL_COORDINATES`, `EVENT_INNER_SAVE_PATH`, `EVENT_INNER_OBSTACLE_AVOIDANCE` (VERIFIED-STRING).
- `TcpAddPath` (command `102900`) parses `ADD_PATH_CMD` JSON subcommands: `ADD_PATH_CMD_LAN_KVS`, `ADD_PATH_CMD_LAN_SDP`, `ADD_PATH_CMD_CLICK_COORDINATES`, `ADD_PATH_CMD_SAVE_PATH`, `ADD_PATH_CMD_ROTATE_IN_PLACE`, `ADD_PATH_CMD_DELETE_PATH`, `ADD_PATH_CMD_RENAME_PATH`; logs `delete path uuid: {}`, `rename path uuid: {}, name: {}`; sends `ADD_PATH_CMD` responses (`send_to_app(ADD_PATH_CMD*, 0/1)`), saves `ResponseEvent 0x15f94/0x15f95`, `InnerEvent 0x7a` (VERIFIED-CODE, `0xf05350.c`; see `mii_app_re/docs/09`).
- App-side flows (`docs/loona-api/08-control-remote.md`): `RunPathPlanningWebRtc` uses `102900` for path-planning control/WebRTC signalling; `AutoRechargeViewModel` handles `102900` subcommand 1 + result -> `jumpRunPath` and `100600/20` recharge-path JSON.

## 7. Mapping-house conclusion

Verified storage is **route/path-centric**:
- path metadata (`path_list`, UUID/name/quality/re_count/waypoint),
- per-path odometry files (`app_odom_data_`, `key_odom_data_`, `image_odom_data_`),
- saved camera feature frames (`frame_debug/frame_`) and visual relocalization/pose estimation.

No occupancy-grid map file, `.pgm`/`.yaml` map, global SLAM graph, loop-closure database, or room map file was found in `slam_data`/`navi_path_cfg` strings, config, or logs. The on-board `Costmap_2d` is a task-local grid. So it records and replays routes; it is not shown to build a persistent map of the house.

## 8. NOT VERIFIED

- Exact serialization format of `app_odom_data_`, `key_odom_data_`, `image_odom_data_`, `frame_debug/frame_` files (the decompiled open/write calls and feature-dump functions are verified; binary/JSON layout not fully decoded in this pass).
- Exact `NaviPathCfg` JSON key names and complete PathInfo field mapping (decompiled code verifies serialization structure and several fields; key literal mapping not fully recovered).
- Exact timestamp/window parameters used by relocalization (`matching_win_size_`, thresholds) beyond observed log fields.
