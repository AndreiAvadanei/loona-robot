# 06 — System Settings Command `100600` (`0x000188F8`)

Command `100600` is the robot’s main settings/configuration envelope. Every payload begins with a **4-byte little-endian subcommand**.

```text
LE32(4 + payload_after_subcommand) | LE32(100600) | LE32(subcommand) | data
```

`SYSTEM_SETTING = 100600`; `sendSettingCommand(actionId, contentId, contentIdType)` is the generic builder:

```text
subcommand = actionId (4-byte LE)
if contentId >= 0:
    if contentIdType == 1: append LE32(contentId)
    else if contentIdType == 2: append LE16(contentId)   # 2-byte short, LE
```

---

## 1. Subcommand Reference

| Subcommand | Builder | Payload after subcommand | Response | Purpose / evidence |
|---:|---|---|---|---|
| `1` | `sendSettingCommand(1, -1, 0)` | none | — | Factory reset (`SYSTEM_SETTING_RESET`); `RestoreFactorySettingsActivity` |
| `2` | `sendSettingCommand(2, value, 2)` | `LE16(value)` | — | Brightness (`SYSTEM_SETTING_BRIGHTNESS`); UI slider 10..100 |
| `3` | `sendSettingCommand(3, value, 2)` | `LE16(value)` | — | Volume (`SYSTEM_SETTING_VOLUME`); UI slider 10..100 |
| `4` | `sendLoonaSystemCommand()` | none | `LE32(4)` + UTF-8 JSON (`RobotSystemInfoBean`) | Get system info (`SYSTEM_SETTING_GET_INFO`); also sent at handshake |
| `8` | `sendSettingLoonaLanguage(json)` | UTF-8 JSON | `LE32(8)` + `LE32(status)` | Language change; JSON from `DialogFactory.setLoonaLexLanguage` |
| `9` | `sendSettingRecharge(json)` | UTF-8 JSON | `LE32(9)` + `LE32(status)` | Auto-recharge settings; `AutoRechargeViewModel` |
| `10` | `sendFaceMasterName(json)` | UTF-8 JSON | — | Owner/face-master profile; `GuideFirstViewModel` |
| `11` | `sendLoonaTimeZoneCommand()` | UTF-8 JSON `{"time_zone":int}` | `LE32(11)` + `LE32(status)` | Timezone |
| `12` | `sendLoonaListenCommand(int)` | `LE32(value)` | `LE32(12)` + `LE32(status)` | Active listening (`listen_actively`) |
| `13` | `sendBehaviorSetting(int)` | `LE32(value)` | `LE32(13)` + `LE32(status)` | Behavior setting (`behavior_settings`) |
| `14` | `sendGptSettingCommand(int)` | `LE32(value)` | `LE32(14)` + `LE32(status)` | GPT setting (`auto_gpt`) |
| `15` | `sendLoonaTimbreVoice(json)` | UTF-8 JSON | `LE32(15)` + `LE32(status)` | Voice timbre |
| `17` | `sendLoonaCommCommand(json)` | UTF-8 JSON (`{"System_lang":"..."}` observed) | — | System language |
| `18` | `sendLoonaVisionCommand(json)` | UTF-8 JSON | `LE32(18)` + `LE32(status)` | Vision/image-text settings |
| `19` | `sendLoonaGptOrListenerCommand(json)` | UTF-8 JSON | `LE32(19)` + `LE32(status)` | GPT / listener mode |
| `20` | `sendRechargePathCommand()` | none | `LE32(20)` + UTF-8 JSON `{"path_list": ...}` | Get auto-recharge paths |

Unobserved subcommands: `5`, `6`, `7`, `16` are not used by any inspected builder. Constants do not define them in `CommDataFactory`.

### 1.1 Byte examples

Factory reset:
```text
08 00 00 00  F8 88 01 00  01 00 00 00
```
`length=8`: 4-byte command + 4-byte subcommand.

GET_INFO:
```text
08 00 00 00  F8 88 01 00  04 00 00 00
```

