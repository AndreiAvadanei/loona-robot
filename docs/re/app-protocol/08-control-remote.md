# 08 — Control, Remote Control, and WebRTC/Agora Transport

## 1. Command `100900` (`0x00018A24`) — Control Envelope

Command `100900` is used for remote/control operations. Payload begins with a 4-byte LE sub-operation selector.

### 1.1 Sub-operation constants and observed usage

| Value | Constant | Observed usage |
|---:|---|---|
| `1` | `CONTROL_DRIVE_JOIN` / `CONTROL_REMOTE_INTO` | Join/enter control |
| `2` | `CONTROL_DRIVE_EXIT` / `CONTROL_REMOTE_EXIT` | Exit control |
| `3` | `CONTROL_REMOTE_VIDEO` | Remote video start/answer or video off; `sendVideoAnswer` sends `I32(3) || JSON(SendStartVideoBean)` |
| `10` | `CONTROL_REMOTE_MIC` | Remote microphone |
| `100` | `CONTROL_DRIVE_GAME` / `CONTROL_REMOTE_CONTROL_ALL` | First int of 7-int all-control payload |
| `101` | `CONTROL_DRIVE_DOWN` (also `POWER_PHOTO_MODE`) | Startup command, e.g. `sendControlCommand(101, value)` |
| `102` | `CONTROL_DRIVE_ACTION` | Action-library execution: `I32(102) || I32(act_index)`; the 45-entry live catalog and names are in [16-actions-and-career.md](16-actions-and-career.md) / [appendix-f-action-list.md](appendix-f-action-list.md) |
| `103` | `CONTROL_DRIVE_RIGHT_ACTION` | Right-side action |
| `104` | `CONTROL_DRIVE_STARTUP` | Startup |
| `300` | `CONTROL_REMOTE_RESOLVING` | Resolving/status request |
| `400` | `CONTROL_REMOTE_POWER` | Power state |
| `500` | `CONTROL_REMOTE_CHECK_UPDATE` | Check update |
| `600` | `CONTROL_REMOTE_UPDATEING` | Updating status |

### 1.2 Builders and payload format

| Builder | Payload |
|---|---|
| `sendControlCommand(int a)` | `I32(a)` |
| `sendControlCommand(int a, int b)` | `I32(a) || I32(b)` |
| `sendControlCommand(int a, String s)` | `I32(a) || UTF8(s)` |
| `sendControlCommand(byte[] body)` | `body` |
| `sendControlCommand2(int a, String s)` | command `102900`, `I32(a) || UTF8(s)` |
| `sendControlCommand2(byte[] body)` | command `102900`, `body` |
| `sendAllControlCommand(a..g)` | command `100900`, seven `I32` values |
| `sendAllControlCommandRemote(a..g, kvs)` | same 7 ints via `KvsUtilsImpl.sendMessage` |
| `sendControlCommandRemote(...)` | command `100900` bean via `KvsUtilsImpl.sendMessage` |

The all-control payload order, from `ControlRemoteNewViewModel.sendAllCommand`:

```text
[100, speed, radian, leftWaist, rightWaist, leftEar, rightEar]
```

- `speed` defaults to `40` if the supplied value is `<= 0`.
- The `isNoTime` boolean is used only for local timer logic, not included in the 7-int payload.
- Exact body: seven consecutive 4-byte LE ints (28 bytes).

### 1.3 Control state constants

| Constant | Value | Notes |
|---|---:|---|
| `CONTROL_DRIVE_MODEL` | `100900` | control command ID |
| `CONTROL_REMOTE` | `100901` | constant; no Java builder using it found |
| `CONTROL_DRIVE_MODEL2` | `102900` | path planning / auto-recharge / WebRTC control |
| `CONTROL_DRIVE_MODEL3` | `102800` | control variant; used in `ControlRemoteNewViewModel`, `ControlIntranetViewModel`, `FreedomCreationViewModel` logs |
| `CONTROL_REMOTE_ERROR_CODE_8888` | `8888` | remote error |
| `CONTROL_REMOTE_ERROR_CODE_10001..10004` | `10001..10004` | remote error codes |
| `CONTROL_REMOTE_ERROR_CODE_20000` | `20000` | remote error code |

