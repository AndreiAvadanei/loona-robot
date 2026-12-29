# 05 — Complete Robot Command Reference (`CommDataFactory`)

This file enumerates every command-building method in `com.keyitech.cutedogbot.socket.CommDataFactory`. “I32” means a 4-byte little-endian signed integer; “I16” means a 2-byte little-endian signed short; all strings are UTF-8 unless noted.

---

## 1. Common Helpers

| Helper | Behavior |
|---|---|
| `assembleOneIntCommand(int v)` | returns `I32(v)` |
| `assembleTwoIntCommand(int a, int b)` | returns `I32(a) || I32(b)` |
| `mergeBytes(byte[][] arrays)` | concatenates all byte arrays |
| `byteMerger(byte[] a, byte[] b)` | concatenates two byte arrays |
| `isBrainConnect()` | returns `MmkvManager.getPhotoDebug() || SocketManager.isConnect()` |
| `requestBrainConnect()` | only logs `"requestBrainConnect"`; does not open a connection |
| `addDataSync(int command)` | `SendDataBean(command)` -> `SocketManager.addDataSync(bean)` |
| `addDataSync(int command, byte[] body)` | `SendDataBean(command, body)` -> `SocketManager.addDataSync(bean)` |
| `addDataSync(byte[] body, int type)` | `SendDataBean(body, type)` -> `SocketManager.addDataSync(bean)` (used for raw Flutter frames) |
| `addDataSync(int priority, SendDataBean bean)` | queue with explicit priority (`-2`, `-1`, `0`) |
| `sendCommand(int command, byte[] body)` | if `isBrainConnect()` -> `addDataSync(command, body)`; else `requestBrainConnect()` |
| `sendByteBufferCommand(byte[] body, int type)` | if `isBrainConnect()` -> `addDataSync(body, type)`; else request reconnect |

### 1.1 Command ID encoding

For every method below, the final frame is:

```text
LE32(4 + body.length) | LE32(command) | body
```

The `comm.body` in the table below is what this file calls **payload**. The command ID is written separately by `SendDataBean.parse()`.

### 1.2 Raw `type = 1` frame path

`sendByteBufferCommand(body, 1)` is used by every Flutter `byteMessageChannel` listener. It creates `SendDataBean(body, type=1)`; `parse()` then writes:

```text
LE32(body.length) | body
```

The Flutter caller must supply `body = LE32(command) || payload`. This is the only observed use of `type != 0`.

---

## 2. Exhaustive `send*` Method Table

