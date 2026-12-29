# 10 — Flutter ↔ Native Bridge (`FlutterMessageChannelManager`)

## 1. Channels and Codecs

`com.keyitech.cutedogbot.flutter.FlutterMessageChannelManager` creates three channels using the Flutter `BinaryMessenger`:

| Code field | Actual channel name | Codec | Purpose |
|---|---|---|---|
| `eventMessageCodec` | `com.loona.MethodChannel` | `MethodChannel` | Flutter ↔ native method calls; success/error results |
| `jsonMessageCodec` | `JSONMessageCodec` | `BasicMessageChannel` + `JSONMessageCodec` | JSON messages |
| `byteMessageCodec` | `BinaryCodec` | `BasicMessageChannel` + `BinaryCodec` | Raw binary robot frames |

> The field names are historical/misleading; the constructor sets the channel-name strings above.

### 1.1 Initialization

- `initMethodChannel(binaryMessenger)`:
  - `new MethodChannel(binaryMessenger, "com.loona.MethodChannel")`
  - sets handler -> logs `收到引导指令==<method>` -> calls `channelListener.messageChannel(call, result)`.
  - registers itself as a skin change listener (`SkinManager.addSkinChangeListener`), sends `setSkin` via `sendMethodChannel("setSkin", {"skin": ...})` when skin changes.
- `initJsonMessage(binaryMessenger)`:
  - `new BasicMessageChannel(binaryMessenger, "JSONMessageCodec", JSONMessageCodec.INSTANCE)`
  - handler -> logs `initJsonMessage message==... reply==...` -> calls `channelListener.jsonMessageChannel(message, reply)` if message non-null.
- `initBinaryMessage(binaryMessenger)`:
  - `new BasicMessageChannel(binaryMessenger, "BinaryCodec", BinaryCodec.INSTANCE)`
  - handler -> logs `收到flutter 消息==<buffer>` -> calls `channelListener.byteMessageChannel(buffer, reply)`.

`MessageChannelListener` default implementations (`DefaultImpls`) are no-ops; each screen/activity overrides the methods it handles.

### 1.2 Native → Flutter send helpers

| Method | Behavior |
|---|---|
| `sendMethodChannel(String method, Object value)` | `eventChannel.invokeMethod(method, value)` |
| `sendMethodChannel(String method, Map map)` | same with map |
| `sendMethodChannel(String method)` | same with no args |
| `sendJsonMessage(Map map)` | `basicJsonMessageChannel.send(map)` |
| `sendByteMessage(byte[] bytes)` | allocates a direct `ByteBuffer`, sets `ByteOrder.LITTLE_ENDIAN`, `put(bytes)`, sends through `BasicMessageChannel<ByteBuffer>` with `BinaryCodec` |

---

## 2. Field → Channel-String Map

From `FlutterMessageChannelManager.<init>()` (OBSERVED):

