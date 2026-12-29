# 22 — Behavior Engine Runtime Evidence, Controller/Mode Catalog, and Gaps

Evidence: live `MII_app.log` (current boot 09:22–14:44) and rotated `MII_app.1.log` (older boots 2022/2025/2026-12-23 to 2026-12-25 09:22), `vision-log.txt`, `MII_app.log` debug strings. Counts below are log-occurrence counts (not unique sessions); vendor behavior tables in the binary are not reverse engineered.

## 1. Event engine evidence

Logs show every event passing through a uniform dispatcher:

```text
创建 内部/响应事件类型 类型 <name> 事件
开始处理 …事件
  (handlers, response lookup, PlayTool, state switch)
处理完成 …事件
后处理完成 [内部/响应事件类型] 类的 [<name>] 事件
```

### 1.1 Top internal/response events (current log counts)

| Event | Count | Notes |
|---|---:|---|
| `人形消失` | 246 | response; person/body left frame |
| `进入休眠` | 241 | internal; sleep transitions |
| `逻辑` / `逻辑事件播放结束` variants | 196 | response/script logic continuation |
| `电池电量变化` | 174 | internal; battery sensor |
| `动画素材播放结束` | 169 | response; PlayTool MP4 end |
| `宠物消失` | 82 | response |
| `特定距离到达成功` | 73 | response; navigation/follow distance reached |
| `人形不动` | 47 | response; person stationary |
| `狗消失` / `猫消失` | 41 / 41 | response; object detection lost |
| `卡住` | 28 | response; stuck/obstacle |
| `唤醒可信度得分` | 20 | internal; KWS wake confidence |
| `检测到小障碍物` | 19 | response; obstacle |
| `障碍物消失` | 14 | response |
| `退出新手引导` | 13 | internal; onboarding |
| `收到gpt响应的消息` | 12 | internal; GPT stream chunks |
| `没有看到人` | 11 | response |
| `收到tts转录之后的消息` | 11 | internal; TTS completion |
| `检测到任意人形` / `近人形` | 8 / 8 | response; person detection |
| `突然障碍物` | 7 | response |
| `游戏球消失` | 7 | response |
| `鉴权通过，连接成功` / `断开APP链接` | 6 / 6 | internal; app session |
| `可变VAD开始/结束` | 6 / 6 | internal; voice activity |
| `收到asr转录的消息` | 2 | internal; ASR result |
| `语控唤醒` | 5 | response; KWS/wake |
| `用户没有说话` | 5 | response; voice timeout |
| `收到TTS返回的语音回复` | 4 | response |
| `低电量20%` | 5 | response; battery threshold |
| `APP指令进入/退出图形化编程` | 3 / 3 | response; graphical mode |
| `充电座消失` | 5 | response |
| `座充` | 3 | response; charging |
| `点击电源键` / `按下POWERKEY` | 3 / 1 | physical key events |
| `挠下巴行为` / `抚摸` / `停止抚摸` / `轻拍` | 3 / 2 / 2 / - | touch/head petting reactions |
| `GPT-讲故事｜讲笑话｜read a book` | 2 | response; Storytelling |
| `情绪-娱乐` / `手势识别弹脑嘣` | 1 / 1 | response; action/gesture |
| `意图分析-嵌入式` / `听不懂语控指令` / `退出GPT` | 1 / 1 / 1 | voice fallback / GPT exit |

Older `MII_app.1.log` includes the same families plus onboarding/factory/game events (`识别到主人1`, `识别到主人_BUDDY`, `检测到不认识的人脸`, `手势识别向左`, `已经面向人了`, `耳朵异常`, `工厂轮子测试`, `陀螺仪数据获取测试`, etc.).

### 1.2 Response lookup results (codes)

Current log `get_response success/fail` patterns (top):
- success: `99999` (196), `20000` (12), `21000` (12), `20001` (6), `10014` (5), `30002` (5), `40000` (5), `49000` (5), `30100` (4), `90002` (3)
- fail: `31002` (246), `99998` (169), `23011` (82), `10032` (73), `32002` (47), `23031` (41), `23021` (41), `20012` (28), `31003` (8), `30100` (7), `31026` (7), `10001` (6), `31050` (5), `30033` (4)

The high fail counts show many events are not acted on in the current response state/mode. `get_response fail` is normal gating, not necessarily an error.

## 2. Controllers

Controllers created/mentioned in logs (`Controller*` occurrence counts current / older):

