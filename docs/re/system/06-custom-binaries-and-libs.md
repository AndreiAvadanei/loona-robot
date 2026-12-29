# 06 — Custom Binaries, Libraries, Scripts, and Models (Inventory Only)

**No binary reverse engineering was performed in this pass.** Sizes, paths, hashes, and roles inferred from names/scripts/configs/processes are recorded below. Use SSH/local dump for binaries themselves.

## 1. Main robot app and graphical runtime

| Path | Type / size | SHA-256 | Notes |
|---|---|---:|---|
| `/app/MII/1.5.22.MII/1.2.82.MII_app` | ELF 64-bit ARM aarch64 PIE, stripped | `be60d12bf0939a61b3ef6bbc51a7bd5c51eca30d40508c6f2322f0ca53a22675` | Active main app (`./1.2.82.MII_app`), 23,023,624 bytes; listens 9676, 13579, 24680, 49152, UDP 9688/10001; runs with `LD_PRELOAD=/usr/lib/libtcmalloc.so` |
| `/app/MII/1.4.78.MII/1.2.53.MII_app` | ELF 64-bit ARM aarch64 PIE, stripped | `fa5fe6afdbd1ec14c9278c66c028082957999d9edd5aee9bd3a148cba6a882bb` | Previous version, 21,598,104 bytes; not selected by `init.sh` |
| `/app/MII/1.5.22.MII/MII_python/main.py` | Python 3.8 source | `27d6062b9ea2e917e49126ef6059a522176108d4d9ee80ebf7341feeb046a772` | Graphical program runner entry; starts `start` + helper threads |
| `/app/MII/1.5.22.MII/MII_python/module.py` | Python 3.8 source (609 lines) | `24aa593cc7fff04d7fdc23ad5b2f60bbba46552591b4958d0383ac69b526b79b` | `Module` class; local TCP JSON client to `127.0.0.1:9679`; perception/execute/audio/video APIs |
| `/app/MII/1.5.22.MII/MII_python/module_define.py` | Python source | — | Enum `GRAPHIC_MODULE_TPYE` values `0..38` |
| `/app/MII/1.5.22.MII/MII_python/net/tcp_client.py`, `net/tcp_define.py` | Python source | — | Length-prefixed JSON TCP client (`tcp_port = 9679`) |
| `/app/MII/1.5.22.MII/MII_python/graphic_thread/*` | Python source | — | `graphic_thread_base`, `start`, `other_th`, `test1`, `test2` thread wrappers |
| `/app/MII/1.5.22.MII/MII_python/README.md` | empty header `# MII_python` | — | — |

`module.py` has 38 API methods (mapped in [10-interactions-and-graphical-runtime.md](10-graphical-python-runtime.md)), connecting to `MII_app` local TCP 9679 with 4-byte native-endian length (`struct.pack("@I")` on little-endian aarch64) + JSON, waiting for response with same `command`.

## 2. App libraries (`/app/MII/1.5.22.MII/lib/`)

Vendor/robot library set: 90 files, 153,586,940 bytes (~146.5 MiB / ~154 MB). Key names (all `.so` unless noted):

- **Algorithms/control:** `libIMUCorrection.so`, `libNavigation_algorithm.so`, `libTof_algorithm.so`, `libVisionMatch.so`, `libalgorithm_fastdds.so`, `libalgorithm_graphical.so`, `libalgorithmfastddstype*.so`, `libfastrtps.so`, `libfastcdr.so`, `libfftw3f.so`, `libvision_control.so`, `libsmartplugin.so`, `libvioplugin.so`, `libteleoperation.so`, `libself_charging.so`
- **Approach/detect/follow/interaction/exploration modules:** numerous `libapproach_*.so` (body, code_ball, foot, common_obs, keep_body, loona, station, tiny_obs), `libdetect_*.so` (cliff, foot, hand, hold_code_ball, obs, script_yaw, station_charge, sudden_obs, vision_*), `libfollow_*.so` (body, code_ball, face_beginner_guide, face_ground, icon, loona, small_obs, station, yaw), `libinteraction_*.so` (face, face_tracking, face_tracking_keep, face_tracking_show, tracking), `libexploration*.so` (direction, edge_left, edge_right, tracking)
- **Plugins/voice/UI:** `libauth_kewosi-x3m.so`, `libduilite-kewosi-x3m-1.54.1-4-20230525163308-Release.so` (voice/DUI), `libbf2253l_plugin.so` (camera sensor plugin), `libstreamerplugin.so`, `libvisualplugin.so`, `libwebsocketplugin.so`, `libsmartplugin.so`, `libvioplugin.so`, `libjsoncpp.so`, `libfreetype.so.6`, `libfoonathan_memory-0.7.3.a`
- Shared `1.4.78.MII/lib/` contains corresponding older versions.

