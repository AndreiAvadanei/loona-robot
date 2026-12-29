# 09 — Games, Activities, and Interaction Command Handlers

This file indexes the handlers registered for game/activity/utility TCP commands. Exact request payloads/responses are derived in [04-tcp-command-protocol.md](04-tcp-command-protocol.md) and per-main function evidence in `../raw/decompiled/`.

## 1. Game/activity handlers (100000–102500)

| ID | Handler class | Associated controller / strings | Summary |
|---:|---|---|---|
| 100000 | `TcpDance` | `ControllerDance` mode 6; `DANCE_MESSAGE` | Dance activity start/stop/state; `enqueue_event`, `send_to_app` |
| 100100 | `TcpHabitFormation` | `ControllerChat`? (`HABIT_MESSAGE`) | Habit formation activity |
| 100200 | `TcpQaGame` | `QA_MESSAGE`; waiting/right/wrong messages | Q&A game; processes right/wrong wait messages |
| 100300 | `tcp_imu` | `IMU_MESSAGE` (short), IMU data streaming | IMU command handler (likely calibration/streaming) |
| 100400 | `TcpNoviceGuide` | `NOVICE_GUIDE_CMD`; `sub_cmd` | Novice guide flow |
| 100500 | `TcpLaserGame` | `ControllerLaserGame` mode 70; `LASER_MASSAGE` | Laser tracking game |
| 100600 | `TcpSystemSettings` | `UserDataLanguage`, `UserDataGptAuth`; `_command {} sub_cmd {}`; fields `volume`, `brightness`, `face_array`, `recharge_priority`, `not_disturb_start_time`, etc. | Generic app settings/configuration (volume, brightness, behavior, auto-recharge, language, GPT auth, etc.) |
| 100700 | `TcpTestMode` | `number_of_file`; test mode logs/`send_rsp_info_to_app` | Factory/test mode commands and logs |
| 100800 | `TcpPhotoShare` | `PHOTO_SHARE_MESSAGE`; `id` | Photo share session |
| 100900 | `TcpLanControl` | LAN/WAN control; `APP_KVS_LAN_MODE_CMD`, `APP_KVS_LAN_SDP_MODE_CMD`, `APP_KVS_LAN_FUN_RACING`, `APP_KVS_LAN_CUT_WH`, `APP_KVS_WAN_CUT_WH`; fields `action`, `recipientClientId`, `sender_client_id`, `message_payload` | LAN/WAN remote control via KVS LAN/SDP mode (remote drive, cut wh, fun racing) |
| 101000 | `TcpBullfight` | `ControllerBullfight` mode 7; `BULLFIGHT_MESSAGE`; `combo`, `pts` | Bullfight game |
| 101100 | `TcpHitHand` | `ControllerHitHandGame` mode 8; `HITHAND_MSG` | Hit-hand game |
| 101200 | `TcpGraphic` | `ControllerGraphic` mode 3000; `TCPGRAPHICCOMMAND` | Graphical programming upload/enter/sync/exit (see [06](06-graphical-runtime.md)) |
| 101300 | `TcpVoice` | `VOICE_MSG` | Voice interaction/command |
| 101400 | `TcpGameball` | `GAMEBALL_MSG` | Game ball activity |
| 101500 | `TcpTigerMechine` | `TIGER_MECHINE_MSG` | Tiger machine game |
| 101600 | `TcpPlayGuess` | `PALY_GUESS_MSG` (typo in source) | Play guess game |
| 101700 | `TcpShellGame` | `SHELL_GAME_MSG` | Shell game |
| 101800 | `TcpChatGpt` | `CHAT_MASSAGE` (typo in symbol) | Chat/GPT request bridge (see [08](08-chat-voice-cloud.md)) |
| 101900 | `TcpDirection` | `ControllerDirection` mode 5000; `DIRECTION_MASSAGE` | Direction/motion control |
| 102000 | `TcpTickle` | `ControllerTickle` mode 915; `TICKLE_MESSAGE`; `ticklemode` | Tickle interaction |
| 102100 | `TcpFeed` | `ControllerFeed` mode 913; `FEED_MESSAGE`; `feedmode`, `id` | Feed/feeding interaction |
| 102200 | `TcpMagic` | `ControllerMagic` mode 916; `MAGIC_MESSAGE`; `MAGIC_MESSAGE_IMPLEMENT`, `MAGIC_MESSAGE_RANDMO`, `MAGIC_MESSAGE_EXAMPLE` | Magic trick interaction |
| 102300 | `TcpGoFishing` | `ControllerFishing` mode 923; `GO_FISHING_MSG` | Fishing game |
| 102400 | `TcpWhackAMole` | `ControllerMole` mode 922; `WHACK_A_MOLE_MSG` | Whack-a-mole game |
| 102500 | `TcpSlingshot` | `ControllerSlingshot` mode 917; `SLINGSHOT_MESSAGE`; `slingshot MAGIC_MESSAGE_USEFUL` | Slingshot game |
| 102900 | `TcpAddPath` | `ADD_PATH_CMD`; commands `ADD_PATH_CMD_LAN_KVS`, `ADD_PATH_CMD_LAN_SDP`, `ADD_PATH_CMD_CLICK_COORDINATES`, `ADD_PATH_CMD_SAVE_PATH`, `ADD_PATH_CMD_ROTATE_IN_PLACE`, `ADD_PATH_CMD_DELETE_PATH`, `ADD_PATH_CMD_RENAME_PATH`; `uuid` | Add-path / map/path editing (save/delete/rename/rotate/click coordinates) |

