# 04 — Configuration Files and Where Settings Live

Evidence: `system/rootfs/etc`, `system/rootfs/app/MII/1.5.22.MII/solution_configs`, `system/rootfs/app/MII/1.5.22.MII/resource`, `system/rootfs/userdata`, `system/rootfs/factory`, `system/rootfs/var/volatile`, live snapshot.

## 1. Storage of configuration (persistent vs volatile)

| Location | FS | Persists? | Contents |
|---|---|---|---|
| `/etc` | root ext4 (`mmcblk0p9`) | Yes | System configuration, init scripts, SSH config/keys, CA store, network defaults |
| `/app/MII/1.5.22.MII/solution_configs` | `/app` ext4 (`mmcblk0p13`) | Yes | AI/vision/audio/camera/display/control/navigation workflows, models, UI web assets |
| `/app/MII/1.5.22.MII/resource` | `/app` | Yes | Fonts, UI images, language JSON, sound sources, VAD model, material symlink |
| `/app/factory_resource` | `/app` | Yes | Factory calibration/training videos/texts, backup dirs |
| `/factory` | `/factory` ext4 (`mmcblk0p14`) | Yes | Factory calibration (`tof_calib.txt`) |
| `/userdata/configs`, `/userdata/MII/config` | `/userdata` ext4 (`mmcblk0p15`) | Yes | Persistent robot/user settings, face DB, growth/medals/tokens, logs |
| `/var/volatile` (and `/tmp` -> `/var/tmp`) | tmpfs | **No** (reset on boot) | Runtime state: `wpa_supplicant.conf`, `wifi.cmd`, logs, pids, tmp files |
| `/run` | tmpfs | No | Runtime pids/sockets (`sshd`, dbus, wpa) |
| `/media` | tmpfs | No | Empty mount point |

`appinit.sh` copies factory defaults from `/etc/configs` into `/userdata/configs` and symlinks `/app/etc -> /userdata/configs`; `/etc/configs/settings.ini` is the default source (38 bytes).

## 2. System configuration (`/etc`)

### 2.1 System/identity
`fstab`, `mtab` symlink, `inittab`, `issue`, `issue.net`, `motd` (empty), `hostname` (absent), `hosts`, `host.conf`, `nsswitch.conf`, `resolv.conf -> /var/run/resolv.conf`, `localtime`, `timezone`, `timestamp`, `ld.so.conf`, `ld.so.cache`, `profile`, `profile.d/`, `limits`, `login.defs`, `login.access`, `securetty`, `shells`, `passwd`, `passwd-`, `shadow`, `shadow-`, `group`, `group-`, `gshadow`, `gshadow-`, `services`, `protocols`, `rpc`, `netconfig`, `sysctl.conf`, `filesystems`, `userfstab`, `mke2fs.conf`, `logrotate.conf`, `logrotate.d/`, `logrotate-dmesg.conf`, `busybox.links`, `version`, `image_version`, `image_base_ver`, `manifest.xml`, `service.json`, `spi_dev.json`, `usb_webcam.conf`.

Notable:
- `/etc/hosts`: `127.0.0.1 localhost.localdomain localhost` + IPv6 localhost/multicast entries.
- `/etc/nsswitch.conf`: `hosts: files dns`; `passwd/group/shadow: compat`.
- `/etc/host.conf`: `order hosts,bind`, `multi on`.
- `/etc/sysctl.conf` (100 bytes) — TCP/IP kernel tunables (see live `networking` script applies `sysctl -e -p /etc/sysctl.conf`).
- `/etc/issue` and `/etc/issue.net`: 65-byte login banner.
- `/etc/timestamp`: build/rootfs timestamp `20251216084417` (15 bytes).
- `/etc/image_version` / `/etc/image_base_ver`: `1.0.72.MII.image`.

