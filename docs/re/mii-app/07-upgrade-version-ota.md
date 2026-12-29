# 07 — Version Query and OTA/Upgrade Handling

Evidence: dynamic symbols, `.rodata` strings, `VersionManager`/`VersionNum`/`UpgradeWidget`, `TcpUpgrade`, `TcpQueryVersion`. Decompiled pseudocode is under `../raw/decompiled/`; update this file with exact payloads when available.

## 1. `TcpQueryVersion` (TCP command 8)

- Registered `DynamicCreator<TcpQueryVersion, (TCP_COMMAND)8>`; handler `TcpQueryVersion::process_msg` at `0xde0cb0`.
- Nearby `.rodata` strings: `local_version`, `local_version_real`, `pre_host`.
- `VersionNum` getters: `get_app_int_version`, `get_app_str_version`, `get_git_SHA1`, `get_git_status`.
- `VersionManager` getters: `get_cur_run_total_version`, `get_back_latest_total_version`, `get_image_version`, `get_program_version`, `get_material_version`, `get_mcu_version`, `get_power_mcu_version`, `get_th1520_version`, `get_total_version`.
- Decompiled (`0xee0cb0.c`): calls `VersionManager::check()`, then builds JSON from `VersionManager::get_total_version()`, `VersionManager::get_cur_run_total_version()`, `WorkDirUtils::get_pre_host()`, and `FaceCallCfg::get_all_cfg()` (adds a face-call availability boolean); sends JSON response with the incoming command. Other version fields from `VersionNum`/`VersionManager` are available in `.dynsym`.

## 2. `TcpUpgrade` (TCP command 9)

- Registered `DynamicCreator<TcpUpgrade, (TCP_COMMAND)9>`; `TcpUpgrade::process_msg` at `0xde1f20`; `TcpUpgrade::send_to_app(TcpUpgrade::TCPUPGRADERES)` at `0xde1e60`.
- `VersionManager` methods (selected): `check`, `down_pre`, `down_progress_cb`, `install`, `install_process_cb`, `finish_update_status`, `back_install`, `update`, `wait_down_finish_entry`, `progress`, `stop`, `init_update_status`.
- `WorkDirUtils::get_upgrade_download_path`; `UpgradeWidget` methods (`fun_init_language`, `fun_set_upgrade_success`, `fun_set_upgrade_count_down`, `fun_set_upgrade_runing_process`, `static_fun_upgrade_time`, `fun_battery_display_icon`, `fun_upgrade_lvgl_icon`).
- Decompiled `TcpUpgrade::process_msg` (`0xee1f20.c`): calls `VersionManager::check()`; if return is non-zero and not `3`, calls `ControllerManager::switch_controller_mode(..., 10000)` (`ControllerUpgrade`) and returns 1; otherwise logs/sends a `TCPUPGRADERES` path. It does not parse an input payload itself.
- Strings: `upgrade.gif`, `m_upgrade_updating_prompt_1_txt`, `m_upgrade_updating_prompt_2_txt`, `m_upgrade_update_failed_txt`, version log messages (`Release version: {}`, `total version : {}`, `program version : {}`, `mcu version : {}`, `powermcu version : {}`, `material version : {}`, `th1520 version : {}`, `image version : {}`).
- Related config/host files: `/app/MII/1.5.22.MII/update_server_host`, `server_host`, `pre_host`; `/etc/image_version`, `/etc/image_base_ver`; platform OTA tools (`/usr/bin/hrut_otaserver`, `hrut_otastatus`, `hrut_otaextrainfo`, `/usr/sbin/update`, `/usr/bin/up_partition.sh`, A/B slot selection in `1mkfs.sh`).
- Cert/key strings in binary: `/mii_key.pem`, `/mii_pubkey.pem`, `/mii_cert.der`, `/intermediate_cert.der`, `/root_cert.der`, `/key/google`; `root-CA.crt` = Amazon Root CA 1 in app dir.

## 3. Related host/version endpoints

- `TcpChangeHost` (405) changes host; `TcpGetHost` (406) returns it (see [05](05-auth-binding-and-network-config.md)).
- Cloud endpoints: `/api/v1/robotupdate/updtime`, `/api/v1/gptcrtimg/updgptimg`, `/upload/check`, `/upload/slice`, `/upload/finish`, `/loona/v2/kvsended`, `/loona/v2/getremoteinfo` (see [08](08-chat-voice-cloud.md), `../raw/api_paths.txt`).
