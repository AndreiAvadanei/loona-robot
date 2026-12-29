# 08 — Networking, Wi-Fi, DNS, NTP, mDNS, Bluetooth

Evidence: live snapshot `<live-snapshot>`, `/etc/network/interfaces`, `/etc/wpa_supplicant.conf`, `/etc/hostapd.conf`, `/etc/udhcpd.conf`, `/etc/resolv.conf`, `/etc/hosts`, `/etc/host.conf`, `/etc/nsswitch.conf`, `/etc/chrony.conf`, `/usr/sbin/wifi_daemon.sh`, `sta_2.sh`, `host.sh`, `wifi_check.sh`, `ntp_start.sh`, `gate_ping.sh`, `bt_start.sh`, `/etc/init.d/mdns`, `appinit.sh`.

## 1. Live network state (2026-12-25 14:19 local)

| Property | Value |
|---|---|
| Interface | `wlan0` (Wi-Fi station), `lo`, `sit0`, `tunl0` |
| wlan0 IPv4 | `<ROBOT_IP>/24` (broadcast `.255`), DHCP |
| wlan0 MAC | `<ROBOT_MAC>` |
| wlan0 IPv6 | `<ROBOT_IPV6_LL>/64` |
| Gateway / default route | `<GATEWAY_IP>` via `wlan0` (`/proc/net/route`: destination `0.0.0.0`, gateway `<GATEWAY_IP>` hex `0114A8C0`) |
| ARP | `<GATEWAY_IP> -> <GATEWAY_MAC>` |
| Wi-Fi link | `/proc/net/wireless`: quality 4, level -65 dBm, noise -95 dBm; ESSID `<USER_WIFI_SSID>` in live `/var/volatile/tmp/wpa_supplicant.conf` |
| DNS servers | `/etc/resolv.conf` (symlink to `/var/run/resolv.conf`) live: `nameserver <LAN_DNS_IP> # wlan0`, `nameserver 1.1.1.1 # wlan0` (DHCP-provided) |
| Hostname | `loona` (no `/etc/hostname`; set by `hostname.sh`/init) |
| `/etc/hosts` | `127.0.0.1 localhost.localdomain localhost` + `::1localhost ip6-localhost ip6-loopback`, multicast/any entries |
| Name resolution | `/etc/nsswitch.conf`: `hosts: files dns`; `/etc/host.conf`: `order hosts,bind`, `multi on` |
| Listening sockets | see [02-services-and-ports.md](03-services-and-ports.md): MII_app 9676/TCP, 13579, 24680, 49152; UDP 9688/10001; mdnsd 5353/38145/43351; adbd 5555/5037; sshd 2222; chronyd 323 |
| Live counters | `wlan0` RX 4.1 MiB / TX 415.9 MiB at snapshot (heavy local transfer/ssh), 0 errors/drops mostly |

## 2. Interface configuration (`/etc/network/interfaces`)

- `lo`: loopback.
- `wlan0`: `inet dhcp`, `wireless_mode managed`, `wireless_essid any`, `wpa-driver wext`, `wpa-conf /etc/wpa_supplicant.conf`.
- `atml0`: DHCP.
- `eth0`, `eth1`: `inet dhcp` (Ethernet not active on live robot; only wlan0/lo).
- `usb0`: static `192.168.7.2/24`, gateway `192.168.7.1` (USB Ethernet/RNDIS gadget).
- `bnep0`: DHCP (Bluetooth PAN; no live bnep0).
- `networking` init only runs `sysctl -e -p /etc/sysctl.conf`; `ifup -a` is commented out. Actual Wi-Fi setup is done by the vendor `wifi_daemon.sh` / `sta_2.sh` / `host.sh` scripts.

## 3. Wi-Fi station mode

- Two different wpa_supplicant files exist:
  - Static `/etc/wpa_supplicant.conf` (what `/etc/network/interfaces` points to): `ssid="iPhone"`, `key_mgmt=WPA-PSK`, `psk="12345687"`, no `scan_ssid`.
  - Live runtime `/var/volatile/tmp/wpa_supplicant.conf` (passed to the running `wpa_supplicant -c /tmp/wpa_supplicant.conf`): `ssid="<USER_WIFI_SSID>"`, `scan_ssid=1`, `key_mgmt=WPA-PSK`, and a **different** 8-character PSK (redacted; value in dump). Its generator is not a shell script in the dump (likely MII_app/provisioning).
  ```text
  ctrl_interface=/var/run/wpa_supplicant
  update_config=1
  ap_scan=1
  network={
    key_mgmt=WPA-PSK
    ssid="<USER_WIFI_SSID>"
    scan_ssid=1
    psk="<redacted>"
  }
  ```