| Method | Command | Payload (`body`) | Caller / purpose |
|---|---:|---|---|
| `sendAskVersionCommand()` | `8` (`0x08`) | none | MonitorDeviceUtils init, ControlRemoteNewViewModel |
| `sendBatteryCommand()` | `3` (`0x03`) | none | battery request |
| `sendBindingCommand(String action)` | `7` (`0x07`) | `action` UTF-8 string (actual caller passes Wi-Fi JSON) | `RobotNetworkingActivity.sendWifiInfo` |
| `sendBullfightCommand(int action)` | `101000` (`0x18A88`) | `I32(action)` | `BullfightViewModel.sendCommendMode` |
| `sendCalibrationCommand(int actionId)` | `101900` (`0x18E0C`) | `I32(actionId)` if `actionId >= 0` | `RobotCalibrationViewModel`, `SettingRbFgViewModel` |
| `sendCalibrationCommand` (guard) | — | if `actionId < 0`, returns without send | — |
| `sendChatGptAnswerCommand(int answer)` | `101800` (`0x18DA8`) | `I32(4) || I32(answer)` | `InnerWorldActivity` (multiple buttons + handler) |
| `sendChatGptCommand(int command)` | `101800` (`0x18DA8`) | `I32(command)` | `ChatGptCreateGameViewModel`, `ChatGptDetailViewModel` |
| `sendChatGptCommand(int command, String json)` | `101800` (`0x18DA8`) | `I32(command) || UTF8(json)` | ChatGPT viewmodels / EncyclopediaActivity |
| `sendCommand(int command, byte[] body)` | caller-supplied | `body` | generic; if not connected only logs |
| `sendCommandPlusSkill(int a, int b)` | `100800` (`0x189C0`) | `I32(a) || I32(b)` | photo/skill two-int form |
| `sendContinueCommand(int command, byte[] body)` | caller-supplied | `body` | `AppsViewModel.sendSwitchGameModel` passes command = current game model, body = `I32(1)` |
| `sendControlCommand(int a)` | `100900` (`0x18A24`) | `I32(a)` | control subcommand |
| `sendControlCommand(int a, int b)` | `100900` (`0x18A24`) | `I32(a) || I32(b)` | control subcommand + value |
| `sendControlCommand(int a, String s)` | `100900` (`0x18A24`) | `I32(a) || UTF8(s)` | video/control JSON |
| `sendControlCommand(byte[] body)` | `100900` (`0x18A24`) | `body` | generic control bytes |
| `sendControlCommand2(int a, String s)` | `102900` (`0x191F4`) | `I32(a) || UTF8(s)` | `RunPathPlanningWebRtc.sendMsg/sendVideoAnswer` |
| `sendControlCommand2(byte[] body)` | `102900` (`0x191F4`) | `body` | generic path-planning control |
| `sendControlCommandRemote(int a, KvsUtilsImpl kvs)` | `100900` (`0x18A24`) | `I32(a)` -> `SendDataBean` -> `kvs.sendMessage(bean)` | remote control over KVS/Agora |
| `sendControlCommandRemote(int a, int b, KvsUtilsImpl kvs)` | `100900` (`0x18A24`) | `I32(a) || I32(b)` over `sendMessage` | remote control |
| `sendControlCommandRemote(int a, String s, KvsUtilsImpl kvs)` | `100900` (`0x18A24`) | `I32(a) || UTF8(s)` over `sendMessage` | remote video |
| `sendAllControlCommand(int a,int b,int c,int d,int e,int f,int g)` | `100900` (`0x18A24`) | `I32(a)..I32(g)` | `ControlRemoteNewViewModel.sendAllCommand`: `[100, speed, radian, leftWaist, rightWaist, leftEar, rightEar]` |
| `sendAllControlCommandRemote(int a..int g, KvsUtilsImpl kvs)` | `100900` (`0x18A24`) | same 7 ints over `sendMessage` | remote all-control |
| `sendDanceCommand(int action)` | `100000` (`0x186A0`) | `I32(action)` if `action >= 0` | `AppsFragment.enterDanceCommand* / exitDanceCommand` |
| `sendEnterLaserTrackModeCommand(int action)` | `100500` (`0x18894`) | `I32(action)` | `LaserTrackViewModel.sendCommendMode` |
| `sendFaceMasterName(String json)` | `100600` (`0x188F8`) | `I32(10) || UTF8(json)` | `GuideFirstViewModel.sendFaceMasterName` |
| `sendFishingGameCommand(int action)` | `102300` (`0x18F9C`) | `I32(action)` | `FishingModel.sendCommendMode` |
| `sendGameBallCommand(int action)` | `101400` (`0x18C18`) | `I32(action)` | `GameBallViewModel.sendCommendMode` |
| `sendGptSettingCommand(int value)` | `100600` (`0x188F8`) | `I32(14) || I32(value)` | `GptSettingViewModel`, `QuestFragment$initView$1` (Flutter) |
| `sendGuideCommand(int c)` | `100400` (`0x18830`) | `I32(c)` | guide flows |
| `sendGuideCommand(int c, int c2)` | `100400` (`0x18830`) | `I32(c) || I32(c2)` | guide flows |
| `sendGuideCommand(int c, String s)` | `100400` (`0x18830`) | `I32(c) || UTF8(s)` | guide flows |
| `sendGuideCommand(byte[] body)` | `100400` (`0x18830`) | `body` | guide flows |
| `sendHabitCommand(int action)` | `200000` (`0x30D40`) | `I32(action)` if `action >= 0` | no Java caller found in inspected DEX |
| `sendHamsterGameCommand(int action)` | `102400` (`0x19000`) | `I32(action)` | `HamsterModel.sendCommendMode` |
| `sendIMUCommand(int action)` | `100300` (`0x187CC`) | `I32(action)` if `action >= 0` | `RobotIMUCalibrationViewModel`, `SettingRbFgViewModel` |
| `sendLoonaCommCommand(String json)` | `100600` (`0x188F8`) | `I32(17) || UTF8(json)` | handshake `System_lang`, `SettingSystemFragment` language change |
| `sendLoonaGptOrListenerCommand(String json)` | `100600` (`0x188F8`) | `I32(19) || UTF8(json)` | `DialogFactory.showLoonaGptDuiHua` |
| `sendLoonaListenCommand(int value)` | `100600` (`0x188F8`) | `I32(12) || I32(value)` | `InitiativeListenViewModel.sendListenCommand` |
| `sendLoonaLogCommand()` | `10` (`0x0A`) | none | `LoonaProblemActivity` |
| `sendLoonaPeiDui(String json)` | `13` (`0x0D`) | `UTF8(json)` | `LoonasViewModel.sendLoonaPeiDui` (multi-Loona pairing) |
| `sendLoonaSystemCommand()` | `100600` (`0x188F8`) | `I32(4)` | handshake GET_INFO; `DialogFactory` auto-recharge dialog buttons |
| `sendLoonaTimbreVoice(String json)` | `100600` (`0x188F8`) | `I32(15) || UTF8(json)` | `DialogFactory.showLoonaTimbreDialog` |
| `sendLoonaTimeZoneCommand()` | `100600` (`0x188F8`) | `I32(11) || UTF8(JSON {"time_zone":int})` | `MonitorDeviceUtils` handshake |
| `sendLoonaVisionCommand(String json)` | `100600` (`0x188F8`) | `I32(18) || UTF8(json)` | `LoonaVisionViewModel`, `QuestFragment` Flutter handler |
| `sendLoonaVoiceIntent(String intent)` | `101300` (`0x18BB4`) | `I32(2) || UTF8(intent)` | `SkillViewModel.sendLoonaVoiceIntent`; JS WebView voice command |
| `sendPhotoRecordCommand(int action)` | `100800` (`0x189C0`) | `I32(action)` if `action >= 0` | `BaseRecordViewModel`, `VideoEditViewModel` |
| `sendPhotoRecordCommand(int action, int value)` | `100800` (`0x189C0`) | `I32(action) || I32(value)` | `BaseRecordViewModel.answerMode/startPhotoMode` |
| `sendPlayGuessGameCommand(int action)` | `101600` (`0x18CE0`) | `I32(action)` | `PlayGuessModel.sendCommendMode` |
| `sendProgramCommand(int action)` | `101200` (`0x18B50`) | `I32(action)` | `GraphicalProgramViewModel.sendExitCommand/sendJumpCommand` |
| `sendProgramSyncCommand(int type, String json)` | `101200` (`0x18B50`) | `I32(type) || UTF8(json)` | `GraphicalProgramViewModel.sendSyncDataCommand` |
| `sendQuizCommand(int action)` | `100200` (`0x18768`) | `I32(action)` if `action >= 0` | quiz mode |
| `sendRechargePathCommand()` | `100600` (`0x188F8`) | `I32(20)` | handshake, `AutoRechargeViewModel` |
| `sendSettingCommand(int actionId,int contentId,int contentIdType)` | `100600` (`0x188F8`) | `I32(actionId)`, plus `I32(contentId)` if type=1, plus `I16(contentId)` if type=2; `contentId < 0` adds no content | `SettingRbFgViewModel`, `RestoreFactorySettingViewModel` |
| `sendSettingLoonaLanguage(String json)` | `100600` (`0x188F8`) | `I32(8) || UTF8(json)` | `DialogFactory.setLoonaLexLanguage` |
| `sendSettingRecharge(String json)` | `100600` (`0x188F8`) | `I32(9) || UTF8(json)` | `AutoRechargeViewModel` |
| `sendShellGameCommand(int action)` | `101700` (`0x18D44`) | `I32(action)` | `ShellViewModel.sendCommendMode` |
| `sendSwitchLoonaServer(String json)` | `405` (`0x195`) | `UTF8(json)` | `DebugActivity$initView$1` |
| `sendThugCommand(int action)` | `101100` (`0x18AEC`) | `I32(action)` | `ThugViewModel.sendCommendMode` |
| `sendTigerGameCommand(int action)` | `101500` (`0x18C7C`) | `I32(action)` | `TigerMachineModel.sendCommendMode` |
| `sendUpdateCommand()` | `9` (`0x09`) | none | `MonitorDeviceUtils.disposableDialogState`; `ControlRemoteNewViewModel` |
| `sendByteBufferCommand(byte[] body, int type)` | `-1` in bean; raw inner body | `body` with `type=1` -> prefix `body.length` | every Flutter `byteMessageChannel` |