---

## 2. Remote Control Architecture

### 2.1 Classes

- `game.control.viewmodel.ControlRemoteNewViewModel` — control state, command senders, response parser.
- `game.control.kvsimpl.KvsUtilsImpl` — Amazon Kinesis Video Streams (KVS) signaling + WebRTC peer connection/data channel.
- `game.control.signaling.*` — signaling models and Tyrus WebSocket client.
- `game.control.agora.AgoraManager` — Agora RTC/RTM client for audio/video and RTM fallback.
- `game.control.bean.ControlRemoteBean` — contains `agora` (`AgoraBean`) and `kvs` (`ControlKvsBean`).
- `game.control.activity.ControlRemoteNewActivity` — UI.

### 2.2 Credential beans

`ControlRemoteBean`:

```text
agora: AgoraBean
kvs:   ControlKvsBean
```

`AgoraBean` fields:

```text
app_id, channel, license_value, product_id,
rtm_token, rtm_uid_app, rtm_uid_loona,
token, user_id
```

`ControlKvsBean` fields:

```text
channel_name, client_id, region, role (ChannelRole), sts (ControlStsBean)
```

`ControlStsBean` (AWS STS credentials) is referenced by `ControlKvsBean.sts`. Exact fields are AWS STS credential fields; not separately decoded here.

### 2.3 KVS / WebRTC setup in `KvsUtilsImpl`

Observed methods and behavior:

| Method | Role |
|---|---|
| `initView()` | initialize WebRTC/KVS with activity and KVS info |
| `initializeWebRtc()` | create peer connection factory, audio source, data channel |
| `createPeerConnectionFactory()` | WebRTC factory (audio device module, EGL base) |
| `createPeerConntion()` | create `PeerConnection` using TURN/STUN config |
| `createDataChannel()` | create WebRTC data channel for robot frames |
| `createSdpOffer()` | create SDP offer, send as `SDP_OFFER` |
| `createSdpAnswer()` | create SDP answer, send as `SDP_ANSWER` |
| `createIceCandidateMessage()` | create `ICE_CANDIDATE` message |
| `onIceCandidate(Event)` | handle remote candidate |
| `checkAndAddIceCandidate` / `handlePendingIceCandidates` | queue candidates until SDP completes |
| `sendMsg(Message)` | send signaling message over WebSocket |
| `sendMessage(SendDataBean)` | send robot frame over Agora RTM or WebRTC DataChannel |
| `sendRemoteHandler(int, long)` | handler scheduling/timers |
| `sendVideoAnswer(int)` | send command `100900` suboperation `3` with `SendStartVideoBean` JSON |
| `release()` | tear down |

**Signaling model** (`Message` fields):

```text
action: String             // SDP_OFFER, SDP_ANSWER, ICE_CANDIDATE
messagePayload: String
recipientClientId: String
senderClientId: String
```

`Event` fields:

```text
action, body, messagePayload, messageType, senderClientId, statusCode
```

`SignalingServiceWebSocketClient` connects to a Tyrus WebSocket endpoint (`wssEndpoint`), logs `Connecting to URI`, and sends `SDP_ANSWER` etc.

`RunPathPlanningWebRtc` uses the same signaling/WebRTC pattern and includes a TURN/STUN server string:

```text
stun:stun.kinesisvideo.%s.amazonaws.com:443
```

and fields `iceServerUserName`, `iceServerPassword`, `iceServerUri`, `wssEndpoint`.

### 2.4 Remote frame transport

`KvsUtilsImpl.sendMessage(SendDataBean)`:

- Calls `SendDataBean.parse()` (normal frame bytes) or `parseByteBuffer()`.
- For one transport path (command != 4 / condition) calls:
  ```text
  AgoraManager.rtmSendMessage(bean.parse())
  ```
- For the WebRTC data-channel path:
  ```text
  DataChannel.Buffer buffer = new DataChannel.Buffer(bean.parseByteBuffer(), true);
  dataChannel.send(buffer)
  ```
- Thus remote control reuses the same outer frame format (`LE32(length) | LE32(command) | payload`) inside WebRTC/Agora messages.

### 2.5 Remote video negotiation

`KvsUtilsImpl.sendVideoAnswer(int type)` creates `SendStartVideoBean`:

```text
session_id   = String.valueOf(System.currentTimeMillis() / 1000)
session_type = type
```

serializes it and calls:

```text
sendControlCommand(3, json)      // command 100900 subop 3
```

`SendStartVideoBean` also has fields `webrtc_status` and `result` (booleans) used in status handling.

### 2.6 Remote UI command methods

`ControlRemoteNewViewModel` observed methods:

- `sendAllCommand(IIIIIIZ)` -> `sendAllControlCommand` or `sendAllControlCommandRemote`.
- `sendActionCommandRemote(int actionNumber)` -> logs `动作素材 102 actionNumber=...`, sends `(102, actionNumber)`.
- `sendStartUpCommand(int value)` -> sends `(101, value)`.
- `sendResolvingCommandRemote(int value)` -> sends `(300, value)`.
- `sendCommandRemote(int a, int b)` -> sends `(a, b)`.
- `sendAskVersionCommand()` -> calls `CommDataFactory.sendAskVersionCommand()` and remote `(500, 2)`.
- `sendUpdateCommand()` -> calls `CommDataFactory.sendUpdateCommand()` and remote `(600, 2)`.
- `offVideo()` -> builds JSON with timestamp and an `id` (2) and sends `(3, json)`.
- `receiveDataObserve()` -> handles `100900` responses and `404`.

### 2.7 Remote response parsing (`receiveDataObserve$lambda$0`)

For `ReceiveDataBean.command == 100900`:

```text
sub = bytesToInt(body, 0)
```

Handled subcommands (from bytecode comparisons):

| Subcommand | Response meaning / action |
|---:|---|
| `1` | remote init/state; error path code handling |
| `2` | remote state/error |
| `300` | resolving value; posts to `robotResolvingValue` LiveData |
| `400` | power value; reads int at offset 4 and sets `SocketManager.BRAIN_ELECTRICITY`, posts `robotPowerValue` |
| `404` (also top-level command `404`) | error code; posts `errorCode` |
| `500` | check-update/version result; forwards body to `MonitorDeviceUtils.backLoonaVersionData` or posts error |
| `600` | updating/result; posts error code |

(Exact branch-to-code mapping for `1`, `2`, `500`, `600` is partially obscured by register re-use; the subcommand switch and result LiveData behavior are OBSERVED.)

**Top-level command `404` in the same handler** reads an error code at body offset 0 and maps it to `errorCode` values / toasts:

| Error code | Action |
|---:|---|
| `47` | `errorCode = 2` |
| `1` | toast `gd_net_low` |
| `10001` | `errorCode = 1` |
| `3` | `errorCode = 5` |
| `40000` or `50000` | `errorCode = code` |
| `10003` | `errorCode = 6` |
| `10004` | `errorCode = 7` |
| other | ignored |

**Top-level command `3`** is also handled in this viewmodel: reads a 2-byte LE short at body offset 0 and sets `SocketManager.BRAIN_ELECTRICITY` / `robotPowerValue`.

### 2.8 UI / state details

- `remoteType` field selects local direct vs remote transport (value `2` observed as “remote” in `sendAllCommand`/`sendStartUpCommand` branches).
- `startActivityDownTimer`, `kvsOverTimer` manage remote action/KVS timeouts.
- `saveVideo` handles recorded remote video; `systemShare` shares media.

