# 03 — Startup Scripts and Boot Sequence

Evidence: `system/rootfs/init`, `init.rc`, `/etc/inittab`, `/etc/init.d/*`, `/usr/sbin/*`, `raw/initd_key_scripts.txt`, `raw/initd_more_scripts.txt`, `raw/initd_short_scripts.txt`, `raw/usr_sbin_scripts.txt`.

## 1. Boot chain overview

```text
kernel (4.14.74, root=/dev/mmcblk0p9, console=ttyS0,921600)
  -> /init (shell) mounts devtmpfs -> exec /sbin/init --second-stage
  -> /sbin/init -> /sbin/init-ad (Android-style init reading /init.rc)
  -> class/property chain:
       banner -> sysfs -> 1mkfs -> mountall -> udev -> modutils -> devpts
       -> readonly -> bootmisc -> populatevolatile -> popvol_ready
       -> dmesg/hostname/load_ko/networking/dbus-1/haveged/defaultip/otaserver/usbsel/adbd/...
       -> loadko_ready -> dispinit (x3dispinit.sh) -> dispinit.ready
       -> appinit.sh (hardware, audio, wifi, app launch, our sshd hook)
       -> /usr/sbin/init.sh launches /app/MII/1.5.22.MII/1.2.82.MII_app + monitor loop
  -> /etc/inittab + /etc/init.d/rcS/rc are SysV-style legacy present on image,
     but live boot behavior follows /init.rc services (confirmed by process args and property chain)
```

- `/init`:
  ```sh
  #!/bin/sh
  /bin/mount -t devtmpfs devtmpfs /dev
  exec 0</dev/console; exec 1>/dev/console; exec 2>/dev/console
  exec /sbin/init $@
  ```
- `/sbin/init -> /sbin/init-ad`; `/init.rc` defines services (`oneshot` mostly, classes and `on property:*` triggers); `/etc/inittab` lists `id:5:initdefault`, `si::sysinit:/etc/init.d/rcS`, `/etc/init.d/rc 0..6` and getty on ttyS0; `/etc/rc?.d` contains SysV links (some duplicated/legacy). `/etc/init.d/rc` sources scripts ending `.sh` and executes others with `start`/`stop`.
- `setprop`/`getprop`-style properties drive boot classes (e.g., `dispinit.ready`, `loadko.ready`, `adbd.start`, `banner.ready`).

## 2. `/init.rc` service table (OBSERVED)