### 2.2 Network/Wi-Fi/Bluetooth
- `/etc/network/interfaces` — `lo` loopback; `wlan0 inet dhcp` with `wpa-conf /etc/wpa_supplicant.conf`; `atml0 inet dhcp`; `eth0`/`eth1` DHCP; `usb0` static `192.168.7.2/24` gw `192.168.7.1`; `bnep0` DHCP.
- `/etc/wpa_supplicant.conf` — static station config (`ssid="iPhone"`, `WPA-PSK`, psk `12345687`); runtime `/tmp/wpa_supplicant.conf` carries `<USER_WIFI_SSID>` with a different PSK (see [08](08-networking-wifi-and-dns.md)).
- `/etc/network/wpa-supplicant` — ifupdown helper script.
- `/etc/default/99_wpa_supplicant` — creates `/var/run/wpa_supplicant` 0700 root.
- `/etc/hostapd.conf` — AP mode config: `interface=wlan0`, `driver=nl80211`, `ssid=MibaoHot`, `channel=36`, `ieee80211n=1`, `hw_mode=a`, `ignore_broadcast_ssid=0`, `wpa=0`, `rsn_pairwise=CCMP`, `wpa_passphrase=...`.
- `/etc/udhcpd.conf` — AP DHCP: range `192.168.14.20–192.168.14.254`, interface `wlan0`, subnet `255.255.255.0`, router `192.168.14.1`, wins `192.168.1.8`, domain `local`, lease `864000` seconds.
- `/etc/udhcpc.d/` — DHCP client scripts.
- `/etc/netconfig`, `/etc/rpc`, `/etc/services`, `/etc/protocols`.
- `/etc/bluetooth/{main.conf,input.conf,network.conf}` — BlueZ config; live `bluetoothd -d -n -E`.

### 2.3 Audio/display/camera/hardware
- `/etc/asound.conf` — ALSA loopback definitions (`loophw00`, `cloop`, `loophw01`, `ploop`, `aduplex`, `loop2jack`).
- `/etc/iar/iar_xj3_mipi320p.json` — IAR MIPI 320x240 panel config.
- `/etc/vio/` — VIO affine transforms/config blobs for 1080p/3840x2160 etc, `ASC16`/`HZK16` fonts, `cfg_0_*.bin`, `hapi_gdc_*` lens distortion files.
- `/etc/cam/` — 50+ MIPI camera sensor configs (`hb_mipi_*.json`) and `dynamic_calibrations_imx327.json`; active sensor per `solution_configs/camera/vio_config.json` is panel camera `iot_vio_x3_bf2253l.json` (`bf2253l` 1600×1200 raw10 30fps).
- `/etc/vio_tool/` — VIO dump configs (`dump_config.json`, `dump_raw.json`, `dump_yuv.json`), `hb_x3player.json`, `sdb_cfg/` BF2253L raw 10-bit offline/online configs.
- `/etc/firmware/` — Broadcom Wi-Fi/BT blobs (`bcm43013a0.hcd`, `fw_bcm43013c1_ag*.bin`, `nvram*.txt`, `clm_bcm43013c1_ag.blob`, `config.txt`) + `rf_test/` with `rf_test.ini` optional and firmware test scripts.
- `/etc/service.json` — Horizon service config (SPI devices, enable flags).
- `/etc/spi_dev.json` — SPI device paths.
- `/etc/diag/` — diagnostics DTC configs: `adas_dtc.json`, `ap_dtc.json`, `general_env.json`, `global.json`, `kernel_dtc.json`, `model_dtc.json`, `perception_dtc.json`, `selftest_cfg.json`.
- `/etc/bluetooth/`: `main.conf`, `input.conf`, `network.conf`.

### 2.4 Time, logging, power
- `/etc/chrony.conf` — drift `/var/lib/chrony/drift`, logs to `/var/log/chrony`, servers `time.cloudflare.com`, `time.google.com`, pools `0/1.pool.ntp.org`, `initstepslew 1`, `makestep 1 3`, `rtcsync`.
- `/etc/syslog.conf`, `/etc/syslog-startup.conf`, `/etc/syslog-startup.conf`, `/etc/logrotate.conf`, `/etc/logrotate.d/*`, `/etc/logrotate-dmesg.conf`.
- `/etc/default/rcS` — `UTC=yes`, `ROOTFS_READ_ONLY=no`, `SULOGIN=no`, `VERBOSE=no`, `EDITMOTD=no`, `ENABLE_ROOTFS_FSCK=no`, `VOLATILE_ENABLE_CACHE=yes`.
- `/etc/default/watchdog` — `run_watchdog=0`.
- `/etc/default/dropbear` — `DROPBEAR_EXTRA_ARGS=" -B"`.
- `/etc/default/tftpd-hpa` — `RUN_DAEMON=yes`, `OPTIONS="-c -l -s /tftpboot"`.
- `/etc/default/99_dbus` — `/var/run/dbus` dir.
- `/etc/default/devpts`, `/etc/default/useradd`, `/etc/default/postinst`.
- `/etc/inittab` — SysV default runlevel 5, getty ttyS0; legacy.
- `/etc/rc*.d/` — SysV symlinks (mostly legacy; duplicate/extra `S99loona_shell` removed? see modifications).
- `/etc/init.d/` — 70 files (startup scripts + helper/backup) (see [03](04-startup-scripts-and-init.md)).

