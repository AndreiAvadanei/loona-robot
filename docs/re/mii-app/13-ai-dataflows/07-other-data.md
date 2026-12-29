# 07 — Other Relevant Data and Telemetry (Verified Only)

**Evidence labels:** `VERIFIED-STRING` = exact binary string/symbol; `VERIFIED-LOG` = exact line in dumped `system/rootfs/userdata/MII/log/MII_app*.log`; `VERIFIED-FILE` = local dumped file; `VERIFIED-CODE` = decompiled handler; `VERIFIED-LIVE` = prior live evidence in `firmware/`; `NOT VERIFIED` = not established.

## 1. Telemetry / state endpoints verified in logs

All paths are under `https://euloona.keyirobot.cn` unless noted; counts from `MII_app.log` + `MII_app.1.log` (exact URL match):

| Endpoint | Count | Verified log context / data |
|---|---:|---|
| `:8001/datapoint/loona` | 697 | `DataTracking` event upload; logs show `DataTracking 累积 1 条信息开始上传` then POST (`MII_app.log:1318` + URL line). Event write example line 1209: fields `event_id: battery`, `property: {battery: 23}`, `sn`, `timestamp`, `version`. |
| `:8001/datapoint/loonacount` | 15 | DataTracking count/datapoint endpoint. |
| `:8001/ping` | 385 | connectivity check (`ping服务器成功` at `MII_app.log:3642`). |
| `:8001/check/loona` | 34 | update/version check request; log body `{"pre_host":"euloona.keyirobot.cn","robot_version":"1.5.22.MII"}` (`MII_app.log:25393`). |
| `:8001/loona/login` | 26 | login POST (`MII_app.log:1046`, `1186`). |
| `/api/v1/robot/updssid` | 18 | WiFi info POST; log line 1263 body fields: `is_update`, `last_local_ip`, `last_ssid`, `net_type`, `user_id` (values redacted). |
| `/api/v1/robotinfo/guideinfo` | 15 | guide state; response example `{\"result\":200,...,\"data\":{\"finish_guide\":100}}` (`MII_app.log:25406`). |
| `/api/v1/robotinfo/ispaired` | 14 | pairing state. |
| `/api/v1/novicetask/updnovicetask` | 39 | novice task upload; local `user_tasks.json` exists. |
| `/api/v1/novicetask/updnovicetaskV2` | 14 | novice task upload. |
| `/api/v1/robotupdate/updtime` | 2 | update time endpoint. |
| `/api/v1/medal/unlockMedal` | 2 | medal upload; local `medals` file exists. |
| `/api/v1/Loonavoicelog/voiceLog` | 2 | voice log upload (`MII_app.1.log:28430`, `107003`). |
| `/api/v1/user/binddata` | 1 | user binding data. |
| `/api/v1/videoverify/routelexjs` | 1 | video verify/Lex routing endpoint. |
| `/api/v1/robot/robotSetVoiceLanguage` | 1 | voice language setting endpoint. |
| `/api/v1/robotnps/updrobotnps` | 1 | NPS upload; local `nps`/`nps8`/`nps_9_10_11` files exist. |
| `/api/v1/robotnps/updue` | 1 | NPS due endpoint. |
| `/api/v1/robot/setvoicetimbre` | string only | binary string; not seen in dumped logs. |
| `/api/v1/fish/lockfish`, `/api/v1/Videoverify/cutests` | string only | binary strings; not seen in dumped logs. |

## 2. Class / method evidence for uploads

