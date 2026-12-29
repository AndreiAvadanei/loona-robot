# 02 — Discovery and Provisioning

## 1. Cloud Server Selection (Before Robot Discovery)

The app's active cloud environment determines the `host` value it will send to the robot during provisioning and authentication.

### 1.1 Endpoint

- `POST /api/v1/Appindex/getServerListV2` (`ApiHelper.GETSERVERLIST`)
- Called by `ApiHelper.postGetServerList()`.

### 1.2 Response model: `ServerConfig`

| Field | Type | Mapping in `ApiUrl.setServerConfig()` |
|---|---|---|
| `id` | int | — |
| `area` | string | — |
| `server_name` | string | active API base URL (`NEW_BASE_URL`) |
| `user_region` | string | stored as `userRegion` / debug region |
| `web_server` | string | active web base URL (`NEW_BASE_WEB_URL`) |
| `cos_server` | string | active file/COS base URL (`NEW_BASE_FILE_URL`) |
| `cos_region` | string | OSS region (`TX_OSS_REGION`) |
| `buket_name` (spelling as in code) | string | OSS bucket name (`TX_OSS_BUCKETNAME`) |

`ApiUrl.setServerConfig()` also maps known debug `server_name` values to debug regions:

| `server_name` | Stored region |
|---|---|
| `https://mibaoliu.coolphper.com` | `liujian_region` |
| `https://mibaowang.coolphper.com` | `laowang_region` |
| `https://tsloona.keyirobot.cn` | `test_region` |
| `https://mibao.coolphper.com` | `ceshizong_region` |
| `https://meiguoloonatest.keyirobot.cn` | `us_test_region` |
| any other | `user_region` from response |

### 1.3 Hardcoded regional hosts (`ApiUrl`)

| Constant | Value |
|---|---|
| `RELEASE_CN_URL` | `https://bjloona.keyirobot.cn` |
| `RELEASE_EU_URL` | `https://euloona.keyirobot.cn` |
| `RELEASE_JP_URL` | `https://jploona.keyirobot.cn` |
| `RELEASE_US_URL` | `https://usloona.keyirobot.cn` |
| `AOZHOU` | `https://auloona.keyirobot.cn` |
| `LOONNA_WEB` | `https://loonaweb.keyirobot.cn` |
| `TEST_LOONA` | `https://tsloona.keyirobot.cn` |
| `US_TEST_URL` | `https://meiguoloonatest.keyirobot.cn` |
| `ZHANGGAOYUAN` | `https://testing.keyirobot.cn` |
| `TEST_ZONG_URL` | `https://mibao.coolphper.com` |
| `LIUJIAN` | `https://mibaoliu.coolphper.com` |
| `LAOWANG` | `https://mibaowang.coolphper.com` |
| `LOONNA_TEST_WEB` | `https://loonaweb.coolphper.com` |

Regional COS hosts:

| Region | COS URL / bucket / region |
|---|---|
| CN | `https://bjloona-1251538927.cos.ap-beijing.myqcloud.com` / `bjloona-1251538927` / `ap-beijing` |
| EU | `https://euloona-1251538927.cos.eu-frankfurt.myqcloud.com` / `euloona-1251538927` / `eu-frankfurt` |
| JP | `https://jploona-1251538927.cos.ap-tokyo.myqcloud.com` / `jploona-1251538927` / `ap-tokyo` |
| US | `https://usloona-1251538927.cos.na-ashburn.myqcloud.com` / `usloona-1251538927` / `na-ashburn` |
| Test | `https://testcute1-1251538927.cos.ap-beijing.myqcloud.com` / `testcute1-1251538927` |

### 1.4 Host format used by robot messages

In provisioning and auth, the app removes the `https://` prefix from the stored base URL before putting it in the robot JSON (`host` field). Example: `https://bjloona.keyirobot.cn` → `bjloona.keyirobot.cn`.

---

## 2. Normal LAN Discovery

### 2.1 mDNS / DNS-SD (primary)

**Service type:** `_MII._tcp.` (with trailing dot).

Classes:

- `com.keyitech.cutedogbot.utils.device.NsdManagerUtil` — Android `NsdManager` discovery.
- `com.keyitech.cutedogbot.utils.device.FindBonjourTool` — alternative NsdManager helper.
- `com.keyitech.cutedogbot.utils.device.RxDnssdUtil` — RxDNSSD browse helper.
- `com.keyitech.cutedogbot.utils.device.DeviceUtils` — converts `NsdServiceInfo` to `DeviceInfo` and decides whether to connect.

#### `Duration`/resolve flow

1. `NsdManagerUtil.startListenerAndDiscovery()` calls `NsdManager.discoverServices("_MII._tcp.", NsdManager.PROTOCOL_DNS_SD, listener)`.
2. `onServiceFound` resolves the service.
3. `DeviceUtils.addDeviceAndTxtRecord(NsdServiceInfo)` creates `DeviceInfo`:

```text
DeviceInfo {
  serviceName : String      // NsdServiceInfo.getServiceName()
  serviceType : String      // NsdServiceInfo.getServiceType()
  serviceHost : String      // getHost().getHostName(), or TXT["ipv4"] if present
  servicePort : String      // String.valueOf(getPort())
  mTxtRecord  : HashMap<String,String>  // decoded TXT attributes
}
```

4. `DeviceUtils.startNsdManager$lambda$0` deduplicates by `serviceHost` in `hostList`, appends to `mList`, and calls `goDecideConnectLona(deviceInfo)`.

#### TXT records

`DeviceUtils.addDeviceAndTxtRecord()` iterates `NsdServiceInfo.getAttributes()`, decodes each value as UTF-8, and stores it in `mTxtRecord`.

**Observed/decoded attribute names:**

| TXT key | Meaning / usage |
|---|---|
| `did` | Device ID; compared to `SHA-256(configured SN)` |
| `ipv4` | IPv4 address; if non-empty, overrides `serviceHost` |
| `SN` | Robot serial number |
| `model` | Model identifier |
| `res` | Resolution/result attribute |

#### Connection decision (`DeviceUtils.goDecideConnectLona`)

Requirements:

- `DeviceUtils.sn` is non-empty.
- `deviceInfo.mTxtRecord` is non-null and non-empty.
- `did = mTxtRecord["did"]` is non-empty.
- `did == SHA-256(DeviceUtils.sn)` (the app uses `EncryptUtils.encryptSHA256ToString`).

On match:

```text
DeviceUtils.stopNsdManager()
DeviceUtils.connectSocket(deviceInfo)
```

`connectSocket(DeviceInfo)`:

```text
SocketManager.initSocketConnection(serviceHost, servicePort, 10)
if (!SocketManager.isConnect()) SocketManager.connect()
```

If `BRAIN_MODEL == 14000` before a normal connect, `connectSocket` resets it to `0` and stops the provisioning countdown/bind state.

**Failure paths** log `搜索服务搜索到内容 ip或者端口号为空`, `did解析失败`, `did=NULL`, `mTxtRecord==NULL`, `sn为空`, and upload custom crash reports with code `1021`.

### 2.2 UDP multicast discovery (alternate/fallback)

Class: `com.keyitech.cutedogbot.utils.UdpMultiCastManager`.

| Property | Value |
|---|---|
| Multicast group | `239.168.1.16` |
| UDP port | `9688` |
| Request command | `888` (`0x378`) |
| Request body | ASCII hexadecimal `SHA-256(loonaSn)` (64 bytes) |
| Wire frame | `LE32(68) | LE32(888) | 64-byte ASCII hex` |
| Request interval | 2000 ms |
| Response command | `889` (`0x379`) |
| Response validation | Sender IP must equal `NetworkUtils.getWifiIp()` (unless a test-host listener is installed) |
| Discovered `DeviceInfo` | `serviceHost = sender IP`, `servicePort = "9676"` |
| Listener callback | `SearchLoonaHostListener.findLoona(DeviceInfo)` |

