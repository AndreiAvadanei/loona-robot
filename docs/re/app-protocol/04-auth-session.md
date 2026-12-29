# 04 — Authentication, Initialization, and Session State

## 1. Command `1` — App Authentication

### 1.1 Trigger

`MonitorDeviceUtils.disposableConnectState()` receives `EVENT_SOCKET_STATE == 1` after a successful socket connection. For normal (non-provisioning) connections, it calls:

```text
MonitorDeviceUtils.startAuthentication()
```

`startAuthentication()` builds a `LinkedHashMap`:

| Key | Value | Source |
|---|---|---|
| `id` | user ID as string | `MmkvManager.getUserId()` |
| `guide` | integer | `MmkvManager.getFinishGuide()` |
| `host` | cloud host without `https://` | `MmkvManager.getBaseUrl().replace("https://", "")` |

It serializes with `JsonTricks.getSimpleString(map)` and creates:

```text
SendDataBean(command = 1, body = UTF-8 JSON)
```

The bean is added directly to `SocketManager.mSendDataDeque` (bypassing `CommQueueManageThread`; `SendCommThread` consumes that deque).

Wire frame:

```text
LE32(4 + json_bytes.length) | 01 00 00 00 | UTF-8 JSON
```

Example JSON:

```json
{"id":"12345","guide":0,"host":"bjloona.keyirobot.cn"}
```

### 1.2 Robot response

Response command: `1`. Response body is UTF-8 JSON parsed by `DeviceUtils.formatCertificationBean(byte[])` using `ChangeJson.getString(json, key)`.

**Exact keys:**

| JSON key | Type | Meaning |
|---|---|---|
| `res` | string parsed by `Boolean.parseBoolean` | Authentication result |
| `SN` | string | Robot serial number (uppercase key) |
| `model` | string | Model identifier |

Example:

```json
{"res":true,"SN":"M004KY001D2VB00151","model":"MII"}
```

`CertificationBean` fields:

```text
res: Boolean
sn: String
model: String
```

### 1.3 Success / failure handling

In `MonitorDeviceUtils.disposableData$lambda$0` when `ReceiveDataBean.command == 1`:

**If `certificationBean.res == true`:**

