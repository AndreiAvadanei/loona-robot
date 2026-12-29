# 20 — Full Autonomous Architecture: Perception → Decision → Action

Scope: how the robot behaves autonomously and how it chooses actions, combining firmware runtime evidence (live `MII_app.log`, `vision-log.txt`, `/proc/1929/maps`), local model/workflow configs, local intent DB, and the captured GPT/agent flow. **No binary reverse engineering**; behavior-table internals remain inferred from logs.

## 0. What was already analyzed vs what is new

- Existing app-side reverse docs already cover:
  - `docs/loona-api/16-actions-and-career.md` — 126 bundled voice intents, cloud action library (45 actions), career/guide tasks, game/mode entry points; §6 explicitly listed autonomous/firmware-embedded behaviors as **UNKNOWN without firmware**.
  - `docs/loona-api/07-games-modes-interactions.md` — mode values, 101800 ChatGPT commands, 101300 voice intents, games.
  - `firmware/10-interactions-and-graphical-runtime.md` — graphical runtime/perception APIs; `14-prompts.md` — prompts incl. AgentIntent; `15`/`16` — models/cloud AI; `17-19` — local BPU models.
- New in this set:
  - Firmware-side event/controller/response engine and how local perception, audio, app commands, and cloud LLMs are arbitrated.
  - Exact local intent DB (`intent.sqlite3`, 3620 phrases/74 intents), AgentBase BERT/intent, and AgentIntent `llama31-chat` routing with observed downstream events.
  - Real log counts/modes/controllers/response-code evidence in [22-behavior-engine-evidence.md](18-behavior-engine-evidence.md).

## 1. High-level shape

The autonomous loop is **event-driven**, not an end-to-end learned policy. `MII_app` (PID 1929) combines:

1. **Local perception** from BPU models (face/ID/age/gender/quality, person/body/hand/pose, 32-class actions, gestures, foot, charge station, objects/gameball, icons, KWS/VAD, ToF/obstacle).
2. **Rule/state machine** — modes/controllers and an event-response database.
3. **Local language intent lookup** — exact phrase DB + BERT/intent embeddings.
4. **LLM routing/generation** — `llama31-chat` AgentIntent router, `gpt-5-mini` Chat/Storytelling, `gpt-image-1-mini` ImageAgent, cloud ASR/TTS.
5. **Action execution** — `PlayTool` behavior scripts/material MP4/TXT/ALG + motor/ear/LED/audio actions; app interaction codes/telemetry.

```text
 camera/audio/sensors/keys/app/TCP+cloud
        │
        ▼
 [Perception] local BPU models + KWS/VAD + ToF/IMU/battery/touch
        │  (events: PERSONDET, face, gesture, action, gameball, charge, obstacle, VAD...)
        ▼
 [Event bus] 内部事件 / 响应事件  (create → handle → post-process)
        │
        ├─ exact phrase lookup: /app/MII/.../resource/material/intent.sqlite3 (3620 rows, 74 intents)
        ├─ semantic intent: AgentBase (BERT/intent embeddings; JSON intent+confidence)
        ├─ agent router: AgentIntent (llama31-chat) → Best_agent + Tool_requirement
        └─ generative: ChatMachine/ChatAssist (gpt-5-mini), StorytellingMachine, ImageAgent (gpt-image-1-mini), TTS
        ▼
 [Mode/Controller] ControllerManager selects/creates active controller
   (语音, 人脸, 地面, 故事, 充电, 休眠, 唤醒, 图形化, 低电量, 新手引导…)
        │
        ▼
 [Behavior response engine]
   get_response → rsp_id/event_code/osgid → switch_state/mode → PlayTool script →
   material mp4/txt + ALG start/stop + motor/audio/TTS + app interaction codes
```

## 2. The layers in detail

### 2.1 Perception inputs (local + simple sensors)

