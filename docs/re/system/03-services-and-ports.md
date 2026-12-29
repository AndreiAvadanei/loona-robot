# 02 — Services, Processes, and Ports

Evidence: `<live-snapshot>`, `raw/live_port_map.txt`, `/init.rc`, `/etc/init.d/*`, `/proc/net/{tcp,tcp6,udp,udp6}`.

## 1. Listening sockets (live, 2026-12-25 14:19 local)

### TCP LISTEN

| Bind address:port | PID / process | Startup source | Purpose / notes |
|---|---|---|---|
| `0.0.0.0:2222` | `sshd` (`/usr/sbin/sshd -f /etc/ssh/sshd_config_loona_lab`) | `/etc/init.d/loona_sshd` via `appinit.sh` hook (our addition) | Key-based root SSH; config disables password auth |
| `0.0.0.0:5555` | `adbd` | `/etc/init.d/adbd` via `/init.rc` class `adbd_class` (`adbd.start=1` from `usbsel.sh`) | Android ADB daemon exposed on all interfaces (TCP 5555) |
| `127.0.0.1:5037` | `adbd` | same as above | ADB server/local port; loopback only |
| `0.0.0.0:9676` | `./1.2.82.MII_app` (PID 1929) | `/usr/sbin/init.sh` launched by `appinit.sh` | Robot app protocol (mTLS by app clients; live robot accepted mTLS) |
| `0.0.0.0:13579` | `1.2.82.MII_app` | same | Vendor/app secondary control/streaming port (purpose not yet traced in binary) |
| `0.0.0.0:24680` | `1.2.82.MII_app` | same | Vendor/app secondary port (purpose not yet traced) |
| `<ROBOT_IP>:49152` | `1.2.82.MII_app` | same | Vendor/app service bound to Wi-Fi IP (purpose not yet traced) |
| `127.0.0.1:9679` | not listening in idle snapshot | `MII_app` (expected by `MII_python/module.py`) | Local graphical-runtime JSON API; `module.py` connects here during graphical execution; not observed idle |

### UDP

| Bind address:port | PID / process | Purpose / notes |
|---|---|---|
| `0.0.0.0:5353` (IPv4 and IPv6) | `/usr/bin/mdnsd` | Multicast DNS / DNS-SD daemon |
| `0.0.0.0:38145` | `/usr/bin/mdnsd` | mDNS auxiliary IPv4 socket |
| `[::]:43351` | `/usr/bin/mdnsd` | mDNS auxiliary IPv6 socket |
| `0.0.0.0:9688` | `1.2.82.MII_app` | Matches app UDP discovery multicast port 9688 (app sends 888; robot side listens/responds); only wildcard bind appears in the live snapshot |
| `0.0.0.0:10001` and `<ROBOT_IP>:10001` | `1.2.82.MII_app` | App/vendor UDP service (purpose not yet traced) |
| `127.0.0.1:323` and `[::1]:323` | `/usr/sbin/chronyd` | NTP client local control/query port |

## 2. Running processes (live snapshot)

