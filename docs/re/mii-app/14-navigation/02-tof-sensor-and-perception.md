# 02 — ToF Sensor, Vision Inputs, and Odometry (Verified Review)

**Evidence:** `solution_configs/navigation/tof.json`, `libTof_algorithm.so`, `libexploration.so`, `libNavigation_algorithm.so`, decompiled functions beneath `mii_app_re/raw/decompiled/verified/nav_tof_base/`, `nav_algorithm_manager/`, and runtime `var/volatile/tmp/navigation.log`.

## 1. Hardware sensor and configuration (`VERIFIED-FILE`)

`/app/MII/1.5.22.MII/solution_configs/navigation/tof.json` (1,898 bytes) is the only file in `solution_configs/navigation/`:

| Section / key | Value |
|---|---|
| `sensor.internal.resolution` | `64` |
| `sensor.internal.frequency` | `30` (Hz) |
| `sensor.internal.order` | `1` |
| `sensor.internal.integration_time` | `5` (ms) |
| `sensor.internal.sharpener` | `20` |
| `sensor.internal.margin` | `400` |
| `sensor.internal.calibration` | `reflectance: 70`, `nb_samples: 16`, `distance: 1000` |
| `sensor.internal.benchmark.integration_time` | `30` |
| `sensor.external.tof_view_angle` | `45` (degrees) |
| `sensor.external.tof_base_Height` | `58` (mm) |
| `sensor.external.tof_data_num` | `64` |
| `sensor.external.tof_data_row_num` / `col_num` | `8` / `8` |
| `sensor.external.tof_calibration_data_path` | `/factory/tof_calib.txt` |
| `sensor.external.tof_calibration_data_path_tmp` | `/factory/tof_calib.tmp` |
| `sensor.external.tof_pitch_horizon_default` | `22.6` |
| `sensor.external.tof_pitch_motor_default` | `30` |
| `sensor.external.tof_radius_rotate` | `80` |
| `exception.driver_limit_time` / `driver_limit_calibration_time` | `5` / `25` |
| `algorithm.land_mode.thresh_dis` | `500` |
| `algorithm.land_segment` | `thresh_plus_angle: 14`, `thresh_minus_angle: -10`, `thresh_waist_valid_deg_min: -5` |
| `algorithm.cliff` | `thresh_waist_valid_deg_max: 5`, `thresh_waist_valid_deg_min: -10` |
| `algorithm.exploration_stuck` | `thresh_x: 150`, `thresh_y: 200`, `thresh_z: 200` |
| `algorithm.exploration_sudden` | `window_size: 15`, `thresh_dis: 300` |
| `algorithm.exploration_enough_space` | `thresh_odom_dis: 1500`, `thresh_check_dis: 1500` |
| `planet.hardware_check_num` / `benchmark_check_num` / `hardware_try_num` | `5` / `3` / `2` |
| `planet.calibration_limit_time` / `benchmark_limit_time` | `5` / `5` |
| `planet.benchmark_valid_state` | `[5, 6, 9]` |
| `planet.benchmark_far_data_tolerance` | `100` |
| `planet.benchmark_near_data_ignore` | rows `5..7`, columns `2..5` |

`libTof_algorithm.so` symbols identify the sensor driver as ST **VL53L5CX** (`vl53l5cx_*` functions; runtime log at `navigation.log:5-18` reports `VL53L5CX_1.1.2`, resolution/frequency/target-order/integration-time/sharpener setup, xtalk calibration, start ranging).

## 2. `libTof_algorithm.so` classes and responsibilities (`VERIFIED-BIN`/`VERIFIED-CODE`)

- `tof_algo::tof_algorithm_manager` (`init`, `start`, `stop`, `pause`, `deinit`, `planet_benchmark`, `planet_calibrate`, `planet_hardware`, `set_callback_read_`)
- `tof_algo::tof_algorithm_manager_impl` (`init_normal_mode`, `init_planet_mode`, `process_callback`, `process_tof`, `start_range`, `stop_range`, `wake_up`, `sleep_down`, `planet_*`)
- `tof_algo::tof_base` (41 methods): configuration (`init_config`), I2C/comms (`init_tof_comms`, `check_tof_is_alive`, `check_tof_data_ready`, `close_tof_comms`), sensor setup (`init_tof_sensor`, `set_tof_resolution`, `set_tof_frequency`, `set_tof_order`, `set_tof_integration_time`, `set_tof_sharpener`, `set_tof_margin`, `set_ranging_mode`, `start_tof_range`, `stop_tof_range`, `set_power_mode`), xtalk calibration (`calibrate_tof_xtalk`, `get_tof_xtalk_from_sensor/file`, `set_tof_xtalk_to_sensor/file`), conversion/filtering (`convert_dis_to_img`, `convert_dis_to_xyz`, `filter_tof_data_by_state`, `normal_filter_tof_data_by_landSeg`, `planet_filter_tof_data_by_landSeg`, `transform_tof_to_base`), and debug visualization (`visualize_*`).
- `tof_algo::tof_config` (`read_config_file`)
- `tof_algo::tof_callback` (`convert_waist_dev2real`, `convert_wheel_dev2real`, `parse_waist_wheel_`, `read_waist_wheel_`, `reset_waist_wheel_`, `tof_callback`)

