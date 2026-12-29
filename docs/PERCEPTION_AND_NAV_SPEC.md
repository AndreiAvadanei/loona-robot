# Loona Perception, Navigation, ToF, VividEyes & 99-Algorithm Specification

Verified architecture & ABI contract for `loona-perceptiond` (Step 2), linking/loading ONLY clean, offline vendor libraries from `/app/MII/1.5.22.MII/lib/` with **ZERO China/cloud libraries** (`libduilite*`, `libauth_kewosi*`, `libagora*`, `libaws*`, `libkvs*`, `libMicrosoft*` are NEVER loaded).

---

## 1. Process Isolation & Zero-Network Invariant

`loona-perceptiond` runs as an isolated worker process communicating with `loona-hald` over `/tmp/loona_hald.sock` (and optional POSIX SHM `/dev/shm/loona_vivideyes_nv12` for zero-copy 25 FPS eye frames).

### Network Audit (Verified Directly in Vendor `.so` Binaries)
1. **`WebsocketPlugin` (`libvision_control.so`):** Controlled by `solution_configs/workflow.json` -> `"display": {"on": false}`. Verified in `VisionControlImp::load_config` (`0x103d7c`): when `false`, `WebsocketPlugin` is **never constructed**.
2. **`KYDomainSHM` (`libalgorithm_fastdds.so`):** Configured via `solution_configs/control/kyfastdds/TopicConfig.json` (`domain 0`, `shared_memory_size = 5 MB`). Explicitly sets `use_builtin_transports = false` and registers ONLY `SharedMemTransportDescriptor` (**ZERO UDP/TCP sockets**).
3. **Hardcoded ZMQ Proxy in `libvision_control.so` (`0x1038d8`):** `VisionControlImp` unconditionally binds `tcp://*:13579` (`XSUB`) and `tcp://*:24680` (`XPUB`), and `SmartPlugin` (`0x106490`) calls `zmq_connect("tcp://127.0.0.1:13579")` (throwing `zmq::error_t` if connect fails).
   - **Containment in `loona-perceptiond`:** On Linux, `loona-perceptiond` supports `--isolate-net` (`unshare(CLONE_NEWNET)` + loopback `lo` up via `SIOCSIFFLAGS`), which keeps `127.0.0.1:13579` functioning cleanly for `SmartPlugin` while guaranteeing **ZERO external LAN/Wi-Fi ports** (`wlan0` does not exist in the worker's network namespace!). Because `loona-hald` uses Unix domain sockets (`/tmp/loona_hald.sock`) and FastDDS uses `/dev/shm`, full IPC continues with zero overhead.

### Verified Vendor `dlopen` Order & Linker Invariants (Tested Under Robot `ld-linux-aarch64.so.1`)
- Required robot `LD_LIBRARY_PATH` (matches `/etc/profile`): `/app/MII/1.5.22.MII/lib:/lib/hbmedia:/lib/hbbpu:/lib/sensorlib:/etc/vio:/etc/cam:/lib:/usr/lib`.
- **`libvision_control.so` MUST be `dlopen`ed BEFORE `libvivideyes.so`**, using **`RTLD_LAZY | RTLD_LOCAL`** (matches `1.2.82.MII_app` ELF startup order; loading `libvivideyes.so` before `libsmartplugin.so` or globally preloading `libjsoncpp.so.25` triggers a constructor ABI clash inside `libsmartplugin.so`).

---

## 2. Clean Vendor `.so` Modules & Exact ABIs

### 2.1 `libvision_control.so` (BF2253L 1600×1200 + Dual BPU)
- **Lifecycle:**
  - `VisionControl::get_instance(cfg_path)` (`solution_configs/workflow.json`)
  - `VisionControl::CameraON()` / `CameraOFF()` (+ 100 ms settle) / `exit()`
  - `VisionControl::init(solution, cb)` / `start(solution)` / `stop(solution)` / `deinit(solution)`
  - `VisionControl::set_param(json)`:
    - Foot toggle: `{"vision_ctrl":{"type":"foot","on":true/false}}`
    - Action/Gesture toggle: `{"vision_ctrl":{"type":"action","on":true/false}}`
    - Streamer config: `{"streamer":{"resolution":"...","payload_type":"h264"}}`
    - Face register: `{"facerec":{"mode":"register","uid":"..."}}`
- **Data Transport:**
  - FastDDS SHM topics (`KYSubscriber`, UTF-8 JSON payloads):
    - `"facerec"` -> `31000` (disappear), `31005` (unknown), `30005` (known) + role `32005..36005`
    - `"persondet"` -> 24 gesture/action event codes (`30010..30017`, `30019`, `30027`, `30031..30036`, `30038..30039`, `30140`, `30143..30147`)
    - `"objdet"` -> `20012` (`STUCK`), plus ball/cat/dog/loona/bullcloth consumed by Navigation & VividEyes
    - `"charge"`, `"laser"`, `"icon"` -> published directly for Navigation / Games
  - Direct C++ callbacks:
    - `"superfeat"` -> `vmatch::FeatureFrame const*` forwarded to `navi_algo_manager::get_frame_feature_data`
    - `"video"` -> 24-byte `VioFrameInfo { int32 frame_id, height, width, data_size; uint8_t* data; }` (320×240 NV12, 115,200 B)
    - `"streamer"` -> `std::vector<uint8_t> const*` hardware VENC H.264/MJPEG bitstream

### 2.2 `libNavigation_algorithm.so` + `libself_charging.so` + VL53L5CX ToF
- `NavigationBridge` subclasses `navi_algo::navi_algo_manager` and binds:
  - `base+0x00`: `read_cb(READ_COMMAND, std::vector<uint8_t>&)` -> forwards to `loona-hald` IPC:
    - `1`: MCU `0x0006` (8B: wheel L/R speed + waist L/R angle)
    - `4`: MCU `0x0016` (2B: `int16_t LE` IMU yaw)
    - `5`: Teleop click coordinate (12B in-memory)
    - `6`: MCU `0x0049` (6B: cumulative wheel odometry)
  - `base+0x20`: `write_cb(WRITE_COMMAND, std::vector<uint8_t> const&)`:
    - **Synchronous low-latency motor commands (`1,2,3,4,13,14,38,45,46`):** forwarded immediately to `loona-hald` -> MCU SPI (`0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x15, 0x11, 0x12`).
    - **Async event commands (`5..85`):** mapped 1-to-1 to exact `ResponseEvent` / `InnerEvent` codes (`20000` mini obs, `20001` sudden obs, `20008` cliff/edge, `20010` corner, `20011` approach success, `20014` reloc, `20015` explore failed, `21000` obs disappear, `22001..22003` loona, `23010..23032` pet/cat/dog, `30000..30200` face/body/distance, `30023..30026` stuck/ball, `30050..30060` charge station/dock lock/foot, `31000..37026` disappear/stay/hand/ball) and pushed to `loona-hald` `BehaviorEngine`!
- `init()` initializes VL53L5CX 8×8 ToF on `/dev/i2c-1` (`/factory/tof_calib.txt`, `solution_configs/navigation/tof.json`) and 5 FastDDS SHM channels (`persondet`, `objdet`, `icon`, `charge` sub; `tof` pub).

### 2.3 `libvivideyes.so` (Direct Zero-LVGL Fast Path)
- Namespace `Algorithm_research::Algorithm_lib::Loona::VividEyes`:
  - `init(cb)`, `stop()`, `exit()`, loads assets from `solution_configs/control/vivideyes/`.
  - Subscribes to FastDDS SHM `"objdet"`, runs 2nd-order low-pass pupil tracking, delivers **320×240 NV12 (`115,200` B) at 25 FPS (40 ms)**.
- **Performance Win vs Stock `MII_app`:**
  - Stock converts `NV12 -> BGRA (sws_scale) -> LVGL canvas -> BGRA -> NV12 -> HB_VOT`.
  - Our pipeline pads 320×240 NV12 vertically (+8 px black top, +8 px black bottom -> 320×256 NV12, `Y=16, UV=128`) and feeds directly into `DisplayOutput::send_nv12_320x256()` (AArch64 NEON CW90 -> double-buffered `HB_VOT_SendFrame(0, 0)`). **Zero LVGL, zero color-space conversion!**

---

## 3. Complete 99-Algorithm Registry (`alg_id` 1..901)

Every row of `material.db` `algorithm` (99 entries) plus binary-only `316` is registered in `loona_hal::alg_registry`:

| Range | Subsystem | `alg_id`s |
|---|---|---|
| **1–11** | BPU Vision (`libvision_control.so` + `libvivideyes.so`) | `1` FaceRec, `2` Body, `3` Gesture/Action, `4` GameBall/ObjDet, `5` Charge, `6` Foot, `7` VividEyes (`is_mp4=0`), `8` FightBull, `9` Laser, `10` Icon (legacy), `11` SuperFeat |
| **101–122** | Navigation Perceptions (`navi_algo_manager::start_perception/detection`) | `101` Cliff (`DET=1`), `102` Obs (`3`), `103` VisionFace (`4`), `104` TinyObs (`5`), `105` VisionBody (`6`), `106` Ball (`7`), `107` SuddenObs (`8`), `108` HoldBall (`9`), `109` Hand (`10`), `110` BodyOnly (`11`), `111` Station (`12`), `112` FootToF (`13`), `113` VisionFoot (`14`), `114` BodyFace (`15`), `115` BodyFaceV1 (`16`), `116` BallCorner (`17`), `117/118` ScriptYaw (`18`), `119` ChargeCode (legacy), `120` Loona (`21`), `121` Pet (`22`), `122` Reloc (`23`) |
| **201–203** | Navigation Sync Functions (`run_function` / ToF) | `201` TinyObsFn (`1`), `202` BallFn (`3`), `203` CloseToF (legacy) |
| **301–331** | Local Voice/VAD Hook, Games, Timers, Ear-Fix, Fishing | `301..303,312..314,316` Local-only VAD/Voice hook (for Step 3 local LLM/ASR, zero cloud), `304` YawAngle, `305..307` BullFight (`FightMer`), `308,311` HitHand (`Hacking`), `309,310` Laser (`LaserTrack`), `315,317,318` Timers (Follow/Touch/Ball 30s -> `35027`), `319` FacingPerson (`EXPL=12`), `320..327` EarRotate prompts, `328..331` Fishing timing (`4500..10860 ms` -> `71008`) |
| **401–431** | Navigation Motion / Exploration / Follow / Self-Charging / Teleop | `401` Exploration (`EXPL=1`), `402` ApproachTinyObs (`8`), `403` ApproachCommon (`9`), `404` ApproachCliff (`11`), `405` Interaction (`16`), `406` FollowFaceGuide (`18`), `407` InteractionFace (`19`), `408` FollowFaceGround (`20`), `409` ApproachBall (`21`), `410` TrackBall (`22`), `411` FollowBody (`23`), `412` ExploreBall (`24`), `413` EdgeLeft (`25`), `414` EdgeRight (`26`), `415` SelfCharging (`27`), `416` ApproachStation (`28`), `417` ApproachFoot (`29`), `418` FaceShow (`30`), `419` KeepBody (`31`), `420` FaceKeep (`32`), `421` FollowBall (`33`), `422` VisualCalib (`IMUCorrection`), `423` FollowSmallObs (`34`), `424` FollowYaw (`35`), `425` FollowStation (`36`), `426` FollowCode (legacy), `427` FollowLoona (`38`), `428` ApproachLoona (`39`), `429` TrackLoona (`40`), `430` Teleop (`41` + MCU `0x48`), `431` ExploreDir (`42` + MCU `0x48`) |
| **501, 901** | Camera FPS & Exhibition | `501` HighFrameRate (`attr=3`: `/usr/sbin/set_camera_fps.sh 30/20`), `901` BodyDetTimer (legacy) |
