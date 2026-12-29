# 05 — Auth, Binding, and Network Configuration Commands

Evidence: dynamic symbols, `.rodata` strings, `NetManager::init()` disassembly, firmware config files. This file focuses on TCP command handling; exact byte layouts from decompilation are appended below as available.

## 1. `TcpAuth` (TCP command 1)

**Auth gate:** disassembly of `TcpAcceptClient::filter_msg_read` shows only command **1** is accepted before authentication; `start_auth_timer()` arms a 10,000 ms alarm. The authenticated flag is stored at `TcpAcceptClient+0x598`.

Class/methods:
- `TcpAuth::TcpAuth()`, `~TcpAuth()`
- `TcpAuth::bind(std::string const&)`
- `TcpAuth::auth(std::string const&)`
- `TcpAuth::is_binded()`, `clear_bind()`, `get_bind_id()`
- `TcpAuth::process_msg(...)`
- static/global `TcpAuth::m_path` (string path for bind state)

Strings referenced near handler:
- `account id decrypt error`
- `ID:{}`
- `bind`
- `guide`
- `auth`
- `TCP_AUTH : {}`
- `host`

Disassembly clues (`TcpAuth::process_msg` at `0xdd9fb0`): it parses JSON, reads key `"res"` (`0x12711c0`), calls `settings::get_instance().get_unique_sn(std::string&)`, invokes `TcpAuth::auth(std::string const&)` at `0xdd9f20`, and calls `WorkDirUtils::set_host(std::string&)` at `0xe9a030`; it sends `SendUtils::send2app(TCP_COMMAND 1, json)` and saves `InnerEvent` codes `0x54` (84) and `0x56` (86). Nearby literals include `account id decrypt error`, `ID:{}`, `bind`, `guide`, `auth`, `TCP_AUTH : {}`, `host`.

Interpretation (pending exact pseudocode):
- `TcpAuth::process_msg` parses the incoming auth payload (likely JSON or encrypted account id), decrypts/validates the account ID, checks/updates binding via `bind()`/`is_binded()`, and replies with `TCP_AUTH` status.
- `TcpAuth::auth`/`bind` manage binding state; `get_bind_id` returns current bind identifier; `clear_bind` resets.
- `TcpBindLoona` (command 13) is a separate handler associated with Loona/account binding: decompiled pseudocode parses JSON config and calls `LoonaBindCfg::set_cfg(...)`, then builds a vector of boolean/status bytes and calls `SendUtils::send2app(13, vector)`. (`TcpBindLoona` returns only that packed status; no direct `TcpAuth` call appears in its pseudocode.)
- `TcpClearBind` (command 6) clears binding; `TcpDistributeNetwork` (command 7) handles Wi-Fi provisioning/network distribution.

## 2. `TcpDistributeNetwork` (TCP command 7)

- Registered `DynamicCreator<TcpDistributeNetwork, (TCP_COMMAND)7>`.
- Related controller: `ControllerDistributeNetwork` mode 14000; methods include:
  - `start_distribution`, `set_ap_conf(ssid, password)`, `get_distribute_config(bytes)`, `remove_net_conf`, `init_country_code`, `init_user_data`, `update_process`, `request_server_step`, `request_update_time`, `get_local_update_time`, `set_update_time_to_local`, `return_result_scanning`, `connect_network_*`, `get_distribute_config`, `send2app`, `novice_guide_*`.
- Strings: `wpa_supplicant` config paths `/tmp/wpa_supplicant.conf` and `/userdata/configs/wpa_supplicant.conf`, `hostapd` path `/tmp/hostapd.conf`, `ssid:{}, password:{}, type:{}`, `distributes`, `distribute.json`, `wifi`, `/api/v1/robot/updssid`, `last_ssid`, `is_update`, `last_local_ip`, `server_url`.
- Decompiled `TcpDistributeNetwork::process_msg` (`0xee0400.c`) creates `InnerEvent` code `0x48` (72), copies the raw payload into the event parameter, and saves it to `EventQueue`; it sends no immediate response itself (the event is handled by `ControllerDistributeNetwork`, mode 14000). The controller then writes wpa_supplicant/hostapd configuration, switches STA/AP modes, persists `distribute.json`, optionally queries cloud `/api/v1/robot/updssid`, and reports scan/connect results.

## 3. Host/server configuration commands

| ID | Class | Strings | Meaning |
|---:|---|---|---|
| 405 | `TcpChangeHost` | `host ` | Decompiled: parses payload/host string, calls `WorkDirUtils::set_host(...)`; on success `sync()` + sends response; logs failure. |
| 406 | `TcpGetHost` | uses `WorkDirUtils::get_host` | Decompiled: builds JSON with `WorkDirUtils::get_host()` and calls `SendUtils::send2app(command, json)`. |
| 407 | `TcpTaskLine` | `send_to_app code:{} state_id:{} mode_id:{}`, `send_to_app data:{}` | Task timeline/state over Zyre queue |

`WorkDirUtils` host-related methods: `get_host`, `get_host_file`, `get_https_host`, `get_mii_https_host`, `get_mii_weak_https_host`, `get_pre_host`, `get_pre_host_file`, `get_pre_host_filename`, `set_host`, `set_pre_host`. Compiled defaults: `server_host` string `usloona.keyirobot.cn`; firmware config file holds `euloona.keyirobot.cn`.

## 4. App settings command `TcpSystemSettings` (100600)

Strings/fields indicate this handler carries generic robot settings:
- `_command {} sub_cmd {}`
- `volume`, `brightness`
- `mii_app_version`, `system_version`
- `face_array`, `recharge_priority`, `is_no_inter_auto_recharge`, `recharge_minutes`, `is_auto_drive_out`, `auto_exit_charge_max_battery`, `not_disturb_start_time`, `not_disturb_end_time`, `is_hello_auto_drive_out`, `hello_exit_charge_max_battery`
- `listen_actively`, `behavior_settings`
- `auto_gpt`, `image_text`, `image_text_chat`, `voice`
- `locale`, `recharge_failed_twice_paths`
- `SET_BEHAVIOR_SETTINGS {}`
- cloud endpoints `/api/v1/robot/robotSetVoiceLanguage`, `/api/v1/robot/setvoicetimbre`
- `UserDataLanguage`, `UserDataGptAuth`
- `gpt_auth`

It persists settings to `/userdata/MII/config/...`, updates system values (brightness/volume), sets locale/voice via cloud and local files, and sends revision status (`mii_app_version`, `system_version`).

## 5. Binding/identity pieces

- `TcpAuth::m_path` likely points to binding config file (see `bind_loona` strings and `/userdata/MII/config/bind`, `bind_loona` firmware files).
- `/api/v1/user/binddata`, `bind_token`, `bind_id`, `group_id`, `robot_name`, `robot_num` strings relate to cloud binding metadata.
- `Binding` also uses `LoonaBindCfg::Info` over Zyre (`ZyreServer::on_bind_update`; `ZyreProcessConfirmBind` sends confirm).