| Service | Command | Class / flags | Notes |
|---|---|---|---|
| `banner` | `/etc/init.d/banner.sh` | `banner`, oneshot | Prints version/banner, sets `banner.ready` |
| `sysfs` | `/etc/init.d/sysfs.sh` | `banner_ready`, oneshot | Sysfs mount/setup |
| `1mkfs` | `/etc/init.d/1mkfs.sh` | `sysfs_ready`, oneshot | Ensures ext4 app/factory partitions, handles A/B OTA boot mode and mounts |
| `mountall` | `/etc/init.d/mountall.sh` | `mkfs_ready`, oneshot | Mounts filesystems |
| `udev` | `/etc/init.d/udev start` | `mount_ready`, oneshot | Starts `udevd -d` |
| `modutils` | `/etc/init.d/modutils.sh` | `udev_ready`, oneshot | Module utilities |
| `devpts` | `/etc/init.d/devpts.sh` | `modutils_ready`, oneshot | Devpts mount |
| `readonly` | `/etc/init.d/read-only-rootfs-hook.sh start` | `pstty_ready`, oneshot | Rootfs readonly hook |
| `bootmisc` | `/etc/init.d/bootmisc.sh` | `readonly_ready`, oneshot | Misc boot cleanup/utmp |
| `populatevolatile` | `/etc/init.d/populate-volatile.sh` | `bootmisc_ready`, oneshot | Creates volatile dirs/symlinks |
| `dmesg` | `/etc/init.d/dmesg.sh` | `popvol_ready`, oneshot | dmesg/logging setup |
| `hostname` | `/etc/init.d/hostname.sh` | `popvol_ready`, oneshot | Sets hostname `loona` |
| `load_ko` | `/etc/init.d/load_ko.sh` | `popvol_ready`, oneshot | Inserts kernel modules; sets `loadko.ready` |
| `updatecheck` | `/etc/rcS.d/S9updatecheck.sh` | `defaultip_ready`, oneshot, console | OTA/update check logic |
| `networking` | `/etc/init.d/networking start` | `popvol_ready`, oneshot | Applies `/etc/sysctl.conf`; `ifup -a` commented out |
| `dbus-1` | `/etc/init.d/dbus-1 start` | `popvol_ready`, oneshot | Starts `dbus-daemon --system` |
| `haveged` | `/etc/init.d/haveged start` | `popvol_ready`, oneshot | Entropy daemon |
| `dropbear` | `/etc/init.d/dropbear start` | `popvol_ready`, **disabled** | Not started |
| `telnetd` | `/etc/init.d/telnetd start` | `popvol_ready`, oneshot | `/usr/sbin/telnetd` absent; no listener |
| `mountnfs` | `/etc/init.d/mountnfs.sh` | `popvol_ready`, oneshot | NFS mount helper (optional) |
| `log-daemon` | `/etc/init.d/log-daemon start` | `popvol_ready` | Starts log supervisor/hobot-log/hbota utility chain |
| `syslog` | `/etc/init.d/syslog start` | `syslog_class` | Starts syslogd/klogd/logcat via helper |
| `klog` | `/sbin/klogd -n` | `syslog_class` | Kernel log daemon |
| `logcat` | `/etc/init.d/start_logcat` | `syslog_class` | `logcat -v time -f /userdata/log/usr/message -r2048 -n 50` |
| `tftpd-hpa` | `/etc/init.d/tftpd-hpa start` | `popvol_ready`, **disabled** | Not started |
| `defaultip` | `/etc/rc5.d/S45defaultip` | `popvol_ready`, oneshot | Default IP helper |
| `otaserver` | `/etc/rc5.d/S46_otaserver.sh` | `popvol_ready`, oneshot | Runs `/usr/bin/hrut_otaserver &`; not observed running at snapshot |
| `usbsel` | `/etc/init.d/usbsel.sh` | `popvol_ready`, oneshot | Selects USB host/device role; sets `adbd.start=1` |
| `adbd` | `/etc/init.d/adbd start` | `adbd_class` (via `on property:adbd.start=1`), oneshot | Configures USB gadget and starts `adbd`; live listener `0.0.0.0:5555`, `127.0.0.1:5037` |
| `chronyd` | `/usr/sbin/chronyd` | `defaultip_ready`, **disabled** | Not started via init.rc; `/userdata/MII/log/wifi/ntp.log` records `ntp_start.sh` starting `chronyd &` repeatedly on 2026-12-25, consistent with live PID 3113 |
| `dispinit` | `/etc/init.d/x3dispinit.sh` | `loadko_ready`, oneshot | Display panel config (`MIPI-320x240P`), recovery/OTA display path; sets `dispinit.ready` |
| `dockerd` | `/etc/init.d/dockerd.sh` | `loadko_ready`, oneshot | Only calls `/etc/rc5.d/S98dockerd.sh` if present (not present) |
| `syscfg_late` | `/etc/init.d/syscfg_late.sh` | `loadko_ready`, oneshot | Sets CPU governor to `ondemand` for x3 board names |
| `appinit` | `/etc/init.d/appinit.sh` | `dispinit_ready`, oneshot | Hardware/audio/Wi-Fi/app startup (detailed below) |
| `factory_test` | `/etc/rc5.d/S90factest.sh` | `loadko_ready`, oneshot | Only runs if `/app/factory_test` exists; runs memory/storage/I2C/BPU/ISP tests into `/app/factory_test.log` |
| `ramdumpconfig` | `/etc/init.d/ramdump-config.sh` | `popvol_ready`, oneshot | Ramdump config |
| `rmnologin` | `/etc/init.d/rmnologin.sh` | `popvol_ready`, oneshot | Removes `/etc/nologin` |
| `start_tty` | `/bin/start_getty 0 ttyS0 vt102` | `hostname_ready`, console | Serial getty (`ttyS0`, vt102) |