### 2.9 Agora details

`AgoraManager` strings and methods include:

- `initRtmClient`, `rtmLogin`, `rtmSendMessage`, `destroyRtmClient`
- RTC event handler `iRtcEngineEventHandler$1`
- `startRemoteMediaRecorder`, `stopRemoteMediaRecorder`
- Error event reporting (`remoteControl.error2`)
- Logs for RTC join channel errors and RTM init/login errors

`AgoraBean.rtm_uid_app` and `rtm_uid_loona` identify the two RTM peers; `channel` + `token` used by RTC.

---

## 3. Path Planning Control (`102900`)

### 3.1 Command semantics

`102900` (`CONTROL_DRIVE_MODEL2`) is used by:

- `RunPathPlanningWebRtc` (`sendControlCommand2`) for path-planning control messages.
- `AutoRechargeViewModel` response handling: a `102900` response whose body first int == `1` has a second int result, posted to `jumpRunPath`.
- Other control-intranet/freedom-creation flows likely use `102900`/`102800` variants.

### 3.2 Payload builders

- `sendControlCommand2(int a, String s)` -> `I32(a) || UTF8(s)`.
- `sendControlCommand2(byte[] body)` -> raw `body`.

### 3.3 Path planning WebRTC

`RunPathPlanningWebRtc` mirrors `KvsUtilsImpl`:

- KVS signaling WebSocket (`wssEndpoint`) + WebRTC peer connection.
- `createSdpOffer`, `createSdpAnswer`, `createIceCandidateMessage`, `sendMsg`, `sendVideoAnswer`, `handlePendingIceCandidates`.
- Uses `ControlRemoteBean`/`AgoraBean` fields and TURN config with `stun:stun.kinesisvideo.%s.amazonaws.com:443`.
- `monitorDisposableData` subscribes to robot receive events and filters path-planning responses.

### 3.4 Auto-recharge path response

`AutoRechargeViewModel.disposableData$lambda$0`:

```text
if command == 100600:
    if body != null and channelManager != null:
        channelManager.sendByteMessage(I32(command) || body)   // forward raw to Flutter
    sub = bytesToInt(body, 0)
    if sub == 9:
        status = bytesToInt(body, 4); rechargeResult.post(status)
    if sub == 20:
        json = String(body, 4, body.length, UTF_8); rechargePathResult.post(json)

if command == 102900:
    if body != null and channelManager != null:
        channelManager.sendByteMessage(I32(command) || body)
    if bytesToInt(body, 0) == 1:
        result = bytesToInt(body, 4); jumpRunPath.post(result)
```

---

## 4. Other Control / Camera Views

- `ControlToOpenActivity` / `ControlToOpenViewModel`: remote-control entry UI; `postRobotInfo` cloud request; response handling in `disposableData` sends `sendControlCommand` variants.
- `ControlIntranetActivity` / `VideoControlIntranetActivity`: local intranet camera/control screens; use Flutter `byteMessageChannel` and `sendControlCommand`/`sendAllControlCommand`; both are **exported** in the manifest.
- `FreedomCreationViewModel` / `ControlIntranetViewModel`: send all-control 7-int arrays and use `photoDebug` to allow local test commands.
- `BaseSteerWheelViewModel` / `BaseRecordViewModel`: control wheel / photo record flows; `sendControlCommand` with `photoDebug` checks.

---

## 5. Unresolved / Unknown

- Exact semantics of each of the 7 all-control ints beyond their source names (`speed`, `radian`, `leftWaist`, `rightWaist`, `leftEar`, `rightEar`).
- Exact Agora/KVS bootstrap endpoint that supplies `ControlRemoteBean` credentials (credentials come from a cloud/AWS flow not fully recovered from `ApiHelper`).
- Full WebRTC signaling JSON envelope structure (fields are known from `Message`/`Event`; exact wire JSON serializer not fully decoded).
- Robot-side handling of `102800` vs `102900` vs `100900`.
