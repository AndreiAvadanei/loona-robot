# 07 — Hardware, Peripherals, and Software Capabilities

Evidence: `/etc/manifest.xml`, `/etc/service.json`, `/etc/spi_dev.json`, `/init.rc`, `load_ko.sh`, `/etc/init.d/appinit.sh`, `/lib/modules/4.14.74/`, `/etc/cam/`, `/etc/vio/`, `/etc/iar/`, `/etc/asound.conf`, `/app/MII/1.5.22.MII/solution_configs/*`, `/app/MII/1.5.22.MII/MII_python/module.py`, live snapshot.

## 1. Hardware platform (OBSERVED/INFERRED)

| Area | Details |
|---|---|
| SoC | Horizon Robotics (hobot) X3-class, aarch64, 4 CPUs; `/etc/manifest.xml` components `hbre/*` (`camera`, `hbutils`, `libbpu`, `libisp`, `libvio`, `libhapi`, `libhbipc`, `libspi`, `libtsn`, `viotool`, etc.) |
| Kernel | Linux 4.14.74 aarch64, built Dec 2025 |
| RAM | ~2 GB (`MemTotal: 2,037,388 kB` in `system/meta/cpu_mem.txt`) |
| Storage | eMMC `mmcblk0`: p9 `/`, p13 `/app`, p14 `/factory`, p15 `/userdata`; `/verity_key` |
| BPU/AI accelerators | Dual BPU cores (`hobot_cnn_host_total.ko`/bpu_framework/bpu_cores; `bpu_config.json`: core_engine dual, enable_core_num 2); model files `.hbm/.bin` |
| Display | MIPI 320×240 panel (`video=hobot:x3sdb-mipi320p`, `/etc/iar/iar_xj3_mipi320p.json`; `x3dispinit` + `iar.ko`, `iar_cdev`, `iar_mmap`, `hobot-fb`; board scripts also reference `/bin/vio_service`, which is absent from the Loona dump) |
| Camera | MIPI camera via BF2253L sensor (`bf2253l` raw10 1600×1200 30fps; `iot_vio_x3_bf2253l.json`, `libbf2253l.so`, `hobot_isp/vio/pym/gdc` modules); optional sensor libraries for IMX/OV/AR/DTS/S5K etc. |
| ToF / depth | ToF sensor (`check_tof.sh`, `/userdata/tof_repair`, `tof_calib.txt`, `Tof_algorithm`, `navigation/tof.json` config resolution 64, 30Hz) |
| Motion/robot body | Head, ears, waist, wheels; ear LED (`ear_led_pwm.ko`), motors/servos; controlled by MII_app and graphical `Module.execute_*` / `percept_*` APIs |
| Battery / power | CW2015 battery gauge (`cw2015_battery.ko`, I2C `i2c-0/0-0062/cw2015_cur_percent`), charge management, `low_power.sh`, `init.sh` PowerOFF on <=10% for 300s; power MCU (I2C) |
| Audio | ALSA + JACK; `snd-soc-th1520.ko`, `hobot-snd-96.ko`, `hobot-snd-7210.ko`, `es7210.ko`, `snd-aloop.ko`, `hobot-cpudai.ko`, `hobot-dma.ko`; speaker/mic softvol; loopback `ploop`/`cloop` |
| Wi-Fi | Broadcom BCM43013 (`bcmdhd.ko`, `cfg80211.ko`, firmware `/etc/firmware/fw_bcm43013c1_ag*.bin`, `nvram_ap6203bm.txt`); station `wlan0` (<USER_WIFI_SSID>) and AP mode (`MibaoHot`, 192.168.14.1) |
| Bluetooth | Broadcom BCM43013 HCI via `brcm_patchram_plus` on `/dev/ttyS1` at 921600, `bt_start.sh`, `/etc/bluetooth/main.conf`, `bluetoothd`; `g_ether` etc for USB |
| USB | DWC3 OTG; configfs gadget with FunctionFS ADB (`adbd`), mass storage/UVC/UAC/RNDIS scripts, `/dev/usb-ffs/adb` |
| Sensors/input | `key_monitor` (physical key/power button), `gt9xx.ko`/`hobot_goodix.ko` touch controllers (present in kernel; touch usage to verify), IMU/accelerometer/gyro libs (`libIMUCorrection.so`, `Loona_Gyro_Calib`, `imu_check`) |
| Secure element / crypto | `hobot_efuse.ko`, `elprsa.ko`, `elpspacc*.ko`, `libsecchip`, GPIO3/27 security chip sequence in `appinit.sh` |
| Storage firmware | SPI NOR/eMMC partitions, A/B OTA (`1mkfs.sh`, `hrut_otastatus`), `/verity_key` |
| Serial console | `ttyS0` at 921600, getty/console via `/init.rc` `start_tty` |

