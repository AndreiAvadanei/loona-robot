# 04 — TCP Command Protocol (9676 / 9677)

## 1. Transport and dispatch

- **Main app protocol server:** `TcpServerSocket(9676)`; AP/provisioning server: `TcpAPServer(9677)`. Both use TLS via `TcpAcceptClient`/`TcpAPClient` and `TcpServerBase`.
- **Dispatch:** `TcpAcceptClient::parse_thread_entry` parses frames, extracts `TCP_COMMAND`, then constructs the registered `ProcessBase` handler via `Factory<TCP_COMMAND, ProcessBase>` and calls:
  `process_msg(TCP_COMMAND const&, iterator payload_begin, iterator payload_end)`.
- **Responses:** handlers call `SendUtils::send2app(TCP_COMMAND, ...)` or typed `send_to_app(...)`; server sends frames to the connected app client (single active client per server object; `TcpServerSocket` tracks client address/state under mutex).
- **Framing (from prior live analysis + binary strings/symbols):** length-prefixed frames; outer header `LE32(4 + payload_len)` + `LE32(command)` + payload; payload begins with inner command/payload bytes consumed by handler iterators.
- **Auth gating (verified from disassembly at `0xdaf800`/`0xdaf820`/`0xdaf840`):** `filter_msg_read(command)` loads the authenticated flag at `this+0x598`; if unauthenticated (`flag==0`) it allows **only TCP_COMMAND 1 (`TcpAuth`)** and rejects all other commands; when authenticated it allows all. `filter_msg_send()` returns the authenticated flag. `start_auth_timer()` arms an `AlarmClock` for **10,000 ms (10 s)**; `auth_cb()` handles expiry.
- **Handler registration:** all 41 handlers registered via static `DynamicCreator` symbols (list in `../raw/tcp_command_creators.txt`).

## 2. Complete TCP command ID map