Brightness 50:
```text
0A 00 00 00  F8 88 01 00  02 00 00 00  32 00
```
`length=10`: 4 command + 4 subcommand + 2 short.

`sendSettingCommand(4, -1, 0)` produces the same bytes as `sendLoonaSystemCommand()`.

---

## 2. Subcommand Details

### 2.1 Subcommand `2` — Brightness

- UI caller: `SettingRobotAdapter$onBindViewHolder$1.onStopTrackingTouch()`.
- It clamps SeekBar progress to `10..100` and calls:
  ```text
  SettingRbFgViewModel.sendSettingCommand(2, progress, 2)
  ```
- Payload: `LE32(2) || LE16(progress)`.
- The app also stores displayed brightness in `MmkvManager` (`getRobotBrightness()` used by `SettingRoBotFragment.initData`).

### 2.2 Subcommand `3` — Volume

- Same adapter path:
  ```text
  SettingRbFgViewModel.sendSettingCommand(3, progress, 2)
  ```
- Payload: `LE32(3) || LE16(progress)`.

### 2.3 Subcommand `4` — GET_INFO / `RobotSystemInfoBean`

Request has no data after subcommand.

Response body:

```text
LE32(4) || UTF-8 JSON object
```

`MonitorDeviceUtils.disposableData` reads `bytesToInt(body, 0)` as subcommand `4`; the remaining bytes (`body[4:]`) are parsed as `RobotSystemInfoBean`.

`RobotSystemInfoBean` fields (OBSERVED):

| Field | Type | Notes |
|---|---|---|
| `auto_exit_charge_max_battery` | int | auto recharge exit threshold |
| `auto_gpt` | int | GPT auto setting |
| `battery` | String | battery text/value |
| `behavior_settings` | int | behavior setting |
| `brightness` | String | brightness |
| `face` | String | face setting |
| `face_array` | List | face data array |
| `face_call` | int | face/call setting |
| `hello_exit_charge_max_battery` | int | hello/exit charge threshold |
| `image_text` | int | vision text toggle |
| `image_text_chat` | int | vision/text chat toggle |
| `is_auto_drive_out` | int | auto drive-out flag |
| `is_auto_recharge` | int | auto recharge flag |
| `is_hello_auto_drive_out` | int | hello auto drive-out |
| `is_no_inter_auto_recharge` | int | no-interaction auto recharge |
| `listen_actively` | int | active listening |
| `not_disturb_end_time` | int | do-not-disturb end |
| `not_disturb_start_time` | int | do-not-disturb start |
| `recharge_battery` | int | recharge battery threshold |
| `recharge_failed_twice_paths` | List | failed recharge paths |
| `recharge_minutes` | int | recharge duration |
| `recharge_priority` | int | recharge priority |
| `voice` | `VoiceBean` | `{locale:String, voice:String}` |
| `volume` | String | volume |

Handler behavior:

1. Logs `SYSTEM_SETTING_GET_INFO json==<json>`.
2. If `recharge_failed_twice_paths` is non-empty, joins entries with `,` and calls `showAutoReChargeDialog(2, joined)`.
3. If `voice` non-null and top activity exists:
   - Calls `POST /api/v1/robot/setvoicelanguage` with `{"voice_language": voice.locale}` (signed cloud request), from `MonitorDeviceUtils$disposableData$lambda$0$5$0...`.
4. Stores raw JSON in `MmkvManager.setLoonaSystemData(json)`.

The same JSON is used by Flutter screens (`FaceHomeActivity` reads `face_array` from `MmkvManager.getLoonaSystemData()`; `SettingRoBotFragment`/home UI reads settings).

### 2.4 Subcommand `8` — Robot language

**Builder:** `sendSettingLoonaLanguage(String json)`.

**Payload JSON keys** (from `DialogFactory.setLoonaLexLanguage$1$invokeSuspend...postCuteBindApp$4`):

```json
{
  "locale": "<LoonaLanguage.language>",
  "token": "<CuteBindApp.bind_token>",
  "timestamp": "<CuteBindApp.timestamp>",
  "user_id": "<MmkvManager.getUserId() as string>"
}
```

Flow:

1. `DialogFactory.setLoonaLexLanguage` first obtains `CuteBindApp` via `POST /api/v1/user/cutebindapp` (cloud token/timestamp).
2. Builds JSON with language `locale`, `token`, `timestamp`, `user_id`.
3. Calls `sendSettingLoonaLanguage(json)` -> `100600` + `[8]` + JSON.

**Response:** `LE32(8) || LE32(status)`.

Handler in `MonitorDeviceUtils`:
- Reads status at offset 4.
- `0`: success path. If stored `AppDataManager.getLastLoonaLanguage()` exists, updates `MmkvManager.setLoonaSettingLanguage(language)` and `setLoonaSettingLanguageName(mark)`; marks `DialogFactory.saveLanguageFirst(2)`; dismisses `SETTING_LOONA_LANGUAGE`; shows success toast; notifies `SkillHomeActivity`, `QuestFragment`, or `VoiceCommandActivity` depending on top activity.
- Non-zero: shows failure toast (`loona_setting_lg_failed`).

### 2.5 Subcommand `9` — Auto-recharge settings

**Builder:** `sendSettingRecharge(String json)`.

**Payload JSON keys** (observed in `AutoRechargeActivity` listener):

```json
{
  "is_auto_recharge": 0,
  "recharge_priority": 0,
  "recharge_battery": 0,
  "recharge_minutes": 0,
  "is_no_inter_auto_recharge": 0,
  "is_auto_drive_out": 0,
  "is_hello_auto_drive_out": 0,
  "auto_exit_charge_max_battery": 0,
  "hello_exit_charge_max_battery": 0,
  "not_disturb_start_time": 0,
  "not_disturb_end_time": 0
}
```

**Response:** `LE32(9) || LE32(status)`.

`AutoRechargeViewModel.disposableData$lambda$0`:
- Reads subcommand; if `9`, reads status at offset 4, posts `rechargeResult` LiveData.
- It also forwards the full raw frame (`I32(command) || body`) to Flutter via `sendByteMessage` when a body exists.

### 2.6 Subcommand `10` — Owner / face-master profile

**Builder:** `sendFaceMasterName(String json)`.

**JSON keys** from `GuideFirstViewModel.sendFaceMasterName`:

| Key | Value in observed guide flow |
|---|---|
| `index` | `0` (integer) |
| `myName` | `""` |
| `birthday` | `""` |
| `gender` | `""` |
| `likeColor` | `new Object()` serialized by `JsonTricks` |
| `luckyNum` | `""` |
| `otherInfo` | `""` |

Payload: `LE32(10) || UTF8(json)`.
No response handler observed in `MonitorDeviceUtils`.

### 2.7 Subcommand `11` — Timezone

**Builder:** `sendLoonaTimeZoneCommand()`.

Payload JSON:

```json
{"time_zone": 8}
```

`time_zone` is integer hours from `CommDataFactory.getTimeZone()`:
`TimeZone.getDefault().getOffset(now) / 60 / 60 / 1000`.

**Response:** `LE32(11) || LE32(status)`.
Handler logs `发送时区数据成功` for status 0, `发送时区数据失败` otherwise; no UI toast.

### 2.8 Subcommand `12` — Active listening

**Builder:** `sendLoonaListenCommand(int value)`.

Payload: `LE32(12) || LE32(value)`. ViewModel `InitiativeListenViewModel.sendListenCommand(int)` forwards UI value.

**Response:** `LE32(12) || LE32(status)`; `[12] + status` posted to `listenResult`.

Source UI values in `InitiativeListenActivity` are 0/1/2-style states from `listen_actively`; the code toggles between them and sends the selected integer. (Exact semantic labels of 1 vs 2 are not recovered.)

### 2.9 Subcommand `13` — Behavior setting

**Builder:** `sendBehaviorSetting(int value)`.

Payload: `LE32(13) || LE32(value)`.

**Response:** `LE32(13) || LE32(status)`; `BehaviorSettingViewModel` posts status to `behaviorSettingResult`.

`BehaviorSettingActivity` toggles UI state based on `behavior_settings` and sends the new int.

