# 10 — Interactions, Robot App Protocol, and Graphical Runtime

Evidence: `/app/MII/1.5.22.MII/MII_python/{main.py,module.py,module_define.py,net/tcp_client.py,net/tcp_define.py,graphic_thread/*}`, `/app/MII/1.5.22.MII/solution_configs/control/`, `/app/MII/1.5.22.MII/resource/`, `/etc/init.d/appinit.sh`, `/usr/sbin/init.sh`, live snapshot, `docs/loona-api/14-graphical-programming.md`.

## 1. Interaction layers

| Layer | Component | What it does |
|---|---|---|
| Robot app protocol | `MII_app` 1.2.82 on TCP 9676 (mTLS app clients), UDP 9688 (discovery/control), other listeners 13579/24680/49152 | Standard robot commands, auth, games/actions, settings, voice/chat, graphical programming (`101200`), status/events |
| Physical input | `key_monitor` (key/power button monitor), `appinit` GPIO/ToF init, sensors (`hobot_sensor`, IMU libs) | Button/power events, power-off logging (`/userdata/MII/log/PowerOFF`), motion/sensor data |
| Audio/voice | ALSA+JACK, `vad_resource/vad_aihome_v0.12c_noDither.bin`, `kws_model.bin`, `libduilite-kewosi-x3m...so` | Wake word, voice activity, voice commands/chat pipeline |
| Vision/AI | VIO/ISP + BPU models in `solution_configs/{facerec,personinfo,objdet,charge,icon,logo,superfeat,lasertrack}` | Face recognition/master/stranger, gestures, person/body keypoints, objects, charge station, logo/icon, laser tracking |
| Motion/expressions | `MII_app` + `libNavigation_algorithm`, `libTof_algorithm`, `libIMUCorrection`, `libvision_control`, interaction libs, eye expression assets | Head/ear/waist/wheels, posture/recovery, autonomous actions, eye/screen animation |
| Graphical programming | App uploads program → local HTTP bundle → `MII_python/main.py` + uploaded `graphical.py` | Runs `start()` and optional helper threads; calls local JSON API on `127.0.0.1:9679` |
| Cloud | `euloona.keyirobot.cn`, `openaikey` OpenAI proxy (`https://euloona.keyirobot.cn:8500`), `gpt-5-mini`, `x-loona-token` JWT | Account/login, OTA, voice/chat GPT, telemetry/content |

## 2. Graphical runtime architecture (`MII_python`)

### Files
- `/app/MII/1.5.22.MII/MII_python/main.py`
- `module.py` (609 lines), `module_define.py`
- `net/tcp_client.py`, `net/tcp_define.py` (`tcp_port = 9679`)
- `graphic_thread/`: `graphic_thread_base`, `start`, `other_th`, `test1`, `test2`

### `main.py` behavior (OBSERVED)
1. Appends `/tmp/graphic/code/` to `sys.path`; imports `graphical` (uploaded program) and `graphic_thread`.
2. Configures rotating log `/tmp/MII_python.log` (20 MB × 1 backup, UTF-8, DEBUG).
3. Finds all subclasses of `graphic_thread.other_th.other_th`; accepts functions in `graphical` matching `^<subclass>[0-9]*$` (e.g., `test1`, `test12`, `test123`).
4. Creates thread objects for each match and one `start` object; starts `start` as daemon, then starts helper threads as daemons; joins `start`.
5. Consequence: graphical programs can define `start()` (main) and extra helper functions whose names match available `other_th` subclasses to spawn background threads.

### Local API transport (`net/tcp_client.py`)
- TCP client connects to `127.0.0.1:9679` with 5-second socket timeout.
- Message framing: `struct.pack("@I", len(json_bytes))` (native-endian 4-byte length; little-endian on aarch64) followed by JSON UTF-8 bytes.
- Receiver thread reads 4-byte header, waits for full body, handles partial/coalesced TCP packets, pushes JSON into a queue.
- `send_and_wait(msg)` requires `"command"`; writes message, waits for queued response whose `"command"` matches; returns `(True, raw_json)`.
- `module.Module.__init__` creates client; each method sends command enum + parameters and extracts `"result"` (defaults to 0/False on error/timeout). Logs JSON requests via `logging.debug`.
- 9679 listener was not present in idle live snapshot; it is expected to be opened by `MII_app`/runtime during graphical execution (verify live when running a graphical program).

