# 13 — Outbound Connections (Robot → External Networks)

**Scope:** public/Internet-bound connections initiated by the robot. Local/LAN/loopback traffic (USB/ADB, app↔robot LAN, SSH from our workstation, mDNS multicast, Wi-Fi AP/DHCP, local 9679) is excluded unless it directly identifies an external destination.

**Methods:** static scan of local dump configs/scripts/logs (`raw/outbound_local_scan.txt`, `raw/outbound_log_context.txt`); live `/proc/net/{tcp,tcp6,udp,udp6}` snapshots and 75 s sampling with inode→PID mapping (`raw/live_outbound_procnet.txt`, `raw/live_net_details.txt`, `raw/live_outbound_sample.txt`, `raw/live_persistent_recheck.txt`); recent live log endpoint extraction (`raw/live_endpoint_tail.txt`, `raw/live_endpoint_tail2.txt`); 40 s tcpdump outside LAN/SSH (`raw/live_tcpdump_40s.txt`); chrony peer logs (`raw/live_net_tools.txt`).

**No binary reverse engineering was used.** All HTTP/HTTPS payloads are encrypted/not decrypted; endpoint names come from MII_app logs and configs.

## 1. Summary

| Class | Destination | Port / protocol | Initiator | Behavior |
|---|---|---|---|---|
| **Persistent/long-lived** | `euloona.keyirobot.cn` → `18.156.21.8` | TCP **5050** (TLS/encrypted) | `1.2.82.MII_app` (PID 1929) | Continuously ESTABLISHED across 75 s sampling and later recheck; same local port `38910`/inode `8323`. Exact protocol/purpose not logged; likely robot-cloud persistent channel. |
| **Recurring/temporary** | `euloona.keyirobot.cn` | HTTPS **8001** | `1.2.82.MII_app` | Recurring API requests; live connection held ~12 s then FIN_WAIT2; new connection created periodically. |
| **Recurring/temporary** | `euloona.keyirobot.cn` | HTTPS **8500** | `1.2.82.MII_app` | Wi-Fi/connectivity check `/ping`; OpenAI/GPT + Microsoft key requests via `openaikey` proxy. |
| **Occasional/temporary** | `euloona.keyirobot.cn` | HTTPS **10088** | `1.2.82.MII_app` | `/api/v2/loona/wakeauth` (voice/wake authorization). |
| **Recurring/temporary** | `euloona.keyirobot.cn` | HTTPS **443** `/api/v1/...` | `1.2.82.MII_app` | Robot/user state, novice task, guide/paired status, SSID update, voice log, medal/NPS etc. |
| **Recurring/temporary** | `loonaotacdn.keyirobot.cn` | HTTPS 443 | `1.2.82.MII_app` | OTA/update checks and asset downloads (image/program/material/MCU/powermcu/th1520). |
| **Recurring/temporary** | `api.weatherapi.com` | HTTPS 443 | `1.2.82.MII_app` | Weather current/forecast queries using a hardcoded API key in URL (secret; redacted here). |
| **Recurring/periodic** | NTP servers (`time.cloudflare.com`, `time.google.com`, `0/1.pool.ntp.org` and resolved peers) | UDP **123** | `/usr/sbin/chronyd` | Continuous NTP synchronization/measurements; peer IPs in chrony logs. |
| **Transient/one-shot** | `joyinside.jd.com` | HTTPS 443 `/device/register` | `1.2.82.MII_app` | JD JoyInside device registration attempt at startup/provisioning; failed `400 unauthorized` on current boot. |
| **Transient/factory-only** | `factory.loonaai.com` | HTTPS 443 `/loona/report` | `1.2.82.MII_app` | Factory/device-info report; one log entry on 2026-12-23, not observed in current boot/live sockets. |
| **Legacy/China fallback** | `bjloona.keyirobot.cn` | HTTPS **8001** | `1.2.82.MII_app` | Present in older logs (pre-time-sync boot); DNS resolution failed; no current traffic observed. |
| **Generated URL / likely phone-side** | `loonaqrcode.keyirobot.cn` | HTTPS URL in log | `1.2.82.MII_app` (URL string only) | QR provisioning URL for Wi-Fi (`?ssid=...&sn=...&ip=192.168.14.1`); no robot socket/DNS request observed in logs or live capture. Likely encoded into QR for the phone/app. |
| **Indirect only** | `api.openai.com` | HTTPS target behind proxy | `1.2.82.MII_app` | Logs show `X-target https://api.openai.com/...` followed immediately by `Proxy https://euloona.keyirobot.cn:8500`; actual outbound destination is the proxy on 8500, not direct OpenAI. |