## 3. System libraries (`/lib`, `/usr/lib`)

- `/lib/hbmedia/`: `libhbmedia.so` (3.6MB), `libhbplayer.so`, `libiar.so`, `libisp.so` -> `libisp.so.1.0.1`, `libisp_algo.so`, `libmultimedia.so` -> `libmultimedia.so.1.2.2` (3.46MB), `libvio.so` -> `libvio.so.2` (3.69MB).
- `/lib/sensorlib/`: camera sensor driver libraries (`libar0143.so`, `libar0144*.so`, `libar0230/0231/0233/0239/0820.so`, `libbf2253l.so`, `libdts_feedback.so`, `libdual_ix019.so`, `libdummy.so`, `libgc02m1b.so`, `libgw5200.so`, `libimx290/327/385/390*.so`, `libix019*.so`, `libmax9296.so`, `libmax96712.so`, `libmmcam01.so`, `libonsemi_dual.so`, `liborat0222.so`, `libos8a10.so`, `libov10635*.so`, `libov13855.so`, `libov5648.so`, `libs5kgm1sp.so`, `libs954.so`, `libs960.so`, `libskcam01.so`, `libv1080*.so`, `libv720*.so`, `libvcam.so`, `libvirtual.so`). Active sensor BF2253L (`libbf2253l.so`, 50KB).
- `/lib/modules/4.14.74/`: Horizon kernel modules; major groups:
  - **Vision/ISP/VIO:** `hobot_isp.ko`, `hobot_isp_log.ko`, `hobot_iq.ko`, `hobot_dwe.ko`, `hobot_gdc.ko`, `hobot_pym.ko`, `hobot_sif.ko`, `hobot_sns_bridge.ko`, `hobot_sensor.ko`, `hobot_lens.ko`, `hobot_ipu.ko`, `hobot_vpu.ko`, `hobot_jpu.ko`, `hobot_codec.ko`, `hobot_sscg.ko`, `videobuf*.ko`, `v4l2*`, `vivid.ko`, `iar*.ko`, `hobot-fb.ko`, `hobot_hdmi*.ko`
  - **BPU/AI:** `bpu_framework.ko`, `bpu_cores.ko`, `bpu_governor.ko`, `hobot_cnn_host_total.ko`
  - **Audio:** `hobot-snd-96.ko`, `hobot-snd-7210.ko`, `snd-soc-th1520.ko`, `snd-aloop.ko`, `es7210.ko`, `hobot-cpudai.ko`, `hobot-dma.ko`, `snd-soc-simple-card*.ko`
  - **Wi-Fi/BT:** `bcmdhd.ko`, `cfg80211.ko`, `mac80211.ko`, `mlan.ko`, `b43.ko`, `bcma.ko`, `ssb.ko`, `r8723bs.ko`, `r8189fs.ko`, `sd8xxx.ko`, `net1080.ko`
  - **Camera/display/input:** `iar.ko`, `iar_cdev.ko`, `iar_mmap.ko`, `gt9xx.ko`, `hobot_goodix.ko`, `hobot_spidev.ko`, `ear_led_pwm.ko`
  - **Power/sensors:** `cw2015_battery.ko`, `hobot_efuse.ko`, `hobot_sensor.ko`
  - **USB/gadget:** `g_ether.ko`, `g_audio.ko`, `g_webcam.ko`, `g_mass_storage.ko`, `g_serial.ko`, `g_hid.ko`, `g_multi.ko`, `g_zero.ko`, `libcomposite.ko`, `usb_f_*.ko`, `usb_f_uac2.ko`, `usb_f_uvc.ko`, `u_audio.ko`, `u_ether.ko`, `u_serial.ko`, `uvcvideo.ko`, `usbnet.ko`, `cdc_*.ko`, `ax88179_178a.ko`, `asix.ko`
  - **Secure element/crypto:** `elpspacc*.ko`, `elprsa.ko`, `elppdu.ko`, `elpmem.ko`, `elpclp800.ko`, `spaccexample.ko`
  - **NFS:** `nfs_layout_flexfiles.ko`