| ID | Handler class | Category | Notes (strings/behavior) |
|---:|---|---|---|
| 1 | `TcpAuth` | Auth | `auth`, `bind`, `TCP_AUTH : {}`, `account id decrypt error`, `ID:{}`, `guide`, `host`; see [05](05-auth-binding-and-network-config.md) |
| 2 | `TcpHeartbeat` | Keepalive | Minimal handler; heartbeat keepalive |
| 3 | `TcpBattery` | Status | Battery response |
| 6 | `TcpClearBind` | Binding | Clear binding |
| 7 | `TcpDistributeNetwork` | Network config | Wi-Fi distribution/provisioning; see [05](05-auth-binding-and-network-config.md) |
| 8 | `TcpQueryVersion` | Version | `local_version`, `local_version_real`, `pre_host`; see [07](07-upgrade-version-ota.md) |
| 9 | `TcpUpgrade` | OTA | `TcpUpgrade::TCPUPGRADERES`; see [07](07-upgrade-version-ota.md) |
| 10 | `TcpErrorLog` | Diagnostics | `ERROR_MSG` + archive bytes; runs `tar -zcvf loona.tar.gz /userdata/MII/log/*` |
| 13 | `TcpBindLoona` | Binding | Bind Loona/account; `TcpBindLoona : {}` |
| 405 | `TcpChangeHost` | Host config | Change server host (`host ` string) |
| 406 | `TcpGetHost` | Host config | Query host |
| 407 | `TcpTaskLine` | Zyre/task | `send_to_app code:{} state_id:{} mode_id:{}`; `send_to_app data:{}` |
| 100000 | `TcpDance` | Dance game | `DANCE_MESSAGE`; `enqueue_event` |
| 100100 | `TcpHabitFormation` | Habit activity | `HABIT_MESSAGE` |
| 100200 | `TcpQaGame` | Q&A game | `QA_MESSAGE`; right/wrong waiting messages |
| 100300 | `tcp_imu` | IMU | `IMU_MESSAGE` (short); `send_to_app(IMU_MESSAGE, short)` |
| 100400 | `TcpNoviceGuide` | Guide | `NOVICE_GUIDE_CMD`, `sub_cmd:{}` |
| 100500 | `TcpLaserGame` | Laser game | `LASER_MASSAGE` |
| 100600 | `TcpSystemSettings` | Settings | `_command {} sub_cmd {}`; volume, brightness, face_array, auto-recharge fields, listen_actively, behavior_settings, auto_gpt, image_text, locale, voice, etc.; see [05](05-auth-binding-and-network-config.md) |
| 100700 | `TcpTestMode` | Test/factory | `TEST_MODE_MASSAGE`; `number_of_file`; log/rsp info |
| 100800 | `TcpPhotoShare` | Photo share | `PHOTO_SHARE_MESSAGE`; `id` |
| 100900 | `TcpLanControl` | Remote/LAN | LAN/WAN KVS control; `APP_KVS_LAN_MODE_CMD`, `APP_KVS_LAN_SDP_MODE_CMD`, `APP_KVS_LAN_FUN_RACING`, `APP_KVS_LAN_CUT_WH`, `APP_KVS_WAN_CUT_WH`; `action`, `recipientClientId`, `sender_client_id`, `message_payload` |
| 101000 | `TcpBullfight` | Bullfight game | `BULLFIGHT_MESSAGE`; `combo {}`, `pts {}` |
| 101100 | `TcpHitHand` | Hit-hand game | `HITHAND_MSG` |
| 101200 | `TcpGraphic` | Graphical programming | `TCPGRAPHICCOMMAND`, JSON data; see [06](06-graphical-runtime.md) |
| 101300 | `TcpVoice` | Voice | `VOICE_MSG`; see [08](08-chat-voice-cloud.md) |
| 101400 | `TcpGameball` | Game ball | `GAMEBALL_MSG` |
| 101500 | `TcpTigerMechine` | Tiger machine | `TIGER_MECHINE_MSG` |
| 101600 | `TcpPlayGuess` | Play guess | `PALY_GUESS_MSG` (typo in source) |
| 101700 | `TcpShellGame` | Shell game | `SHELL_GAME_MSG` |
| 101800 | `TcpChatGpt` | Chat/GPT | `CHAT_MASSAGE`; see [08](08-chat-voice-cloud.md) |
| 101900 | `TcpDirection` | Motion | `DIRECTION_MASSAGE`; `ControllerDirection` mode 5000 |
| 102000 | `TcpTickle` | Tickle | `TICKLE_MESSAGE`; `ticklemode` |
| 102100 | `TcpFeed` | Feed | `FEED_MESSAGE`; `feedmode`, `id` |
| 102200 | `TcpMagic` | Magic | `MAGIC_MESSAGE`; `MAGIC_MESSAGE_IMPLEMENT/RANDMO/EXAMPLE` |
| 102300 | `TcpGoFishing` | Fishing | `GO_FISHING_MSG` |
| 102400 | `TcpWhackAMole` | Whack-a-mole | `WHACK_A_MOLE_MSG` |
| 102500 | `TcpSlingshot` | Slingshot | `SLINGSHOT_MESSAGE`; `slingshot MAGIC_MESSAGE_USEFUL`, `slingshot type` |
| 102900 | `TcpAddPath` | Path/map | `ADD_PATH_CMD_LAN_KVS`, `ADD_PATH_CMD_LAN_SDP`, `ADD_PATH_CMD_CLICK_COORDINATES`, `ADD_PATH_CMD_SAVE_PATH`, `ADD_PATH_CMD_ROTATE_IN_PLACE`, `ADD_PATH_CMD_DELETE_PATH`, `ADD_PATH_CMD_RENAME_PATH`; `uuid`, `delete path uuid`, `rename path uuid, name` |
| 200000 | `TcpEventGenerator` | Events | Synthetic/internal event emission |
| 999999 | `TcpFactory` | Factory | `FM1230_AES`, `get sn id`, `testName`; factory test commands |

## 3. Per-command details (from decompilation)

This section is populated from the decompiled `process_msg` handlers (see `../raw/decompiled/`); until then the map above is based on symbols + `.rodata` strings. Exact request fields, subcommand bytes, status codes, and response payloads are recorded per handler below as decompiled output becomes available.

## 4. Decompiled handler observations

Bulk decompilation (`process_msg`, 48 functions) wrote pseudocode under `../raw/decompiled/process_msg/functions/`. Highlights:

| Handler | Observed behavior from pseudocode |
|---|---|
| `TcpHeartbeat` (2) | Empty body: `return 1;` (no response sent). |
| `TcpBattery` (3) | Calls `InputBatteryPowerEvent::get_instance()->get_current_power()`, builds a 2-byte vector (low byte, high byte) and calls `SendUtils::send2app(3, bytes)`. |
| `TcpClearBind` (6) | Logs, calls `TcpAuth::clear_bind()`, `SendUtils::send2app(6)`, obtains `Robot::get_instance()` and calls `TcpServerSocket::disconnet_client(...)`, then `HelloService::start()`. |
| `TcpErrorLog` (10) | Starts a detached `std::thread` and returns 1 immediately; thread work is the log archive/upload path (strings: `tar -zcvf loona.tar.gz /userdata/MII/log/*`). |
| `TcpTaskLine` (407) | Parses 4-byte little-endian sub-command from payload; if value `1000`, queues `InnerEvent` code `0x6457f`; returns 1. |
| `TcpUpgrade` (9) | Calls `VersionManager::check()`; if result is non-zero and not 3, calls `ControllerManager::switch_controller_mode(..., 10000)` (`ControllerUpgrade`) and returns 1; otherwise logs/responds via `TcpUpgrade` path (no input payload parsing seen). |
| `TcpDistributeNetwork` (7) | Logs, creates `InnerEvent` code `0x48` (72), copies raw payload bytes into its param, saves it to `EventQueue`; returns 1 (work handled by `ControllerDistributeNetwork`, mode 14000). |
| `TcpGetHost` (406) | Builds a JSON object from `WorkDirUtils::get_host()` and calls `SendUtils::send2app(command, json)`. |
| `TcpChangeHost` (405) | Parses payload as string/JSON, extracts host string, calls `WorkDirUtils::set_host(...)`; on success calls `sync()` and sends response `FUN_00ef3170(command, 0)`; logs on failure. |
| `TcpAuth` (1) | Parses JSON, calls `TcpAuth::auth(string)` (result 0 -> JSON result `"1"`; result 2 -> logs/throws); on success calls `WorkDirUtils::set_host(...)`; reads integer field (value `100` saves `InnerEvent 0x56`), sets result `true`, calls `SendUtils::send2app(1, json)`, then saves `InnerEvent 0x54`. |
| `TcpBindLoona` (13) | Parses JSON config and calls `LoonaBindCfg::set_cfg(...)`; builds a vector of boolean/status bytes and calls `SendUtils::send2app(13, vector)`. |
| `TcpQueryVersion` (8) | Calls `VersionManager::check()`, builds JSON using `VersionManager::get_total_version()`, `get_cur_run_total_version()`, `WorkDirUtils::get_pre_host()`, and `FaceCallCfg::get_all_cfg()` (face-call availability boolean); sends JSON response with the incoming command. |
| `TcpGraphic` (101200) | Reads first 4-byte sub-command: `1` -> queues `ResponseEvent` `0x15f92`; `2` -> queues `ResponseEvent` `0x1637a`; `3` -> converts remaining bytes to string, parses JSON string field (`FUN_00eefef0(&..., &DAT_013427d8)`), creates `InnerEvent` `0x61bad` with bytes param and saves to `EventQueue`; unknown values return 1. |
| `TcpLanControl` (100900) | Parses LAN/WAN control JSON (session_id/action/recipient fields); handles KVS LAN/WAN modes; queues `ResponseEvent` codes `90000`, `0x16376`, `90999`; sends `SendUtils::send2app(0x18a24 /*100900*/, json)` for LAN command dispatch. |
| `TcpAddPath` (102900) | Dispatches `ADD_PATH_CMD` subcommands (LAN_KVS, LAN_SDP, CLICK_COORDINATES, SAVE_PATH, ROTATE_IN_PLACE, DELETE_PATH, RENAME_PATH); uses `send_to_app(ADD_PATH_CMD, ...)`, queues `ResponseEvent` `0x15f94`/`0x15f95`, `InnerEvent 0x7a`; handles UUID/name/path payloads. |
| `TcpVoice` (101300) | Checks current `ControllerManager` mode; saves `ResponseEvent 0x274e`; may switch controller mode to `22000` (`ControllerAPPOrder`), creates `InnerEvent 0x61bb7` with payload, sends `VOICE_MSG` via `send_to_app`. |
| `TcpChatGpt` (101800) | Builds messages with strings ` please reply to me in `, calls `ChatGpt::set_custom_role` / `set_qa_role`, saves `ResponseEvent 0x1117a`, queues `InnerEvent 0x61bb1`, sends `CHAT_MASSAGE` via `send_to_app`; handles image/text payload paths. |
| `TcpSystemSettings` (100600) | Large dispatch with many subcommands (`send_to_app` cases 1..20); handles volume/brightness, language/voice, GPT auth, face call config, behavior/listen settings, auto-recharge, chat memory path, etc.; interacts with `WorkDirUtils`, `Robot`, `ControllerManager`, `EventQueue`. See [05](05-auth-binding-and-network-config.md). |
| `TcpFactory` (999999) | `enqueue_event(...,310000)`, `send_to_app(2,json)`, enqueues many factory `EVENT_INNER_CODE`s `0x4baf1`–`0x4bb20`, `send_to_app(0x22,json)`, etc.; FM1230/AES test paths and factory test commands. |
| `TcpEventGenerator` (200000) | Copies payload, creates `ResponseEvent` with a code derived from bytes, saves to `EventQueue`. |
| `TcpTestMode` (100700) | Parses JSON/test payload, copies bytes to events, handles test-mode logging/response helpers. |
| Other game handlers | Mostly parse a small subcommand + payload, enqueue/save typed `*_MESSAGE` events, and call their `send_to_app(...)`; see [09](09-games-and-interaction-commands.md) and raw pseudocode files. |
