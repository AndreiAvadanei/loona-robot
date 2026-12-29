# 16 — Pre-defined Actions, Robot Capabilities, and the Career Path

**Scope:** static analysis of the Loona Android 3.0.1 APK plus read-only live EU cloud metadata queried on 2026-12-23 (action library and growth-task tree). No robot commands were sent and no robot was contacted.

**Evidence labels:** OBSERVED = in APK bytecode/assets or live cloud response; INFERRED = interpretation from callers/names; UNKNOWN = requires robot firmware/runtime testing.

---

## 1. The Action Layers (What You Can Actually Send)

The robot exposes several distinct layers. They are different APIs, not one uniform "action" command.

| Layer | Protocol | What it is for | Catalog |
|---|---|---|---|
| **Voice intents** | `101300` + `I32(2)` + UTF-8 intent | Pre-defined behaviors triggered by the same intent engine used for voice commands | 13 categories / 140 entries / 126 unique intents in bundled snapshot — [Appendix E](appendix-e-voice-intents.md) |
| **Action library** | `100900` + `I32(102)` + `I32(act_index)` | Server-provided movement/emotion/performance actions used by creative/freedom and remote control | 45 actions live (EU): 10 Interact, 16 Act, 19 Emotion — [Appendix F](appendix-f-action-list.md) |
| **Game / mode actions** | Command-specific IDs (`100000`, `101000`…`102900`) + action int | Enter/exit/jump/start/send state machines and games | Section 5 |
| **Guided onboarding / career tasks** | `100400` guide commands + cloud `locktask`/`novicetask`; app checks robot events | Step-by-step “adoption manual”, voice, eye contact/touch, GPT/vision tasks | Section 2 |
| **Graphical programming** | `101200` enter/sync/exit; uploaded `graphical.py` calls `module_obj.*` | Most flexible programmable action surface (33 robot methods) | [14-graphical-programming.md](14-graphical-programming.md) |
| **Low-level control / teleop** | `100900/100,101,103,104`, `102900`, remote KVS/Agora | 6-axis control, stand-up/action commands, path planning | [08-control-remote.md](08-control-remote.md) |
| **Settings / media / OTA / provisioning** | `100600/*`, `100800/*`, `8/9`, `7`, `405` | Not “actions” per se but robot state and modes | [06](06-system-settings-100600.md), [11](11-updates-ota.md) |

**Key point:** most personality/autonomous behavior (wake-word listening, face tracking, petting reactions, following, emotional reactions, ball play, autonomous exploration, charging) is executed by robot firmware. The app can *initiate* many of these through voice intents, action-library IDs, game modes, guide/task flows, or uploaded Python; it does not expose a generic “run arbitrary firmware behavior X” command.

---

## 2. The Career Path from the Start (Growth / Adoption Tasks)

### 2.1 Cloud data model

The app calls `POST /api/v1/locktask/locktasklist` with a signed form whose business arg is:

```json
{"category": 2}
```

`HomeViewModel.postLockTaskList` hardcodes `category=2`; `QuestViewModel.postLockTaskList(int category)` takes a category argument. The response contains a `list` of task stages, each with `lock_id`/`pid` tree entries:

```text
TaskLineBean.ListDTO {
  task_id : int
  title : String
  content : String
  son_list : List<ListDTO.SonListDTO>
}
ListDTO.SonListDTO {
  lock_id : int
  task_id : int
  title : String
  content : String
  is_lock : int
}
```

The bundled test asset `home_task_test2.json` uses a richer variant with `sort`, `is_pass`, `category`, `rive_path`, `img_url`, `icon_path`, `title_path`, `hex_color`, `is_new`, `tip`. The live EU response (sanitized at `cloud_samples/history/locktask_path.json`) contains the same 4-stage tree in English; on the tested account every lock/step in all four stages had `is_pass=1` (already completed; the top-level stage objects do not carry `is_pass` in the live response).

Related endpoints (all signed `SecureRequest` form posts):

| Endpoint | Business arg keys observed | Purpose |
|---|---|---|
| `api/v1/locktask/locktasklist` | `category` | Fetch growth-task tree |
| `api/v1/locktask/cptlocktask` | `lock_id` | Mark a lock/task item complete |
| `api/v1/novicetask/novicetasklistV2` | (none observed; common fields only) | Game/novice task list |
| `api/v1/novicetask/cptnovicetaskV2` | `task_id`, `type` | Complete a novice task |
| `api/v1/user/updateUserGuide` | `finish_guide` | Update server-side guide progress |
| `api/v1/aitalk/lockintent` | `intent_id` | Unlock a locked voice intent |
| `api/v1/aitalk/aicard` | `opt_lan`, `act_type`, `category` | Fetch voice-card categories/lock list |

App-side `LoonaGrowth` (`home/growth/LoonaGrowth`) consumes command `12` (`LOONA_GROWTH_CHANGE_MODEL`) JSON containing `task_list`, updates the guide cards, and sends the Flutter method-channel call `setGrowthModel` with `{"schedule": <int>}` (`sendLoonaSchedule`). It also reacts to `noviceTaskListEvent` / `cptNoviceTaskEventChange`.

### 2.2 The four stages (live EU response, English)

| Stage | Task ID | Title | Lock items | What it teaches / tests |
|---|---:|---|---|---|
| 1 | 1 | **Adoption Manual** | 1 `Get to know Loona` | Basics; emotions/needs; interaction/games/chat/motion recognition/following/autonomous exploration; habits/preferences; growth tasks and bond |
| 2 | 2 | **Voice command** | 10 `Master Voice Commands` | Say **“Hello Loona”**, wait for light bars on both sides, then say the command (`%s`) |
| 3 | 3 | **Intimate interaction** | 21 `Establish eye contact`; 49 `Pet your Loona` | Eye contact/following/face recognition; touch-sensitive zones and petting |
| 4 | 4 | **GPT** | 57 `Talk to Loona`; 67 `Blend visuals into talk` | Natural-language GPT chat; visual question answering with camera |