## 2. Live socket evidence

### 2026-12-25 ~14:34–14:37 local

- `/proc/net/tcp` outbound entries to public IP `18.156.21.8` (reverse of `08159C12`) = `euloona.keyirobot.cn` (local DNS resolution confirmed `18.156.21.8`):
  - `<ROBOT_IP>:38910 -> 18.156.21.8:5050` **ESTABLISHED**, inode `8323`, mapped to `/proc/1929` → `./1.2.82.MII_app`.
  - `<ROBOT_IP>:35650` / `35652` → `18.156.21.8:8001`: ESTABLISHED for ~12 s, then FIN_WAIT2 (no inode/process listed in FIN_WAIT2), repeatedly replaced by a new local port; process during ESTABLISHED = `1.2.82.MII_app` (PID 1929).
- 75 s sampler (14:35:08–14:36:22, 2 s interval):
  - 38 samples showed `tcp <ROBOT_IP>:38910 -> 18.156.21.8:5050 ESTABLISHED proc=1929:./1.2.82.MII_app`.
  - `8001`: 6 samples ESTABLISHED on local port 35650, 30 samples FIN_WAIT2 on 35650, then new ESTABLISHED on 35652 at 14:36:22 — all `MII_app`.
- Recheck at 14:37:41: `38910 -> 18.156.21.8:5050` still ESTABLISHED, inode 8323 still `MII_app`; `35652 -> 18.156.21.8:8001` now FIN_WAIT2.
- No other public TCP connections owned by another process were observed during sampling; UDP socket table showed only listeners (mdnsd/chronyd/MII_app), no connected public UDP sockets (NTP is unconnected UDP and visible in chrony logs).
- 40 s tcpdump outside LAN/SSH: only link-local IPv6 mDNS/ICMPv6 multicast (neighbor discovery/mDNS); no additional public flow happened to cross during that window.

### Process attribution

- All application-level external HTTP/HTTPS/5050/8001/8500/10088 connections observed are initiated by **`/app/MII/1.5.22.MII/1.2.82.MII_app`** (PID 1929). Logs show embedded HTTP client messages `HttpsRequest::request`, `curl_easy_perform`, `WifiConnectMonitor`, `post请求`, `get请求`, and `X-target/Proxy`.
- **`chronyd`** (/usr/sbin/chronyd, PID 3113, started by `ntp_start.sh` via Wi-Fi commands/legacy) initiates NTP UDP 123.
- DNS resolution is performed by the libc resolver for MII_app/chrony using `/etc/resolv.conf` (`<LAN_DNS_IP>` LAN resolver and `1.1.1.1`); DNS queries themselves leave the robot to those resolvers.
- No evidence of `hrut_otaserver`, `adbd`, `ssh`, `wpa_supplicant`, `wifi_daemon`, `mdnsd`, or other processes initiating external connections; `adbd`/`sshd` are inbound listeners; `mdnsd` is local link-local multicast.

## 3. Destination details

### 3.1 `euloona.keyirobot.cn` (EU main cloud; resolves to `18.156.21.8`)

Observed in config `/app/MII/1.5.22.MII/server_host` and `update_server_host`, and in current MII_app log (499 mentions in `MII_app.log`, 2026-12-25 09:22–14:12; also older logs).

**Port 5050 (persistent):**
- Long-lived TCP socket from `MII_app`; not mentioned in logs/configs, so protocol/purpose cannot be confirmed from text files (TLS/encrypted likely). Could be vendor push/control/stream channel for multi-function robot. Treat as **permanent while app runs**; reconnects if dropped.

**Port 8001 (HTTPS, temporary/periodic API calls):**
Endpoints seen in logs:
- `/loona/login`
- `/ping`
- `/datapoint/loona`
- `/datapoint/loonacount`
- `/check/loona`
- `/switch/hellollona`
- `/snapshot/need`
- `/tools/ip2region`
- `/v2/key/gpt`
- `/v2/key/microsoft`
- `/aiJoyinside/key`
- `/inference/stt`

Observed current-log frequency: 365 mentions between 09:22:44 and 14:12:17, including boot-time fan-out, periodic state/login/datapoint calls and event-triggered calls; live socket held ~12 s then FIN_WAIT2; new connection later.