- `/usr/lib/` includes standard glibc/Python/Perl/valgrind/gcc toolchain plus vendor libraries; custom/vendor Python packages are minimal.

## 4. Custom/vendor executables in `/usr/bin` (names matching vendor prefix/pattern)

```
adb_auth.sh, api_cmd, api_cmd_camquery, aplay-jack.sh, arecord-jack.sh,
bluemoon, ciptool, cw2015_check, defaultip.sh, discoverNatBehavior,
hbipc-utilsd, hbota_utility, hbpkg, hello, hobot-log, hrsom_timesyncd,
hrut_390camtype, hrut_boardid, hrut_bpu, hrut_bpuprofile,
hrut_camt_autoexpo_val_set, hrut_camt_configure, hrut_camt_frmrate,
hrut_camt_frmrate_type0/1, hrut_camt_manual_analog_gain_set(+type0/1),
hrut_camt_manual_isp_gain_set, hrut_camt_manualexpo_val_set,
hrut_camt_readback(+type0/1), hrut_camt_sensortemp(+type0/1),
hrut_camt_setflag, hrut_checkinfo, hrut_checkprogress, hrut_checksuccess,
hrut_cleanuserdata, hrut_count, hrut_countflag, hrut_ddr, hrut_ddr_alterpara,
hrut_ddr_ecc, hrut_ddr_freq, hrut_duid, hrut_eeprom, hrut_gpio, hrut_hbm,
hrut_ina226, hrut_ip, hrut_ipfull, hrut_ispota, hrut_logmask, hrut_mac,
hrut_otaextrainfo, hrut_otaserver, hrut_otastatus, hrut_resetreason,
hrut_socuid, hrut_somid, hrut_somstatus, hrut_switch_peri_pll,
hrut_syswhitelist, hrut_updateflag, hrut_veeprom_layout.sh,
key_monitor, read_cw2015.sh, read_powermcu.sh, tinycap.sh, tinyplay.sh,
uac-demo.sh, uac-driver.sh, up_partition.sh, usb3_otg.sh, usb_net.sh,
uvc-uac2-ecm.sh, uvc-uac2-rndis.sh, x3dispinit
```

Additional notable non-symlink binaries in `/usr/bin`: `aarch64-keyi-linux-*` toolchain, `alsa_in/out`, `amixer`, `aplay`, `arecord`, `dbus-*`, `ffmpeg` (264KB), `ffprobe`, `gdb/gdbserver`, `adbd`, `curl`, `iw`, `btmgmt`, `hciattach`, `hostapd`, `chronyd`, `logrotate`, `tc`, etc.

Types/hashes for selected:
- `key_monitor`: ELF aarch64 PIE, stripped, 10,544 bytes, SHA-256 `2732232da0172f4a2ebd034c8d602e1ec54e67dc51887f164ff057be1da10ee1` (physical key/power monitor; writes `/userdata/MII/log/PowerOFF` logs).
- `hobot-log`: POSIX shell script (logging helper, 6,421 bytes).
- `hrut_otaserver`: ELF aarch64, 52,944 bytes, not stripped, SHA-256 `3bb6ec585c1789e2ddfa6fd5fbdcba5ab6757b9e6267097ec20513ccc0f6e280` (OTA server).
- `mdnsd`: ELF aarch64, 1,186,848 bytes, SHA-256 `9af341638970b363fc23036f4b500fc29204e1c160ecce02e8b3e49cb8d9ee00`.
- `ffmpeg`: ELF aarch64, 264,376 bytes, SHA-256 `260eaaafd7ba8b3950b690c3ff4af70e1f59f20a3a6683ebd841c7a17341f2e3`.
- `adbd`: ELF aarch64, 133,944 bytes, SHA-256 `4b90de80185fbf6645ff944cbe93d4078447ed253bae0216888a8a33a8d13c59`.
- `sshd`: ELF aarch64, 794,368 bytes, hash `504240e2ab84f96bf8b0f0f269140720b551e713bac653bc89ebec27313be961` (OpenSSH 7.8p1).
- `dropbearmulti`: 261,872 bytes, hash `593e2e6161dafb6f23a1830eebba8a3fdb3292f62bbe7389a29aa32216d5e188`.

## 5. Custom/vendor executables/scripts in `/usr/sbin`