#### Stage 1 — Adoption Manual (task_id 1)
- `lock_id=1`: “Get to know Loona” — basic interactions and games.
- Steps (live `lock_id` values):
  - `2` “Learn Loona's Basics.”
  - `3` “Loona senses your emotions, responds to your needs, and offers warm companionship.”
  - `4` “Loona excels in interaction, gaming, chat, motion recognition, following, and autonomous exploration.”
  - `5` “As an AI pet, Loona learns your habits and preferences, answers questions, and listens to your dreams.”
  - `6` “Through growth tasks, you can better understand Loona, build rapport, and deepen your bond.”
  - `9` completion animation (`public/locktask/complete-10759126.riv`).
- Rive assets: `1_1.riv` … `1_5.riv`.

#### Stage 2 — Voice command (task_id 2)
- `lock_id=10`: “Master Voice Commands”.
- Steps `11`, `13`, `14` (completion).
- Instruction (`lock_id=13`): say **“Hello Loona”** and wait for light bars to appear on both sides of the screen (listening mode), then say `%s`.
- Flutter task data files (`package:flutter_module/tasks/task_detail/task_data/`): `task_voice_data.dart`, `task_voice_second_data.dart`; `task_detail_os.json` maps `2_1_*` keys, and Flutter also contains `flutter_task_os_2_2_*` localization strings (see [Appendix G](appendix-g-career-os-keys.md)).

#### Stage 3 — Intimate interaction (task_id 3)

**`lock_id=21` — Establish eye contact**
- Steps:
  - `22` “Master the trick to catch Loona's attention.”
  - `23` Say “Hello Loona” and, when light bars appear, speak `%s`.
  - `24` Loona looks for you; bring your face closer.
  - `28` Ensure a bright environment; keep face about **90 cm** away.
  - `29` Tip: clean Loona's camera with a soft cloth.
  - `25` Loona blushes when she looks at you.
  - `26` When Loona looks at you, she follows if you move away.
  - `27` Letting Loona see you is the key to many interactions.
  - `30` completion.
- Related Flutter strings: “Making eye contact with Loona not only makes her follow you continuously, but also makes her listen to you more attentively!”; “Command successful! Loona is looking for you, get ready to make eye contact.”; `Look at me` is the voice command shortcut. Task event keys `3_1_*`.

**`lock_id=49` — Pet your Loona**
- Steps:
  - `50` Pet Loona to strengthen your bond.
  - `51` / `53` Images show Loona's touch-sensitive areas.
  - `52` Petting Loona for interactive fun.
  - `54` **Loona will not respond to petting in game mode.**
  - `55` If touch response is unresponsive, try pressing down on Loona's head.
  - `56` completion.
- Task keys `3_touch_*`; separate gesture task keys `3_gesture_*` (wave, good, heart, rock, etc.) exist in Flutter.

#### Stage 4 — GPT (task_id 4)

**`lock_id=57` — Talk to Loona**
- Steps `58`–`66`, plus `80`–`82`.
- `58` natural-language conversations with GPT; `59` enable GPT fallback when a voice command exceeds on-board understanding; `60` click a button to start a fun topic; `61` say “Hello Loona”, wait for light bars, talk; `62` say `%s` in listening mode; `63` gently pet her head to end conversation; `64` double-tap her head to interrupt and return to listening mode; `65` discover more topics; `66` completion.
- App permission/privacy prompt: before chatting, allow messages to be uploaded to the cloud for GPT support.

**`lock_id=67` — Blend visuals into talk**
- Steps `68`–`77`, plus `83`–`85`.
- `69` With this feature on, Loona activates the camera when visual input is needed.
- `70` click a button to start an interesting topic; `71`/`76` say “Hello Loona”, wait for light bars, ask a visually-based question; `72` starting the question with **“Look”** (“Bak” in the Turkish test asset) makes visual answering easier; `75` prepare the object for Loona to look at; `77` completion; `83`–`85` “Say your question.” → “Loona is responding…” → “Conversation successfully established!”
- Flutter task files: `task_gpt_data.dart`, `task_gpt_comon.dart`, `task_gpt_I2T.dart`, `task_gpt_talk.dart`, `task_gpt_authorization.dart`.

### 2.3 How to initiate/advance the career path

1. **Robot-side interactions (firmware + app event detection):** wake with “Hello Loona”/“Hey Loona”, give the required voice command, establish eye contact/face presence at ~90 cm in good light, pet/touch Loona's touch zones, make gestures, chat with GPT, ask a “Look …” visual question. The robot firmware and Flutter task widgets detect the result and the app calls `cptlocktask` / `novicetask` endpoints.
2. **Direct guide command (`100400`):** `MonitorDeviceUtils.startGuide(guideCode)` sends `sendGuideCommand(1, guideCode)`. Guide codes observed: `50` mechanical, `51` find people, `52` fondle, `53` listen name, `60` face, `90` Lingyang; default when `guideCode==0` sends `(1, 50)`. `MONITOR` special-cases `BRAIN_MODEL == 18000` (charging) and refuses guide start with `gd_into_charge_tip`.
3. **Voice intents to trigger the taught behaviors directly:** e.g. `SayHello`, `Recognition` (face recognition/look at me), `Follow`, `FaceToFace`, `Jump`, `Run`, `TurnAround`, `GPT`, `EndGPT`, `LearningWords`, `LearningLanguage`, `SituationalDialogues`. Send via `101300` (see §4).
4. **Face/owner profile setup:** `100600/10` `sendFaceMasterName(json)` with `index`, `myName`, `birthday`, `gender`, `likeColor`, `luckyNum`, `otherInfo`; `100600/4` GET_INFO returns `face`, `face_array`, `face_call`, `voice`.
5. **Cloud progress:** `POST api/v1/user/updateUserGuide` with `{"finish_guide": N}`; robot auth command `1` sends `guide` = `finish_guide` (EU example: `guide=100`). If auth is rejected, retry with `guide=0` (CLI does this automatically).