Local model pipelines (see [17-local-models-inventory.md](13-local-models-inventory.md), [18-local-models-workflows.md](14-local-models-workflows.md), [19-local-models-runtime.md](15-local-models-runtime.md)) produce:
- face boxes/landmarks/pose/quality/identity embedding, age/gender;
- body/head/hand boxes, 19 body keypoints, 21 hand landmarks, 106 face landmarks, speaking flag;
- gesture sequences (8/16/32-frame models) and **32 action classes** (e.g. 摸下巴, 关门出去, 踩, 弹脑瓜, 碰拳, 蹲下, 打招呼, 手拿球);
- foot contact, charging station/landmarks, objects (`cat`, `dog`, `loona`, `gameball`, `redcape`, `sign-bull`), toy icons;
- SuperPoint relocalization, laser/logo algorithms;
- audio KWS wake (`*** KWS TRIGGERED! ***`), VAD onset/offset (`vad_aihome`), ASR (`ky-asr`/Whisper/Azure STT).

Physical/logic inputs seen in logs: touch/head petting, power key (`点击电源键`, `按下POWERKEY`, `POWERKEY按下3S`), pickup (`拿起`), battery changes/low battery 20%, charging (`线充`, `座充`, `结束线充`), obstacle/cliff (`检测到小障碍物`, `突然障碍物`, `边缘检测`, `卡住`), IMU/ground state, app connection/auth/commands, cloud responses.

### 2.2 Event bus

Logs show a uniform event lifecycle:

```text
创建 内部事件类型 类型 <name> 事件 → 开始处理 内部事件类型 类的 <name> 事件 → 处理完成 … → 后处理完成 …
创建 响应事件类型 类型 <name> 事件 → 开始处理 响应事件类型 类的 <name> 事件 → get_response …
```

Two families:
- **内部事件 (internal events):** perception/audio/timers/state signals, e.g. `电池电量变化`, `进入休眠`, `唤醒可信度得分`, `收到asr转录的消息`, `收到gpt响应的消息`, `收到tts转录之后的消息`, `可变VAD开始/结束`, `意图分析-嵌入式`, `触发聊天agent`, `故事模式总结`, `图形化同步数据结果`, `按下POWERKEY`, `鉴权通过，连接成功`.
- **响应事件 (response events):** behavior triggers generated from models/people/app/protocol, e.g. `近人形`, `人形消失`, `检测到任意人脸`, `抚摸`, `停止抚摸`, `蹲下行为`, `狗消失`, `猫消失`, `游戏球消失`, `卡住`, `边缘检测`, `突然障碍物`, `低电量20%`, `语控唤醒`, `用户没有说话`, `收到TTS返回的语音回复`, `GPT-讲故事…`, `收到gpt响应的消息`.

Events are additive inputs to the current state/controller; not every event results in a visible behavior: `响应事件` handlers call `get_response` and often log `get_response fail. rsp_id=X event_code=Y` when no response matches the current state/mode (e.g., event `30033`/`31002`/`30000` in state 2111). This is the core gating: **the current state/response table determines whether an event produces an action.**

### 2.3 Controllers and modes

`ControllerManager` + `ControllerBase` / `ControllerRoleBase` manage mode/controller lifetimes. Controllers observed in logs:
- `ControllerVoice` — wake/ASR/intent/chat/story voice sessions;
- `ControllerFace`, `ControllerFaceToFace` — face/person interactive modes;
- `ControllerGround` — two/four-wheel ground locomotion;
- `ControllerStorytelling` — GPT story mode;
- `ControllerAutomaticRecharge` — auto recharge/charge;
- `ControllerGameBall` — ball game;
- `ControllerNovicePossess`, `ControllerNoviceListenName` — onboarding;
- `ControllerGraphic` — graphical Python mode;
- `ControllerDistributeNetwork` — Wi-Fi provisioning;
- `ControllerBase`, `ControllerRoleBase` — generic/behavior role base (`ControllerRoleBase` has the majority of log mentions ~136/336).

Mode names observed in transition logs (`当前控制模式: X, 切换到控制模式: Y`):
`启动时空模式`, `安装模式`, `配网模式`, `内部错误模式`, `IMU校准模式`, `工厂模式`, `新手引导附身模式`, `新手引导诞生模式`, `新手引导听名字模式`, `新手引导求合拍模式`, `人脸模式`, `语控模式`, `语控配置模式`, `地面模式`, `低电量模式`, `图形化编程模式`, `充电模式`, `休眠模式`, `唤醒模式`, `关机`.