**Port 8500 (HTTPS proxy/AI gateway):**
- Config `/userdata/MII/config/openaikey`: `"proxy": "https://euloona.keyirobot.cn:8500"`, model `gpt-5-mini`.
- Logs: `WifiConnectMonitor test https://euloona.keyirobot.cn:8500/ping`, `WifiConnectMonitor find usable proxy https://euloona.keyirobot.cn:8500`, GPT/OpenAI target lines with `Proxy https://euloona.keyirobot.cn:8500`.
- Current log 39 mentions 09:23:50–14:10:24; periodic connectivity checks + on-demand GPT chat/image calls. OpenAI is not contacted directly.

**Port 10088 (HTTPS, wake auth):**
- `/api/v2/loona/wakeauth`; 6 mentions in current log 09:23:54–10:03:29; occasional wake/voice authorization call.

**Port 443 (`/api/v1/...`):**
Observed endpoints:
- `/api/v1/robotinfo/guideinfo`
- `/api/v1/robotinfo/ispaired`
- `/api/v1/robot/updssid`
- `/api/v1/robot/robotSetVoiceLanguage`
- `/api/v1/robotupdate/updtime`
- `/api/v1/novicetask/updnovicetask`
- `/api/v1/novicetask/updnovicetaskV2`
- `/api/v1/robotnps/updrobotnps`
- `/api/v1/robotnps/updue`
- `/api/v1/user/binddata`
- `/api/v1/videoverify/routelexjs`
- `/api/v1/medal/unlockMedal`
- `/api/v1/Loonavoicelog/voiceLog`
- `/api/v1/gptcrtimg/updgptimg`
- (older log also `/api/v1/...` variants as seen in log list)

Current log 49 mentions 09:23:48–14:10:28; periodic/boot state sync.

### 3.2 `loonaotacdn.keyirobot.cn` (OTA CDN, .cn)

- Endpoints seen in logs (current + older):
  - `/robot/image/1.0.64.MII.image.zip`, `/robot/image/1.0.72.MII.image.zip`
  - `/robot/program/1.2.53.MII/...`, `/robot/program/1.2.82.MII/1.2.53_TO_1.2.82/1.2.82.MII.program.zip`, `/robot/program/1.2.82.MII/1.2.81_TO_1.2.82/1.2.82.MII.program.zip`
  - `/robot/material/1.2.51.MII/...`, `1.2.70.MII/...`
  - `/robot/mcu/1.1.96.MII.mcu.zip`, `1.1.98.MII.mcu.zip`
  - `/robot/powermcu/1.0.16.MII.powermcu.zip`
  - `/robot/th1520/1.1.26.MII.th1520.zip`
- Current log: 14 mentions 09:23:46–14:10:20, correlated with `检查更新结果` (update check); result said local `1.5.22.MII`, remote `1.5.22.MII`, `不需要更新` (no update needed). Temporary/periodic GET/HEAD/download; initiated by MII_app.

### 3.3 `api.weatherapi.com` (weather, not .cn)

- Endpoints: `/v1/current.json?q=auto:ip&key=<redacted>` and `/v1/forecast.json?key=<redacted>&q=<lat,lon>&lang=en`.
- Hardcoded API key appears in URL in MII_app logs (redacted; sensitive).
- Current log: 12 mentions 09:23:58–14:10:24; older log 15 mentions across 2025-09-22, 2026-12-23, 2026-12-25. Temporary weather lookups (current IP location + forecast).
- The public IP `185.111.111.159` seen once in older log is **not a separate service**: it is the resolved IP recorded in a 2025-09-22 `请求诊断` line for `api.weatherapi.com` (`解析IP:185.111.111.159`).

### 3.4 `joyinside.jd.com` (JD JoyInside, .com)

- Endpoint: `POST https://joyinside.jd.com/device/register`.
- Current log: 2 mentions 09:39:38–09:39:40; failed `400 unauthorized`, log `regeditJoyinsideDevice 创建设备失败`; older log 20 mentions on 2026-12-23 and 2026-12-25.
- Transient registration attempt on startup/provisioning; initiated by MII_app. Related key fetch is `euloona.keyirobot.cn:8001/aiJoyinside/key` (not a connection to JD for key).

### 3.5 `factory.loonaai.com` (factory report, .com)

- Endpoint: `POST https://factory.loonaai.com/loona/report` with `send_device_info_to_server` context.
- One older-log entry at `2026-12-23 03:07:29 -06:00`; not in current log/live sockets. Transient/factory-provisioning report; initiated by MII_app if factory mode/config applies.