| Controller | Role (inferred from logs/name) |
|---|---|
| `ControllerManager` | Creates/switches controllers, manages active mode/state |
| `ControllerBase` | Base controller lifecycle, threads, stop/start |
| `ControllerRoleBase` | Common role/behavior base (largest log volume) |
| `ControllerVoice` | Wake/VAD/ASR/intent/chat/story/TTS session; owns `m_chat_machine`, `m_chat_assist`, `m_azure_client`, `m_azure_stt_client`, `m_whisper_client`, `m_image_agent`, `m_gemini_agent`, `m_jack_player_tools`, `AgentBase` |
| `ControllerFace` / `ControllerFaceToFace` | Face/person interaction and face-to-face mode |
| `ControllerGround` | Ground movement / two-wheel vs four-wheel locomotion |
| `ControllerAutomaticRecharge` | Low-battery/auto recharge and docking |
| `ControllerStorytelling` | GPT story mode (`mode_id:600`/story TTS) |
| `ControllerGameBall` | Game ball / bullfight game |
| `ControllerDistributeNetwork` | Wi-Fi provisioning / network distribution |
| `ControllerNovicePossess` / `ControllerNoviceListenName` | Onboarding stages |
| `ControllerGraphic` | Graphical Python programming mode |
| `ControllerSettingsBase` | Settings/control settings base |

## 3. Modes and transitions

Mode names observed in `当前控制模式: X, 切换到控制模式: Y`:
`启动时空模式` → `安装模式` → `配网模式` → `内部错误模式` / `IMU校准模式` / `工厂模式` / `关机`; onboarding chain `新手引导附身模式` → `新手引导诞生模式` → `新手引导听名字模式` → `新手引导求合拍模式`; then `人脸模式`, `语控模式`, `语控配置模式`, `地面模式`, `低电量模式`, `图形化编程模式`, `充电模式`, `休眠模式`, `唤醒模式`, `关机`.

Mode IDs in `swhich_mode` DataTracking (current log): `1` (12), `2` (8), `40` (5), `10000` (5), `14000` (5), `4` (5), `3000` (3), `22000` (3), `600` (2), `20000` (1), `18000` (1), `16000` (1), `17000` (1). Older log adds `30`, `912`, `20`, `50/51/52/53`, `400`.

Known relationships from logs/app docs:
- `mode 4` = voice mode: voice events sent with `mode_id:4`; `switch_mode:4 state:411`; `ControllerVoice`.
- `mode 600` = Storytelling: TTS/story events with `mode_id:600`, `state_id:60011`.
- `mode 400` = GPT-回充设置 observed switch (`switch_mode:400 state:40011`), stops `ControllerVoice`.
- `mode 18000` = charge/docking-related UI branch (app doc 04); `switch_mode:18000` / `swhich_mode 18000` observed once.
- `mode 2` = face-related mode (ControllerFace/FaceToFace); app docs list mode constants 1..4; exact mode-name mapping should be verified against runtime.

## 4. Response/action execution (`PlayTool`)

For matched responses logs show:

- `get_response success. rsp_id=<id> event_code=<code>`
- `get_DBState state/rsp_state/...`; `state find finished`
- `switch_state current state id:<state>`; `switch_state_plus switch_state:<state> over`
- `Find rsp_id:<id> behavior:1 from rsp.`; `rsp find finished`; `m_current_rsp is ok. cur_rsp_id=<id>`
- `获取到的osgid:<id>` → `随机到的osgid:<id>` (randomized response/OS variant); `rsp_id:<id> 没有配置osg, 跳过os文案获取`
- `PlayTool::play_message_process::PLAY/STOP`; `开始播放：/app/MII/1.5.22.MII/resource/material/<name>/<name>`; rounds `第 0 轮` TXT, `第 1 轮` MP4, `第 2 轮` ALG; `开始播放的mp4文件为...`; `播放时长/总时长`; `正式脚本播放完, 开始播放内心os`; `callback_sendos`.
- Algorithm activation: `call_alg_start. last_algs:N cur_algs:M`; `real call algs:K`; `t_alg:<id> attr:<x> over`; `call_alg_stop`; `stop_foot`, `start_action`, `WRITE_*` commands; `插值算法传入电机角度, l:<...>, r:<...>`.
- App bridge: `send_to_app code:<event_code> state_id:<state> mode_id:<mode>` plus binary payload; `loona>app主动上报交互码`; `发送tcp数据`; `DataTracking 写入数据到数据库`.
- Audio/TTS: `audioPlayByJack::init/deinit`, `jackPlayer::clear_buffer`, `音频解码完成`, `语控模式开始播放Polly语音流`, `azure.proxy服务器 返回`, `ssml.proxy 成功. received speech data`, `Speech synthesized to speaker for text: [<speak ...><voice name="en-US-AvaNeural">...</voice></speak>]`.