Property triggers in `/init.rc`: `sys.powerctl=*` → `powerctl`, `syslog.start=1`, `adbd.start=1`, and `banner.ready` → `sysfs.ready` → `mkfs.ready` → `mount.ready` → `udev.ready` → `modutils.ready` → `pstty.ready` → `readonly.ready` → `bootmisc.ready` → `popvol.ready` → `loadko.ready` → `dispinit.ready` → `hostname.ready`/`defaultip.ready`; `on init` triggers `boot`, `on late-init` starts `late_class`.

## 3. `/etc/init.d` catalog (70 files)

### 3.1 Active in boot path or called by `/init.rc`

- `banner.sh` — boot banner/version display; sets `banner.ready`.
- `sysfs.sh` — sysfs setup.
- `1mkfs.sh` — ext4 partition check/format, eMMC/NOR/UBI mode handling, mount `/app`/`/factory`, A/B slot selection.
- `mountall.sh`, `mountnfs.sh`, `umountfs`, `umountnfs.sh` — filesystem mount/umount helpers (NFS optional).
- `read-only-rootfs-hook.sh` — read-only rootfs preparation.
- `bootmisc.sh`, `populate-volatile.sh` — volatile directories and boot cleanup.
- `dmesg.sh`, `hostname.sh`, `sysfs.sh` — early system setup.
- `udev` — starts udevd.
- `modutils.sh` — kernel module helper.
- `devpts.sh` — devpts mount.
- `load_ko.sh` — inserts Horizon modules (see [07](07-hardware-drivers-and-peripherals.md)).
- `networking` — applies `/etc/sysctl.conf`; `ifup -a` commented; interfaces managed by Wi-Fi scripts.
- `dbus-1`, `haveged` — system bus/entropy.
- `log-daemon`, `syslog`, `start_logcat` — logging stack.
- `usbsel.sh`, `adbd` — USB role/ADB setup.
- `x3dispinit.sh` — display init; MIPI-320x240P profile; recovery OTA path (`disp_update`, `otaupdate`).
- `dockerd.sh`, `syscfg_late.sh` — optional Docker hook and CPU governor tweak.
- `appinit.sh` — main hardware/app init (see §4).
- `ramdump-config.sh`, `rmnologin.sh` — misc boot setup.
- `functions` — shared SysV init helper functions (shell library, not a service).
- `loona_sshd` — **our custom** systemd-less start/stop script for OpenSSH on port 2222; called by hook in `appinit.sh`.
- `loona_shell` — **our custom** dormant start/stop script for old test shell; no longer hooked.

### 3.2 Legacy/board/disabled/standby scripts

- `dropbear` — Dropbear SSH init; disabled in `/init.rc`.
- `sshd` — original OpenSSH init script (`/usr/libexec/openssh/sshd_check_keys`, start-stop-daemon); not invoked by `/init.rc`; original `/etc/ssh/sshd_config` has no host keys by default.
- `telnetd` — checks `/usr/sbin/telnetd` (binary absent on this image).
- `tftpd-hpa` — TFTP server; disabled in `/init.rc`; `/etc/default/tftpd-hpa` points to `/tftpboot`.
- `chronyd` — chrony init; disabled in `/init.rc`; `ntp_start.sh` starts it (confirmed by `ntp.log`); `/etc/rc5.d/S80chronyd` also contains `chronyd &` as a legacy hook.
- `bluetooth` — bluetoothd SysV init (live bluetoothd was started by `bt_start.sh`).
- `watchdog` — software watchdog daemon; `run_watchdog=0` in script and `/etc/default/watchdog`.
- `lvgldemo` — starts `/usr/bin/lvgl-demo` (not observed running).
- `mdns` — starts Apple/Darwin `mdnsd` (live `mdnsd` started directly in `appinit.sh`).
- `pstore-log.sh` — pstore log helper.
- `forcefde.sh` — full-disk-encryption/cryptsetup helper.
- `checkroot.sh`, `resize.sh`, `setfiles.sh`, `save-rtc.sh`, `sendsigs`, `single`, `halt`, `reboot`, `rcS`, `rc`, `stop-bootlogd`, `bootlogd` — SysV standard helpers.
- `appdeinit.sh` — shutdown hook for board IDs `204/205` (`/mnt/j2ready 0`).
- `nfscommon`, `nfsserver`, `rpcbind` — NFS/RPC services (not active in live snapshot).
- `usb-gadget.sh` — USB composite gadget helper (not directly in `/init.rc` service list).
- `skinit.sh`, `mminit.sh`, `monoinit.sh`, `quadinit.sh`, `quad_mon_eth.sh`, `j2devinit.sh`, `x2devinit.sh`, `x2ipcinit.sh` — board-variant init helpers (some reference `/bin/vio_service` — binary not present in the Loona dump — set CPU governor, network monitor, camera/ISP init; not part of live Loona `/init.rc` chain).
- `appinit.sh.loona_lab_orig` — backup of pre-test `appinit.sh` (before our sshd hook).
- `loona_shell` — dormant custom script; no boot hook after removal.