### 2.1 Verified decompiled behavior

- `tof_base::convert_dis_to_img(double d)` (`0x165150.c`) computes width from range using the configured view angle: it evaluates `tan(tof_view_angle * 0.5 * pi / 180)` and returns `(d + d) * tan(...)`. This is used to scale distances into image/grid dimensions.
- `tof_base::convert_dis_to_xyz()` (`0x165738.c`) loops over `tof_data_row_num` (8) and `tof_data_col_num` (8), computes per-cell image/depth coordinates using row/column center offsets and `convert_dis_to_img`; it writes distance and coordinate arrays for the 64 zones.
- `tof_base::filter_tof_data_by_state()` (`0x1651a8.c`) reads the sensor state bytes and keeps only readings whose state is in `tof_benchmark_valid_state` (`[5, 6, 9]`); rejected cells are replaced/filtered; it copies accepted distances into multiple cell arrays.
- `tof_base::check_land_mode()` (`0x165880.c`) initializes two flags to 1 and compares zone distances against `land_mode_thresh_dis` (500) across the 8x8 grid; if a zone exceeds the threshold, the flags are cleared and the function returns early. It is the ToF floor/land check.
- `tof_base::normal_filter_tof_data_by_landSeg()` (`0x16d978.c`) and `planet_filter_tof_data_by_landSeg()` (`0x165270.c`) use Eigen matrices and row/column neighborhoods to filter ToF cells by land segment/surface consistency; the planet variant uses the `planet` calibration/benchmark settings (`benchmark_near_data_ignore`, `benchmark_far_data_tolerance`, etc.).
- `tof_base::check_driver_func()` (`0x166020.c`) checks per-driver state and returns status codes; `check_driver_thread()` (`0x1662a8.c`) loops with time checks and logs `vl53l5cx driver {:#d} success` / `fail`.
- `tof_base::init_config()` (`0x165da8.c`) and `set_tof_*` functions load/apply the JSON settings and call the VL53L5CX wrapper functions; `get_tof_xtalk_from_file`/`set_tof_xtalk_to_file` use `/factory/tof_calib.txt` (and temp path `/factory/tof_calib.tmp`).
- Runtime `navigation.log` lines `5-18`, `35-41`, `158-162`, `334-340`, `345-349` show the exact lifecycle: comms init, `is_alive`, ULD ready `VL53L5CX_1.1.2`, resolution/frequency/target-order/integration/sharpener, calibration read, `start_ranging`, `stop_ranging`, sleep/wake.

## 3. Navigation-side ToF abstraction (`libexploration.so`, `Tof`)

`Tof` has 59 methods (`VERIFIED-BIN`), including:
- raw/filtered data access: `GetTofRawData`, `GetTofFliterData` [sic], `GetTofCartData`, `GetTofCartRawData`, `GetToFNoRotateData`, `GetTofHeight`, `GetTofCliffData`, `Filter_valid`, `Transform`, `UpdateOdom`, `UpdateFilterWindow`, `ResetFilterWindow`
- behavior checks: `CheckLandMode`/`GetLandMode`, `CheckNeighbor`, `CheckPlayMode`/`GetPlayMode`, `CheckPlaySpace`, `CheckStuckMode`/`GetStuckMode`, `CheckSuddenObstacle`/`GetSuddenObs`, `GetCliffMode`, `GetTrapYaw`/`ResetTrapYaw`, `LandSeg_direct`, `LandSeg_misAvoid`, `LandThreshProtect`, `GetApproachTinyArc`/`ResetApproachTinyArc`, `GetNearObsDis`
- debug: `Tof_visualize_cliff`, `Tof_visualize_landSeg`, `Tof_visualize_raw`, `Tof_benchmark`, `Tof_calibration`, `Tof_process`, `Tof_launch`, `Tof_sleep`, `Tof_wakeUp`, `Tof_init`, `Tof_close`, `Tof_open`, `Tof_isAlive`, `Tof_setparm`, `Tof_set_range_mode`, `Tof_initValue`, `SetIsReady`, `GetIsReady`, `GetConfiguration`, `GetPitch`

`navi_algo_manager::detect_common_obs` (`0x140920.c`), `detect_tiny_obs` (`0x14bb20.c`), and `detect_code_ball` (`0x14c308.c`) call `Tof::GetIsReady`, `Tof::GetTofFliterData`, `Tof::GetTofHeight`, and pass results to `ObjectDetect` plus vision boxes. Runtime logs show `detect cliff`, `detect tiny obs`, `detect vision code ball`, `detect vision face`, etc. threads.