This confirms behavior responses are **selected from a response table + material scripts**, not generated by the LLM. LLM output only enters through specific response events (`收到gpt响应的消息`, `收到tts转录之后的消息`, `意图分析-*`, `GPT-*`).

## 5. How perception drives behavior (observed event names)

- **Vision/person/object:** `检测到任意人形`, `近人形`, `人形消失`, `人形不动`, `检测到任意人脸`, `检测到近人脸`, `检测到中人脸`, `人脸不动`, `检测到不认识的人脸`, `识别到主人1`, `识别到主人_BUDDY`, `狗消失`, `猫消失`, `宠物消失`, `游戏球消失`, `检测到loona`, `loona消失`, `找到人脚`, `人手靠近`, `人手远离`, `人手靠近-球`, `已经面向人了`, `特定距离到达成功`, `趋近成功`, `卡住`, `边缘检测`, `检测到小障碍物`, `突然障碍物`, `障碍物消失`, `充电座消失`, `检测到充电座离开80cm范围`, `座充`.
- **Actions/gestures:** `MODEL PREDICT ACTION` labels (32 action classes) feed `gesture`/action events; `手势识别弹脑嘣`, `手势识别向左`; `挠下巴行为`, `抚摸`, `停止抚摸`, `轻拍`, `停止轻拍`, `蹲下行为`, `姿态正确`, `拿起`, `人手靠近-球`, `耳朵异常`.
- **Battery/power/touch/key:** `电池电量变化`, `低电量20%`, `低电量关机`, `充电类型`, `结束线充`, `线充`, `座充`, `点击电源键`, `按下POWERKEY`, `POWERKEY按下3S`, `进入休眠`, `唤醒模式`.
- **Voice:** `可变VAD开始/结束`, `检测到用户开始说话`, `检测到用户停止说话(小停顿)`, `收到asr转录的消息`, `唤醒可信度得分`, `语控唤醒`, `用户没有说话`, `收到gpt响应的消息`, `收到tts转录之后的消息`, `GPT-*`, `意图分析-*`, `触发聊天agent`, `听不懂语控指令`, `退出GPT`.

## 6. State/decision outline inferred from logs

1. `ControllerManager` picks/creates controller for mode; controller owns sub-agents/ALGs and listens to event bus.
2. Event arrives → handlers decide response based on current state/response table; `get_response` returns success/fail; state may switch (`switch_state`/`switch_mode`) and controller replaced.
3. On success, `PlayTool` plays material script and/or starts ALGs, motor/audio, sends app codes, and waits for internal/end events (e.g., `动画素材播放结束`, `逻辑事件播放结束`, `本段语音播完`).
4. On end/stop event, `get_response` finds next response or returns to idle/current controller; state transitions e.g. `state 211 -> ...`; many events ignored in states where no response entry exists.
5. Voice session (`ControllerVoice`) overlays same loop: KWS wake → VAD → ASR → local lookup/AgentBase/AgentIntent/ChatMachine → GPT/agent events → TTS/response events → conversation stop; `ControllerVoice` teardown stops subagents and returns to face/ground/idle mode.
6. Safety/background loops: `init.sh` battery monitor, `ControllerAutomaticRecharge`, low-battery response/`PowerOFF`, thermal/frequency limits, charging/mode events run independently of LLM decisions.

## 7. Gaps / verification plan

- Vendor behavior table (event → state → response id/script) is inside `MII_app` and not reverse engineered; counts/IDs above are observed subset, not exhaustive. To reconstruct fully would need binary RE or systematic fuzzing of app/voice intents/events.
- `AgentBase` endpoint, `AgentIntent` model service URL, and `m_gemini_agent` activation are unknown; no captured traffic for them; only model names/timing/response logs.
- `visual_tool`/`visual Q&A` path not observed; `image_text_chat=0` current setting. Could test by enabling `100600/18` `image_text_chat=1` and speaking a visual question; not done.
- `assist_agent`/`close_agent` selection not observed; `close_agent` prompt inconsistency noted.
- `auto_gpt=0` behavior not live-tested; exact fallback thresholds/timing (AgentBase 2 s) not systematically measured.
- Mode-ID ↔ controller-name mapping is partially inferred from logs; verify with targeted mode changes and controller logs.
- Response table IDs/`event_code` semantics mostly unknown; top fail codes reflect state gating but exact conditions not documented.
- No binary reverse engineering performed; all evidence from live/dumped logs, prompts, configs, local intent DB, model configs.