### 2.4 Flutter task event keys

`task_detail_os.json` maps 43 task event names (`1_1_start`, `1_1_step_1`…`4_2_*`, `hello_loona_timeout`, `gpt`, `listen`) to `flutter_task_os_*` localization keys. The full table is in [Appendix G](appendix-g-career-os-keys.md). Flutter task source paths include:

```text
package:flutter_module/tasks/growth_model.dart
package:flutter_module/tasks/task_detail/task_line_detail.dart
package:flutter_module/tasks/task_detail/task_voice.dart
package:flutter_module/tasks/task_detail/task_voice_second.dart
package:flutter_module/tasks/task_detail/task_interact.dart
package:flutter_module/tasks/task_detail/task_interact_gesture.dart
package:flutter_module/tasks/task_detail/task_interact_touch.dart
package:flutter_module/tasks/task_detail/task_gpt_comon.dart
package:flutter_module/tasks/task_detail/task_gpt_talk.dart
package:flutter_module/tasks/task_detail/task_gpt_I2T.dart
package:flutter_module/tasks/task_gpt_authorization.dart
```

---

## 3. Action Library (`api/v1/Action/actionList`) — 45 Pre-defined Actions

### 3.1 Endpoint and execution

- `POST /api/v1/Action/actionList` (signed form `param`; optional `x-md-global-theme: ast` when skin type indicates AST; Cookie PHPSESSID).
- Request business args observed: none in `FreedomCreationViewModel.getNetAction()` (common signed fields only).
- Response `ActionListBean`:
  - `list`: array of action records. [`FreedomAction`](appendix-d-classes.md) fields include `action_id`, `act_index`, `act_type`, `name`, `title` (localized JSON string), `pic_path`, `video_path`, `act_time`, `update_time`; the live JSON also includes `rsp_name` (not present in the Java bean fields, so it may be parsed as an extra/map field).
  - `type_list`: array of `{type_name (localized JSON), act_type}`.
- Live EU response (2026-12-23) saved at `cloud_samples/history/action_list.json`; full table in [Appendix F](appendix-f-action-list.md).

**Execute one:**

```text
100900  (LE32)
  LE32(102)   // CONTROL_DRIVE_ACTION
  LE32(act_index)
```

Local path: `BaseSteerWheelViewModel.sendActionCommand(act_index)` → `CommDataFactory.sendControlCommand(102, act_index)`. Remote path (`remoteType == 2`): `ControlRemoteNewViewModel.sendActionCommandRemote(act_index)` → `sendControlCommandRemote(102, act_index, KvsUtilsImpl)`. Creative intranet: `ControlIntranetActivity.executeAction(FreedomAction)` uses `act_index`.

### 3.2 Live action catalog (EU, 45 entries)

`act_type` categories: `0 = All`, `1 = Interact`, `2 = Act`, `3 = Emotion`.

| Type | Action IDs and English titles (live `act_index` = `action_id`) |
|---|---|
| **Interact** (10) | `1` Sniff (`Cr_smell`), `2` Push (`Cr_mini_obstacle`), `3` Say hi (`Cr_douer`), `4` Knock (`Cr_s_hand`), `5` Be hit (`Cr_qigong`), `6` Coquetry (`Cr_headdown`), `7` Fist-bump (`Cr_highfive`), `8` Kiss (`Cr_happy`), `27` Hello (`Cr_say_hi`), `28` Ask for touch (`Cr_ask_For_Touch`) |
| **Act** (16) | `9` Fart (`Cr_fart`), `10` Enjoy (`Cr_touchhead`), `11` Circle (`Cr_turn`), `12` Raise leg (`Cr_leg_right`), `13` Cute pose (`Cr_pose`), `14` Welcome (`Cr_welcome`), `15` Spy (`Cr_spy`), `16` Bark (`Cr_bark`), `17` Sneeze (`Cr_sneeze`), `18` Bad temper (`Cr_angry`), `19` Poor (`Cr_leave`), `20` Make face (`Cr_attention`), `21` Say papa (`Cr_papa`), `22` Wink (`Cr_wink`), `23` Scratch ears (`Cr_scratch_ears`), `45` Struggle (`Cr_struggle`) |
| **Emotion** (19) | `24` Shy (`Cr_blush`), `25` Doubt (`Cr_doubt`), `26` Afraid-move back (`Cr_afraid`), `29` Happy_shy (`Cr_happy_shy`), `30` Happy_stamp feet (`Cr_happy_feet`), `31` Happy_look up (`Cr_happy_look_up`), `32` Happy_shake ears (`Cr_happy_ear`), `33` Excited_stamp feet (`Cr_excited_feet`), `34` Excited_expect (`Cr_excited_expect`), `35` Excited_agree (`Cr_excited_afree`), `36` Sad (`Cr_sad`), `37` Sad_sign (`Cr_sigh`), `38` Sad_helpless (`Cr_sad_no_idea`), `39` Angry (`Cr_angry_short`), `40` Doubt_look up (`Cr_doubt_look_up`), `41` Doubt_move back (`Cr_doubt_back`), `42` Scared_move back (`Cr_surprised_back`), `43` Scared_shocked (`Cr_surprised_shocked`), `44` Afraid-bow (`Cr_afraid_bow`) |