`UdpMultiSend.<init>` creates a `SendDataBean(888, SHA256(SN))` and calls `parse()` to build the datagram. `UdpMultiReceive.run()` receives the datagram, then reads the command from offset 4 of the received byte array with `ByteUtils.bytesToInt(data, 4)` (the first 4 bytes are the length prefix), and checks for command `889`.

If `searchTestHostListener` is non-null, any received datagram is accepted immediately and reported as `host = packet address`, `port = "9676"` (used by debug/test tooling).

### 2.3 Cached last-known IP

`MonitorDeviceUtils.ipConnectTcp()` tries the cloud-cached `RobotInfoX.last_local_ip`:

```text
host    = robotInfo.last_local_ip
port    = "9676"
timeout = 3 seconds
SocketManager.initSocketConnection(host, "9676", 3)
SocketManager.connect()
```

If `last_local_ip` is null/blank or `SocketManager.isConnect()` is true, it takes the connection failure/fallback path. `Constant.TCP_PORT` is also `"9676"`.

---

## 3. First-Time Provisioning (AP/Hotspot Mode)

This is the onboarding path when the robot has no station Wi-Fi configured or the user wants to change Wi-Fi. It uses a **different port** (`9677`) and skips normal command-1 authentication.

### 3.1 Flow overview

```text
Phone joins robot AP/Wi-Fi
   -> TCP/TLS 192.168.14.1:9677 (BRAIN_MODEL = 14000)
   -> cloud POST /api/v1/user/cutebindapp -> {user_id, bind_token, timestamp}
   -> robot command 7 + Wi-Fi JSON
   -> robot responds short status (0 = accepted)
   -> app polls POST /api/v1/robot/robotInfo with {"scan_sn":"<SN>"}
   -> success when list.robot_num == localSn && list.timestamp == localTimestamp
```

### 3.2 Network and connection

- Default AP IP: `192.168.14.1` (`Constant.DEFT_IP`).
- `RobotNetworkingViewModel.configureNetConnect()`:

```text
if SocketManager.isConnect(): SocketManager.disConnect()
apIP = MmkvManager.getApIP()
SocketManager.BRAIN_MODEL = 14000
SocketManager.initSocketConnection(apIP, "9677", 10)
SocketManager.connect()
```

- `ssidEqualAp()` checks the current Wi-Fi SSID (`NetworkUtils.getWifiSsid().trim()`) equals `MmkvManager.getApSSID().trim()`.
- The port string `"9677"` is hardcoded in `RobotNetworkingViewModel.configureNetConnect()`.

### 3.3 Cloud binding token: `/api/v1/user/cutebindapp`

- Caller: `SetRobotWifiViewModel.postCuteBindApp()`.
- Request has no business-specific fields; it uses the common signed `arg` metadata (see [09-cloud-api.md](09-cloud-api.md)).
- Response bean `CuteBindApp`:

| Field | Type |
|---|---|
| `user_id` | String |
| `bind_token` | String |
| `timestamp` | String |

The onboarding activities persist the returned binding values in MMKV (`setApBindTimestamp`, `setApBindingSN`, `getApBindToken`, etc.).

### 3.4 Command `7` — Wi-Fi provisioning payload

`RobotNetworkingActivity.sendWifiInfo()` builds a `LinkedHashMap` and calls `CommDataFactory.sendBindingCommand(JsonTricks.getSimpleString(map))`.

Command: `7` (`0x00000007`, `DISTRIBUTION_BINDING`).
Payload: UTF-8 JSON.

**Exact JSON keys (OBSERVED):**

```json
{
  "id": "<MmkvManager.getUserId()>",
  "ssid": "<stored target Wi-Fi SSID>",
  "password": "<stored target Wi-Fi password>",
  "token": "<MmkvManager.getApBindToken()>",
  "ap": 1,
  "timestamp": "<stored local binding timestamp>",
  "host": "<active base URL without https://>",
  "country": "<UserInfoX.region or empty string>"
}
```

Field sources in code:

| Key | Source |
|---|---|
| `id` | `MmkvManager.getUserId()` as string |
| `ssid` | `MmkvManager.getWifiName()` |
| `password` | `MmkvManager.getWifiPw()` |
| `token` | `MmkvManager.getApBindToken()` (must be non-empty) |
| `ap` | `MmkvManager.getNetState()` |
| `timestamp` | `RobotNetworkingViewModel.getLocalTimestamp()` |
| `host` | `MmkvManager.getBaseUrl()` with all `"https://"` removed |
| `country` | `UserInfoX.region` if non-empty else `""` |

If token or local timestamp is empty, `RobotNetworkingActivity` shows an error path with custom code `4001` (see §3.7).

### 3.5 Command `7` response

`RobotNetworkingViewModel.disposableData$lambda$0`:

```text
if ReceiveDataBean.command == 7:
    value = ByteUtils.bytesToShort(body, 0)     // 2-byte LE short
    if value == 0: sendConfigureWifiInfoState = true
```

No additional response payload fields are read.

### 3.6 Cloud polling with `scan_sn`

`RobotNetworkingViewModel.getNetList()` sends:

```text
POST /api/v1/robot/robotInfo
arg: { "scan_sn": "<localSn>" , ...common fields }
```

Response is parsed as `RobotInfo`:

```text
RobotInfo {
  list: RobotInfoX
  robot_info: List?
  finish_guide: Integer?
}
```

`RobotInfoX` relevant fields:

```text
robot_num, timestamp, last_local_ip, last_ssid, ssid, cute_version,
is_update, update_desc, update_ing_versions, model_num, net_type, ...
```

The collector in `RobotNetworkingViewModel$getNetList$lambda$0...postRobotInfo$4` succeeds when all are true:

1. `list.timestamp` non-empty
2. `getLocalTimestamp()` non-empty
3. `localSn` non-empty
4. `list.timestamp == localTimestamp`
5. `list.robot_num == localSn`

It then removes handler message `1` (timeout) and completes provisioning.

### 3.7 Provisioning error / retry codes (OBSERVED strings)

| Code | Meaning from `RobotNetworkingActivity` strings |
|---:|---|
| `4001` | Failed to obtain cloud auth info (`cutebindapp` bind token/timestamp empty) |
| `4002` | Sending provisioning info timed out or failed |
| `4004` | Phone tried connecting to robot 5 times and still failed |
| `4005` | Failed to send provisioning info to robot (step 2) |
| `4006` | Polling cloud 10 times still failed |
| `4007` | Fifth poll request returned an API error |
| `4008` | Fifth poll returned success but validation failed |

The UI strings around these codes also reference steps: connect robot hotspot, send Wi-Fi info, poll API; custom crash upload calls exist for several.

---

## 4. Discovery/Provisioning Class Index

| Class | Role |
|---|---|
| `DeviceUtils` | `DeviceInfo` conversion, TXT parsing, SHA-256 `did` match, `connectSocket` |
| `NsdManagerUtil` | Android NsdManager listener for `_MII._tcp.` |
| `FindBonjourTool` | Alternative NsdManager helper for `_MII._tcp.` |
| `RxDnssdUtil` | RxDNSSD browse helper |
| `UdpMultiCastManager` + `UdpMultiSend` / `UdpMultiReceive` | UDP multicast `888`/`889` discovery |
| `RobotNetworkingViewModel` | Provisioning TCP connect, command `7` response, `scan_sn` polling |
| `RobotNetworkingActivity` | `sendWifiInfo`, error dialogs, AP SSID check, step timers |
| `SetRobotWifiViewModel` | `postCuteBindApp` cloud request |
| `SetRobotWifiActivity`, `SetRobotHotSpotActivity` | Persist binding SN/timestamp, UI for Wi-Fi/hotspot setup |
| `CheckRobotStatusViewModel`, `CheckRobotStatusActivity` | Post-binding status checks / robot info |
| `ChangeBindingViewModel` | `snIsBind` / `isallow` checks |
| `RobotInfoX` | Cloud robot record, including `last_local_ip` |
| `CuteBindApp` | Cloud binding response |
| `Constant` | `DEFT_IP = 192.168.14.1`, `TCP_PORT = 9676`, local program URLs |