### 3.6 `bjloona.keyirobot.cn:8001` (legacy China server, .cn)

- Older log only: 246 mentions, all around `1969-12-31 18:00–18:06` (pre-NTP boot); endpoints `/datapoint/loona`, `/loona/login`.
- Errors: `Could not resolve host: bjloona.keyirobot.cn`; no current DNS/socket traffic. Legacy/fallback China Mainland API host baked into app logic; not active in current EU configuration.

### 3.7 `loonaqrcode.keyirobot.cn` (QR provisioning URL, .cn)

- Older log: 10 mentions generating `https://loonaqrcode.keyirobot.cn/web/index/qrcode/wifi?ssid=Loona-<SN_SUFFIX>&sn=<SN>&ip=192.168.14.1` for AP/provisioning QR display.
- No robot DNS/socket request to this host observed; likely only encoded as QR content for the phone/app. Mark as **possible .cn URL, not confirmed robot outbound**.

### 3.8 NTP (chronyd)

- Config `/etc/chrony.conf`: `time.cloudflare.com`, `time.google.com`, pool `0.pool.ntp.org`, pool `1.pool.ntp.org` (iburst minpoll 4 maxpoll 6; initstepslew 1; makestep 1 3; rtcsync).
- Chrony logs show actual peers (IPv4): `162.159.200.1`, `162.159.200.123`, `216.239.35.4`, `216.239.35.12`, `<NTP_PEER_5>`, `<NTP_PEER_6>`, `<NTP_PEER_7>`, `<NTP_PEER_1>`, `<NTP_PEER_2>`, `<NTP_PEER_3>`, `<NTP_PEER_4>`. (`0.0.0.0` in log is a format/placeholder, not a destination.)
- Initiator: `chronyd` (PID 3113); periodic permanent NTP polling while daemon runs; UDP 123.

### 3.9 DNS resolver

- `/etc/resolv.conf` live: `nameserver <LAN_DNS_IP>` (LAN) and `nameserver 1.1.1.1` (public) from DHCP.
- DNS queries to these resolvers are issued by robot processes needing domain resolution (MII_app, chronyd, etc.); `<LAN_DNS_IP>` is local and outside scope; `1.1.1.1` is public UDP/TCP 53. No explicit DNS server config found in firmware other than DHCP-provided resolv.conf.

## 4. Permanent vs temporary classification

- **Permanent while running:** `MII_app` TCP 5050 → `euloona.keyirobot.cn` (18.156.21.8). Same socket/inode/process across 75 s and 2+ min rechecks; likely established at startup and kept alive.
- **Periodic/temporary application connections:**
  - `euloona.keyirobot.cn` HTTPS 8001 (repeated API calls, new TCP connections; observed ~12 s hold + FIN_WAIT2),
  - `euloona.keyirobot.cn` HTTPS 8500 (proxy ping/GPT),
  - `euloona.keyirobot.cn` HTTPS 443 `/api/v1/...` (state/task/guide),
  - `euloona.keyirobot.cn` HTTPS 10088 (wakeauth, occasional),
  - `loonaotacdn.keyirobot.cn` HTTPS 443 (OTA checks/downloads),
  - `api.weatherapi.com` HTTPS 443 (weather),
  - `joyinside.jd.com` HTTPS 443 (registration attempt; transient/failed).
- **One-shot/legacy:** `factory.loonaai.com` report (older boot), `bjloona.keyirobot.cn` (failed legacy fallback), `loonaqrcode.keyirobot.cn` (generated URL only).
- **Independent daemon:** `chronyd` UDP 123 NTP to listed peers — continuous/periodic for time sync.
- **No direct OpenAI connection:** `api.openai.com` is target behind proxy `euloona.keyirobot.cn:8500`.

## 5. Limits / follow-ups

- Not reverse engineered: TCP 5050 payload/protocol, exact reconnect/keepalive timing, certificate pinning/verification, and whether any domain uses DoH/HTTPS-over-443 alternate paths.
- Logs contain older boots/dates (1969/2022/2023/2025 due RTC before NTP and rotated logs); older `bjloona`/`factory`/`qrcode` behavior may correspond to earlier firmware versions/regions.
- Some endpoints are only known from log strings; live observation confirms only 5050/8001 on `18.156.21.8` during the sampled window. Subsequent OTA/weather/wake calls were not all caught live.
- No packet payload decryption; TLS/HTTPS content not inspected.
- Raw API key/secret values appear in original logs/configs; redacted from this document. Keep `firmware/` and `system/` private.