`act_time` is populated for older actions (`1`–`23`, e.g. `1` Sniff=15, `2` Push=8, `4` Knock=17) and `0` for actions `24`–`45` in this snapshot. `pic_path` and `video_path` are relative COS paths (full values in [Appendix F](appendix-f-action-list.md)). `rsp_name` appears to be the firmware response/action name; exact behavior and response payload are not documented in the APK.

> The live list is server/skin/version-dependent. Re-fetch with `python3 -m loona_lab cloud-query --path api/v1/Action/actionList` (using the saved session) before relying on IDs.

---

## 4. Voice Intents (`101300`) — 126 Pre-defined Voice Actions

### 4.1 Command and response

```text
Send:   command 101300
        payload = LE32(2) || UTF8(intent)

Reply:  command 101300
        payload = LE32(2) || LE32(result)
        result 0 = success; nonzero = failure (SkillViewModel logs/toasts)
```

- `CommDataFactory.sendLoonaVoiceIntent(String intent)` replaces null/empty with `""`, builds `I32(2) || UTF8(intent)`, and sends `101300` if connected.
- `SkillViewModel.sendLoonaVoiceIntent` shows loading, sets a **5-second** timeout handler, then sends the intent. On a `101300` response, it reads the first int (must be `2`), removes the timeout, dismisses loading, and reads the second int: `0` → success toast (`game_mini_toast_tips`), nonzero → `set_try_again`.
- App UI path: `SkillHomeActivity` WebView JS bridge (`window.messageHandlers.voiceCommand`) receives JSON:
  - `{"type":"execute","data":"<intent>"}` → requires socket connected → `SkillViewModel.sendLoonaVoiceIntent(data)`
  - `help`, `exit`, `setLan` (language dialog), `eventTracking` (analytics) are WebView/UI-only commands.
- `VoiceCommandActivity` is a Flutter activity; the Flutter voice-command page files include `home/voice_command_page.dart`, `home/voicecommand/voice_command_data.dart`, `vc_category_list_view.dart`, `vc_category_detail_widget.dart`, `vc_item_widget.dart`, `language_selector.dart`.

### 4.2 Catalog structure

Bundled English snapshot `assets/flutter_assets/assets/configs/test_voicecommand.json` contains **13 categories / 140 entries / 126 unique canonical intents** (Chinese snapshot: `test_voicecommand2.json`). Each entry has:

```text
skill_id, category, title, sub_title, content (alias list),
intent (canonical string), intent_id, loona_control_order,
grand_par_id, cover_path, cover_rive, bottom_title, is_lock
```

Runtime cloud calls: `POST api/v1/aitalk/aicard` with args `opt_lan`, `act_type`, `category`; `AiViewModel.postVoiceCategory(actType, intent_list, category)` (default call `(3, "", 1)`). Live sample for `{"opt_lan":"en","act_type":3,"category":1}` returned `list` of 4 featured cards and `lock_list` of 6 locked cards (`progress=0`). Locked intents can be unlocked via `POST api/v1/aitalk/lockintent` with `{"intent_id": id}` (`AiFragment` click path). The bundled full catalog is the best static reference; re-check `aicard` for current region/version/locks.

| Category | Entries | Examples of intents |
|---|---:|---|
| Voice today | 14 | `Protego`, `Reducio`, `Fire`, `Lightning`, `Snow`, `Cat`, `Duck`, `Dinosaur` |
| Function set | 7 | `GoToCharge`, `AutoChargeSetting`, `Sleep`, `PowerOff`, `PowerDisplay`, `TurnDownBrightness`, `TurnDowmVolume` |
| Games | 11 | `Games`, `Bullfight`, `Fishing`, `Gameball`, `HandSlap`, `Jackpot`, `LaserChase`, `PlayAndGuess`, `ShellGame`, `TossACoin`, `WhackAMole` |
| Main interaction | 7 | `Accompany`, `EndAccompany`, `Follow`, `FaceToFace`, `GuardianMode`, `BeQuiet`, `Recognition` |
| GPT | 8 | `GPT`, `EndGPT`, `TellStory`, `Weather`, `Date`, `Advise`, `BadQuestion`, `Introduce` |
| Pet training | 15 | `Cat`, `Dog`, `Pig`, `Cow`, `Tiger`, `Sloth`, `Panda`, `Wolf`, `Duck`, `Dinosaur` etc. |
| Little interaction | 16 | `ActCute`, `Birthday`, `Kiss`, `Makeface`, `PlayDead`, `PassGas`, `FistBump`, `Welcome`, `Farewell`, `LuckyNumber`, `SayHello` etc. |
| Animal world | 13 | animal voices/behaviors (`Cat`, `Dog`, `Cow`, `Pig`, `Tiger`, `Chicken`, `Frog`, `Rabbit`, `Dinosaur`, `Duck`, `Panda`, `Wolf`, `Sloth`) |
| Express | 5 | `Like`, `Praise`, `Encourage`, `Roast`, `Dislike` |
| Talent show | 9 | `Show`, `Sing`, `Cowboy`, `Pirate`, `BruceLee`, `SpecialAgent`, `Primitive`, `TheMonkeyKing`, `BBOX` |
| Magic spell | 22 | `Lumos`, `Fire`, `Rain`, `Wind`, `Snow`, `Earthquake`, `Water`, `Fog`, `Lightning`, `Kamehameha`, `Stupefy`, `Protego`, `Enforgio`, `Reducio`, `Wood`, `Densaugeo`, `Sectumsempra`, `Obliviate`, `Incarcerous`, `Immobility`, `Impedimento` etc. |
| National landmark | 10 | `China`, `France`, `America`, `Egypt`, `Australia`, `England`, `Russia`, `Japan`, `Korea`, `Italy` |
| Language learning | 3 | `LearningLanguage`, `LearningWords`, `SituationalDialogues` |