### 2.5 Cloud/security/CA
- `/etc/ssl/openssl.cnf`, `/etc/ssl/certs/ca-certificates.crt` (system Mozilla CA bundle), `/etc/ca-certificates.conf`, `/usr/share/ca-certificates/mozilla/*`.
- `/etc/passwd`, `/etc/shadow`, `/etc/group`, `/etc/gshadow`.
- `/etc/adbkey.pub` — public key blob (717 bytes).
- `/etc/pubkey.pem` — 451-byte RSA public key (likely vendor signature/OTA verification key).
- `/etc/ssh/` — original `sshd_config`, `sshd_config_readonly`, `ssh_config`, `moduli`, plus our added `sshd_config_loona_lab` and host keys.
- `/etc/dropbear/dropbear_rsa_host_key` — 805-byte private host key (legacy Dropbear, disabled).
- `/etc/localtime`, `/etc/timezone`.

## 3. Robot app configuration (`/app/MII/1.5.22.MII`)

### 3.1 `solution_configs/` (models/workflows)

| Dir | Files / content |
|---|---|
| `bpu/` | `bpu_config.json`: `core_engine: dual`, `engine_type: naive`, `max_task: 64`, `max_bpu_buffer: 2048`, `enable_core_num: 2` |
| `camera/` | `iot_vio_x3_bf2253l.json` (sensor/VIO pipeline; BF2253L 1600×1200, 30 fps, pyramid layers), `vio_config.json`, `sensor.sh`, `README.MD` (pyramid/resolution notes) |
| `charge/` | `solution.json`, `workflow.json`, `workflow_2.json`, `charge_station_vote_method.json`, `yolopoints_method.json`, `yolov5_*`, models `chargepoints.bin` (2.49MB), `yolopoints.bin` (2.43MB), `yolov5n_608x800_nv12*.bin` (~3.0MB) |
| `control/` | `kyfastdds/TopicConfig.json` (DDS topics), `vivideyes/` expression masks/images (`black.bmp`, `eyeball.jpg`, `happy_mask*.bmp`, `highlight.tif`, `mask.bmp`, `pupil.bmp`) |
| `display/` | `visualplugin.json` (display modes QT/WEB/UVC/ZMQ, `display_mode:1` WEB, user/password, H264 settings, rndis port `9999`, zmq IPC path `/userdata/zmq_ipc_communication_file`, mic/UAC settings), `websocketplugin_attribute.json` (vehicle/gender/gesture labels), `start_nginx.sh`, `webservice/` HTML/JS assets |
| `facerec/` | face detection/recognition/age/gender/mask/pose/quality feature/landmark/snapshot JSON workflows; models `faceID.hbm` 12.5MB, `faceMultitask.hbm` 5.1MB, `faceAgeGender.hbm`, `faceMask.hbm`, `faceQuality.hbm` |
| `icon/` | `icon.bin` 3.0MB, workflow/solution JSON (icon detection) |
| `kws/` | keyword spotting model `kws_model.bin` 526KB, workflow/solution JSON (`KWSPredictMethod`/`KWSPostProcessMethod`, input `spectrogram`) |
| `lasertrack/` | `lasertrack_detection.json`, `lasertrack_solution.json` |
| `logo/` | `keyilogo_flip.jpg`, `logo_detection.json`, `logo_method_cfg.json`, `logo_solution.json` |
| `navigation/` | `tof.json` (ToF config: resolution 64, frequency 30, integration 5, sharpener 20, margin 400, reflectance calibration) |
| `objdet/` | `objects.bin` 3.0MB, `fightmer.png`, filter/postprocess/workflow JSON (object detection, fight/mer) |
| `personinfo/` | body/head/hand landmark, gesture detection/voting, matting, age, face pose, multitask configs; models `yolov5n_608x800_nv12.bin`, `gestureDet*.hbm`, `handLMKs.hbm`, `faceLandmark106pts.hbm`, `multitask_body_kps_960x544.hbm`, `matting_trimapfree*.bin`, etc. |
| `streamer/` | `streamer_config.json`: layer 0, 1600×1200, frame_buf_depth 5, `use_vb:1`, `is_cbr:1`, bitrate 4000, framerate 20, payload `h264` |
| `superfeat/` | `SuperPoint.bin` 1.64MB, workflow/solution JSON |
| `video/` | `frame.json`: `pyramid_layer: 9` |