## 4. `/etc/init.d/appinit.sh` detailed flow (OBSERVED)

1. Defines `MII_CONFIGS_USER_DIR=/userdata/configs`, `MII_CONFIGS_FACTORY_DIR=/etc/configs`, `KEY_MONITOR_DIR=/userdata/MII/log/PowerOFF`; creates key monitor dir.
2. Sources `/etc/loona_env` (sets `SSL_CERT_DIR=/etc/ssl/certs`; optional `/userdata/MII/config/timezone`).
3. Starts `/usr/sbin/set_date.sh &` (RTC/date sync), runs `/usr/sbin/read_iot_pem.sh` (if `/app/MII/iot.cert.pem` exists, sets system time from cert "not before"; file absent in dump).
4. Initializes `/userdata/configs` from `/etc/configs` if missing; symlinks `/app/etc -> /userdata/configs`; runs `write_oem.sh lcd`; ensures `settings.ini`.
5. `cw2015_check`: if battery gauge check fails, performs display reset/backlight recovery and `rtcwake -s 3 -m mem`.
6. `modprobe cw2015_battery`; exports `LD_LIBRARY_PATH` with `/lib/sensorlib:/lib/hbmedia:/etc/vio`.
7. Factory PCBA test mode: if `/userdata/testmode` exists, removes it, creates `/tmp/factorytest`, syncs, exits 1.
8. Reads `/sys/class/socinfo/board_id`; exits if empty.
9. Security chip GPIO: GPIO3 out pulse, GPIO27 in (probable secure element/authentication).
10. ToF init: `/usr/sbin/check_tof.sh`, GPIO50/51; camera GPIO51; starts `/usr/bin/mdnsd &`, `/usr/sbin/spk_softvol &`, `/usr/sbin/wifi_daemon.sh &`.
11. Handles `/app/factory_image.ini` marker; runs `/usr/sbin/wifi_check.sh`; applies brightness from `/userdata/configs/settings.ini` to `/sys/devices/virtual/graphics/iar_cdev/iar_backlight`.
12. Starts `/usr/sbin/mic_softvol &`; reads volume from `settings.ini` (default file value 80; `appinit.sh` falls back to 60 if missing/invalid), computes `vol*255/100`, sets ALSA `Master Playback Volume` (numid=4) to that value and `Digital Capture Volume` (numid=5) to 120 via `amixer`.
13. Sets thermal trip point `95000` (95°C) at `/sys/devices/virtual/thermal/thermal_zone0/trip_point_1_temp`.
14. Starts `jackd -d alsa -d default -i 1 -o 1 -r 16000 -p 320 -n 4 -S &`, sleeps 0.5.
15. Starts `key_monitor &`, `bt_start.sh &`, `set_lang_ver.sh &`, `/usr/sbin/init.sh &`.
16. **Custom hook (ours):** if `/etc/init.d/loona_sshd` exists, starts sshd (`/etc/init.d/loona_sshd start`). The unauthenticated shell hook was removed.

## 5. `/usr/sbin/init.sh` — app launcher and monitor