> `sendSwitchLoonaServer` payload is confirmed from `DebugActivity`: JSON `{"host":"tsloona.keyirobot.cn"}` or `{"host":"usloona.keyirobot.cn"}`.

---

## 3. Generic / Low-Level Builders

### 3.1 `sendCommand(int command, byte[] body)`

```text
if (isBrainConnect()) addDataSync(command, body)
else requestBrainConnect()
```

### 3.2 `sendContinueCommand(int command, byte[] body)`

Same connectivity check, but logs `切换游戏模式` + command; used by `AppsViewModel.sendSwitchGameModel(int)`:

```text
sendContinueCommand(currentGameModel, I32(1))
```

So “switch to game mode N” is `command = N`, payload `01 00 00 00`.

### 3.3 `sendControlCommand*`

All variants prefix command `100900` (`0x18A24`):

- `(int a)` -> `I32(a)`
- `(int a, int b)` -> `I32(a)|I32(b)`
- `(int a, String s)` -> `I32(a)|UTF8(s)`
- `(byte[] b)` -> `b`
- remote variants build `new SendDataBean(100900, payload)` and call `KvsUtilsImpl.sendMessage(bean)`.

`sendControlCommand2*` uses `102900` (`0x191F4`) with `I32(a)|UTF8(s)` or raw bytes.