`solution_configs` overall file types (400 files): 92 JSON, 72 JS (webservice UI), 101 `png` + 4 `PNG` (105 PNG images), 14 BMP, 4 HTML, 26 OGG, 21 M4A, 15 HBM, 15 BIN, 2 FBX, 3 JPG, 2 CSS, 2 conf, etc.

### 3.2 `resource/`

- `font/loona_font.otf` (8.3MB), `font/loona_language.json` (47KB)
- `material` — symlink to `/app/MII/resource/material/1.2.70.MII.material/` (shared material resources; both 1.2.51 and 1.2.70 material dirs exist under `/app/MII/resource/material/`)
- `sound_source/`: `Sound_effective.aac`, `Sound_invalid.aac`, `start_listen.aac`
- `ui_source/`: screen images (battery, wifi, volume, expression transition, face scan, open camera, mp4 dir, etc.)
- `vad_resource/vad_aihome_v0.12c_noDither.bin` (370KB)
- `factory_resource/dynamic_sound/`: `dynamic_sound.mp4` (225,191 bytes) + `dynamic_sound.txt` (99,472 bytes)

### 3.3 `/app/factory_resource/` (factory calibration assets)
- `Loona_Fatigue/` (31.96MB MP4 + 1.2MB txt)
- `Loona_Gyro_Calib/` (192KB txt)
- `Loona_Motion_Integrity/` (4.27MB MP4 + 105KB txt)
- `Loona_pilao/` (4.09MB MP4 + 1.2MB txt)
- `Loona_Wheel/` (72KB txt)
- `Loona_Backup/Loona_Backup_1..3/` dirs

### 3.4 Legacy app version `/app/MII/1.4.78.MII`
Same structure as 1.5.22 with `1.2.53.MII_app`, own `lib/`, `MII_python/`, `resource/`, `solution_configs/` (older copies). `init.sh` selects the highest version directory, so 1.5.22 is active.

## 4. Runtime/user configuration (`/userdata`)

### 4.1 `/userdata/configs` (symlinked as `/app/etc`)
- `settings.ini`:
  ```ini
  [SETTING]
  brightness = 80
  volume = 80
  ```
- `resolv.conf` (0 bytes template), `rtc_record.ini` (UTC epoch recording), `wifi_module_fault.log` (356KB runtime log).

### 4.2 `/userdata/MII/config` (persistent user/robot state)

| File | Content / purpose |
|---|---|
| `behavior_settings_cfg` | `{"behavior_settings": 1}` |
| `listen_actively_cfg` | `{"listen_actively": 1}` |
| `voice_auto_gpt_cfg` | `{"auto_gpt": 1}` |
| `voice_image_text_cfg` | `{"image_text": 1, "image_text_chat": 0}` |
| `time_zone` | `{"time_zone": 2}` |
| `timezone` | `export TZ=<ROBOT_TZ>` |
| `lex-locale` | `{"locale":"en_US"}` |
| `lex-region` | `{"region":"eu-central-1"}` |
| `country` | `{"country":"<COUNTRY>"}` |
| `face_call_cfg` | JSON array with face entry `callingName: "Buddy"`, `callingNameIndex: 3`, index 0, other fields empty |
| `low_battery_cfg` | auto-recharge/low battery thresholds: `auto_exit_charge_max_battery:100`, `hello_exit_charge_max_battery:70`, `is_auto_drive_out:0`, `is_auto_recharge:1`, `is_hello_auto_drive_out:0`, `is_no_inter_auto_recharge:1`, `not_disturb_start_time:75600`, `not_disturb_end_time:32400`, `recharge_battery:25`, `recharge_minutes:35`, `recharge_priority:1` |
| `noviceguide` | `{"novice_guide": 1}` |
| `nps`, `nps8`, `nps_9_10_11` | NPS/usage counters (`wakeup_counts`, `gpt_used`, per-type counts/thresholds/timestamps) |
| `growth`, `medals`, `user_tasks.json` | progress/gamification/task state (JSON, 12KB/15.8KB/3.2KB) |
| `LoonaFaceID_v0.0.1.db` | 12KB SQLite-ish face DB |
| `warehouse.db`, `data_tracking.db` | 12KB/32KB databases |
| `bind`, `bind_loona` | binding state (`bind` 16 bytes binary, `bind_loona` `[{}]`) |
| `imu_check`, `update_time`, `send_dev_info_ok` | small state files |
| `distribute.json` | Wi-Fi/account provisioning record: `ssid: "<USER_WIFI_SSID>"`, `password` (encoded/obfuscated, redacted), `type: 1` |
| `openaikey` | JSON: `apikey` (secret, redacted), `gptModel: "gpt-5-mini"`, `organization: "<REDACTED_VENDOR_OPENAI_ORG>"`, `proxy: "https://euloona.keyirobot.cn:8500"` |
| `x-loona-token` | JSON `{"last_time": <LAST_TIME>, "token": "<JWT>"}` (JWT contains robot SN, iss `keyitech`, aud `Loona`, exp/nbf; redacted) |
| `chat_memory/conversation_record`, `memory_convert` | conversation memory state |
| `tts_voices_cfg_1` | TTS voice config (578 bytes) |

