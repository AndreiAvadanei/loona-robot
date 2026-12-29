# 08 — Local Network Scanning and Discovery (Verified Only)

**Evidence labels:** `VERIFIED-STRING` = exact string/symbol in `1.2.82.MII_app`; `VERIFIED-CODE` = decompiled code; `VERIFIED-SCRIPT` = local dumped script; `VERIFIED-LOG` = exact dumped log line; `NOT VERIFIED` = not established.

## 1. Wi-Fi AP scanning (VERIFIED-SCRIPT + VERIFIED-STRING)

- Dumped script `system/rootfs/usr/sbin/wifi_daemon.sh` lines 111–126 implements command `scanning`:
  - line 113: `ifconfig wlan0 up`
  - line 114: `mkdir -p /tmp/scan_ret/`
  - line 115: `result_file=/tmp/scan_ret/wifi_scanning_result.ini`
  - line 121: `file=/tmp/scan_ret/scanning_ret$time`
  - line 122: `iwlist wlan0 scanning > $file`
  - line 123: `cp $file $result_file`
  - line 124: `echo done > /tmp/wifi.cmd`
- `1.2.82.MII_app` strings include (addresses from `raw/strings_rodata.txt`):
  - `0x12275a0`: `iwlist wlan0 scanning`
  - `0x12275b8`: `ESSID:"`
  - `0x1227678`: `echo ap_start > /tmp/wifi.cmd`
  - `0x123b040`: `/tmp/scan_ret/wifi_scanning_result.ini`
  - `0x123b068`: `scanning`
  - `0x123b138`: `Interface doesn't support scanning`
  - `0x123b210`–`0x123b440`: `return_result_scanning` log strings including `return_result_scanning SSID : {}` and `new_ssid : {}`
  - `0x12276b0`: `https://loonaqrcode.keyirobot.cn/web/index/qrcode/wifi?`
- `system/rootfs/usr/sbin/host.sh` starts AP mode with `hostapd /tmp/hostapd.conf -B`, configures `wlan0 192.168.14.1 netmask 255.255.255.0`, and starts `udhcpd -fS /etc/udhcpd.conf`.
- `hostapd.conf` / `wpa_supplicant.conf` / `var/tmp/hostapd.conf` in the dump contain `12345687` (AP credential material; values not repeated here).
- **VERIFIED-CODE** (`raw/decompiled/verified/{wifi,network}/functions/`):
  - `ControllerDistributeNetwork::return_result_scanning` (`0xdad370.c`) calls `UniversalUtils::system` with literal `iwlist wlan0 scanning` (line 38) and parses output strings (`0x13275b8`/`0x134a148`).
  - `WifiConnectMonitor::return_result_scanning` (`0xe9b790.c`) references `/tmp/scan_ret/wifi_scanning_result.ini` and writes command `scanning` through `FileUtils::write_file` to the command-file field at `param_1+0x70`, then logs `return_result_scanning SSID : {}` / `new_ssid : {}`; `return_result_scanning_tnd` (`0xe9b050.c`) references the same result file and `scanning` command.
  - `ControllerDistributeNetwork::start_distribution` (`0xdb1210.c`) calls `WifiConnectMonitor::wifi_check`, `start_wificheck_thread`, `stop_wificheck_thread`, and `UniversalUtils::system`.
  - `ControllerDistributeNetwork::create_qrecode` (`0xdafd00.c`) references `https://loonaqrcode.keyirobot.cn/web/index/qrcode/wifi?`.
- **What is verified:** Wi-Fi SSID scanning is implemented by the dumped script command `scanning`, by `ControllerDistributeNetwork::return_result_scanning` (`iwlist wlan0 scanning`), and by `WifiConnectMonitor::return_result_scanning`; AP setup is in `host.sh`. The exact app-side trigger path from a specific TCP command to `scanning` was not fully decompiled in this pass (see `TcpDistributeNetwork` handler in `04-tcp-command-protocol.md`).

### Verified controller mode IDs

`raw/controller_modes_sorted.txt`: `14000 ControllerDistributeNetwork`, `22000 ControllerAPPOrder` (VERIFIED-FILE).

## 2. Reachability checks / pings (VERIFIED-STRING + VERIFIED-SCRIPT)

- `WifiConnectMonitor` method/string evidence in `1.2.82.MII_app`: strings include `wifi check`, `iwconfig wlan0 | grep -E 'ESSID|Link Quality' ...`, `wl ssid`, `ping -c 1 -W 2`, `ping_url`, `/ping`, `/tmp/wifi_connect_state`, `/usr/sbin/wifi_check.sh`, `send_device_info_to_server`, `send_wificonf_to_server`, `m_need_up_tcp_server`, `m_need_send_ssid_to_server`, `m_need_chk_update`.
- **VERIFIED-CODE**: `WifiConnectMonitor::send_wificonf_to_server` (`0xea45b0.c`) uses `WorkDirUtils::get_https_host_abi_cxx11_` + `/api/v1/robot/updssid` (line 80), `HttpsAppRequest`, `get_cur_ssid`, `UniversalUtils::get_ip_address`, and `TcpAuth::get_bind_id`; `request_server_step` (`0xdb4a80.c`) uses host + `/api/v1/user/binddata` (disassembly `0xcb4b24`/`0xcb4b2c`), `HttpsAppRequest`, `TcpAuth::bind/clear_bind`, `LangManager`, and `VersionType`; `get_gpt_conf` (`0xea2f20.c`) uses host + `/v2/key/gpt`; `get_azure_conf` (`0xea3d00.c`) uses host + `/v2/key/microsoft`; `request_loona_guide_process` (`0xea5250.c`) uses host + `/api/v1/robotinfo/guideinfo`; `request_loona_bind_cfg` (`0xea5a50.c`) uses host + `/api/v1/robotinfo/ispaired`; `ping_server` (`0xea6220.c`) uses host + `/ping`; `get_loona_city_weather` (`0xea7c90.c`) uses host + `/tools/ip2region`.
- Dumped `/usr/sbin/gate_ping.sh` line 71 runs `ping -c 2 -q $gateip`; line 74 writes `ok` to `/tmp/gate_ping_result.ini`.
- Dumped `/usr/sbin/ntp_start.sh` starts `chronyd` according to firmware audit (`firmware/03-startup-scripts.md`); `/etc/chrony.conf` lists NTP servers.
- Log evidence: `MII_app.log` repeatedly contains `HttpsRequest::request`/`ping服务器成功` and `WifiConnectMonitor find usable proxy https://euloona.keyirobot.cn:8500` (for example lines 1446, 25411).