- Selects highest version directory in `/app/MII` matching `^([0-9]+\.){3}MII$` (currently `1.5.22.MII`), requires one `*MII_app` executable, sets `LD_PRELOAD=/usr/lib/libtcmalloc.so` if present.
- Starts target app `./1.2.82.MII_app &` (or factory mode with `$1`), logs to `/userdata/MII/log/init_MII/init_MII.log`.
- Starts `/usr/sbin/loop2jack &` and sets `/tmp/sys_monitor.ini`.
- Infinite monitor loop (sleep 2): every 300s (20s emergency) logs `free` memory, MII_app `/proc/<pid>/status` fields, battery percent/voltage (`cw2015_cur_percent`/`cw2015_cur_vol`), CPU temperature, BPU0/BPU1 frequencies, and CPU0–3 frequencies to `init_MII.log`; if battery <=10% for >=300s executes `PowerOFF`.

## 6. `/usr/sbin` helper scripts (custom/vendor)

| Script | Purpose (from source) |
|---|---|
| `init.sh` | App launcher/monitor (above) |
| `wifi_daemon.sh` | Infinite loop polling `/tmp/wifi.cmd` for `sta_start`, `sta_start_45`, `sta_stop`, `ap_start`, `ap_stop`, `scanning`, `check_sta`, `ntp_start`; logs/rotates Wi-Fi logs; records UTC RTC; thermal frequency-limit check |
| `sta_2.sh` | Station-mode connect: kills old daemons, `ifconfig wlan0 up`, `wpa_supplicant -D nl80211 -i wlan0 -c /tmp/wpa_supplicant.conf -B`, checks `wpa_cli status` and `udhcpc`; writes `/tmp/wifi_connect_state`; sets `wl PM 0` |
| `host.sh` | AP mode: stops station daemons, `hostapd /tmp/hostapd.conf -B`, sets `wlan0 192.168.14.1/24`, runs `udhcpd -fS /etc/udhcpd.conf &` |
| `wifi_check.sh` | Waits for `wlan0`; if module missing, removes/reloads `bcmdhd`, touches `/tmp/mmc_rescan.ini`, logs to `/userdata/configs/wifi_module_fault.log`, optionally marks fault file |
| `wifi_stop.sh` | Stops Wi-Fi daemons |
| `check_sta_status.sh`, `check_camera_type.sh`, `check_tof.sh`, `lease_check.sh`, `low_power.sh`, `gate_ping.sh` | Connectivity/camera/ToF/battery diagnostics; `gate_ping.sh` pings default gateway and writes `/tmp/gate_ping_result.ini` |
| `set_date.sh` / `read_iot_pem.sh` | RTC/date sync from `/userdata/configs/rtc_record.ini` or cert timestamp |
| `read_oem.sh` / `write_oem.sh` | Read/write OEM partition fields at 1024+ offsets: SN (0/30), reset reason (50/20), image (100/200), LCD brightness (300/10), language version (310/10) |
| `set_lang_ver.sh` | Sets OEM language version from `/app/MII/lasting_config/loona_language` or `en` |
| `bt_start.sh` | Starts `dbus-daemon --system`, `bluetoothd -d -n -E`, `brcm_patchram_plus --enable_hci --no2bytes --tosleep 200000 --baudrate 921600 --patchram /etc/firmware/bcm43013a0.hcd /dev/ttyS1` |
| `loop2jack` | Starts `alsa_out -j ploop -dploop -q 1` and `alsa_in -j cloop -dcloop -q 1`, connects JACK ports after 1s (see [09](09-media-audio-video-streaming.md)) |
| `spk_vol.sh` / `mic_vol.sh` | Validate 0–100 volume and `amixer cset` Master (numid 4) / Capture (numid 5) |
| `set_camera_fps.sh` | Camera FPS helper |
| `log_wifi` | Logging helper used by Wi-Fi/NTP/bt scripts |
| `ntp_start.sh` | Starts `chronyd`, waits for stratum 1–5 or RTC jump, touches `/tmp/time_synced.ini`, rotates logs, signals `udhcpc` |
| `adb_hotplug.sh`, `restore_system`, `restore_tof`, `update`, `factory`, `fectest`, `play.sh`, `probe.sh`, `sta.sh`, `mic_softvol`, `spk_softvol`, `mdnsd`, `chronyd`, `dropbearmulti`, `sshd`, `watchdog` | Vendor utilities/daemons; binaries or small scripts |