| Field | String |
|---|---|
| `dailyRoute` | `/router/daily` |
| `eatRoute` | `/router/eat` |
| `featherRoute` | `/router/feather` |
| `magicRoute` | `/router/magic` |
| `dangongRoute` | `/router/slingshot` |
| `aitalk_guide_skip` | `aitalk_guide_skip` |
| `back_pop` | `back_pop` |
| `backStateMethodName` | `backState` |
| `bindLoona` | `bindLoona` |
| `canEnter` | `can_enter` |
| `backStateName` | `canBack` |
| `canEnterGame` | `canEnterGame` |
| `changeLoonaLanguage` | `changeLoonaLanguage` |
| `enterAiTalk` | `enterAiTalk` |
| `enterTaskDetail` | `enterTaskDetail` |
| `eventData` | `eventData` |
| `eventTracking` | `eventTracking` |
| `flutterSetLayer` | `flutterSetLayer` |
| `getBullets` | `getBullets` |
| `getCommonInitState` | `getCommonInitState` |
| `getFaces` | `getFaces` |
| `getGPTAuthorized` | `getGPTAuthorized` |
| `getGrowthModel` | `getGrowthModel` |
| `getHistory` | `getHistory` |
| `getIATalkGuideTargetPos` | `getIATalkGuideTargetPos` |
| `getInProgress` | `getInProgress` |
| `getLastweek` | `getLastweek` |
| `getLeftRightSpace` | `getLeftRightSpace` |
| `getLockTaskList` | `getLockTaskList` |
| `getLoonaMode` | `getLoonaMode` |
| `getLoonas` | `getLoonas` |
| `getPostDataWithDic` | `getPostDataWithDic` |
| `getServerInfo` | `getServerInfo` |
| `getUpdateInfo` | `getUpdateInfo` |
| `guideMethodName` | `guide` |
| `guideName` | `isGuide` |
| `jsonMessageCodec` | `JSONMessageCodec` |
| `jumpDrawPathVC` | `jumpDrawPathVC` |
| `plusLoction` | `loona_location` |
| `loonaModeChange` | `loonaModeChange` |
| `loonaUpdateState` | `loonaUpdateState` |
| `messageType` | `messageType` |
| `muteAudio` | `muteAudio` |
| `methodName` | `navPop` |
| `backSuccess` | `navPopCallback` |
| `jumpOneRoute` | `navPush` |
| `openConnectLoona` | `openConnectLoona` |
| `openUrl` | `openUrl` |
| `receiveHeartOSInfo` | `receiveHeartOSInfo` |
| `receiveSlaveHeartOSInfo` | `receiveSlaveHeartOSInfo` |
| `rechargePathData` | `rechargePathData` |
| `reconnect` | `reconnect` |
| `routeNameTag` | `routeName` |
| `sendEventShow` | `sendEventShow` |
| `sendLoonaBattery` | `sendLoonaBattery` |
| `sendLoonaGuide` | `sendLoonaGuide` |
| `sendLoonaOsState` | `sendLoonaOS` |
| `sendLoonaState` | `sendLoonaState` |
| `sendRechargeShow` | `sendRechargeShow` |
| `setActionTypeDic` | `setActionTypeDic` |
| `setGPTAuthorized` | `setGPTAuthorized` |
| `setGrowthModel` | `setGrowthModel` |
| `setInteractLoona` | `setInteractLoona` |
| `locale` | `setLocalLanguage` |
| `setSkin` | `setSkin` |
| `showTabUi` | `showTabUi` |
| `takePhoto` | `takePhoto` |
| `tap_event` | `tap_event` |
| `tap_loona` | `tap_loona` |
| `tapRecharge` | `tap_recharge` |
| `taskPlayAudio` | `taskPlayAudio` |
| `updateBullets` | `updateBullets` |
| `updateNickName` | `updateNickName` |
| `upLoadLockId` | `upLoadLockId` |
| `uploadScore` | `uploadScore` |
| `user_loona_stata` | `user_loona_stata` |

> `dangongRoute` maps to `/router/slingshot` even though the field name suggests Dangong; likely reused route ID.

---

## 3. Raw Binary Robot Frame Bridge

### 3.1 Flutter → native

All observed `byteMessageChannel` implementations do the same thing:

```java
@Override
public void byteMessageChannel(ByteBuffer message, BasicMessageChannel.Reply reply) {
    byte[] raw = message.array();
    CommDataFactory.sendByteBufferCommand(raw, 1);
}
```

`sendByteBufferCommand(raw, 1)` -> `SendDataBean(body=raw, type=1)` -> frame:

```text
LE32(raw.length) | raw
```

Therefore Flutter must provide `raw = LE32(command) || payload`. Native does **not** add a command ID for type 1.

This path is used by:

- `TranslucentFlutterActivity`, `BullfightActivity`, `NewFishingActivity`, `GameBallActivity`, `LaserTrackActivity`, `ThugActivity`, `VideoControlIntranetActivity`
- `AiTakeGuideActivity`, `LoonasActivity`, `VoiceCommandActivity`, `QuestFragment`
- `AnswerBookFragment`, `DanGongFragment`, `FeedFragment`, `MagicFragment`, `TickleFragment`
- `AutoRechargeActivity`, `FaceHomeActivity`, `RunPathPlanningActivity`

### 3.2 Native → Flutter raw

Native screens subscribe to `SocketManager.getSocketReceiveDataEvent()` and forward selected frames as:

```java
channelManager.sendByteMessage( ByteUtils.intToBytes(command) + body );
```

Thus Flutter receives raw inner body `LE32(command) || payload` (no length prefix).

Examples:

| Screen / viewmodel | Forwarded frames |
|---|---|
| `GameBallActivity.createObserver$lambda$1` | command `101400` raw; command `4` -> `loonaModeChange`; command `12` -> `LoonaGrowth.loonaDataChange` |
| `AutoRechargeViewModel.disposableData$lambda$0` | command `100600` and `102900` raw |
| `QuestFragment` / `newgamephoto` fragments | selected game/mode responses raw |
| `AiTakeGuideActivity`, `VoiceCommandActivity` | raw byte events for guide/voice flows |

### 3.3 Why this design exists

The Java layer owns:

- Socket connection, TLS, heartbeat, queueing.
- Auth and initialization.
- Mode/battery/error state and UI-driven screens.
- Cloud updates.