- `Growth::upload`, `Growth::upload(json)`; `Medal::upload`, `Medal::upload(json)`; `NpsBase::upload`, `Nps_1_2::upload`, `Nps_8::upload`, `Nps_9_10_11::upload` (VERIFIED-STRING, `raw/dynsym_all_demangled.txt`). Local files `growth`, `medals`, `nps`, `nps8`, `nps_9_10_11`, `user_tasks.json` exist in `/userdata/MII/config/` (VERIFIED-FILE).
- `DataTracking` methods in symbols include `get_upload_counts_from_server`; local DB `/userdata/MII/config/data_tracking.db` (32,768 bytes) exists (VERIFIED-FILE). Observed `event_id` counts in dumped logs (`DataTracking 写入数据到数据库 data:` lines): `battery` 421, `swhich_mode` 144, `model_time` 49, `mini_obstacle` 47, `v25_ground_mode` 38, `tcp_disconnect` 34, `gesture` 26, `v24_update` 19, `hallucination` 18, `v25_face_mode` 15, `power_on` 11, `touch` 11, `v25_face_to_face_mode` 9, `voice_com` 8, `interrupt_state` 8, `alive` 7, `pick_up` 6, `voice_gpt` 5, `power_off` 3, `charge_type` 3, `gpt_auth` 2, `double_listen_result` 2, `v24_game_ball` 2, `wakeup` 1, `language` 1 (VERIFIED-LOG). `MII_app.log:1209` shows a `battery` event written with `sn`, `timestamp`, `version`; `MII_app.log:20815` shows `model_time` event `type: gpt-image-1-mini`; `MII_app.log:21966` shows `model_time` event `type: bert`.
- **VERIFIED-CODE** (`raw/decompiled/verified/chat/functions/`): `ChatMachine::upload_chat_record` (`0x11f2fa0.c`) builds a timestamped filename from `settings::get_sn()`, `UniversalUtils::split("/")` and `WorkDirUtils::get_chat_memory_path`, calls `FileUtils::set_json_to_file`, then starts a detached `std::thread` with a lambda; `ChatMachine::upload_chat_summary` (`0x11f3730.c`) uses the same SN/timestamp/chat-memory path pattern, writes JSON via `FileUtils::set_json_to_file`, and starts a detached thread. The exact HTTP/upload endpoint inside the detached lambda was not recovered by `--name Chat` decompilation; no successful network call was found in dumped logs. `chat_record`, `_summary`, `.tar.gz`, `tar -czf` strings exist in the binary but the upload destination remains **NOT VERIFIED**.
- `TcpErrorLog::process_msg` string evidence: `tar -zcvf loona.tar.gz /userdata/MII/log/*`; the decompiled `TcpErrorLog::process_msg` body is a small wrapper that starts a thread (`0xeeeff0.c` lines 25–30) and does not itself show an upload URL; destination NOT VERIFIED.
- `BotClient` methods `bot_stat_upload`, `bot_stat_upload_thread_entry`, `report_enable_wan_to_server`, `request_token`, `get_token`, `set_token`, `set_wakeup_cmd`, `heartbeat`, `onwakeup`, `process_msg` exist (VERIFIED-STRING). Strings include `https://192.168.0.152:10088/api/v1/loona/hwstat`, `/api/v2/loona/wakeauth`, `/api/v2/loona/remotecontrol`, `enableWan`, `report enable wan to server`, `connect to remote wakeup-server success`, `receive HEARTBEAT`.
- Dumped logs contain `connect to remote wakeup-server success` (for example `MII_app.log:1897`), `cmd 4 body` / `receive HEARTBEAT` (`MII_app.log:1903–1905`), and `heartbeat_thread_entry send cmd_heartbeat error` (`MII_app.log:58`); `BotClient::process_msg` decompiled handles command `2` (string compare -> `onwakeup()`) and command `4` (log `receive HEARTBEAT`). Payload of TCP 5050 is encrypted and not decoded.
- `WifiConnectMonitor` methods/strings include `send_device_info_to_server`, `send_wificonf_to_server`, `connect_wifi_thread_entry`, `wificheck_thread_entry`; logs show `发送wifi信息到服务器` with fields above and `第[1]次发送wifi信息到服务器时数据成功` to `/api/v1/robot/updssid`, `/api/v1/robotinfo/guideinfo`, `/api/v1/robotinfo/ispaired`.

## 3. Local sensitive/persistent data observed in `/userdata/MII/config/` (VERIFIED-FILE)

- `openaikey`: JSON fields `apikey` (redacted), `gptModel: gpt-5-mini`, `organization: org-...` (redacted suffix), `proxy: https://euloona.keyirobot.cn:8500`.
- `x-loona-token`: 309-byte file (token; value redacted).
- `distribute.json`: 78-byte list containing provisioning data (WiFi fields; values redacted).
- `chat_memory/conversation_record`, `LoonaFaceID_v0.0.1.db` (12,288 bytes), `data_tracking.db` (32,768 bytes), `warehouse.db` (12,288 bytes), `face_call_cfg`, `growth` (12,097 bytes), `medals` (15,778 bytes), `nps`, `nps8`, `nps_9_10_11`, `user_tasks.json` (3,196 bytes).
- SQLite inspection (VERIFIED-FILE): `data_tracking.db` table `DataItems(id, data)` with **52 rows**; `LoonaFaceID_v0.0.1.db` table `LoonaFaceID_v0.0.1(id, url, feature_attr, feature)` with **3 rows**; `warehouse.db` table `warehouse(set_name, model_version, feature_size, distance_threshold, similar_threshold, db_file, is_check_attr)` with **1 row**.
- `googlekey` path exists as a binary string (`/userdata/MII/config/googlekey` at `0x12837d8`), but no `googlekey` file was present in the captured `/userdata/MII/config/` directory listing (VERIFIED-FILE absence in this dump).
- Logs: `/userdata/MII/log/MII_app.log` (2,506,702 bytes), `MII_app.1.log` (10,485,900 bytes), `vision-log.txt` (3,921,024 bytes), `algorithm/*`, `kernel/*`, `wifi/*` (VERIFIED-FILE sizes).
- Other config files: `listen_actively_cfg`, `voice_auto_gpt_cfg`, `voice_image_text_cfg`, `behavior_settings_cfg`, `low_battery_cfg`, `lex-locale`, `lex-region`, `tts_voices_cfg_1`, `face_call_cfg`.

## 4. Server-command handlers that can affect data/config

- `TcpSystemSettings` (100600) decompiled in `raw/decompiled/process_msg/functions/0xed26e0.c`; `TcpTestMode`, `TcpFactory`, `TcpTaskLine`, `TcpQueryVersion`, `TcpUpgrade` decompiled in same directory; see `mii_app_re/docs/04-tcp-command-protocol.md` and `09-games-and-interaction-commands.md`.
- `TcpErrorLog` tar string mentioned above; no upload destination verified.
- `ControllerFishing::upload_fish_to_server` symbol exists; `/api/v1/fish/lockfish` is a binary string; no dumped-log occurrence found for `/api/v1/fish/lockfish` (NOT VERIFIED invocation).

## 5. NOT VERIFIED

- Exact payload bodies of telemetry POSTs beyond logged fields; most POSTs only log URL/method, not body.
- Whether `bot_stat_upload` actually contacts `https://192.168.0.152:10088/api/v1/loona/hwstat` (string only in inspected logs/strings; no log occurrence found).
- Destination/trigger of `ChatMachine::upload_chat_record`/`upload_chat_summary` and `TcpErrorLog` archive upload.
- Exact content/fields of `voiceLog` uploads.
- `googlekey` file contents and whether it is created at runtime.