## 2. Software runtime capabilities

- **OS/userland:** glibc 2.28, BusyBox 1.29.2, OpenEmbedded/Yocto-like package DB (`/usr/lib/opkg`), no systemd.
- **Python:** `/usr/bin/python3` 3.8.12; standard library + `site-packages` (pip/setuptools/certifi, etc.); graphical runtime `MII_python` with `module` library and local JSON TCP client.
- **Compilers/debug:** no `/usr/bin/gcc` or `g++` symlinks; `aarch64-keyi-linux-*` binutils toolchain binaries present; `gdb`, `gdbserver`, `strace` present; `valgrind` libs/tools present.
- **Multimedia:** `ffmpeg`/`ffprobe`, ALSA tools (`aplay`, `amixer`, `alsa_in/out`, `alsactl`, `jackd`), VIO/ISP libs/tools (`hrut_camt_*`, `x3dispinit`, `/etc/vio_tool`), `libhbplayer`, `libmultimedia`, `libiar`.
- **Networking:** `wpa_supplicant`, `hostapd`, `udhcpd`, `udhcpc`, `wpa_cli`, `iw`, `ifconfig`, `ping`, `curl`, `wget`, `openssl`, `chronyd`, `mdnsd`, `proxy` cloud; no iptables/nftables binary observed in `/usr/sbin`/`/bin`.
- **Remote access:** OpenSSH 7.8p1 (`sshd`, `ssh`, `scp`, `ssh-keygen`; `/usr/libexec/sftp-server` exists, `/usr/libexec/openssh/sftp-server` does not), Dropbear multi (disabled), `adbd` on 5555/5037, telnetd binary absent, tftpd disabled.
- **Cloud/AI:** `openaikey` with `gptModel=gpt-5-mini` and proxy `https://euloona.keyirobot.cn:8500`; MII_app cloud protocol and EU server `euloona.keyirobot.cn`; `/app/MII/1.5.22.MII/root-CA.crt` is Amazon Root CA 1. Exact AWS services used by the robot were not verified in this firmware audit; phone-app-side cloud/remote integration is covered in `docs/loona-api`.
- **Logging/telemetry:** syslogd/klogd/logcat to `/userdata/log`, `/userdata/MII/log`, hobot-log, hbota_utility, logrotate.

## 3. AI / perception workflows (`solution_configs`)

| Workflow | Models / files | Capability |
|---|---|---|
| Face detection/recognition | `facerec/models/faceID.hbm`, `faceMultitask.hbm`, `faceAgeGender.hbm`, `faceMask.hbm`, `faceQuality.hbm`; personinfo models | Face detect, recognize/master/stranger, age/gender, mask, quality, pose, landmarks |
| Person/body/pose | `personinfo/models/multitask_body_kps_960x544.hbm`, `croppersonMultitask_w192h384.hbm`, `w384h192.hbm`, `faceLandmark106pts.hbm`, `facePose.hbm`, `handLMKs.hbm`, `gestureDet*.hbm`, matting models | Person/body detection, body keypoints, hand/face landmarks, gesture detection/voting, matting |
| Object/icon/logo | `objdet/models/objects.bin`, `icon/models/icon.bin`, `logo/keyilogo_flip.jpg`, `superfeat/models/SuperPoint.bin` | General object detection, fight/mer, icon/logo recognition, SuperPoint features |
| Charge station | `charge/models/chargepoints.bin`, `yolopoints.bin`, `yolov5n_608x800_nv12*.bin`, `charge/workflow*.json` | Dock/charge station detection & alignment |
| KWS / wake word | `kws/models/kws_model.bin`, `kws/workflow.json` (input `spectrogram`) | Keyword spotting / wake-word ("Hello Loona") |
| Navigation / ToF | `navigation/tof.json`, `libTof_algorithm.so`, `libNavigation_algorithm.so` | ToF obstacle/distance, navigation |
| Laser track | `lasertrack/lasertrack_*.json` | Laser tracking game |
| Camera/VIO | `camera/iot_vio_x3_bf2253l.json`, VIO/lens distortion configs | 1600×1200 raw pipeline, pyramid layers, display/vision input |