The Flutter module (`package:flutter_module`) owns many new UI flows (games, voice command, face editing, multi-Loona, path planning, tasks, slingshot, magic, etc.). It sends raw robot commands through `BinaryCodec` and parses raw responses. Native mode/OS events are sent as structured MethodChannel messages.

---

## 4. Native → Flutter Structured Payloads

Observed payload shapes (from Java call sites):

| Method | Payload example | Meaning |
|---|---|---|
| `sendLoonaBattery` | `{"battery": <double>}` | battery value |
| `sendLoonaState` | `{"state": <int>}` | connection/device state |
| `sendLoonaGuide` | `{"guideType": <int>}` | guide state |
| `sendLoonaOS` (field `sendLoonaOsState`) | `{"os": <bool>}` | OS state |
| `sendEventShow` | `{"show": <object>}` | event visibility |
| `loonaModeChange` | `{"loonaMode": <int>}` | `SocketManager.BRAIN_MODEL` |
| `receiveHeartOSInfo` | `{"loonaOS": "<text or empty>"}` | OS text from `OsUtils.getOsText` |
| `getCommonInitState` response | `{"voice_language":"...","cos_server":"...","skin":"..."}` | initial language/COS/skin |
| `getLoonaMode` response | `{"loonaMode": <int>}` | current mode |
| `setSkin` | `{"skin": <skinId>}` | skin change |
| `jumpDrawPathVC` | method call | open path drawing screen |
| `tap_loona` / `tap_recharge` / `tap_event` | method/args | analytics/tap events |

`receiveHeartOSInfo` is produced when `MonitorDeviceUtils.osTextStateChange` changes; screens call `OsUtils.getOsText(BRAIN_OS_ID, callback)` and send `loonaOS` to Flutter.

---

## 5. Listener Coverage (All Observed Implementations)

Full table is in [appendix-c-flutter-listeners.md](appendix-c-flutter-listeners.md). Summary by area:

### 5.1 Home / global

- `QuestFragment$initView$1`: handles `can_enter`, `canEnterGame`, `enterAiTalk`, `eventData`, `getCommonInitState`, `getGPTAuthorized`, `getLeftRightSpace`, `getLockTaskList`, `getLoonaMode`, `getPostDataWithDic`, `getServerInfo`, `muteAudio`, `setActionTypeDic`, `setGPTAuthorized`, `showTabUi`, `taskPlayAudio`, `upLoadLockId`, `user_loona_stata`, raw byte forwarding.
- `HomeFragment$initView$1`: `getCommonInitState`, `getLeftRightSpace`, `tap_recharge`, `tap_event`, `tap_loona`.
- `LoonasActivity$initView$1`: `back_pop`, `bindLoona`, `getCommonInitState`, `getLoonaMode`, `getLoonas`, `openConnectLoona`, `setInteractLoona`, `updateNickName`.
- `TranslucentFlutterActivity$initView$1`: `back_pop`, `getCommonInitState`, `getUpdateInfo`, `reconnect`.
- `NewHelpAndSupportActivity$initView$1`: `back_pop`, `getCommonInitState`, `getPostDataWithDic`, `setActionTypeDic`; builds web URLs with `app_version`, `plat=android`, `issue_plat`, `sn`, `user_id`, `lan`.
- `VoiceCommandActivity$initView$1`: `back_pop`, `getCommonInitState`, `getPostDataWithDic`, `openConnectLoona`, `setActionTypeDic`.
- `AiTakeGuideActivity$initView$1`: `aitalk_guide_skip`, `back_pop`, `getCommonInitState`, `getIATalkGuideTargetPos`, `getPostDataWithDic`.

### 5.2 Games

- `BullfightActivity`: `back_pop`, `canEnterGame`, `getCommonInitState`, `getHistory`, `getInProgress`, `getLastweek`, `getLoonaMode`, `getServerInfo`, `uploadScore`.
- `NewFishingActivity`: `back_pop`, `canEnterGame`, `getCommonInitState`, `getLoonaMode`, `getPostDataWithDic`.
- `GameBallActivity`, `LaserTrackActivity`, `ThugActivity`: `back_pop`, `canEnterGame`, `getCommonInitState`, `getLoonaMode`.
- All have raw byte forwarding.

### 5.3 Photo / inner-world fragments

- `AnswerBookFragment`: `backSuccess`, `getCommonInitState`.
- `DanGongFragment`: `backSuccess`, `flutterSetLayer`, `getBullets`, `getCommonInitState`, `guide` (`guideMethodName`), `isGuide` (`guideName`), `updateBullets`.
- `FeedFragment`: `backState`, `canBack`, `backSuccess`, `eventTracking`, `getCommonInitState`, `guide`, `isGuide`.
- `MagicFragment`: same as Feed plus `收到魔法引导命令` string.
- `TickleFragment`: `backSuccess`, `getCommonInitState`.

