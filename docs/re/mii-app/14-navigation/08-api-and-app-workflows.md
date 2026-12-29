# 08 — App/API Integration for Navigation and Path Control (Verified Review)

**Evidence:** `MII_app` symbols/strings, decompiled `TcpAddPath::process_msg` (`0xf05350.c`), `mii_app_re/docs/04-tcp-command-protocol.md`, `mii_app_re/docs/09-games-and-interaction-commands.md`, `docs/loona-api/08-control-remote.md`, `firmware/10-interactions-and-graphical-runtime.md`.

## 1. `102900` / `TcpAddPath` — path planning and path editing

- TCP command `102900` is registered to `TcpAddPath` (`Factory<TCP_COMMAND, ProcessBase>::DynamicCreator<TcpAddPath,(TCP_COMMAND)102900>`), and is called `CONTROL_DRIVE_MODEL2` in app analysis (`docs/loona-api/appendix-a-command-constants.md`).
- `TcpAddPath` handles `ADD_PATH_CMD` subcommands (VERIFIED-STRING in `MII_app` and decompiled `0xf05350.c`):
  - `ADD_PATH_CMD_LAN_KVS`
  - `ADD_PATH_CMD_LAN_SDP`
  - `ADD_PATH_CMD_CLICK_COORDINATES` (error string `tcp add path recv data error!`)
  - `ADD_PATH_CMD_SAVE_PATH`
  - `ADD_PATH_CMD_ROTATE_IN_PLACE`
  - `ADD_PATH_CMD_DELETE_PATH` (log `delete path uuid: {}`)
  - `ADD_PATH_CMD_RENAME_PATH` (log `rename path uuid: {}, name: {}`)
- Observed decompiled control flow: `TcpAddPath::process_msg` parses the payload, dispatches per subcommand, queues `ResponseEvent` codes `0x15f94` and `0x15f95` and `InnerEvent 0x7a`, calls `TcpAddPath::send_to_app(ADD_PATH_CMD*, 0/1)` and `local_post_result(char const*, int)`, and logs errors for malformed payloads and unknown commands (`tcp add path unknown cmd: {}`). `ADD_PATH_CMD` is also the response message type.
- App-side payload builders (`docs/loona-api/08-control-remote.md`):
  - `sendControlCommand2(int a, String s)` -> `I32(a) || UTF8(s)`
  - `sendControlCommand2(byte[])` -> raw bytes
  - Used by `RunPathPlanningWebRtc` (`sendMsg`, `sendVideoAnswer`) and `AutoRechargeViewModel`.
- App interpretation of `102900` responses: if body first int == 1, second int is `jumpRunPath` result (`AutoRechargeViewModel.disposableData`).
- WebRTC/path-planning channel: `RunPathPlanningWebRtc` uses KVS signaling/WebRTC (same KVS infrastructure as remote control) with `102900` control messages; `docs/loona-api/08` documents `createSdpOffer`, `createSdpAnswer`, `createIceCandidateMessage`, `handlePendingIceCandidates`, and TURN config `stun:stun.kinesisvideo.%s.amazonaws.com:443`.

## 2. `ControllerAddPath` (mode `19000`)

Symbols (VERIFIED-BIN): `ControllerAddPath::start_algs`, `stop_algs`, `thread_start`, `thread_end`, `process_inner_event`, `pre_process_response_event`.

Strings (VERIFIED-STRING):
- `ControllerAddPath. p_kvs_video_control.reset() start/over`
- `received alg path_id:{}`, `path_id:{} uuid:{}`
- `EVENT_INNER_KVS_SDP_PATH`, `EVENT_INNER_TELEOPER_SUCCESS`, `EVENT_INNER_CONTRAL_COORDINATES`, `EVENT_INNER_SAVE_PATH`, `EVENT_INNER_OBSTACLE_AVOIDANCE`
- `WRITE_TELEOPERATION_SUCCESS`, `WRITE_TELEOPERATION_ID`
- `start_exploration(TELEOPERATION) failed.`, `stop_exploration(TELEOPERATION) failed.`
- `TcpAddPath` response/event handling connects app path-drawing commands to this controller; `start_algs` starts navigation exploration/teleoperation and `stop_algs` stops it.

This is the app-driven path editing/recording flow: draw/click coordinates in app -> `102900` -> `ControllerAddPath` -> teleoperation/navigation task records waypoints/frames/odometry -> `NaviPathCfg` saves path metadata.

## 3. `100900` / `TcpLanControl` and `102800`/`102900` variants

- `TcpLanControl` (100900) handles LAN KVS/SDP mode and remote-control control messages; strings include `APP_KVS_LAN_MODE_CMD`, `APP_KVS_LAN_SDP_MODE_CMD`, `APP_KVS_LAN_FUN_RACING`, `APP_KVS_LAN_CUT_WH`, `APP_KVS_WAN_CUT_WH` (VERIFIED-STRING; see `mii_app_re/docs/13-ai-dataflows/05-video.md`).
- App docs note `102800`/`102900` variants in control-intranet/freedom-creation flows; robot-side handling of `102800` vs `102900` vs `100900` is only partially documented in `docs/loona-api/08-control-remote.md` (NOT fully verified).
- `AutoRechargeViewModel` handles `100600/20` recharge-path JSON and `102900` subcommand-1 results -> `jumpRunPath`; `sendRechargeCommand`/`sendSettingRecharge` control auto-recharge settings. `go to charging` voice intent triggers controller mode 400/state 40011 (see `firmware/21` and `mii_app_re/docs/13-ai-dataflows/04-audio.md`), which invokes the charging/navigation path flow.

## 4. Graphical Python API (local 9679)

`MII_python/module.py` exposes robot perception/execution calls used by graphical programs; navigation-relevant examples from `firmware/10-interactions-and-graphical-runtime.md`:
- perception: `percept_operate_check_vision(switch,type)`, `percept_camera_vision_location(type,pos)`, `percept_camera_vision_angle(type,pos)`, `percept_vision_distance(type)`, `percept_obstacle()`, `percept_obstacle_distance()`, `percept_obstacle_for_distance(d)`
- execution: `execute_run_status`, `execute_wheel_speed`, `execute_direction_speed`, `execute_direction_distance`, `execute_radius_circle`, `execute_rotate`, head/waist/ear commands
These are graphical-runtime APIs (documented in `firmware/10`); exact mapping of each call to the C++ navigation task was not re-decompiled in this pass.

## 5. NOT VERIFIED

- Exact JSON schema for each `ADD_PATH_CMD_*` payload beyond app builder format and decompiled dispatch/strings.
- Full robot-side handling of `102800`/`102900`/`100900` variants.
- Exact `ControllerAddPath` algorithm start/stop path and WebRTC signaling payload fields.
- Mapping of every graphical API call to `Tof`/`Costmap_2d`/navigation task calls.