### 2.10 Subcommand `14` — GPT setting

**Builder:** `sendGptSettingCommand(int value)`.

Payload: `LE32(14) || LE32(value)`.

**Response:** `LE32(14) || LE32(status)`; `GptSettingViewModel` posts status to `listenResult`.

`GptSettingActivity` toggles `auto_gpt` (0/1-style) and sends value. `QuestFragment` Flutter handler also calls `sendGptSettingCommand(int)`.

### 2.11 Subcommand `15` — Voice timbre

**Builder:** `sendLoonaTimbreVoice(String json)`.

**Payload JSON keys** from `DialogFactory.showLoonaTimbreDialog$lambda$2$0...postCuteBindApp$4`:

```json
{
  "locale": "<current language locale>",
  "voice": "<selected voice>",
  "token": "<CuteBindApp.bind_token>",
  "timestamp": "<CuteBindApp.timestamp>",
  "user_id": "<MmkvManager.getUserId() as string>"
}
```

Flow similar to language:
1. `POST /api/v1/user/cutebindapp` to get bind token/timestamp.
2. Build JSON.
3. `sendLoonaTimbreVoice(json)` -> `100600` `[15]` + JSON.

**Response:** `LE32(15) || LE32(status)`.
`MonitorDeviceUtils`: status 0 dismisses `SETTING_LOONA_TNBRE_LANGUAGE` and shows success; non-zero shows failure.

### 2.12 Subcommand `17` — System language

**Builder:** `sendLoonaCommCommand(String json)`.

Observed JSON from `MonitorDeviceUtils` handshake and `SettingSystemFragment`:

```json
{"System_lang":"<LanguageUtils.getLanguage()>"}
```

Payload: `LE32(17) || UTF8(json)`.
No specific response handler in `MonitorDeviceUtils`.

### 2.13 Subcommand `18` — Vision / image-text

**Builder:** `sendLoonaVisionCommand(String json)`.

**Payload JSON** from `LoonaVisionViewModel.sendLoonaVisionCommand(int imageText, int imageTextChat)`:

```json
{"image_text": 0, "image_text_chat": 0}
```

**Response:** `LE32(18) || LE32(status)`; `LoonaVisionViewModel` posts status to `listenResult`.

### 2.14 Subcommand `19` — GPT / listener composite

**Builder:** `sendLoonaGptOrListenerCommand(String json)`.

Observed JSON from `DialogFactory.showLoonaGptDuiHua$lambda$1`:

```json
{"auto_gpt": 0, "image_text": 0}
```

**Response:** `LE32(19) || LE32(status)`.

`MonitorDeviceUtils`: status 0 saves GPT dialog state, dismisses `GPT_LISTEN_OPEN_DIALOG`, shows success; non-zero shows failure. Also `GptSettingViewModel` may observe status 14 separately.

### 2.15 Subcommand `20` — Recharge paths

**Builder:** `sendRechargePathCommand()` with no data.

**Response:** `LE32(20) || UTF8(JSON)` where JSON contains `path_list`.

`MonitorDeviceUtils` handler for subcommand 20:
- Parses `body[4:]` as `Map` via `JsonTricks.jsonToMap` with a generic `Map<String,Object>` type.
- Reads `map["path_list"]`.
- Iterates `ActivityUtils.getActivityList()`; if a `MainActivity2` is found, calls `homeFragment.showHomeAutoRecharge(pathList)`.
- Logs `json111111111111==<json>`.

`AutoRechargeViewModel` also handles subcommand 20:
- Reads `body[4:]` as UTF-8 string and posts `rechargePathResult`.

---

## 3. Settings Response Routing Summary