| PID | Process / command | Role |
|---:|---|---|
| 1 | `/sbin/init --second-stage` | PID 1, Android-style init |
| 1290 | `/sbin/udevd -d` | Device manager / hotplug |
| 1416 | `/bin/sh /etc/init.d/log-daemon start` | Log daemon supervisor |
| 1444/1476 | `/bin/start_getty 0 ttyS0 vt102` → `/sbin/getty -L 0 ttyS0 vt102` | Serial console login |
| 1448 | `/usr/sbin/haveged -w 1024 -v 1` | Entropy daemon |
| 1461 | `/bin/sh /usr/bin/hobot-log` | Horizon/vendor logging helper |
| 1488 | `/bin/sh /usr/bin/hbota_utility` | Horizon OTA utility loop |
| 1703/1704/1705/1708/1710 | `syslog` init, `klogd -n`, `start_logcat`, `logcat -v time -f /userdata/log/usr/message -r2048 -n 50`, `syslogd -n -O /userdata/MII/log/kernel/message -s 2048 -b 50` | Kernel/app log collection |
| 1789 | `adbd` | ADB daemon |
| 1818 | `/bin/bash /usr/sbin/wifi_daemon.sh` | Wi-Fi state machine/control loop (`/tmp/wifi.cmd`) |
| 1821 | `/usr/bin/mdnsd` | mDNS daemon |
| 1852 | `jackd -d alsa -d default -i 1 -o 1 -r 16000 -p 320 -n 4 -S` | JACK audio server (16 kHz, 320 frames) |
| 1871 | `key_monitor` | Physical key/button monitor |
| 1874 | `/bin/bash /usr/sbin/init.sh` | App launcher + system monitor loop |
| 1913 | `/usr/sbin/sshd -f /etc/ssh/sshd_config_loona_lab -E /userdata/sshd_loona_lab.log` | Our persistent SSH (port 2222) |
| 1925 | `brcm_patchram_plus --enable_hci --no2bytes --tosleep 200000 --baudrate 921600 --patchram /etc/firmware/bcm43013a0.hcd /dev/ttyS1` | BCM Bluetooth firmware loader |
| 1929 | `./1.2.82.MII_app` | Main robot app (protocol, games, AI, control, etc.) |
| 1939/1940 | `alsa_out -j ploop -dploop -q 1`, `alsa_in -j cloop -dcloop -q 1` | JACK/ALSA loopback bridges, launched by `loop2jack` |
| 2445 | `wpa_supplicant -D nl80211 -i wlan0 -c /tmp/wpa_supplicant.conf -B` | Wi-Fi station mode |
| 2592 | `dbus-daemon --system` | D-Bus system bus |
| 2648 | `/usr/libexec/bluetooth/bluetoothd -d -n -E` | Bluetooth daemon |
| 2769 | `udhcpc -i wlan0` | DHCP client for Wi-Fi |
| 3113 | `chronyd` | NTP client; `init.rc` chronyd service is disabled, but `/userdata/MII/log/wifi/ntp.log` shows `ntp_start.sh` running `chronyd &` repeatedly (e.g., 09:26–14:10 on 2026-12-25) |

Additional boot processes that may exit or be transient: `hobot-log`, `hbota_utility`, `mdnsd`, `jackd`, `alsa_*`, `wpa_supplicant`, `udhcpc`, `chronyd`. `hrut_otaserver` is referenced by `/etc/rc5.d/S46_otaserver.sh` but was not observed in `ps` at snapshot time; `lvgl-demo` not observed; `nginx`/display webservice not observed.

## 3. Boot service graph (`/init.rc`)

The boot manager uses Android-style init with class/property gating (`setprop <class>.ready 1` → `on property:<class>.ready=1 class_start <next>`). Complete service list is in [03-startup-scripts.md](04-startup-scripts-and-init.md). Summary:

| Service/name | Command | Class / state | Notes |
|---|---|---|---|
| `banner` | `/etc/init.d/banner.sh` | `banner` oneshot | Boot banner/version |
| `sysfs`, `1mkfs`, `mountall`, `udev`, `modutils`, `devpts` | `/etc/init.d/...` | chained `*_ready` oneshots | Early filesystem/devices |
| `readonly`, `bootmisc`, `populatevolatile`, `dmesg`, `hostname`, `load_ko` | `/etc/init.d/...` | `popvol_ready` chain | Mounts, volatiles, kernel modules |
| `updatecheck` | `/etc/rcS.d/S9updatecheck.sh` | `defaultip_ready` oneshot (console) | OTA/update check script |
| `networking` | `/etc/init.d/networking start` | `popvol_ready` oneshot | Mostly sysctl; `ifup -a` commented out |
| `dbus-1`, `haveged`, `mountnfs`, `log-daemon`, `syslog`, `klog`, `logcat` | init scripts | `popvol_ready`/`syslog_class` | System services/logging |
| `dropbear`, `tftpd-hpa`, `chronyd` | init scripts | `disabled` | Not started by init.rc; legacy/disabled |
| `telnetd` | `/etc/init.d/telnetd start` | `popvol_ready` oneshot | `/usr/sbin/telnetd` binary absent → no service |
| `defaultip` | `/etc/rc5.d/S45defaultip` | `popvol_ready` oneshot | IP/network helper |
| `otaserver` | `/etc/rc5.d/S46_otaserver.sh` → `/usr/bin/hrut_otaserver &` | `popvol_ready` oneshot | OTA server helper (not seen running) |
| `usbsel` | `/etc/init.d/usbsel.sh` | `popvol_ready` oneshot | USB role select / triggers `adbd.start` |
| `adbd` | `/etc/init.d/adbd start` | `adbd_class` (property `adbd.start=1`) oneshot | Starts `adbd` and USB gadget |
| `dispinit` | `/etc/init.d/x3dispinit.sh` | `loadko_ready` oneshot | Display panel init; sets `dispinit.ready` |
| `dockerd` | `/etc/init.d/dockerd.sh` | `loadko_ready` oneshot | Checks `/etc/rc5.d/S98dockerd.sh` (absent) |
| `syscfg_late` | `/etc/init.d/syscfg_late.sh` | `loadko_ready` oneshot | CPU governor -> ondemand on x3 boards |
| `appinit` | `/etc/init.d/appinit.sh` | `dispinit_ready` oneshot | Main hardware/app init (critical) |
| `factory_test` | `/etc/rc5.d/S90factest.sh` | `loadko_ready` oneshot | Runs only if `/app/factory_test` marker exists |
| `ramdumpconfig`, `rmnologin` | init scripts | `popvol_ready` oneshot | Misc |
| `start_tty` | `/bin/start_getty 0 ttyS0 vt102` | `hostname_ready`, console | Serial getty |