- `init.sh` (app launcher/monitor)
- Wi-Fi helpers: `wifi_daemon.sh`, `wifi_check.sh`, `wifi_stop.sh`, `sta.sh`, `sta_2.sh`, `host.sh`, `check_sta_status.sh`, `lease_check.sh`, `ntp_start.sh`, `gate_ping.sh`, `log_wifi`, `bt_start.sh`, `adb_hotplug.sh`
- System helpers: `set_date.sh`, `read_iot_pem.sh`, `read_oem.sh`, `write_oem.sh`, `set_lang_ver.sh`, `low_power.sh`, `loop2jack`, `spk_vol.sh`, `mic_vol.sh`, `set_camera_fps.sh`, `check_tof.sh`, `check_camera_type.sh`, `cap.sh`, `ch6_cap.sh`, `play.sh`, `probe.sh`, `restore_system`, `restore_tof`, `update`
- Daemons/binaries: `mdnsd`, `chronyd`, `sshd`, `dropbearmulti`, `watchdog`, `factory`, `fectest`, `spk_softvol` (ELF aarch64, 33,680 bytes), `mic_softvol` (ELF aarch64, 109,960 bytes, BuildID, debug_info)
- Flash/storage tools: `flash_erase*`, `flash_lock*`, `flash_unlock*`, `flash_otp_*`, `flashcp*`, `mtd_debug`, `mtdinfo`, `mtdpart`, `nfsstat`, `rpc.*`
- Standard/system: `adduser`/`group*`/`chgpasswd`, `hostapd`, `btmgmt`, `ethtool`, `i2c*`, `iw`, `nfc` none, etc.

## 6. Startup scripts (`/etc/init.d`)

Custom/vendor init scripts (all paths under `/etc/init.d/`):
`1mkfs.sh`, `adbd`, `appdeinit.sh`, `appinit.sh`, `appinit.sh.loona_lab_orig`, `banner.sh`, `banner_version.sh`, `bluetooth`, `chronyd`, `dbus-1`, `dockerd.sh`, `dropbear`, `haveged`, `load_ko.sh`, `log-daemon`, `loona_shell` (ours, dormant), `loona_sshd` (ours), `lvgldemo`, `mdns`, `mminit.sh`, `monoinit.sh`, `networking`, `populate-volatile.sh`, `pstore-log.sh`, `quadinit.sh`, `quad_mon_eth.sh`, `ramdump-config.sh`, `read-only-rootfs-hook.sh`, `rmnologin.sh`, `skinit.sh`, `start_logcat`, `syscfg_late.sh`, `syslog`, `telnetd`, `tftpd-hpa`, `usb-gadget.sh`, `usbsel.sh`, `watchdog`, `x2devinit.sh`, `x2ipcinit.sh`, `x3dispinit.sh`, plus standard SysV scripts/helpers and `sshd` legacy. Full catalog in [03-startup-scripts.md](04-startup-scripts-and-init.md).

## 7. Models and data assets (non-executable custom assets)

- Face recognition/analysis: `solution_configs/facerec/models/*.hbm` (`faceID.hbm` 12.5MB, `faceMultitask.hbm`, `faceAgeGender.hbm`, `faceMask.hbm`, `faceQuality.hbm`), personinfo models (gesture, body/face landmarks, matting, age, pose, YOLOv5).
- Object/charge/icon/logo/SuperPoint/lasertrack: `objdet/models/objects.bin`, `charge/models/*.bin` (`chargepoints.bin`, `yolopoints.bin`, `yolov5n_608x800_nv12*.bin`), `icon/models/icon.bin`, `superfeat/models/SuperPoint.bin`.
- KWS: `kws/models/kws_model.bin`.
- VAD: `resource/vad_resource/vad_aihome_v0.12c_noDither.bin`.
- Fonts/UI/media: `resource/font/loona_font.otf` (8.3MB), `loona_language.json`, `resource/sound_source/*.aac`, `resource/ui_source/*`, `factory_resource/*.mp4/*.txt`.
- Factory sample text/video data: `Loona_Fatigue`, `Loona_Motion_Integrity`, `Loona_pilao`, `Loona_Wheel`, `Loona_Gyro_Calib`.

## 8. Not yet done (by request)

- No disassembly/decompilation of `MII_app`, `lib*.so`, vendor `hrut_*`/`hb*` binaries, `mdnsd`, `key_monitor`, etc.
- No dynamic protocol fuzzing of ports 13579/24680/49152/9679 or ADB port 5555.
- No firmware partition images/bootloader/kernel extraction beyond rootfs/app/factory/userdata.
- Next reverse-engineering targets are listed in `11-findings-risks-next-steps.md`.