Movement/pose intents: `ComeForward` (40014), `BackUp` (40015), `TurnLeft` (40016), `TurnRight` (40017), `TurnBack` (40018), `TakeThis` (40019), `StandStill` (40020), `LookDown` (40021), `LookUp` (40022), `TurnAround` (40023), `RightEar` (40026), `RightHand` (40029), `Jump` (40030), `Attack` (40033), `Run` (40032). Full intent IDs, aliases, `skill_id`, and lock flags are in [Appendix E](appendix-e-voice-intents.md).

### 4.3 Initiate directly

Using the test CLI (`loona_lab/README.md`):

```bash
python3 -m loona_lab send --command 101300 --subcommand 2 --payload-text SayHello --auth-id <APP_USER_ID> --guide 100
python3 -m loona_lab send --command 101300 --subcommand 2 --payload-text Jump --auth-id <APP_USER_ID> --guide 100
python3 -m loona_lab send --command 101300 --subcommand 2 --payload-text FistBump --auth-id <APP_USER_ID> --guide 100
```

`--subcommand 2` produces `I32(2)` and `--payload-text` appends UTF-8 `intent`. The robot reply is command `101300` with `I32(2) || I32(result)`.

---

## 5. Game, Mode, and Feature Commands — Complete Action Map

Every payload below is the body after the command ID in the normal frame `LE32(4+len) | LE32(command) | body`; `I32` = 4-byte LE signed int.

### 5.1 Guide commands (`100400`)

`CommDataFactory` overloads:

```text
sendGuideCommand(int code)            -> I32(code)
sendGuideCommand(int code, int arg)   -> I32(code) || I32(arg)
sendGuideCommand(int code, String s)  -> I32(code) || UTF8(s)
sendGuideCommand(byte[] body)         -> body
```

**Start-guide form (OBSERVED):** `MonitorDeviceUtils.startGuide(int guideCode, activity)` calls `sendGuideCommand(1, guideCode)`; if `guideCode==0`, it sends `(1, 50)`. The second int is the guide code:

| guideCode | Constant | Meaning |
|---:|---|---|
| `50` | `COMM_GUIDE_MECHANICAL` | mechanical guide / basics |
| `51` | `COMM_GUIDE_FIND_PEOPLE` | find people |
| `52` | `COMM_GUIDE_FONDLE` | fondle/petting |
| `53` | `COMM_GUIDE_LISTEN_NAME` | listen for name |
| `60` | `COMM_GUIDE_FACE` | face guide |
| `90` | `COMM_GUIDE_LINGYANG` | “Lingyang” guide |

Other observed `100400` payloads from guide activities (one/two-int variants):

| Location | Payload observed | Context |
|---|---|---|
| `GuideTakePhotoActivity` | `500`, `502`, `(9, modelId)` | take-photo guide UI; modelId random 0..2 |
| `NewGuideAnimationActivity` | `10` | guide animation |
| `NewGuideFirstActivity` | `8`, `(5, JSON)`, `7`, `2` | onboarding/face/voice/personality steps |
| `MonitorDeviceUtils.startGuide` | `(1, 50)` or `(1, code)` | main start-guide request |

Response handling (`MonitorDeviceUtils`): for `command == 100400`, first LE32 must be `1`; if optional second int is `0`, launch guide activity; nonzero → `set_try_again` toast. The guide start is blocked when `BRAIN_MODEL == 18000` (charging) or not connected.

### 5.2 Game / interaction mode commands