### 3.4 `sendAllControlCommand`

Payload is seven `I32` values (`28` bytes). `ControlRemoteNewViewModel.sendAllCommand` passes:

```text
[100, speed (default 40 if <= 0), radian, leftWaist, rightWaist, leftEar, rightEar]
```

The `isNoTime` boolean controls local activity-timer behavior, not the payload.

### 3.5 `sendSettingCommand`

Exact payload cases:

```text
actionId < 0                        -> no send
contentId < 0                       -> I32(actionId)
contentId >= 0 and contentIdType=1  -> I32(actionId) || I32(contentId)
contentId >= 0 and contentIdType=2  -> I32(actionId) || I16(contentId)
other contentIdType                 -> I32(actionId)
```

Actual UI calls:

- `sendSettingCommand(1, -1, 0)` — reset (only `[1]`).
- `sendSettingCommand(2, progress, 2)` — brightness (`progress` 10..100, 2-byte LE).
- `sendSettingCommand(3, progress, 2)` — volume (`progress` 10..100, 2-byte LE).
- `sendSettingCommand(4, -1, 0)` — GET_INFO (same as `sendLoonaSystemCommand`).

### 3.6 `sendPhotoRecordCommand` action values

From `BaseRecordViewModel` (OBSERVED):

| Action | Meaning in code |
|---:|---|
| `1` | enter photo mode (`ENTER_PHOTO_MODE`) |
| `2` | quit photo mode (`QUIT_PHOTO_MODE`) |
| `3` | start photo mode (`START_PHOTO_MODE`); second int = type (`START_PHOTO_MODE_BOOK_TYPE=1`, `START_PHOTO_MODE_PLUS_TYPE=2`) |
| `4` | stop photo mode (`STOP_PHOTO_MODE`) |
| `5` | look mode (`SHOW_ME_PHOTO_MODE`) |
| `6` | share mode (`SHARE_PHOTO_MODE`) |
| `101` | home mode (`POWER_PHOTO_MODE`) |
| `106` | answer mode (`ACT_SHOOT_PHOTO_MODE`) |
| `111` | user look (`CLICK_LOOK`) |
| `112` | user share (`CLICK_SHARE`) |
| `113` | user close (`CLOSE_DIALOG`) |

### 3.7 `sendGuideCommand` and guide codes