## 4. Robot interaction capabilities

Graphical `module.Module` exposes 38 API methods (enum `GRAPHIC_MODULE_TPYE` values 1–38; enum 0 unused) via local TCP 9679 to `MII_app`:

- **Perception (`percept_*`):** head angle, head-to-waist angle (`percept_head_waist_angle`), head pat count, head caress, ear angle, wheel speed, wheel status (two/four-wheel ground state), pickup/up-with, fallen/down, posture normal, `percept_down_up` (attempt stand), vision enable/disable per detector (face, human, face recognition, gesture, obstacle), identify face/human, identify master/other, identify gestures (left/right/up/heart/fist bump/forehead flick/rock/love/thumb), camera vision location/angle, vision distance, hear "Hello Loona", obstacle presence/distance, obstacle-for-distance.
- **Execution (`execute_*`):** run status (two-wheel balance/four-wheel ground), min-radius turn, direction+distance, direction+speed, radius circle/run, wheel speed (left/right, forward/back), ear angle, ear LED status (both/left/right; off/on/breathe/blink), head angle, waist angle.
- **Media (`play_*`/`execute_*`):** `play_video(path, is_end)`, `play_audio(path, is_end)`, `execute_play_recording(path, is_end)`, `execute_svg(path)`, `execute_screen_animation(name, is_end)`.
- **Thread model:** `MII_python/main.py` runs `graphical.start()` in main thread; it also auto-starts any functions in `graphical` whose names match subclasses of `other_th` (`test1`, `test2`, ...) as daemon threads. A graphical script can therefore spawn extra threads by defining functions matching those names.
- **Local API protocol:** `module.py` connects `127.0.0.1:9679`; sends `LE32`/native `@I` length + JSON `{"command": <enum>, ...}`; waits for JSON response with same `command`; reads `"result"`; defaults to `0`/`False` on timeout/error. `MII_app` implements 9679 handler (binary not yet RE'd).
- **Physical interactions:** `key_monitor` handles hardware key/power button and writes `/userdata/MII/log/PowerOFF`; app handles voice/KWS, touch (if used), camera/gesture/face, cloud; robot protocol commands (e.g., `101300` voice intent, `100900`/`102900` control, game/guide/settings) are documented from app analysis in `docs/loona-api/`.
- **Graphical programming path:** app upload `101200` (enter -> local HTTP URL bundle -> sync status -> execute/exit) runs `MII_python/main.py` with uploaded `graphical.py`; full details in [10-interactions-and-graphical-runtime.md](10-graphical-python-runtime.md) and [14-graphical-programming.md](../app-protocol/14-graphical-programming.md).

## 5. Capability limitations / notes

- No Bluetooth/BLE API in phone app; robot has Bluetooth hardware/daemon and `bnep0` config, but current features likely use Wi-Fi for app/cloud/remote.
- Wi-Fi AP mode exists (`MibaoHot`, 192.168.14.1) for provisioning; normal mode is station (`<USER_WIFI_SSID>`).
- Display physical panel is 320×240 MIPI; web/display config claims 1600×1200 sensor/H264 stream, and `display/visualplugin.json` has WEB/UVC/ZMQ modes; many vendor tools are generic platform tools not all used in Loona.
- 9679 graphical bridge only appears/used when graphical runtime runs; idle snapshot did not show it listening.
- `mdnsd` runs but its mDNS advertisements were not observed from the routed test VM; verify on LAN.