| Feature | Command | Builder | Payload / observed action values | Initiating caller / notes |
|---|---:|---|---|---|
| Dance | `100000` | `sendDanceCommand(int)` | `I32(action)`: `1` enter (`enterDanceCommand`), `3` exit (`exitDanceCommand`); `enterDanceCommand2` sends `currentGameModel` as payload | `AppsFragment`; no `*_EXIT=2` constant for dance |
| Quiz (`GAME_QW`) | `100200` | `sendQuizCommand(int)` | `I32(action)` (if >=0) | no direct Java caller found |
| IMU calibration | `100300` | `sendIMUCommand(int)` | `1` IMU_INTO, `2` IMU_EXIT, `7` IMU_START, `8` IMU_STOP | `RobotIMUCalibrationViewModel`, `SettingRbFgViewModel` |
| Laser tracking | `100500` | `sendEnterLaserTrackModeCommand(int)` | `1` jump/enter (`LASER_TRACK_MODE_JUMP`), `2` exit (`LASER_TRACK_MODE_EXIT`) | `LaserTrackViewModel.sendCommendMode` |
| Bullfight | `101000` | `sendBullfightCommand(int)` | `1` jump, `2` exit | `BullfightViewModel.sendCommendMode`; cloud `bullperiod/*` |
| Thug game | `101100` | `sendThugCommand(int)` | `1` jump, `2` exit | `ThugViewModel.sendCommendMode` |
| Graphical program | `101200` | `sendProgramCommand(int)`, `sendProgramSyncCommand(int,String)` | `1` enter, `2` exit, `3` sync (`I32(3)||UTF8({"url":...})`) | `GraphicalProgramViewModel`; see [14](14-graphical-programming.md) |
| Voice intent | `101300` | `sendLoonaVoiceIntent(String)` | `I32(2) || UTF8(intent)` | `SkillViewModel` / WebView JS bridge |
| GameBall | `101400` | `sendGameBallCommand(int)` | `1` jump, `2` exit | `GameBallViewModel.sendCommendMode` |
| Tiger machine | `101500` | `sendTigerGameCommand(int)` | `1` jump (`TIGERMACHINE_GAME_MODE_JUMP`); exit constant not defined | `TigerMachineModel.sendCommendMode` |
| Play guess | `101600` | `sendPlayGuessGameCommand(int)` | `1` jump; exit constant not defined | `PlayGuessModel.sendCommendMode` |
| Shell game | `101700` | `sendShellGameCommand(int)` | `1` jump, `2` exit | `ShellViewModel.sendCommendMode` |
| ChatGPT | `101800` | `sendChatGptCommand(int)`, `sendChatGptCommand(int,String)`, `sendChatGptAnswerCommand(int)` | `1` jump, `2` send, `3` chat-home send; `4` + answer int (`I32(4)||I32(answer)`) | ChatGPT/InnerWorld/Encyclopedia viewmodels |
| Angle correction | `101900` | `sendCalibrationCommand(int)` | `1` jump, `2` exit, `3` start, `4` stop | `RobotCalibrationViewModel` |
| Tickle | `102000` | none (Flutter raw) | `QUIT_TICKLE_MODE=2`; enter via Flutter/raw | `TickleFragment` / `byteMessageChannel` |
| Feed | `102100` | none (Flutter raw) | `QUIT_FEED_MODE=2`; enter via Flutter/raw | `FeedFragment` |
| Magic | `102200` | none (Flutter raw) | `QUIT_MAGIC_MODE=2`; enter via Flutter/raw | `MagicFragment` |
| Fishing | `102300` | `sendFishingGameCommand(int)` | `1` jump (`FISH_GAME_MODE_JUMP`); exit constant not defined | `FishingModel.sendCommendMode` |
| Hamster | `102400` | `sendHamsterGameCommand(int)` | `1` jump (`HAMSTER_GAME_MODE_JUMP`); exit constant not defined | `HamsterModel.sendCommendMode` |
| Dangong | `102500` | none (Flutter raw) | enter via Flutter/raw | `DanGongFragment` |
| Control model 3 | `102800` | none | constant `CONTROL_DRIVE_MODEL3`; logs only | `ControlRemoteNewViewModel`, `ControlIntranetViewModel`, `FreedomCreationViewModel` |
| Path planning / control model 2 | `102900` | `sendControlCommand2(int,String)`, `sendControlCommand2(byte[])` | `I32(subcommand) || UTF8(json)` or raw | `RunPathPlanningWebRtc`, `AutoRechargeViewModel` |
| Inner-world model | `111300` | none | constant `COMM_INNER_WORLD_MODEL` | `InnerWorldActivity` / Flutter |
| GPT community / encyclopedia / image | `111301`–`111303` | none | constants only | GPT Flutter features |
| Habit mode | `200000` | `sendHabitCommand(int)` | `I32(action)` if >=0 | no Java caller found; habit cloud endpoints exist |

**Game switching helper:** `AppsViewModel.sendSwitchGameModel(gameModel)` sends `sendContinueCommand(gameModel, I32(1))` — i.e. a generic command whose ID is the selected game model and payload is `I32(1)`. `AppsViewModel.sendCommand(gameModel, action)` sends arbitrary `I32(action)` to a game model.

**Native game viewmodel pattern:** each game viewmodel has `sendCommendMode(int)` forwarding to its `CommDataFactory.send*GameCommand(int)`. Flutter game screens also use `BinaryCodec` raw frames for game-specific protocol messages; a received `101400` in `GameBallActivity` is parsed/logged then forwarded to Flutter as `I32(command) || body`.

### 5.3 Photo / record actions (`100800`)

`BaseRecordViewModel` constants and method calls:

| Action | Method | Payload |
|---:|---|---|
| `1` | `enterPhotoMode` | `I32(1)` |
| `2` | `quitPhotoMode` | `I32(2)` |
| `3` | `startPhotoMode` | `I32(3) || I32(type)`; `type 1` = book, `2` = plus |
| `4` | `stopPhotoMode` | `I32(4)` |
| `5` | `jumpLookMode` / `SHOW_ME_PHOTO_MODE` | `I32(5)` |
| `6` | `jumpShareMode` / `SHARE_PHOTO_MODE` | `I32(6)` |
| `101` | `jumpHomeMode` / `POWER_PHOTO_MODE` | `I32(101)` |
| `106` | `answerMode` / `ACT_SHOOT_PHOTO_MODE` | `I32(106) || I32(value)` |
| `111` | `userLookMode` | `I32(111)` |
| `112` | `userShareMode` | `I32(112)` |
| `113` | `userCloseMode` | `I32(113)` |

`VideoEditViewModel.enterPhotoMode` also sends action `1`. `sendCommandPlusSkill(int a, int b)` sends `100800` with `I32(a)||I32(b)`.

### 5.4 Control / teleop actions (`100900`)

Payload starts with 4-byte sub-operation:

| Sub-op | Constant | Payload / meaning |
|---:|---|---|
| `1` | `CONTROL_DRIVE_JOIN` / `CONTROL_REMOTE_INTO` | enter control session |
| `2` | `CONTROL_DRIVE_EXIT` / `CONTROL_REMOTE_EXIT` | exit control session |
| `3` | `CONTROL_REMOTE_VIDEO` | video start/answer (`I32(3)||UTF8(SendStartVideoBean JSON)`) or off |
| `10` | `CONTROL_REMOTE_MIC` | remote microphone toggle |
| `100` | `CONTROL_DRIVE_GAME` / `CONTROL_REMOTE_CONTROL_ALL` | all-control `[100, speed, radian, leftWaist, rightWaist, leftEar, rightEar]` |
| `101` | `CONTROL_DRIVE_DOWN` | `sendStartUpCommand`: `I32(101) || I32(value)` (stand-up/startup path; also `POWER_PHOTO_MODE` name) |
| `102` | `CONTROL_DRIVE_ACTION` | **execute action-library entry:** `I32(102) || I32(act_index)` |
| `103` | `CONTROL_DRIVE_RIGHT_ACTION` | right/all control: `I32(103) || six control ints` (`sendRightAllCommand`) |
| `104` | `CONTROL_DRIVE_STARTUP` | `sendActionStartupCommand`: `I32(104) || I32(value)` |
| `300` | `CONTROL_REMOTE_RESOLVING` | resolving/status: `I32(300) || I32(value)` |
| `400` | `CONTROL_REMOTE_POWER` | power state |
| `500` | `CONTROL_REMOTE_CHECK_UPDATE` | check update |
| `600` | `CONTROL_REMOTE_UPDATEING` | updating status |

Remote variants (`sendControlCommandRemote`, `sendAllControlCommandRemote`) send the same `100900` frames through `KvsUtilsImpl.sendMessage` (KVS WebRTC data channel or Agora RTM). `100900/102` action calls use `act_index`; see §3.

Control response handling in `ControlIntranetActivity`:

- top-level `404` with body int `40000` or `50000` → stand-up success (`control_stand_up`); code `0` → robot down/pickup handling.
- `100900` response with first int `2` → exit/return result; second int `0` → `destroyState`; nonzero → `cr_game_return_fail`.

### 5.5 System/settings, graphical, and other action-related commands

- **`100600` settings envelope** (see [06](06-system-settings-100600.md)): subcommands `1` reset, `2` brightness, `3` volume, `4` GET_INFO, `8` language, `9` recharge, `10` face-master, `11` timezone, `12` active listening, `13` behavior, `14` GPT, `15` timbre, `17` System_lang, `18` vision, `19` GPT/listener, `20` recharge paths.
- **`101200` graphical program** (see [14](14-graphical-programming.md)): `1` enter, `2` exit, `3` sync URL. Uploaded `graphical.py` can call 33 `module_obj.*` methods:
  - motion: `execute_head_angle`, `execute_waist_angle`, `execute_ear_angle`, `execute_direction_distance`, `execute_direction_speed`, `execute_min_radius`, `execute_radius_circle`, `execute_radius_run`, `execute_setwheel_speed`, `execute_play_recording`, `execute_screen_animation`, `execute_svg`, `execute_ear_status`
  - perception: `percept_head_pat`, `percept_head_caress`, `percept_down_up`, `percept_hear`, `percept_camera_vision_angle`, `percept_camera_vision_location`, `percept_identify_facebody`, `percept_identify_gesture`, `percept_identify_persion`, `percept_obstacle_distance`, `percept_obstacle_for_distance`, `percept_operate_check_vision`, `percept_down`, `percept_ear_angle`, `percept_head_waist_angle`, `percept_posture_normal`, `percept_up_with`, `percept_wheel_speed`
  - media: `play_audio`, `play_video`
- **`100400` guides:** see §5.1.
- **`100900` low-level control:** see §5.4 and [08](08-control-remote.md).
- **`102900` path planning/auto-recharge:** `sendControlCommand2`; Flutter `RunPathPlanningWebRtc` handles WebRTC signaling/control; `AutoRechargeViewModel` forwards `102900` subcommand `1` + second int to `jumpRunPath`.
- **`405` debug server switch:** `{"host":"tsloona.keyirobot.cn"}` / `{"host":"usloona.keyirobot.cn"}`; debug only, see [12](12-hidden-debug-security.md).

---

## 6. Autonomous / Firmware-Embedded Behaviors (Observed or Inferred)

These are **not exposed as a single generic command**; the app can only trigger them indirectly (voice intents, action IDs, modes, guide tasks, or Python program APIs). Robot side is **UNKNOWN** without firmware/runtime testing.

