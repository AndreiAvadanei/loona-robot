# 07 — Games, Modes, Guides, and Feature Interactions

## 1. Mode / Game Command Map

Every game/mode command below uses a 4-byte LE int action payload unless noted. Constants `*_JUMP` are `1`; `*_EXIT` are `2` where defined. `Program` also defines `SYNC = 3`. `ChatGPT` defines `SEND = 2` and `CHAT_HOME_GPT_GAME_MODE_SEND = 3`.

| Game / mode | Command ID | Constant | Java builder | Java caller |
|---|---:|---|---|---|
| Dance | `100000` | `GAME_DANCE` | `sendDanceCommand(int)` | `AppsFragment.enterDanceCommand`, `enterDanceCommand2`, `exitDanceCommand` |
| Quiz (`GAME_QW`) | `100200` | `GAME_QW` | `sendQuizCommand(int)` | no direct Java caller found |
| IMU calibration | `100300` | `IMU` | `sendIMUCommand(int)` | `RobotIMUCalibrationViewModel`, `SettingRbFgViewModel` |
| Guide request | `100400` | `COMM_GUIDE_REQ` | `sendGuideCommand(...)` | guide flows |
| Laser tracking | `100500` | `LASER_TRACK_MODE` | `sendEnterLaserTrackModeCommand(int)` | `LaserTrackViewModel.sendCommendMode` |
| System settings | `100600` | `SYSTEM_SETTING` | see [06](06-system-settings-100600.md) | settings screens |
| Photo/record/modes | `100800` | `PHOTO_MODE` | `sendPhotoRecordCommand`, `sendCommandPlusSkill` | `BaseRecordViewModel`, `VideoEditViewModel` |
| Control/remote | `100900` | `CONTROL_DRIVE_MODEL` | see [08](08-control-remote.md) | remote/control screens |
| Bullfight | `101000` | `BULLFIGHT_GAME_MODE_TYPE` | `sendBullfightCommand(int)` | `BullfightViewModel.sendCommendMode` |
| Thug game | `101100` | `THUG_GAME_MODE_TYPE` | `sendThugCommand(int)` | `ThugViewModel.sendCommendMode` |
| Graphical program | `101200` | `PROGRAM_GAME_MODE_TYPE` | `sendProgramCommand`, `sendProgramSyncCommand` | `GraphicalProgramViewModel` |
| Voice intent / inner-world voice | `101300` | `COMM_INNER_WORLD_VOICE` | `sendLoonaVoiceIntent(String)` | `SkillViewModel` |
| GameBall | `101400` | `GAMEBALL_GAME_MODE_TYPE` | `sendGameBallCommand(int)` | `GameBallViewModel.sendCommendMode` |
| Tiger machine | `101500` | `TIGERMACHINE_GAME_MODE_TYPE` | `sendTigerGameCommand(int)` | `TigerMachineModel.sendCommendMode` |
| Play guess | `101600` | `PLAYGUESS_GAME_MODE_TYPE` | `sendPlayGuessGameCommand(int)` | `PlayGuessModel.sendCommendMode` |
| Shell game | `101700` | `SHELL_GAME_MODE_TYPE` | `sendShellGameCommand(int)` | `ShellViewModel.sendCommendMode` |
| ChatGPT mode | `101800` | `CHAT_GPT_GAME_MODE_TYPE` | `sendChatGptCommand`, `sendChatGptAnswerCommand` | ChatGPT / InnerWorld / Encyclopedia |
| Angle correction | `101900` | `ANGLE_CORRECT_TYPE` | `sendCalibrationCommand(int)` | `RobotCalibrationViewModel`, `SettingRbFgViewModel` |
| Tickle | `102000` | `TICKLE_MODE` | none | Flutter/raw path |
| Feed | `102100` | `FEED_MODE` | none | Flutter/raw path |
| Magic | `102200` | `MAGIC_MODE` | none | Flutter/raw path |
| Fishing | `102300` | `FISH_GAME_MODE_TYPE` | `sendFishingGameCommand(int)` | `FishingModel.sendCommendMode` |
| Hamster | `102400` | `HAMSTER_GAME_MODE_TYPE` | `sendHamsterGameCommand(int)` | `HamsterModel.sendCommendMode` |
| Dangong | `102500` | `DANGONG_MODE` | none | `DanGongFragment`/Flutter |
| Control model 3 | `102800` | `CONTROL_DRIVE_MODEL3` | none (generic control) | `ControlRemoteNewViewModel`, `ControlIntranetViewModel`, `FreedomCreationViewModel` |
| Control model 2 | `102900` | `CONTROL_DRIVE_MODEL2` | `sendControlCommand2` | path planning/auto-recharge/WebRTC |
| Inner-world model | `111300` | `COMM_INNER_WORLD_MODEL` | none | InnerWorldActivity/Flutter |
| GPT community chat | `111301` | `COMM_GPT_CHAT_COMMUNITY` | none | GPT chat |
| GPT encyclopedia chat | `111302` | `COMM_GPT_CHAT_ENCYCLOPEDIA` | none | Encyclopedia |
| GPT image | `111303` | `COMM_GPT_IMAGE` | none | GPT image |
| Habit mode | `200000` | `HABIT_MODE` | `sendHabitCommand(int)` | no Java caller found |