1. `osTextStateChange.setValue(OSTYPEZERO)`
2. `connectPoint(0)` (local connection-point/analytics state; not a robot command)
3. Sends the initialization sequence in [§2](#2-initialization-sequence).
4. If `isAutoConnect != 0`, shows success toast (`connect_success`).
5. Dismisses `LOONA_CONNECT_BREAK_DIALOG` if a top activity exists.

**If `res != true`:**

1. `connectPoint(100)`
2. Logs/uploads crash marker `鉴权失败2200`
3. If `isAutoConnect != 0`, shows failure toast with code `2200` (`connect_failed` + `2200`).
4. Does not send initialization commands.

### 1.4 `isBrainConnect()` short-circuit

`CommDataFactory.isBrainConnect()` returns:

```text
MmkvManager.getPhotoDebug() || SocketManager.isConnect()
```

If `photoDebug` is enabled (hidden debug flag), command builders treat the session as connected even when the TCP socket is not connected. Otherwise a disconnected builder calls `CommDataFactory.requestBrainConnect()`, which only logs `"requestBrainConnect"` and does not initiate a reconnect. See [12-hidden-debug-security.md](12-hidden-debug-security.md).

---

## 2. Initialization Sequence

Immediately after `res == true`, `MonitorDeviceUtils` sends these commands in order:

| Order | Builder | Command | Payload | Purpose |
|---:|---|---:|---|---|
| 1 | `sendLoonaTimeZoneCommand()` | `100600` | `LE32(11) + JSON {"time_zone": <int hours>}` | Sync robot timezone |
| 2 | `sendLoonaCommCommand(json)` | `100600` | `LE32(17) + JSON {"System_lang":"<language>"}` | System language |
| 3 | `sendLoonaSystemCommand()` | `100600` | `LE32(4)` | GET_INFO |
| 4 | `sendAskVersionCommand()` | `8` | none | Ask robot version |
| 5 | `sendRechargePathCommand()` | `100600` | `LE32(20)` | Get charging paths |

### 2.1 Timezone value

`CommDataFactory.getTimeZone()`:

```text
TimeZone.getDefault().getOffset(currentTimeMillis()) / 60 / 60 / 1000
```

This is an integer offset in hours (e.g., `8` for UTC+8), put in JSON as an integer:

```json
{"time_zone": 8}
```

The cloud request metadata uses a separate string formatter in `ApiHelper.getTimeZone()`:

- non-negative: `GMT+%02d`
- negative: `GMT_%02d` (uses `Math.abs` plus underscore, as implemented)

### 2.2 Mode and battery events after initialization

| Command | Expected body | Handler |
|---:|---|---|
| `4` | 4-byte LE int mode | `MonitorDeviceUtils` sets `SocketManager.BRAIN_MODEL` and drives mode-dependent UI |
| `3` | 2-byte LE short battery | `MonitorDeviceUtils` sets `SocketManager.BRAIN_ELECTRICITY` |
| `8` | UTF-8 JSON | `MonitorDeviceUtils.backLoonaVersionData()` |
| `10`/`11`/`5`/`15` | OS/message events | See below |

---

## 3. Command `4` — Robot Mode

### 3.1 Handler logic

On command `4`:

```text
mode = ByteUtils.bytesToInt(body, 0)
SocketManager.BRAIN_MODEL = mode
if (mode != 8000) SocketManager.GPT_MESSAGE = null
```

The handler logs:

```text
当前模式model==<mode>   topActivity==<activity class>
```

### 3.2 Special mode branches (OBSERVED)

| Mode value | Handler behavior |
|---:|---|
| `18000` | Charge/docking-related branch. If top activity is a supported activity and dialog priority allows, shows charge dialog (`game_into_charge` + `hm_home`, button `cr_end_playing`), exits currency game / graphical program / photo record / calibration flows as appropriate. |
| `700` | Ear-error branch. Shows `showLoonaEarErrDialog` for relevant top activities; exits games/program/photo record where applicable. |
| `300` | Special branch: if top activity is `ControlRemoteNewActivity`, sets `errorCode = 7`; handles photo/video/newgamephoto fragments, `finishInnerWorld()`, etc. |
| `8000` | Treated specially in the mode handler: `GPT_MESSAGE` is **not** cleared for mode 8000 (all other modes clear it). |
| `14000` | Provisioning model; normal `startAuthentication` path is skipped when this mode is active. |
| `4000` / `5000` | Calibration modes; calibration viewmodels handle related `404` codes (`4008` for IMU, `5001`/`5002` for angle). |
| other values | Only mode storage/logging in `MonitorDeviceUtils`; other screens may react to `loonaMode` events. |

Constants for modes are in [Appendix A](appendix-a-command-constants.md): `COMM_CURRENT_MODE_*`, including `0,1,2,3,4,6,7,8,70,300,700,4000,5000,8000,14000,16000,18000`, plus `911..917`.

---

## 4. Command `3` — Battery

- Request: `sendBatteryCommand()` queues `SendDataBean(command=3)` with no payload.
- Response body: `ByteUtils.bytesToShort(body, 0)` (2-byte LE).
- Stored in `SocketManager.BRAIN_ELECTRICITY`.
- `HomeFragment.sendLoonaBattery()` forwards a double to Flutter via method `sendLoonaBattery` as `{"battery": <double>}`.

Exact trigger interval for `sendBatteryCommand()` is not established; it is an explicit API call.

---

## 5. Commands `5` and `15` — OS Info Events

`MonitorDeviceUtils` handles commands `5` (`COMM_OS`) and `15` (`COMM_OS2`) in the same branch.

Payload:

```text
first 4 bytes: LE32(showOs)       // if body length >= 4; default 0
remaining bytes: optional OS data
```

Behavior:

| `showOs` | Behavior |
|---:|---|
| `0` | If body length >= 8: parses OS ID via `OsUtils.getOsId(body)` and stores it in `SocketManager.BRAIN_OS_ID`. Sets OS state: command `5` -> `OSTYPETHREE`; command `15` -> `OSTYPETEN`. |
| `1` | Clears `BRAIN_OS_ID = ""`. Sets state: command `5` -> `OSTYPEFOUR`; command `15` -> `OSTYPEELEVEN`. |
| other | No `osTextStateChange` update; logs `Os处理==...`. |

`osTextStateChange` is a `MutableLiveData<Integer>` consumed by screens/Flutter to display OS/heart messages (`receiveHeartOSInfo` payload `{"loonaOS": ...}`).

---

## 6. Command `11` — OS / GPT Message Event

`MonitorDeviceUtils` handles command `11` (constant `CHATGPT_TYPE` shares the number).

Payload:

```text
first 4 bytes: LE32(showMessage)  // if body length >= 4; default 0
remaining bytes: raw message/body
```

Behavior:

| `showMessage` | Behavior |
|---:|---|
| `0` | If body length >= 8: stores full body in `SocketManager.GPT_MESSAGE` and sets `OSTYPEFIVE`. |
| `1` | Sets `GPT_MESSAGE = null` and `OSTYPESIX`. |
| `2` | Sets `OSTYPEEIGHT`. |
| other | No OS-state update. |

This event is also consumed by ChatGPT/encyclopedia flows; e.g., `EncyclopediaActivity.createObserver$lambda$0` checks command `101800`, treats body first int `5` with second int `0` as success, and starts `InnerWorldActivity` with extra `fromType=10`.

---

## 7. Command `404` — Error Handling

`MonitorDeviceUtils`:
- Reads `code = ByteUtils.bytesToInt(body, 0)`.
- Calls `errorHandle(code)`.

Game/settings viewmodels inspect `404` directly for context-specific codes, e.g.:

- Angle correction (`RobotCalibrationViewModel`): if `BRAIN_MODEL == 5000`, `5001` -> result 1, `5002` -> result 0; other codes -> 2.
- IMU calibration (`RobotIMUCalibrationViewModel`): if `BRAIN_MODEL == 4000`, `4008` -> result 1; other codes -> 0/2.
- Remote control (`ControlRemoteNewViewModel`): error codes `10001..10004`, `20000`, `8888` handled in `receiveDataObserve`.

Full error constant values are in [Appendix A](appendix-a-command-constants.md).

---

## 8. Command `407` — Diagnostic Command

- Reads first int `code` at offset 0.
- If body length > 4, reads optional `code2` at offset 4.
- Logs `command==407 code==... code2==...`.
- No robot-state change in `MonitorDeviceUtils`.
- Likely diagnostic/echo/error reporting; exact semantics UNKNOWN.

---

## 9. Command `8` / `9` — Version and Update (summary)

See [11-updates-ota.md](11-updates-ota.md) for full detail.

- Command `8` response is UTF-8 JSON parsed into `AskVersionBean` (`local_version`, `local_version_real`, `pre_host`, `face`).
- Command `9` request has no payload; response body is 4-byte LE int status (0 = success in `MonitorDeviceUtils`).

---

## 10. Session/Connection-State UI Summary

`MonitorDeviceUtils.disposableConnectState` (RxJava subscriber) also handles disconnect states:

- State `1`: connected; may start auth; hides connect-break dialogs.
- State `2`: connect failure; shows failure/toast or fallback.
- State `3`: app normal disconnect.
- State `4`: abnormal disconnect.
- State `6`: robot/brain normal disconnect.

For disconnect states `3`/`4`/`6`, it inspects the top activity class and:

- Dismisses guide dialogs.
- For currency games, calls `exitUi()` and checks `HAND_CURRENT_MODE`.
- For `GraphicalProgramActivity`, checks `getIsExecuteProgram()` and exits if needed.
- For photo/newgamephoto/video screens, calls `exitUi()` / `backClick` / `finish`.
- For main home or game activities, shows `LOONA_CONNECT_BREAK_DIALOG` or equivalent with retry/setup actions.

Exact dialog text is localized via `LanguageUtils`; the underlying state transitions are in `MonitorDeviceUtils.disposableConnectState$lambda$0`.

---

## 11. Connection Failure Diagnostics

`SocketManager$4.onSocketConnectionFailed` calls `SocketManager.yuanchengCeShiTcp(message)`, which spawns a new thread (`SocketManager$$ExternalSyntheticLambda0`) and runs a diagnostic TCP connect/ping attempt. On failure, the app also logs custom codes:

- `2000`: connection failure with exception message
- `2100`: SSL certificate loading error (`添加ssl证书错误==`)
- `2200`: authentication failure (`鉴权失败2200`)
- `2300`: abnormal socket disconnect
- `2400`: robot-side normal disconnect
- `2500`: app normal disconnect