| Behavior | Evidence | How the app reaches it |
|---|---|---|
| Wake word / listening mode | Task text: say “Hello Loona”/“Hey Loona”; light bars on both sides; `flutter_task_os_2_1_*`; `SayHello` intent | Voice/audio; `SayHello` (`101300`) or actual wake word |
| Voice intent behavior engine | 126 bundled intents; `101300`; `SkillViewModel` | Voice or direct `101300` intent string |
| Eye contact / face detection / following | Task Stage 3 text: blushes on eye contact, follows if you move away; `Look at me` shortcut; `Recognition`, `Follow`, `FaceToFace` intents; `percept_identify_facebody`, `percept_head_*` | Voice intents; face presence; GPT/vision settings; camera-based firmware |
| Touch/petting reactions | Task text: touch-sensitive areas; “Loona loves your touch! Pet her a bit more!”; `3_touch_*`; “Loona will not respond to petting in game mode”; press head if unresponsive | Physical touch/head press; action IDs `10` Enjoy, `28` Ask for touch, `8` Kiss, etc. |
| Gesture recognition | `3_gesture_*` keys (wave, good, heart, rock, other); “Gesture commands are fun and practical…”; `percept_identify_gesture`; `percept_head_pat`/`caress` | Camera gestures; voice-intent shortcuts; graphical program perception methods |
| Emotional reactions | Action library Emotion 19 entries (`rsp_name` `Cr_afraid`, `Cr_happy`, `Cr_sad`, `Cr_angry`, etc.); strings about praise/roast/encourage | Action library `100900/102`; voice intents; autonomous responses |
| Ball play / following | GameBall task tips: hold game ball within 1 m; say “find your ball”; `Gameball` intent; `101400` game mode | `Gameball` voice intent, `101400` enter, Flutter raw game protocol |
| Autonomous exploration | Task text says “autonomous exploration”; `Follow`/`Accompany`/`GuardianMode` intents; mode states | Firmware mode; not separately commandable in observed API |
| Charging / docking / sleep | `GoToCharge`/`AutoChargeSetting`/`Sleep`/`PowerOff` intents; mode `18000` charging branch; `100600/20` recharge paths; `100600/9` auto-recharge settings | Voice intents, `100600/20`, `100600/9`, `102900` path planning |
| GPT conversation / visual Q&A | Task Stage 4; `GPT`/`EndGPT`/`LearningWords`/`Weather` intents; `101800`; `100600/14,18,19`; cloud GPT endpoints | Voice/`101800`/settings; requires cloud and app permissions |
| Game behaviors | Game command IDs and Flutter game logic; `gameball`, `bullfighting`, `fish`, `hithand`, `lasertracking`, `slingshot`, `magic`, `cook` | Game mode commands, voice intents (`Games`, individual game intents), Flutter raw frames |

**Autonomous vs commandable:** the task text and Flutter strings show firmware reacts autonomously to face/touch/voice/sensors; no app command is known that directly invokes, e.g., “autonomous exploration” or “blush” outside the action/voice catalogs. Use voice intents, action IDs, or game/guide modes as the controllable entry points.

---

## 7. Quick Initiation Cheat Sheet

All examples use `loona_lab`. Add `--auth-id <APP_USER_ID> --guide 100` (EU) or `--skip-auth` as appropriate; the CLI resolves the robot IP automatically unless `--host` is given.

| Goal | CLI command |
|---|---|
| Voice intent `SayHello` | `python3 -m loona_lab voice-intent SayHello --auth-id <ID> --guide 100` (or raw `send --command 101300 --subcommand 2 --payload-text SayHello`) |
| Action library #7 Fist-bump | `python3 -m loona_lab action 7 --auth-id <ID> --guide 100` (or `action Fist-bump`; raw `send --command 100900 --subcommand 102 --payload-ints 7`) |
| All-control movement (speed 40, radian 0, waists/ears 0) | `python3 -m loona_lab send --command 100900 --payload-ints 100,40,0,0,0,0,0 --auth-id <ID> --guide 100` |
| GameBall enter (`101400` action 1) | `python3 -m loona_lab send --command 101400 --subcommand 1 --auth-id <ID> --guide 100` |
| Start guide mechanical (`100400` `[1,50]`) | `python3 -m loona_lab start-guide --code 50 --auth-id <ID> --guide 100` (or raw `send --command 100400 --payload-ints 1,50`) |
| Start photo mode book (`100800` `[3,1]`) | `python3 -m loona_lab send --command 100800 --payload-ints 3,1 --auth-id <ID> --guide 100` |
| ChatGPT answer `101800` `[4, answer]` | `python3 -m loona_lab send --command 101800 --payload-ints 4,1 --auth-id <ID> --guide 100` |
| Browse offline catalogs | `python3 -m loona_lab actions --query Fist-bump`; `python3 -m loona_lab voice-intents --query SayHello`; `python3 -m loona_lab career` |
| Fetch live action library | `python3 -m loona_lab cloud-query --path api/v1/Action/actionList` |
| Fetch live growth task tree | `python3 -m loona_lab cloud-query --path api/v1/locktask/locktasklist --arg-json '{"category":2}'` |
| Full graphical program test | `python3 -m loona_lab test-program --auth-id <ID> --guide 100 --python-file ./my_graphical.py --observe 5` |

---

## 8. Unknowns / Verification Needed

- Robot firmware execution semantics for `actionList` `rsp_name`/`act_time`; whether `act_index` equals `action_id` across all regions/skins.
- Whether all 126 voice intents execute on firmware without cloud (some may require network/GPT/entitlement), and behavior of locked intents (`is_lock`) when sent directly.
- Exact action values for Flutter-only game modes and missing `EXIT` constants on `101500`/`101600`/`102300`/`102400`.
- Whether `100400` guide codes beyond 50/51/52/53/60/90 have stable semantics; guide subcommands `2/5/7/8/9/10/500/502` are observed call sites but not fully traced to UI.
- Exact robot-side behavior of autonomous exploration, touch zones, and emotion reactions; no firmware was available.
- Live `aicard` catalog may differ from the bundled `test_voicecommand.json` snapshot; re-query for current data.

---

## 9. Related Documents

- [07-games-modes-interactions.md](07-games-modes-interactions.md) — modes, games, guided features
- [05-command-reference.md](05-command-reference.md) — all `CommDataFactory` builders
- [06-system-settings-100600.md](06-system-settings-100600.md) — settings subcommands
- [08-control-remote.md](08-control-remote.md) — `100900`/`102900` and remote control
- [14-graphical-programming.md](14-graphical-programming.md) — `101200` and `module_obj` API
- [Appendix E — Voice intents](appendix-e-voice-intents.md)
- [Appendix F — Live action library](appendix-f-action-list.md)
- [Appendix G — Career task OS keys](appendix-g-career-os-keys.md)
- `cloud_samples/README.md` — live EU sanitized samples
- `loona_lab/README.md` — test CLI/API