## 2. Non-game utility command handlers

| ID | Handler | Summary |
|---:|---|---|
| 1 | `TcpAuth` | Auth/bind protocol (see [05](05-auth-binding-and-network-config.md)) |
| 2 | `TcpHeartbeat` | Heartbeat (no-op / keepalive) |
| 3 | `TcpBattery` | Battery status response |
| 6 | `TcpClearBind` | Clear binding |
| 7 | `TcpDistributeNetwork` | Network/Wi-Fi distribution/provisioning |
| 8 | `TcpQueryVersion` | Query firmware/app/material/MCU version fields |
| 9 | `TcpUpgrade` | OTA upgrade flow (see [07](07-upgrade-version-ota.md)) |
| 10 | `TcpErrorLog` | Upload error log: runs `tar -zcvf loona.tar.gz /userdata/MII/log/*` and sends archive |
| 13 | `TcpBindLoona` | Bind Loona/account flow |
| 200000 | `TcpEventGenerator` | Synthetic event generation/forwarding |
| 999999 | `TcpFactory` | Factory test commands incl. `FM1230_AES`, `get sn id`, `testName` |
| 405 | `TcpChangeHost` | Change server host |
| 406 | `TcpGetHost` | Get current server host |
| 407 | `TcpTaskLine` | Task/timeline sync over Zyre (`send_to_app code/state_id/mode_id`; `ZyreClient` queue); decompiled: reads 4-byte little-endian sub-command; value `1000` queues `InnerEvent` `0x6457f` |

## 3. Common handler behavior

Each handler implements `process_msg(TCP_COMMAND const&, iterator begin, iterator end)` and sends replies via `SendUtils::send2app(TCP_COMMAND, ...)` or its typed `send_to_app(...)`. Game handlers commonly support subcommands (start/stop/state/event) and enqueue/save `EVENT_RESPONSE_CODE` events. Exact byte layouts for each handler are captured in [04-tcp-command-protocol.md](04-tcp-command-protocol.md) and raw decompiled files.

## 4. Event / response codes observed in decompiled handlers

From `raw/decompiled/process_msg/functions/*.c` (pseudocode):

- `TcpDance`: `send_to_app` codes/values `0x12d`, `0x191`, `0x65`, `0xc9` (with status `1`).
- `TcpLaserGame`: `ResponseEvent` `0x11172`, `0x1155a`.
- `tcp_imu`: `ResponseEvent` `0x15f93`, `0x1637b`, `0x1637f`, `0x16380`.
- `TcpNoviceGuide`: `InnerEvent` `0x55`; typed `send_to_app(NOVICE_GUIDE_CMD*, 1)`.
- `TcpBullfight`: `send_to_app` `10/11/12` (values 0), `InnerEvent` `0x61b0e`–`0x61b13`.
- `TcpHitHand`: `ResponseEvent` `0x11171`, `0x11559`.
- `TcpGameball`: `ResponseEvent` `0x11174`, `0x1155c`.
- `TcpTigerMechine`: `ResponseEvent` `0x11175`.
- `TcpPlayGuess`: `ResponseEvent` `0x11176`.
- `TcpShellGame`: `ResponseEvent` `0x11173`, `0x1155b`.
- `TcpDirection`: `ResponseEvent` `0x15f9a`, `0x16382`, `0x16384`, `0x16385`.
- `TcpFeed`: `ResponseEvent` `uVar2 + 0x164aa`.
- `TcpMagic`: `ResponseEvent` `uVar2 + 0x165d7`, `uVar2 + 0x16602`, `uVar2 + 0x1662a`.
- `TcpGoFishing`: `ResponseEvent` `0x11178`, `0x11179`.
- `TcpWhackAMole`: `ResponseEvent` `0x11177`.
- `TcpSlingshot`: `ResponseEvent` `uVar5 + 0x1663a + uVar6 * 10`.
- `TcpAddPath`: `ResponseEvent` `0x15f94`, `0x15f95`; `InnerEvent` `0x7a`; typed `send_to_app(ADD_PATH_CMD*, 0/1)`.
- `TcpVoice`: `ResponseEvent` `0x274e`; `InnerEvent` `0x61bb7`.
- `TcpChatGpt`: `ResponseEvent` `0x1117a`; `InnerEvent` `0x61bb1`.

These numeric codes are internal `EVENT_RESPONSE_CODE`/`EVENT_INNER_CODE` values; semantic labels require mapping from controller handlers (`Controller*` not all decompiled in this pass).