**Corrected from caller bytecode:** the start-guide call is `sendGuideCommand(1, guideCode)` — payload `I32(1) || I32(guideCode)`. If `guideCode == 0`, `MonitorDeviceUtils.startGuide` sends `(1, 50)`. Guide activities additionally use one/two-int subcommands (`500`, `502`, `(9, modelId)`, `10`, `8`, `7`, `2`, `(5, JSON)`); see [16-actions-and-career.md](16-actions-and-career.md#51-guide-commands-100400).

Known guide codes from `CommDataFactory`:

```text
50  COMM_GUIDE_MECHANICAL
51  COMM_GUIDE_FIND_PEOPLE
52  COMM_GUIDE_FONDLE
53  COMM_GUIDE_LISTEN_NAME
60  COMM_GUIDE_FACE
90  COMM_GUIDE_LINGYANG
```

Command `100400` responses are handled in `MonitorDeviceUtils`:

```text
first int must be 1
if body.length > 4: second int == 0 -> startGuideActivity(); else toast failure
```

### 3.8 `sendIMUCommand` / `sendCalibrationCommand`

- `100300` IMU actions: `IMU_INTO=1`, `IMU_EXIT=2`, `IMU_START=7`, `IMU_STOP=8`.
- `101900` angle correction actions: `ANGLE_CORRECT_JUMP=1`, `ANGLE_CORRECT_EXIT=2`, `ANGLE_CORRECT_START=3`, `ANGLE_CORRECT_STOP=4`.

### 3.9 `sendChatGptCommand` / `sendChatGptAnswerCommand`

- `101800` with one int (`sendChatGptCommand(int)`): `I32(command)`.
- `101800` with int + JSON string: `I32(command) || UTF8(json)`.
- `101800` answer: `I32(4) || I32(answer)`.

`EncyclopediaActivity` interprets a command `101800` response as:

```text
status = bytesToInt(body, 0)
if status == 5 and (body length >= 8 ? bytesToInt(body, 4) : -1) == 0:
    start InnerWorldActivity with fromType=10
else toast
```

---

## 4. Command IDs Set by Method but Without a Dedicated Builder

These IDs exist in constants or are sent by Flutter raw frames, but no Java `send*` method wraps them:

- `101400` etc. have builders; the following do not have a direct Java builder:
  - `TICKLE_MODE 102000`
  - `FEED_MODE 102100`
  - `MAGIC_MODE 102200`
  - `DANGONG_MODE 102500`
  - `COMM_INNER_WORLD_MODEL 111300`
  - `COMM_GPT_CHAT_COMMUNITY 111301`
  - `COMM_GPT_CHAT_ENCYCLOPEDIA 111302`
  - `COMM_GPT_IMAGE 111303`
  - `HABIT_MODE 200000` (builder exists: `sendHabitCommand`, but no Java caller)
  - `COMM_SUBPACKAGE/SUIJIBBOX 401` (no direct caller)
  - `LOONAS_MODEL 123456`
  - `SUIJIDANCE 101`, `SUIJISONG 201`, `SUIJIBIAOYAN 301` (constants; no direct caller found)

These are likely driven from the Flutter module via `BinaryCodec` raw frames; Java still forwards their responses through the `SocketManager` subject or specific `byteMessageChannel` handlers.

---

## 5. Caller Map (Feature → Builder)

| Feature / screen | Builder / command |
|---|---|
| Boot/auth/init | `sendLoonaTimeZoneCommand`, `sendLoonaCommCommand`, `sendLoonaSystemCommand`, `sendAskVersionCommand`, `sendRechargePathCommand` |
| Battery | `sendBatteryCommand` |
| Wi-Fi provisioning | `sendBindingCommand` (`7`) |
| Multi-Loona pair | `sendLoonaPeiDui` (`13`) |
| Bullfight | `sendBullfightCommand` (`101000`) |
| Fishing | `sendFishingGameCommand` (`102300`) |
| GameBall | `sendGameBallCommand` (`101400`) |
| Hamster | `sendHamsterGameCommand` (`102400`) |
| Laser track | `sendEnterLaserTrackModeCommand` (`100500`) |
| Play guess | `sendPlayGuessGameCommand` (`101600`) |
| Shell game | `sendShellGameCommand` (`101700`) |
| Thug game | `sendThugCommand` (`101100`) |
| Tiger machine | `sendTigerGameCommand` (`101500`) |
| Dance | `sendDanceCommand` (`100000`) |
| Quiz | `sendQuizCommand` (`100200`) |
| Photo/record | `sendPhotoRecordCommand` (`100800`) |
| Graphical program | `sendProgramCommand`, `sendProgramSyncCommand` (`101200`) |
| Voice intent | `sendLoonaVoiceIntent` (`101300`) |
| ChatGPT | `sendChatGptCommand`, `sendChatGptAnswerCommand` (`101800`) |
| Angle calibration | `sendCalibrationCommand` (`101900`) |
| IMU calibration | `sendIMUCommand` (`100300`) |
| GPT/listener | `sendLoonaGptOrListenerCommand` (`100600/19`) |
| Vision | `sendLoonaVisionCommand` (`100600/18`) |
| Voice timbre | `sendLoonaTimbreVoice` (`100600/15`) |
| Robot language | `sendSettingLoonaLanguage` (`100600/8`) |
| Auto recharge | `sendSettingRecharge` (`100600/9`) |
| Face-master | `sendFaceMasterName` (`100600/10`) |
| Timezone | `sendLoonaTimeZoneCommand` (`100600/11`) |
| Active listening | `sendLoonaListenCommand` (`100600/12`) |
| Behavior | `sendBehaviorSetting` (`100600/13`) |
| GPT setting | `sendGptSettingCommand` (`100600/14`) |
| Visual text/vision | `sendLoonaVisionCommand` (`100600/18`) |
| Recharge paths | `sendRechargePathCommand` (`100600/20`) |
| OTA | `sendAskVersionCommand` (`8`), `sendUpdateCommand` (`9`) |
| Debug server switch | `sendSwitchLoonaServer` (`405`) |
| Remote control | `sendControlCommand*`, `sendAllControlCommand*`, `sendControlCommand2*` |