- Live process: `wpa_supplicant -D nl80211 -i wlan0 -c /tmp/wpa_supplicant.conf -B`; `udhcpc -i wlan0` (DHCP client).
- `wifi_daemon.sh` (running as `/bin/bash /usr/sbin/wifi_daemon.sh`):
  - Polls `/tmp/wifi.cmd` every 0.2s for commands: `sta_start`, `sta_start_45`, `sta_stop`, `ap_start`, `ap_stop`, `scanning`, `check_sta`, `ntp_start`.
  - `sta_start` → `sta_2.sh start`; `sta_start_45` → `sta_2.sh start 45`; `ap_start` → `host.sh`; `ap_stop` → kills `hostapd`/`udhcpd`; `scanning` → `iwlist wlan0 scanning` writes `/tmp/scan_ret/wifi_scanning_result.ini`; `check_sta` → `check_sta_status.sh`; `ntp_start` → `ntp_start.sh`.
  - Also records UTC RTC to `/userdata/configs/rtc_record.ini`, rotates logs every 18000 iterations, checks thermal trip point.
- `sta_2.sh`: kills old Wi-Fi daemons, `ifconfig wlan0 down/up`, brings up `wlan0 0.0.0.0`, runs `wpa_supplicant`, polls `wpa_cli status` for `state=COMPLETED` (25s timeout), then `udhcpc -i wlan0` (20s timeout), writes `/tmp/wifi_connect_state` (`begin`/`connected`/`ok`/`failed`); after DHCP sleeps 12s and sets `wl PM 0` (disable power save).
- `wifi_check.sh`: if `wlan0` missing, tries `rmmod bcmdhd`/`modprobe bcmdhd` with `/tmp/mmc_rescan.ini`; logs `/userdata/configs/wifi_module_fault.log`, fault flag `/userdata/configs/wifi_module_fault.ini`; commented reboot.
- Wi-Fi logs: `/userdata/MII/log/wifi/` (`wifi_daemon.log`, `sta_2.log`, `ntp.log`, `gate_ping.log`, `bt_start.log`).

## 4. Wi-Fi AP/hotspot provisioning mode

- `host.sh` stops station daemons, `ifconfig wlan0 down/up`, starts `/usr/sbin/hostapd /tmp/hostapd.conf -B`, sets `wlan0 192.168.14.1/24`, starts `udhcpd -fS /etc/udhcpd.conf &`.
- `/etc/hostapd.conf` (mode `0755`): `interface=wlan0`, `driver=nl80211`, `ssid=MibaoHot`, `channel=36`, `ieee80211n=1`, `hw_mode=a`, `ignore_broadcast_ssid=0`, `wpa=0`, `rsn_pairwise=CCMP`, `wpa_passphrase=12345687`. `host.sh` launches `/tmp/hostapd.conf` (runtime copy present at `/var/volatile/tmp/hostapd.conf`). With `wpa=0`, AP is open; passphrase is present for optional WPA config.
- `/etc/udhcpd.conf`: DHCP pool `192.168.14.20`–`192.168.14.254`, interface `wlan0`, subnet `255.255.255.0`, router `192.168.14.1`, wins `192.168.1.8`, domain `local`, lease `864000` seconds.
- Default AP IP in app/firmware: `192.168.14.1` (phone provisioning connects to robot on TCP 9677; see app docs).

## 5. DNS

- `/etc/resolv.conf` is symlink to `/var/run/resolv.conf` (initially `/etc/configs/resolv.conf` is empty 0-byte template). `udhcpc` updates live `/etc/resolv.conf` with nameservers; live values `<LAN_DNS_IP>`, `1.1.1.1` (both tagged `# wlan0`).
- `/etc/hosts` static localhost + IPv6 entries; `/etc/host.conf`, `/etc/nsswitch.conf`.
- `/etc/netconfig` (TI-RPC transport table) and `/etc/services`/`protocols` standard.
- `/etc/gai.conf`? not present.

## 6. Time / NTP