### 5.4 Settings / utilities

- `AutoRechargeActivity`: `getCommonInitState`, `jumpDrawPathVC`, `rechargePathData`.
- `FaceHomeActivity`: `back_pop`, `getCommonInitState`, `getFaces`.
- `RunPathPlanningActivity`: `getCommonInitState`.
- `VideoControlIntranetActivity`: `back_pop`, `getCommonInitState`, `reconnect`.

---

## 6. WebView JavaScript Bridge in `SkillHomeActivity`

In addition to Flutter, `SkillHomeActivity` exposes a JavaScript interface to WebView content:

```java
class JavaScriptInterface {
    @JavascriptInterface
    public void voiceCommand(String json) { ... }
}
```

`voiceCommand` parses JSON into a `Map` and handles `type`:

| `type` value | Behavior |
|---|---|
| `"execute"` | If connected: `SkillViewModel.sendLoonaVoiceIntent(data)` -> command `101300`, payload `I32(2) || UTF8(data)` |
| `"help"` | `DialogFactory.showSkillGuideDialog(activity)` |
| `"exit"` | `finish()` |
| `"setLan"` | Parses `data.language` and `data.mark`, calls `DialogFactory.setLoonaLexLanguage(activity, LoonaLanguage)` |
| `"eventTracking"` | `AppViewModel.postDataPointApp(data)` |

WebView skill URLs include:

- `web/Boxoftricks/voicecontrol?platform=android&user_id=...&sn=...`
- `loonaweb.keyirobot.cn/web/skill/backbtn`
- `loonaweb.keyirobot.cn/web/skill/jumpVoiceList`

---

## 7. Custom Interaction Details

### 7.1 Multi-Loona flow

`LoonasActivity$initView$1.messageChannel`:

- `getLoonas`: `setResult(result); setRequestType(1); LoonasViewModel.postUserRobot()`.
- `openConnectLoona`: `MonitorDeviceUtils.titleConnectBrainClick(..., 0, ...)`, replies success.
- `updateNickName`: `DialogFactory.setLoonaNameDialog(...)` with callback.
- `getLoonaMode`: replies `{"loonaMode": SocketManager.BRAIN_MODEL}`.
- `setInteractLoona`: reads `act_type` and `slave_sn`:
  - `act_type == "1"`: `setRequestType(2); postUserRobot()`.
  - else: map `{robot_num_one: <MmkvManager.getApSN()>, robot_num_two: slave_sn, type:"2"}` -> `postRobotPair`.
  - after pairing result: map `{bind_id: group_id, name: loonaName, sn: slave_sn}` -> `sendLoonaPeiDui` -> command `13`.
- `bindLoona`: starts onboarding activity.
- `getCommonInitState`: replies voice_language, cos_server, skin.

### 7.2 Auto-recharge / path planning

`AutoRechargeActivity$initView$1.messageChannel`:

- `getCommonInitState`: replies `{"skin": ...}` (in this handler).
- `getRechargePathData`: returns result, shows loading, calls `AutoRechargeViewModel.sendRechargePathCommand()` (`100600/20`), starts timeout.
- `jumpDrawPathVC`: starts path drawing activity; sends `CommDataFactory.sendCommand(102900, assembleOneIntCommand(1))` (when not `photoDebug`), starts timeout.

### 7.3 Face

`FaceHomeActivity$initView$1`:
- `getCommonInitState`, `back_pop`, `getFaces`.
- `getFaces` returns `face_array` from stored `LoonaSystemData`.

### 7.4 Game response/forwarding pattern

For Flutter games, native activity usually:

1. Registers a `MessageChannelListener`.
2. In `byteMessageChannel`, forwards raw frame to robot.
3. In `createObserver`, listens to `SocketManager` events:
   - command `4` -> `loonaModeChange` map.
   - game command -> raw `sendByteMessage`.
   - `404`/others -> UI/dialog logic.
4. On `breakConnect`, sends `loonaModeChange`/disconnect message to Flutter.

---

## 8. Known Unknowns

- Exact full `.dart` logic and method arguments for every Flutter screen are not recovered (Dart AOT decompilation incomplete).
- Channel `JSONMessageCodec` / `BinaryCodec` names look like codec names; their exact Flutter-side `BasicMessageChannel` construction was not inspected (only native-side names confirmed).
- Some MethodChannel fields (`sendShowIcon`, etc.) may be used dynamically via map keys; full runtime call set not captured.