## 3. `GRAPHIC_MODULE_TPYE` enum and `Module` API

`module_define.py` defines enum values 0–38. `module.py` methods:

| Enum | Method | Parameters / meaning |
|---:|---|---|
| 0 | `MODULE_TPYE_NULL` | unused |
| 1 | `percept_head_angle()` | head angle integer |
| 2 | `percept_head_pat(count)` | head pat detection; source adds 1 to payload `count` (`0` = 1 pat, `1` = 2 pats, ...) |
| 3 | `percept_ear_angle(type)` | ear angle; `type` 0=left ear, 1=right ear |
| 4 | `percept_wheel_speed(type)` | wheel speed float; `type` 0=left wheel, 1=right wheel |
| 5 | `percept_up_with()` | being picked up/held |
| 6 | `percept_down()` | fallen/down |
| 7 | `percept_down_up()` | attempt to stand/recover |
| 8 | `percept_posture_normal()` | normal posture |
| 9 | `percept_wheel_status(type)` | current robot state; `type` 0=two-wheel state, 1=four-wheel ground state |
| 10 | `percept_operate_check_vision(switch, type)` | enable/disable vision detection; `switch` 0=enable, 1=disable; `type` 0=face, 1=person, 2=face recognition, 3=gesture, 4=obstacle |
| 11 | `percept_identify_facebody(type)` | identify face/body type |
| 12 | `percept_identify_persion(type)` (typo in source) | face recognition; `type` 0=master/owner, 1=other person |
| 13 | `percept_identify_gesture(type)` | gesture detected; `type` 0=left, 1=right, 2=up, 3=heart, 4=fist bump, 5=forehead flick, 6=rock, 7=love, 8=thumb |
| 14 | `percept_camera_vision_location(type, pos)` | vision target location boolean |
| 15 | `percept_camera_vision_angle(type, pos)` | vision target angle |
| 16 | `percept_vision_distance(type)` | vision distance |
| 17 | `percept_hear()` | heard wake/phrase |
| 18 | `percept_obstacle()` | obstacle detected |
| 19 | `percept_obstacle_distance()` | obstacle distance |
| 20 | `execute_run_status(type)` | switch driving state; `type` 0=two-wheel balance, 1=four-wheel ground |
| 21 | `execute_min_radius(angle, is_end)` | minimum radius turn |
| 22 | `execute_direction_distance(angle, type, distance, is_end)` | move direction/distance |
| 23 | `execute_direction_speed(angle, speed, type)` | move direction/speed |
| 24 | `execute_radius_circle(dis, type, count, is_end)` | circle with radius `dis`; `type` 0=clockwise, 1=counterclockwise; `count` circles; wait if `is_end` |
| 25 | `execute_radius_run(dis, type)` | run with radius `dis`; `type` 0=forward, 1=backward |
| 26 | `execute_setwheel_speed(wheel_type, speed, type)` | individual wheel speeds |
| 27 | `execute_ear_angle(type, angle, is_end)` | ear angle |
| 28 | `execute_ear_status(type, status)` | ear LED status |
| 29 | `execute_head_angle(angle, is_end)` | head angle |
| 30 | `play_video(path, is_end)` | play video file |
| 31 | `execute_svg(path)` | play/execute SVG |
| 32 | `play_audio(path, is_end)` | play audio file |
| 33 | `execute_play_recording(path, is_end)` | play recorded media |
| 34 | `execute_screen_animation(name, is_end)` | screen animation |
| 35 | `percept_head_caress()` | head caress detected |
| 36 | `percept_obstacle_for_distance(distance)` | obstacle within given distance |
| 37 | `execute_waist_angle(type, angle, is_end)` | waist angle; `type` 0=left waist, 1=right waist |
| 38 | `percept_head_waist_angle(type)` | head-to-waist angle; `type` 0=left side, 1=right side (method name in `module.py`; enum name `MODULE_TPYE_PERCEPT_WAIST_ANGLE`) |

Each `module.py` method builds a payload dict `t_p` with `"command"` plus method-specific keys and calls `self.tcp.send_and_wait(t_p)`; exact parameter key names are visible in source lines 32–607. The graphical Blockly generator (`loona_lab/graphical.py`) emits calls only for a subset; `module.py` supports all 38 methods above (including head caress, head-waist angle, wheel status, obstacle-distance) for custom programs.