### 1.1 Game action conventions

- `1` generally = jump/enter/start (`*_JUMP`), `2` = exit/stop (`*_EXIT`), where those constants exist.
- `PROGRAM_GAME_MODE_JUMP=1`, `EXIT=2`, `SYNC=3`.
- `CHAT_GPT_GAME_MODE_JUMP=1`, `SEND=2`, `CHAT_HOME_GPT_GAME_MODE_SEND=3`.
- `ANGLE_CORRECT_JUMP=1`, `EXIT=2`, `START=3`, `STOP=4`.
- `IMU_INTO=1`, `EXIT=2`, `START=7`, `STOP=8`.
- Photo actions are documented in [05-command-reference.md](05-command-reference.md#36-sendphotorecordcommand-action-values).

---

## 2. Game Screens and Response Routing

### 2.1 Native game viewmodels

The following classes only wrap cloud task/score APIs and send a mode action via `CommDataFactory`:

- `game.bullfight.BullfightViewModel.sendCommendMode(int)` -> `101000`
- `game.fishing.FishingModel.sendCommendMode(int)` -> `102300`
- `game.gameball.GameBallViewModel.sendCommendMode(int)` -> `101400`
- `game.hamster.HamsterModel.sendCommendMode(int)` -> `102400`
- `game.laser.LaserTrackViewModel.sendCommendMode(int)` -> `100500`
- `game.playguess.PlayGuessModel.sendCommendMode(int)` -> `101600`
- `game.shell.ShellViewModel.sendCommendMode(int)` -> `101700`
- `game.thug.ThugViewModel.sendCommendMode(int)` -> `101100`
- `game.tigermachine.TigerMachineModel.sendCommendMode(int)` -> `101500`

Some also expose cloud leaderboard/task methods (`postBullCurrent`, `postBullhistory`, `postBulllastweek`, `postUpdbullscore`, `postCptNoviceTask`, `postNoviceTaskList`) from `ApiHelper`; see [09-cloud-api.md](09-cloud-api.md).

### 2.2 Native game activities / Flutter bridge

Game activities such as `BullfightActivity`, `NewFishingActivity`, `GameBallActivity`, `LaserTrackActivity`, and `ThugActivity` embed Flutter. Their `initView$1` listeners handle method calls from Flutter and raw byte frames.

Example `GameBallActivity` response routing (`createObserver$lambda$1`):

| Receive command | Action |
|---:|---|
| `4` | Reads mode int; sends method `loonaModeChange` with `{"loonaMode": mode}` to Flutter |
| `12` | Passes the `ReceiveDataBean` to `LoonaGrowth.loonaDataChange(bean)` |
| `101400` | Parses several ints for logging (`code1`, `code2`, `code3`), then sends `I32(command) || body` raw to Flutter via `sendByteMessage` |
| other | Ignored in this handler |

`createObserver$lambda$0` handles OS state changes and sends `receiveHeartOSInfo` with `{"loonaOS": "<text>"}`; it also calls `postNoviceTaskList()` when `OSTYPEZERO` arrives.

`GameBallActivity.breakConnect` sends `loonaModeChange` with `{"loonaMode": ...}` when the connection breaks.

### 2.3 Flutter game files (`package:flutter_module`)

Observed source URIs under `flutter_module/` include:

- `games/bullfighting/*`: `bullfighting.dart`, `bullfighting_countdown_progress.dart`, `bullfighting_mode.dart`, `leaderboard/*`, `result_score.dart`
- `games/fish/*`: `fish_game_page.dart`, `fish_config.dart`, `fish_data.dart`, `fish_end_game.dart`, `fish_first_success_dialog.dart`, `fish_help_dialog.dart`, `fish_start_game.dart`
- `games/gameball.dart`, `games/game_common.dart`, `games/game_help.dart`, `games/game_order.dart`, `games/game_result.dart`
- `games/hithand.dart`, `games/lasertracking.dart`, `games/video_controllntranet.dart`
- `slingshot/*`: bullets (`baseball`, `candy`, `firework`, `plunger`, `stone`, `water`), `boundaries.dart`, `slingshot_game.dart`
- `magic/*`: `magic_data.dart`, `magic_drawing.dart`, `magic_guide.dart`
- `cook/*`: `cook.dart`, `cook_data.dart`, `cook_guide.dart`, `food_ingredients.dart`

Flutter-specific class tokens in `libapp.so` include `GameOrder`, `HitHandPage`, `LaserTrackingPage`, `MultiLoonaInteractCommand`, `LoonaInteractState`, `GameOrder` and task/guide widgets. Flutter uses the `BinaryCodec` channel for raw frames; see [10-flutter-bridge.md](10-flutter-bridge.md).

### 2.4 Auto-recharge / path planning controls

- `AutoRechargeViewModel.sendRechargeCommand(json)` -> `sendSettingRecharge` (`100600/9`).
- `AutoRechargeViewModel.sendRechargePathCommand()` -> `100600/20`.
- `RunPathPlanningWebRtc` uses `sendControlCommand2` (`102900`) for control/path messages and WebRTC signaling.
- `RunPathPlanningActivity$initView$1` handles Flutter method calls; `byteMessageChannel` forwards raw frames.
- `AutoRechargeViewModel.disposableData` forwards `100600` and `102900` responses raw to Flutter and handles:
  - `100600/9` -> `rechargeResult`
  - `100600/20` -> `rechargePathResult` (JSON string)
  - `102900` subcommand `1` + second int -> `jumpRunPath` result

---

## 3. Guided / Standard Interactions

### 3.1 Guide commands (`100400`)

**Corrected payload form for starting a guide:** `MonitorDeviceUtils.startGuide(guideCode, activity)` calls `sendGuideCommand(1, guideCode)` — payload is `I32(1) || I32(guideCode)`. If `guideCode == 0`, it sends `(1, 50)`.

| guideCode (second int) | Constant | Meaning |
|---:|---|---|
| `50` | `COMM_GUIDE_MECHANICAL` | mechanical guide / basics |
| `51` | `COMM_GUIDE_FIND_PEOPLE` | find people |
| `52` | `COMM_GUIDE_FONDLE` | fondle/petting |
| `53` | `COMM_GUIDE_LISTEN_NAME` | listen for name |
| `60` | `COMM_GUIDE_FACE` | face guide |
| `90` | `COMM_GUIDE_LINGYANG` | "Lingyang" guide |

Guide activities also use the one/two-int overloads for sub-steps: `500`, `502`, `(9, modelId)`, `10`, `8`, `7`, `2`, and `(5, JSON)` were observed (see [16-actions-and-career.md](16-actions-and-career.md#51-guide-commands-100400)).

Response handling in `MonitorDeviceUtils`:

```text
if body[0..4] (LE32) != 1: return
remove handler message 2
dismiss loading on top activity
if body.length > 4:
    result = bytesToInt(body, 4)
    if result == 0: startGuideActivity()
    else toast(set_try_again)
```

`GuideFirstViewModel.monitorSocketReceiveData` filters incoming events for `command` in `{5, 404, 100400, 100600}` and forwards `ReceiveDataBean` list to its UI via `receiveDataLiveData`. `GuideFirstViewModel.sendFaceMasterName` sends command handled by subcommand `10` (`100600`).

### 3.2 Onboarding / owner setup

- `GuideFirstViewModel` builds `FaceMaster` JSON through `sendFaceMasterName` (`100600/10`); fields `index`, `myName`, `birthday`, `gender`, `likeColor`, `luckyNum`, `otherInfo`.
- `GuideFirstViewModel.postGuideUpdateUser` calls cloud `api/v1/user/updateUserGuide`.
- `GuideFirstViewModel` also uses `ApiHelper` / task data and `photoDebug`.

### 3.3 Inner-world / Magic / Feed / Tickle / Dangong

Native classes and Flutter fragments:

- `game.innerworld.InnerWorldActivity`, `InnerWorldViewModel`:
  - `InnerWorldViewModel.monitorSocketReceiveData` stores every `ReceiveDataBean` in a list and notifies UI.
  - `InnerWorldActivity` sends `sendChatGptAnswerCommand` (`101800` + `I32(4) || I32(answer)`) from `executeNext` and a handler.
- `newgamephoto.fragment.AnswerBookFragment`, `DanGongFragment`, `FeedFragment`, `MagicFragment`, `TickleFragment`:
  - Embed Flutter fragments (`initMessageFlutter$2`) and register `MessageChannelListener`.
  - `byteMessageChannel` forwards raw frames to robot.
  - `sendStartPhotoCommand` / `onBack` / `sendMessage` etc. send method channel events and `sendJsonMessage`.
- Mode constants: `TICKLE_MODE 102000`, `FEED_MODE 102100`, `MAGIC_MODE 102200`, `DANGONG_MODE 102500`, `COMM_INNER_WORLD_MODEL 111300`.
- `newgamephoto` classes use `MmkvManager.getPhotoDebug()` to allow local/photo-debug flows without normal connection state.

### 3.4 Voice / AI / GPT

- **Voice intent:** `SkillViewModel.sendLoonaVoiceIntent(String)` -> `101300` + `I32(2) || UTF8(intent)`.
  - Caller: `SkillHomeActivity$JavaScriptInterface.voiceCommand` JS bridge.
  - JS sends JSON `{"type":"execute","data":"<intent>"}`; `type` can also be `help`, `exit`, `setLan`, `eventTracking`.
- **ChatGPT:** `101800` commands; `sendChatGptCommand(int)` (mode/action), `sendChatGptCommand(int,String)` (command + JSON), `sendChatGptAnswerCommand(int)` (`[4][answer]`).
  - `ChatGptViewModel`, `ChatGptCreateGameViewModel`, `ChatGptDetailViewModel`, `EncyclopediaActivity`, `InnerWorldActivity`.
  - `EncyclopediaActivity` handles `101800` status 5 + second int 0 by launching `InnerWorldActivity(fromType=10)`.
- **GPT setting:** `100600/14` (`sendGptSettingCommand`).
- **GPT/listener dialog:** `100600/19` (`sendLoonaGptOrListenerCommand`) with `{"auto_gpt":int,"image_text":int}`.
- **Vision:** `100600/18` (`sendLoonaVisionCommand`) with `{"image_text":int,"image_text_chat":int}`.
- Cloud endpoints: `api/v1/Chatgpt/*`, `api/v1/aitalk/*`, `api/v1/boxtricks/languageControlApi`, `api/v1/robot/languageListApi`, `api/v1/robot/voicetimbrelist`, `api/v1/robot/setvoicelanguage`.

### 3.5 Face / owner customization

- `FaceHomeActivity` Flutter bridge:
  - `getFaces` returns `face_array` from `MmkvManager.getLoonaSystemData()` / stored system info.
  - `getCommonInitState` returns `skin`.
- `100600/10` `sendFaceMasterName(json)` is the owner/face-master profile path.
- `GET_INFO` (`100600/4`) returns `face`, `face_array`, `face_call`, `voice`.
- Flutter source files: `setting/face_setting/face_manager.dart`, `face_edit/face_name.dart`, `face_calling.dart`, `face_other.dart`, `color_picker.dart`.

### 3.6 Multi-Loona pairing

- **Cloud pair:** `api/v1/robotinfo/robotpair` with map `{robot_num_one, robot_num_two, type:"2"}`.
- **Local pair:** command `13` `sendLoonaPeiDui(json)`:
  - `LoonasActivity` builds map `{bind_id: <cloud group_id>, name: <robot name>, sn: <slave_sn>}` after cloud pairing and sends it.
  - An empty-map path sends command `13` with `{}` (unpair/exit).
- Flutter UI files: `setting/multi_loona_settting/multi_loona_interact.dart`, `multiple_loona_setting.dart`, `multi_loona_data.dart`, `loona_card.dart`.
- Flutter class tokens: `MultiLoonaInteractCommand`, `MultiLoonaInteractRequestWidget`, `MultiLoonaInteractWidget`, `MultiLoonaNotifier`.

### 3.7 Photo / record modes

`BaseRecordViewModel` action constants:

| Action | Method | Purpose |
|---:|---|---|
| `1` | `enterPhotoMode` | enter photo mode |
| `2` | `quitPhotoMode` | quit photo mode |
| `3` | `startPhotoMode` | start (with type: book=1, plus=2) |
| `4` | `stopPhotoMode` | stop |
| `5` | `jumpLookMode` | show/look mode |
| `6` | `jumpShareMode` | share mode |
| `101` | `jumpHomeMode` | home/power photo mode |
| `106` | `answerMode` | answer-book mode (with second int) |
| `111` | `userLookMode` | user look |
| `112` | `userShareMode` | user share |
| `113` | `userCloseMode` | user close |

`VideoEditViewModel.enterPhotoMode` also sends action `1`.
`PhotoRecordActivity`, `BaseRecordActivity`, `BaseRecordViewModel`, `newgamephoto` fragments use `photoDebug` checks around recording flows.

### 3.8 Calibration modes

- **Angle correction (`101900`)**: `RobotCalibrationActivity`, `RobotCalibrationViewModel.sendIMUCommand(int)` calls `sendCalibrationCommand(int)`; action constants `1..4`.
- **IMU calibration (`100300`)**: `RobotIMUCalibrationActivity`, `RobotIMUCalibrationViewModel.sendIMUCommand(int)`.
- Response format for both: `ByteUtils.byteToByteTypeContent(body)` = `LE32(type) || content`.
- `404` error mapping:
  - Angle: `BRAIN_MODEL == 5000`, code `5001` -> result 1, `5002` -> result 0, other -> result 2.
  - IMU: `BRAIN_MODEL == 4000`, code `4008` -> result 1, other -> result 0/2.
- `SettingRbFgViewModel` also handles `100300`, `100600`, `101900`.

---

## 4. Mode Values Observed in `MonitorDeviceUtils`

| `BRAIN_MODEL` | Meaning / handling |
|---:|---|
| `0` | default/idle/no mode |
| `1`..`4`, `6`, `7`, `8`, `70` | mode constants; UI-specific handling in screens/viewmodels |
| `300` | `CONTROL_REMOTE_RESOLVING` also value; `MonitorDeviceUtils` special branch for photo/inner-world/remote |
| `700` | ear-error UI branch |
| `4000` (`COMM_CURRENT_MODE_13000`) | IMU calibration mode (`RobotIMUCalibrationViewModel` checks `BRAIN_MODEL == 4000` for code `4008`) |
| `5000` | angle calibration mode (`RobotCalibrationViewModel` checks `BRAIN_MODEL == 5000` for codes `5001`/`5002`) |
| `8000` | preserves `GPT_MESSAGE`; likely GPT/assistant mode |
| `14000` | provisioning mode (no normal command-1 auth) |
| `16000` | mode constant; no specific MonitorDeviceUtils branch |
| `18000` | charge/docking UI branch |

> Note: constant names can be counter-intuitive (`COMM_CURRENT_MODE_13000 = 4000`); use the numeric value from [Appendix A](appendix-a-command-constants.md) when matching runtime values.

---

## 5. HTTP/Cloud Methods Used by Game Screens

Game viewmodels also call cloud endpoints, including:

- `api/v1/bullperiod/bullCurrent` (`postBullCurrent`)
- `api/v1/bullperiod/bullhistory` (`postBullhistory`)
- `api/v1/bullperiod/bulllastweek` (`postBulllastweek`)
- `api/v1/bullperiod/updbullscore` (`postUpdbullscore`)
- `api/v1/games/gameScore` (`postGameScore`)
- `api/v1/games/questionList` (`postQuestionList`)
- `api/v1/games/steplist` (`postStepList`)
- `api/v1/novicetask/cptnovicetaskV2` (`postCptNoviceTask`)
- `api/v1/novicetask/novicetasklistV2` (`postNoviceTaskList`)
- `api/v1/Habit/*` habit endpoints

These follow the signed `SecureRequest` form protocol documented in [09-cloud-api.md](09-cloud-api.md). Their individual business payloads were not all recovered; paths and helper methods are in [appendix-b-cloud-endpoints.md](appendix-b-cloud-endpoints.md).