- `/etc/chrony.conf`: drift `/var/lib/chrony/drift`, logs `/var/log/chrony`, servers `time.cloudflare.com`, `time.google.com`, pools `0.pool.ntp.org`, `1.pool.ntp.org` (iburst, minpoll 4, maxpoll 6), `initstepslew 1`, `makestep 1 3`, `rtcsync`.
- Live `/usr/sbin/chronyd` running; UDP 323 loopback control socket. The `init.rc` chronyd service is `disabled`, but `/userdata/MII/log/wifi/ntp.log` contains repeated `ntp_start.sh` runs that log `chronyd &` (last at 2026-12-25 14:10:52); `ntp_start.sh` starts chronyd, waits for `chronyc tracking` stratum 1–5 or RTC jump, touches `/tmp/time_synced.ini`, signals `udhcpc`, and runs logrotate.
- `set_date.sh` uses `/userdata/configs/rtc_record.ini` to restore RTC time; `read_iot_pem.sh` can set time from `/app/MII/iot.cert.pem` cert notBefore if present (file absent in dump).
- `/etc/init.d/chronyd` exists; `/etc/rc2.d/S20chronyd`, `/etc/rc3.d/S20chronyd`, `/etc/rc4.d/S20chronyd`, and `/etc/rc5.d/S20chronyd` symlink to it (legacy SysV links; not used by `/init.rc`).

## 7. mDNS

- `/usr/bin/mdnsd` (Apple/Darwin mDNSResponder derivative) started directly in `appinit.sh` (`/usr/bin/mdnsd &`) and by `/etc/init.d/mdns`.
- Live sockets: UDP 5353 IPv4+IPv6, 38145, 43351; PID `1821`.
- No `/etc/mdnsd.conf` or `/etc/avahi` directory found; it runs with defaults.
- Phone app discovery expects mDNS `_MII._tcp.local` with TXT `did=SHA256(SN)` (from app analysis). From the routed test VM, mDNS did not discover the robot; advertisement behavior on the same L2 segment is unverified. UDP multicast discovery in the app uses `239.168.1.16:9688` (`888` request / `889` response); robot MII_app binds UDP `0.0.0.0:9688` (live observed).

## 8. Bluetooth

- Started by `/usr/sbin/bt_start.sh` (invoked from `appinit.sh`): starts `dbus-daemon --system`, `/usr/libexec/bluetooth/bluetoothd -d -n -E &`, and `brcm_patchram_plus --enable_hci --no2bytes --tosleep 200000 --baudrate 921600 --patchram /etc/firmware/bcm43013a0.hcd /dev/ttyS1 &`.
- Live processes: `bluetoothd`, `brcm_patchram_plus`; `dbus-daemon --system`.
- `/etc/bluetooth/main.conf`, `input.conf`, `network.conf`; `bnep0` network interface configured for DHCP in `/etc/network/interfaces`.
- `/etc/init.d/bluetooth` is legacy SysV init (not in `/init.rc` service list; `bt_start.sh` does the work).

## 9. Cloud / server hostnames

- `/app/MII/1.5.22.MII/server_host` and `update_server_host`: `euloona.keyirobot.cn` (EU region).
- `/userdata/MII/config/openaikey` proxy: `https://euloona.keyirobot.cn:8500`, model `gpt-5-mini`, organization `<REDACTED_VENDOR_OPENAI_ORG>`.
- `/userdata/MII/config/lex-region`: `eu-central-1`; locale `en_US`; country `RO`.
- `/etc/chrony.conf` external NTP servers; cloud APIs are also used by app `/api/v1/...` (not in firmware; see docs 09).
- Detailed outbound endpoint/initiator analysis (persistent 5050, temporary 8001/8500/443/10088, OTA CDN, weather, JD/factory/legacy `.cn` hosts, NTP peers) is in [13-outbound-connections.md](11-outbound-connections.md).

## 10. Ports / firewall / packet handling notes

- No `iptables`/`nft` binary found in `/usr/sbin`/`/bin` listing (no local firewall observed); network exposure is via services binding `0.0.0.0` (includes sshd 2222, adbd 5555, MII_app 9676/13579/24680, mdnsd, etc.).
- `sysctl.conf` applied at boot; inspect values if hardening needed.
- `adbd` is configured via `/etc/init.d/adbd` USB gadget; live adbd listens TCP 5555 on all interfaces (ADB over network) and 5037 loopback.
- `wifi_daemon.sh` `sta_2.sh` closes power save (`wl PM 0`) after connect; no VPN/tunnel config seen (`tunl0`/`sit0` standard kernel defaults, inactive).