`/etc/inittab` and `/etc/rc?.d` also exist (SysV style), but live boot uses `/init.rc` (confirmed by `/init.rc` services and process names). Our custom `loona_sshd` hook is appended to `appinit.sh`; the unauthenticated `loona_shell` hook was removed and port `44445` is closed.

## 4. Service configuration quick reference

| Service | Config / files |
|---|---|
| `MII_app` | `/app/MII/1.5.22.MII/1.2.82.MII_app`, `server_host`, `solution_configs/`, `resource/`, `/userdata/MII/config`, `/userdata/configs/settings.ini` |
| `MII_python` | `/app/MII/1.5.22.MII/MII_python/main.py`, `module.py`, `module_define.py`, `net/tcp_client.py`; local TCP `127.0.0.1:9679` |
| `sshd` (ours) | `/etc/ssh/sshd_config_loona_lab`, `/etc/ssh/ssh_host_*`, `/home/root/.ssh/authorized_keys`, `/etc/init.d/loona_sshd` |
| `adbd` | `/etc/init.d/adbd`, `/etc/adbkey.pub`, configfs gadget `/sys/kernel/config/usb_gadget/g1`, functionfs `/dev/usb-ffs/adb` |
| `mdnsd` | `/etc/init.d/mdns`, `/usr/bin/mdnsd` (no dedicated config found; default args) |
| `chronyd` | `/etc/chrony.conf`, `/etc/init.d/chronyd`, `/usr/sbin/ntp_start.sh`, `/userdata/MII/log/wifi/ntp.log` |
| `wifi_daemon` | `/usr/sbin/wifi_daemon.sh`, `/usr/sbin/sta_2.sh`, `/usr/sbin/host.sh`, `/usr/sbin/wifi_check.sh`, `/tmp/wifi.cmd`, `/tmp/wpa_supplicant.conf`, `/userdata/MII/log/wifi/` |
| `jackd`/audio | `/etc/asound.conf`, `/etc/init.d/appinit.sh` (starts jackd/softvol/amixer), `/usr/sbin/loop2jack` |
| `mdnsd`, `bluetoothd` | `/etc/init.d/mdns`, `/usr/sbin/bt_start.sh`, `/etc/bluetooth/main.conf`, `/etc/firmware/bcm43013a0.hcd` |
| logging | `/etc/init.d/log-daemon`, `/etc/init.d/start_logcat`, `/etc/syslog.conf`, `/etc/syslog-startup.conf`, `/etc/logrotate.conf`, `/userdata/MII/log/`, `/userdata/log/` |
| display/camera | `/etc/iar/iar_xj3_mipi320p.json`, `/etc/vio/*`, `/etc/cam/*`, `/app/MII/1.5.22.MII/solution_configs/camera/*`, `display/*`, `streamer/*` |