### 4.3 `/userdata/MII/config` vs `/userdata/MII/log`
Logs under `/userdata/MII/log/`: `MII_app.log` (2.5MB), `MII_app.1.log` (10MB), `init_MII/init_MII.log`, `kernel/message*`, `wifi/*.log`, `algorithm/*.txt`, `PowerOFF/power_off.log`, `boot`, `bluetooth`, `ota_show`.
`/userdata/log/` contains `reset_reason.txt` (POWER_RESET entries), `usr/message`/`.umsg` logcat messages, `coredump`.

### 4.4 `/factory`
- `tof_calib.txt` (1906 bytes) — ToF calibration data.

### 4.5 `/var/volatile` (runtime, not persistent)
Captured live state: `log/chrony/{statistics,measurements,tracking}.log`, `log/boot`, `log/wtmp`, `tmp/vio_group_info_pid1929`, `tmp/wakeup_src`, `tmp/fps.ini`, `tmp/time_synced.ini`, `tmp/lease.ini`, `tmp/lease_rtc.ini`, `tmp/wifi_connect_state`, `tmp/wpa_supplicant.conf` (SSID <USER_WIFI_SSID> + PSK redacted), `tmp/PROFILER_METHOD.txt`, `tmp/scan_ret/`, `tmp/hostapd.conf`, `tmp/navigation.log`, `tmp/tof_calib.txt`, `tmp/sys_monitor.ini`, `tmp/wifi.cmd`, `tmp/temp.bin`, `tmp/lob.conf`, `tmp/otaipipe`, `tmp/volatile.cache`.

## 5. Other config details

- `/etc/profile` sets PATH/PS1 etc; `/etc/profile.d/` contains shell env snippets.
- `/etc/dbus-1/system.d/` D-Bus policy files (wpa_supplicant, bluetooth, etc.).
- `/etc/udev/` rules (device permissions for USB/camera/adb).
- `/etc/ipk-postinsts/` package post-install hooks; `/usr/lib/opkg` opkg package database (DPKG-like status/alternatives from OpenEmbedded/Yocto-style build).
- `/etc/nfs-utils.conf`, `/etc/rpcbind.conf`, `/etc/nfsmount.conf` — NFS/RPC config (services not running live).
- `/etc/cryptsetup`, `/etc/fstab`, `/etc/userfstab` — storage/crypto config.

## 6. Notable config findings

1. `display/visualplugin.json` stores `user: admin`, `password: 123456`, display mode WEB, H264 6000kbps; this is vendor display service config, not required for normal app operation.
2. Static `/etc/wpa_supplicant.conf` and `/etc/hostapd.conf` both use the numeric passphrase `12345687`; AP SSID is `MibaoHot`, static station SSID is `iPhone`. The live runtime `/var/volatile/tmp/wpa_supplicant.conf` uses SSID `<USER_WIFI_SSID>` with a different 8-character PSK (redacted).
3. `openaikey` includes `gptModel: gpt-5-mini`, org id, and proxy `https://euloona.keyirobot.cn:8500`; API key and x-loona JWT are secret values stored in plaintext JSON.
4. Auto-recharge/low-battery thresholds live in `/userdata/MII/config/low_battery_cfg`; graphics brightness/volume in `/userdata/configs/settings.ini`.
5. `/etc/init.d/appinit.sh` contains our `# loona_lab sshd hook`; original is `/etc/init.d/appinit.sh.loona_lab_orig`.