## 3. LAN discovery / presence (VERIFIED-STRING/CODE, prior live evidence cited)

| Mechanism | Verified evidence | NOTES |
|---|---|---|
| `HelloService` | symbols `HelloService::*`; string `239.168.1.16` at `0x1244ae8`; `HelloService replyMessage type:`, `HelloService t_did:`, `HelloService sockfd:`; live/app docs document UDP multicast `239.168.1.16:9688`, type 888/889 | Exact port/type numbers come from prior live/app documentation (`mii_app_re/docs/README.md`, `firmware/08-networking-dns.md`), not from a fresh decompile in this pass |
| `BroadcastNetwork` | symbols `BroadcastNetwork::*`; strings `BroadcastNetwork service started`, `Broadcast address: {}`, `Broadcast Received message from {}`, `Broadcast message sent: {}`, `Failed to create UDP socket`, `Failed to enable broadcast on socket`; prior docs/live port UDP 10001 | `BroadcastNetwork` sends/receives broadcast presence messages; exact port from prior evidence |
| Zyre | symbols `ZyreServer::start/stop/on_peer_enter/on_peer_exit/on_peer_whisper/on_peer_shout/on_bind_update`, `ZyreClient::*`, `ZyreOnlineManager::*`; strings `ZyreServer::on_peer_enter. uuid:{} name:{} address:{} headers:` and `on_peer_exit. uuid:{} name:{}`; `libzyre`/`libczmq` | Peer discovery/communication through Zyre; exact Zyre ports not in app strings and were not verified here |
| mDNS | `/etc/init.d/appinit.sh:88` runs `/usr/bin/mdnsd &`; dumped/ live `mdnsd` process; prior firmware docs list UDP 5353 and local sockets | Exact advertisement records were not captured in this pass |
| `ControllerDistributeNetwork` | strings include `ControllerDistributeNetwork::thread_start m_zyre_server->stop`, `m_bot_client->stop`, `m_net_monitor->stop`, `m_tcp_server->stop_thread`, `m_hello_server->stop`, `12345687`, `WiFi`, `connect_wifi`, `pw_err`, `ap_ssid`; **VERIFIED-CODE** (`network/functions/`): `return_result_scanning` runs `UniversalUtils::system("iwlist wlan0 scanning")`; `start_distribution` calls `WifiConnectMonitor::wifi_check`, `start_wificheck_thread`, `stop_wificheck_thread`; `request_server_step` posts host + `/api/v1/user/binddata` via `HttpsAppRequest`; `thread_start` exists in decompiled output with LAN-service stop strings | Provisioning/scanning/server-step behavior verified in decompiled functions; exact app TCP command → controller switch is in `TcpDistributeNetwork` handler (`raw/decompiled/process_msg/functions/0x...`), not re-traced here |
| `BroadcastNetwork` | **VERIFIED-CODE** (`network/functions/`): `send_broadcast_msg` (`0xf0c2f0.c`) calls `sendto`; `receive_callback` (`0xf0aeb0.c`) calls `recvfrom` and creates an `InnerEvent`; `get_broadcast_address` (`0xf0a7b0.c`) uses `getifaddrs`; prior live/docs port `10001` | LAN broadcast presence; exact port/socket setup is in constructor/start functions and prior live evidence |
| `WifiConnectMonitor` | **VERIFIED-CODE** (`wifi/functions/`): scanning/config/ping endpoints listed in §2; `send_wificonf_to_server` posts `/api/v1/robot/updssid`; `request_server_step` in network controller posts `/api/v1/user/binddata`; `get_gpt_conf`/`get_azure_conf`/`guideinfo`/`ispaired`/`ping`/`ip2region` paths verified in decompiled strings | Provisioning/connectivity/cloud config |

## 4. Port/IP scanning assessment (VERIFIED by inspection, with scope limit)

- Static inspection of `1.2.82.MII_app` strings and demangled symbols found no strings/classes for `nmap`, `masscan`, `arp-scan`, `netdiscover`, raw SYN scanning, or subnet-sweep logic.
- The only SSID/network enumeration string observed is `iwlist wlan0 scanning` (Wi-Fi scan) and ping helpers above. No TCP/UDP port scan loop was found in inspected strings/symbols.
- `/usr/bin/discoverNatBehavior` exists in the firmware dump as a separate binary, but `grep` over `1.2.82.MII_app` `strings_rodata.txt` and `dynsym_all_demangled.txt` found **no** `discoverNatBehavior` reference in this binary. Whether another script invokes it was not verified here.
- **NOT VERIFIED:** exhaustive dynamic packet capture of every LAN operation, exact trigger conditions for `HelloService`/`BroadcastNetwork`/Zyre messages, and any external binary behavior.