## 4. Graphical program execution flow (app ↔ robot)

1. App sends command `101200` subtype 1 (enter graphical mode) over robot mTLS protocol; robot returns status `0` = success.
2. App starts local HTTP/bundle server (AndServer on phone, port 23031 in test setup), sends subtype 3 with URL `{"url": "http://<phone>:<port>/..."}`; robot returns status `0` on success (sync/fetch bundle).
3. Robot prepares `/tmp/graphic/code/graphical.py` and starts Python runtime (`/app/MII/1.5.22.MII/MII_python/main.py`).
4. `graphical.py` begins `# coding=utf-8`, `import module`, defines `def start():`, creates `module_obj = module.Module()`, and calls `execute_*`/`percept_*`/`play_*`.
5. `Module` calls local 9679 JSON API implemented by `MII_app`; MII_app maps commands to robot actions/perception/media.
6. Exit graphical mode via `101200` subtype 2 (exit); runtime terminates/program exits. Heartbeat frames command 2 keep transport alive.

Known live results: PoCs from `examples/` executed (`graphical_ear_light.py`, `graphical_media_poc.py`, `graphical_socket_poc.py`, `graphical_recon.py`, `graphical_start_shell.py`, `graphical_install_persistence.py`); `graphical_socket_poc.py` opened reverse TCP to local listener and printed `hello from robot graphical.py`, proving arbitrary Python code execution via graphical flow. Full protocol/session details in `docs/loona-api/14-graphical-programming.md` and `17-graphical-testing-playbook.md`.

## 5. Local 9679 JSON API (inferred/expected)

- Address `127.0.0.1:9679`, no authentication observed in Python client (localhost only).
- Request: JSON with `"command": <enum int>` plus method-specific fields; length prefix native `@I`.
- Response: JSON with `"command"` echo and `"result"`; frames can be coalesced/fragmented; timeout defaults: TCP connect 5s; `send_and_wait` blocks until matching command or disconnect.
- MII_app implements/opens the listener; if 9679 is closed, all Module calls fail/time out and return default values. Future RE target: locate handler in `1.2.82.MII_app` to recover exact parameter names/types and semantics for all 38 command methods.

## 6. Voice / gesture / face interaction specifics

- Wake word / KWS: `kws_model.bin` + `KWSPredictMethod`/`KWSPostProcessMethod`; model input `spectrogram`; VAD model `vad_aihome_v0.12c_noDither.bin`.
- Gestures (from `websocketplugin_attribute.json`): `Finger Heart`, `Thumb Up`, `Victory`, `Mute`, `Palm Move`, `IndexFingerAntiClockwise`, `IndexFingerClockwise`, `Pinch`, `Palmpat`, `Palm`, `Okay`, `ThumbRight`, `ThumbLeft`, `Awesome`, `PinchMove`, `PinchAntiClockwise`, `PinchClockwise`.
- Face pipeline: detection (`faceMultitask`), recognition (`faceID`, DB `/userdata/MII/config/LoonaFaceID_v0.0.1.db`), age/gender, mask, quality, pose, landmarks; master/user identity used in face call/interaction (`face_call_cfg`).
- Body/person: body keypoints (`multitask_body_kps_960x544`), hand landmarks, gesture detection/voting, matting.
- Expression/eye display: `control/vivideyes` masks and `resource/ui_source`; screen animation API `execute_screen_animation`.
- Audio prompts: `resource/sound_source/*.aac`, OGG/M4A assets in solution_configs; `play_audio` API; `settings.ini` volume.
- App commands beyond graphical: standard robot protocol commands documented in `docs/loona-api/` (auth, heartbeat, control, media, games, settings, OTA, etc.); robot `MII_app` is the handler for all.

## 7. Open interaction questions (not yet reverse engineered)

- Exact purpose and protocol of MII_app TCP 13579, 24680, 49152 and UDP 10001.
- When/how `MII_app` opens TCP 9679; handler implementation and exact 38 command schemas.
- `graphic_thread.other_th` subclass names available (only `test1`, `test2` observed in file list; verify `graphic_thread/` contents).
- How `key_monitor` maps physical buttons to events and which log/event reaches MII_app.
- Whether `streamer`/`display` web stack or UVC/RNDIS modes are used in production firmware; no standalone process observed live.