## 4. Vision inputs used by navigation (`libexploration.so`, `Vision`/`ObjectDetect`)

`Vision` has 56 methods (`VERIFIED-BIN`): parsing/updating/reading/resetting data for `charge`, `icon_bone`, `icon_bell`, `icon_footprint`, `icon_ball`, `object`, `person`, `face`, `body`, `body_id`, `hand`, `foot`, `cat`, `dog`, `code_ball`, `loona`, `station`; `read_frame_data`/`update_frame_data`; `predict_code_ball_dis_`, `predict_foot_dis_`, `predict_loona_dis_`; `write_*_data_`; `Vision::reset_*_data` called by `navi_algo_manager::start_perception`/`start_exploration`.

`ObjectDetect` has 52 methods (`VERIFIED-BIN`):
- detection/fusion: `Update`, `UpdateBodyTof`, `UpdateBodyVisionFusion`, `UpdateBodyVisionFusionConsToF`, `UpdateBodyVisionFusionConsVision`, `UpdateBodyVisionFusionFocus`, `UpdateBodyVisionFusionTrack`, `UpdateBodyVisionFusionTrackCenter`, `UpdateCatVisionFusion`, `UpdateCodeBallVisionFusion`, `UpdateDogVisionFusion`, `UpdateFaceVisionFusion`, `UpdateFootVisionFusion`, `UpdateHandVisionFusion`, `UpdateLoonaVisionFusion`, `UpdateStationVisionFusion`
- obstacle/arch/cover: `ArchDetect`, `CommonDetect`, `GetCommonObs`, `GetCommonObsGoal`, `GetCommonCoverObs`, `GetCommonCoverObsGoal`, `SmallDetect`, `SmallDetectConstrain`, `GetSmallObs`, `GetSmallObsGoal`, `GetSmallCoverObs`, `GetSmallCoverObsGoal`, `IsNeighbor`, `LineApprox`, `Dis2Cart`, `Tof_dis2Img`, `isDisSafe`
- object boxes: `GetBodyBoxTof`, `GetBodyBoxVision`, `GetBodyBoxEdge`, `GetBodyBoxMean`, `GetFaceBoxVision`, `GetCodeBallBoxVision`, `GetStationBoxVision`, `GetCatBoxVision`, `GetDogBoxVision`, `GetFootBoxVision`, `GetHandBoxVision`, `GetLoonaBoxVision`

So navigation fuses ToF depth with camera detections to estimate obstacle boxes/distances; it does not rely on ToF alone for object identity.

## 5. Odometry and motor feedback (`VERIFIED-BIN`/`VERIFIED-STRING`)

- `navi_task::Odometry`: `getInitOdometry`, `getRelativeOdometry`, `resetRelativeOdometry`, `resetRelativeOdometryYaw`, `update` (in `libNavigation_algorithm.so`, `libexploration.so`, `libexploration_direction.so`, `libteleoperation.so`).
- `Motor` (20 methods): `CombineDevIMU`, `CombineDevMotor`, `Convert2Dev_ear`, `Convert2Dev_waist`, `Convert2Dev_wheel`, `CubicHermiteSpline`, `InAngleCompute`, `ReadIMU_yaw_data`, `ReadMCU_waist_data`, `ReadMCU_wheel_data`, `RevertFromDevWaist`, `RevertFromDevWheel`, `SpliteDevMotor`, `WriteInMCU_ear_data`, `WriteInMCU_waist_data`, `WriteInMCU_wheel_data`, `WriteInMCU_wheel_lock_data`, `WriteInMCU_yaw_data`, `WriteInX3M_int16_data`, `WriteInX3M_int32_data`.
- `FakeControl` (65 methods) tracks yaw/trajectory/wheel/waist control state (`GetCurdYaw`, `GetCurPos`, `GetCurVel`, `GetInTrajWheel`, `GetKeepYaw`, etc).
- `tof_callback` converts waist/wheel device values to real units (`convert_waist_dev2real`, `convert_wheel_dev2real`, `parse_waist_wheel_`, `read_waist_wheel_`); runtime log shows `imu debug thread: odom out of range...`, `rel_odom_x/y/yaw` in exploration-direction tasks.

## 6. NOT VERIFIED

- Exact mathematical formulas of `planet_filter_tof_data_by_landSeg`/`normal_filter_tof_data_by_landSeg` beyond their Eigen matrix/element loops and config use; full line-by-line derivation not completed.
- Exact calibration procedure in `calibrate_tof_xtalk` and response values from `tof_algorithm_manager_impl::planet_*`.
- Exact mapping between all numeric `DETECTION_TYPE` values and sensor task names.