Mode IDs seen in `swhich_mode` DataTracking: `1`, `2`, `4`, `40`, `600`, `3000`, `10000`, `14000`, `18000`, `22000`... and `send_to_app` `mode_id` values include `1`, `2`, `4`, `600`, `40`. Voice events are emitted with `mode_id:4`; Storytelling TTS events use `mode_id:600`; GPT-回充设置 switches to `mode:400 state:40011`.

A mode switch stops the old controller (`开始停止controller:语控模式`, `ControllerBase::stop_thread`) and starts the new one. For example, when voice selects `charge_setting_agent`, state switches to 400 / 40011 and `ControllerVoice` tears down its sub-clients.

### 2.4 Decision/arbitration hierarchy

The observed decision order is:

1. **Direct explicit command (highest determinism):**
   - app/CLI `101300` voice intent (`TellStory`, `EndGPT`, `GPT`, `SayHello`...) → direct internal event/response; verified: `TellStory` → `GPT-讲故事…` response + StorytellingMachine.
   - app commands/modes (e.g., graphical `101200`, calendar, game commands) → controller/mode changes.
2. **Local exact intent/phrase match:**
   - ASR transcript queried against `/app/MII/1.5.22.MII/resource/material/intent.sqlite3` → `SELECT intent_name,type FROM DataItems WHERE data='<text>' LIMIT 1`.
   - On hit → local event/intent; this bypasses LLM routing. DB: 3,620 phrases, 74 intents (top: `Advise` 648, `ComeForward` 433, `GPT` 335, `Cat` 293, `BeQuiet` 218, `Bullfight` 185, `BackUp` 183...).
3. **Semantic intent + agent routing (parallel):**
   - no exact match → transcript pushed to embedding queue; `AgentBase bert` / `AgentBase intent` returns `{"intent": "...", "dis": ...}` (examples `Wind` 1.0, `Fire` 1.0, `Encourage` 0.989, `PlayDead` 1.0, `SayHello` 0.984, `""` 0) → `意图分析-嵌入式` event → response event (e.g. `风`, `控制狂喜（鼓励）`, `装死`, `听不懂语控指令`).
   - `AgentIntent` `llama31-chat` classifies transcript into `Best_agent` (`chat_agent`, `draw_agent`, `charge_setting_agent`, `assist_agent`, `close_agent`) and `Tool_requirement` (`visual_tool`/`none_tool`).
4. **Generative AI agents/tools (when chosen or auto_gpt):**
   - `chat_agent` → `触发聊天agent` → ChatAssist/ChatMachine `gpt-5-mini` with robot-dog persona + conversation record + environment.
   - `draw_agent` → `意图分析-文图` → `GPT解析文生图` → ImageAgent `gpt-image-1-mini` → generated image + cloud upload.
   - `charge_setting_agent` → `GPT-回充设置` → state 400 / 40011 + stop voice controller (effectively a setting/charging behavior).
   - `assist_agent`/`close_agent` are defined in the prompt but no observed invocation in captured logs.
5. **Local safety/autonomy rules (can preempt/interrupt):**
   - battery low (`低电量20%`, `低电量关机`; `init.sh` PowerOFF <=10% for 300s), charging/auto-recharge (`ControllerAutomaticRecharge`, mode 18000/charge), obstacle/cliff (`卡住`, `边缘检测`, `突然障碍物`), pickup/fall, thermal trip, KWS wake, app disconnect (`断开APP链接`).
   - These are rule/local-model-driven, not LLM decisions.

### 2.5 Response selection and action execution

After an event handler decides a response:

- `get_response success. rsp_id=<id> event_code=<code>` or `get_response fail` (no matching response in current state/table).
- `switch_state current state id:<state>` / `switch_state_plus`; `switch_mode:<mode> state:<state>`; `Find rsp_id:<id> behavior:1`; `获取到的osgid:<g>` / `随机到的osgid:<g>` (response-group/OS id selection with possible random variant); `rsp_id:<id> 没有配置osg, 跳过os文案获取`.
- `PlayTool` runs the behavior:
  - STOP/PLAY; `开始播放：/app/MII/1.5.22.MII/resource/material/<id>/<id>`; rounds: TXT script, MP4 animation, ALG algorithms;
  - `call_alg_start`/`call_alg_stop` activates perception/behavior algorithms (e.g., follow/track/action/perception) with specific `t_alg` IDs and parameters;
  - drives motors (`插值算法传入电机角度`), ear/head/waist/wheel actions, LED/display animations, audio via JACK (`audioPlayByJack`), TTS/Polly stream;
  - sends app events: `send_to_app code:<event_code> state_id:<state> mode_id:<mode>` + binary payload; `loona>app主动上报交互码`; `DataTracking` event rows.
- “内心 OS” (`os` / inner monologue) is generated and sent to the app around behaviors (`callback_sendos`, `发送 os`, `停止os`).

### 2.6 How immediate action choice is made (concrete examples from logs)

- **Petting / touch:** local touch/vision events `抚摸` → response event; `PlayTool` plays material (`resource/material/...`), then `停止抚摸` stops it and switches to `G_stop_touch` animation/audio.
- **Person appears/disappears:** local `PERSONDET`/face/body events create `近人形`, `人形消失`, `人形不动`, `狗消失`, `猫消失`; response handlers look up current state/response tables; some succeed (`event 99999`), many fail in current state (no action).
- **Action recognition:** `MODEL PREDICT ACTION` (local ResNet18 classifier) yields an action label (e.g., `14-摸下巴`); `ActionFilterMethod` fuses body/hand/gesture; resulting `action_cls` is converted to response event/logic (e.g., gesture/action reaction); DataTracking `gesture` events record gesture results (`r_30033` etc.).
- **Ball/charge/obstacle:** `VisionReadGameBall`/`VisionReadCharge`/SuperPoint feed events; e.g., `特定距离到达成功`, `检测到充电座离开80cm范围`, `座充`, `低电量20%` trigger mode/controller/state changes.
- **Voice command flow:** wake (`KWS TRIGGERED`) → VAD → ASR → local lookup/AgentBase/AgentIntent → follow-up event:
  - `chat_agent` → `触发聊天agent` → GPT stream (`gpt msg <emotion> - <text>`), response event `收到gpt响应的消息`, conversation record update; TTS via `azure.proxy`/`ssml.proxy` / `Polly`.
  - `draw_agent` → `意图分析-文图` → `GPT解析文生图` → ImageAgent; `产生图片` event; upload.
  - `charge_setting_agent` → `GPT-回充设置` → state 400; stop voice controller.
  - `TellStory` (101300) → response event `GPT-讲故事｜讲笑话｜read a book`; StorytellingMachine streams 7-chapter story + summary + TTS.
- **Low battery / safety:** `电池电量变化` events → `低电量20%` response; `init.sh` independently monitors <=10% for 300s and executes `PowerOFF`.

## 3. What this means

- **Not a free-roaming LLM agent:** the LLM never directly sends motor commands. It produces text/JSON or selects among predefined agents (`Best_agent`/`Tool_requirement`); the firmware's `ControllerManager`/response table/PlayTool executes bounded behaviors and local perception/action libraries.
- **Autonomy is a hybrid:** local ML perception + rule/state machine + response scripts + selective cloud LLM for language/reasoning/creative tasks.
- **Arbitration is stateful:** the same event can be ignored in one state (`get_response fail`) and acted on in another; mode/controller transitions gate what behavior scripts/ALGs can run.
- **Cloud failure degrades locally:** local exact intents / BERT / local actions continue; GPT/STT/TTS need network (`auto_gpt`, Azure/proxy). Observed `Sorry, what did you say?` fallback (`L_unknown_1`, intent `i_57`) when local intent routing fails/empty.

See [21-voice-intent-agent-routing.md](17-voice-intent-agent-routing.md) for the full voice/llama31/agents pipeline and [22-behavior-engine-evidence.md](18-behavior-engine-evidence.md) for event/mode/controller/response evidence and gaps.