| Subcommand response | Handler(s) |
|---|---|
| `4` + JSON | `MonitorDeviceUtils` (parse + voice sync + MMKV); `SettingRbFgViewModel` also handles `100600` responses generally |
| `8` + status | `MonitorDeviceUtils` (language UI logic) |
| `9` + status | `AutoRechargeViewModel` |
| `11` + status | `MonitorDeviceUtils` (log only) |
| `12` + status | `InitiativeListenViewModel` |
| `13` + status | `BehaviorSettingViewModel` |
| `14` + status | `GptSettingViewModel` |
| `15` + status | `MonitorDeviceUtils` (timbre UI) |
| `18` + status | `LoonaVisionViewModel` |
| `19` + status | `MonitorDeviceUtils` (GPT listener UI) |
| `20` + JSON | `MonitorDeviceUtils` + `AutoRechargeViewModel` |

`RestoreFactorySettingViewModel` also observes `100600` responses for the reset flow; it logs subcommand/content and sets `unBandingRobotSuccess` when reset-related response observed (string constant `"20"` appears in this handler).

---

## 4. Settings UI Classes and Methods

| UI / ViewModel | Relevant methods and fields |
|---|---|
| `SettingRoBotFragment` | `initData`, `initClick`, `showPickUpDialog`, `showLoonaTimbreDialog`, `setLoonaBatterData`; reads `MmkvManager.getRobotBrightness/Volume`, `SocketManager.BRAIN_ELECTRICITY` |
| `SettingRobotAdapter$onBindViewHolder$1` | `onStopTrackingTouch`: brightness/volume slider -> `sendSettingCommand(2/3, progress, 2)` |
| `SettingRbFgViewModel` | `sendSettingCommand`, `postUpdRobotName`, `postUserRobot`, `sendIMUCommand`, `sendCalibrationCommand`, `disposableData` handles `100300`, `100600`, `101900` |
| `AutoRechargeActivity` / `AutoRechargeViewModel` | `sendRechargeCommand(json)` -> `sendSettingRecharge`; `sendRechargePathCommand()`; `disposableData` handles `100600/9`, `100600/20`, `102900`; forwards raw frames to Flutter |
| `BehaviorSettingActivity` / `BehaviorSettingViewModel` | `sendBehaviorSetting(value)`; response `100600/13` |
| `GptSettingActivity` / `GptSettingViewModel` | `sendGptSettingCommand(value)`; response `100600/14` |
| `InitiativeListenActivity` / `InitiativeListenViewModel` | `sendListenCommand(value)`; response `100600/12` |
| `LoonaVisionActivity` / `LoonaVisionViewModel` | `sendLoonaVisionCommand(imageText, imageTextChat)`; response `100600/18` |
| `RestoreFactorySettingsActivity` / `RestoreFactorySettingViewModel` | `sendSettingCommand(1, -1, 0)`; `postUnbindRobot`; observes `100600` |
| `RobotCalibrationActivity` / `RobotCalibrationViewModel` | `sendIMUCommand` -> `sendCalibrationCommand(101900)`; handles `101900` + `404` codes `5001`/`5002` |
| `RobotIMUCalibrationActivity` / `RobotIMUCalibrationViewModel` | `sendIMUCommand(100300)`; handles `100300` + `404` code `4008` |

---

## 5. JSON Data Models

### 5.1 `RobotSystemInfoBean.VoiceBean`

```text
locale: String
voice: String
```

### 5.2 `QuestFragment` / Flutter init state

`getCommonInitState` response map (used by Flutter):

```json
{
  "voice_language": "<MmkvManager.getLoonaSettingLanguage()>",
  "cos_server": "<ApiHelper.getNewBaseFileUrl2()>",
  "skin": "<SkinManager.getCurrentSkinId()>"
}
```

### 5.3 Face data

`FaceHomeActivity$initView$1.messageChannel` returns `face_array` from stored system JSON (`MmkvManager.getLoonaSystemData()`), and logs `dataList`/`loonaSystemData` before sending to Flutter.

---

## 6. Unresolved Details

- Exact numeric semantics of `listen_actively` values (1 vs 2) and `behavior_settings` bitfields are not established beyond UI toggles.
- Subcommand `8`/`15` token validation on the robot is inferred from the payload containing cloud-issued `token`, `timestamp`, `user_id`; robot-side verification is not in the app.
- Some settings screens use `photoDebug` to bypass connection/model checks; see [12-hidden-debug-security.md](12-hidden-debug-security.md).
