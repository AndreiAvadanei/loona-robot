# 21 — Voice → ASR → Intent → llama31 Agent Routing → Chat/Action

Evidence: live `MII_app.log` / `MII_app.1.log`, `vision-log.txt`, `/app/MII/.../resource/material/intent.sqlite3` (copied to `raw/intent.sqlite3`; counts `raw/intent_phrase_counts.tsv`), prompts in `14-prompts.md`, model/service inventory in `15-models-and-proxy-bypass.md` and [16-ai-calls-and-owners.md](12-ai-calls-and-owners.md). No binary reverse engineering.

## 1. End-to-end voice pipeline

```text
wake word / KWS trigger ("Hello Loona"/"Hey Loona")
   │  local KWS model + DUI/Kewosi library; logs "*** KWS TRIGGERED! *** , <score>",
   │  "Wakeup!", "wake up threshold---> 0.85/0.9"; optional wakeauth :10088
   ▼
ControllerVoice (mode 4 / 语控模式) + VariableVAD (vad_aihome_v0.12c_noDither.bin)
   │  VAD events: 可变VAD开始 / 检测到用户开始说话 / 检测到用户停止说话(小停顿) / 停止说话
   │  audio chunks (e.g. 21760 bytes) → AzureSttClient / Whisper client
   ▼
ASR: POST https://euloona.keyirobot.cn:8001/inference/stt  (ky-asr)
   │  response: {"combinedPhrases":[{"text":"yeah"}]}  (model_time type=ky-asr, ~1.9 s)
   ▼
收到asr转录的消息 event
   ├─ exact local lookup: SELECT intent_name,type FROM DataItems WHERE data='<text>' LIMIT 1
   │     in /app/MII/1.5.22.MII/resource/material/intent.sqlite3
   │     hit → local intent event; no LLM needed
   └─ no hit → push embedding to queue; AgentBase BERT/intent; AgentIntent llama31-chat;
        ChatMachine/ChatAssist (gpt-5-mini) if auto_gpt / chat agent
   ▼
AgentIntent: llama31-chat → {"Best_agent":"...","Tool_requirement":"..."}
   ├─ chat_agent          → 触发聊天agent → ChatMachine/ChatAssist GPT → TTS
   ├─ draw_agent          → 意图分析-文图 → GPT解析文生图 → ImageAgent → upload
   ├─ charge_setting_agent→ GPT-回充设置 → mode 400/state 40011; stop ControllerVoice
   ├─ assist_agent        → (defined; not observed)
   └─ close_agent         → (defined; not observed; prompt Do's omits it)
   ▼
AgentBase embedded intent → 意图分析-嵌入式 → response (e.g. 风 / 装死 / 听不懂语控指令)
   ▼
ControllerVoice / TTS / response table / PlayTool → TTS audio + app interaction codes
```

### 1.1 Wake / VAD / ASR details

- KWS: local keyword spotting (`kws/kws_model.bin`, 1-channel spectrogram) + DUI/Kewosi lib; logs `*** KWS TRIGGERED! *** , 474/6/7/158/11`, `Wakeup! now ---> 0.98`, `wake up threshold---> 0.85/0.9`; DataTracking `hallucination` records wake threshold/type. `wakeauth` is posted to `https://euloona.keyirobot.cn:10088/api/v2/loona/wakeauth` periodically/on wake (observed 6-9 times).
- VAD: `VariableVAD cfg {"fullMode":1,"pauseTime":100,"resBinPath":".../vad_aihome_v0.12c_noDither.bin"}`; events `检测到用户开始说话`, `检测到用户停止说话(小停顿)` (e.g. 680 ms), `检测到用户停止说话`, `可变VAD结束`.
- STT: `AzureSttClient` gets key/url from `https://euloona.keyirobot.cn:8001/v2/key/microsoft` (logs `AzureSttClient 获取key和url成功`), uploads audio to `https://euloona.keyirobot.cn:8001/inference/stt`; response JSON `{"combinedPhrases":[{"text":"..."}]}`; timing 1,866–1,911 ms in observed session; `model_time` type `ky-asr`. `whisper` client starts/stops alongside; logs `Whisper request_server_get_key success`. Two transcripts can appear per utterance (small-pause `okah`, final `yeah`).

## 2. Local exact intent lookup (`intent.sqlite3`)

- Path: `/app/MII/1.5.22.MII/resource/material/intent.sqlite3` (symlink `/app/MII/resource/material/1.2.51.MII.material/intent.sqlite3`); copied raw: `raw/intent.sqlite3`.
- Schema:
  ```sql
  CREATE TABLE DataItems (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    data TEXT UNIQUE,
    intent_name TEXT,
    type INTEGER
  );
  ```
- Contents: **3,620 rows**, **74 unique intents**; `type` counts: `1` = 3,600 rows, `0` = 20 rows (20 type-0 rows include multilingual/free-form phrases, e.g. `Quién es`→Advise, `Oggi`→Birthday, `I like a cat`→Cat, `Медведь`→Bee, `你的生日是什么时候`→Birthday, `帮我画一幅可爱的猫咪吧`→Cat; exact-vs-semantic meaning of `type` not fully confirmed).
- Top intent phrase counts: `Advise` 648, `ComeForward` 433, `GPT` 335, `Cat` 293, `BeQuiet` 218, `Bullfight` 185, `BackUp` 183, `Christmas` 181, `Count` 166, `Birthday` 127, `Chicken` 71, `Accompany` 67, `ChineseNewYear` 62, `Sing` 62, `Attack` 53, `Bee` 51, `BBOX` 51, `Recognition` 40, `Imaging` 40, `ActCute` 39, `BruceLee` 28, `Show` 23, `Run` 21, `Games` 18, `Follow` 16, `GoToCharge` 15, `BadQuestion` 15, `China` 14, `AutoChargeSetting` 12... full list in `raw/intent_phrase_counts.tsv`.
- Observed lookup behavior: `LocalEvent 查询本地事件数据, sql:SELECT intent_name,type FROM DataItems WHERE data= 'okah' LIMIT 1;` → `查询本地事件数据失败, 未找到对应数据`; `LocalEvent::create_event_from_local not match`; then `push embedding to queue, transcript: yeah, type: 0, src: 1`.
- If a phrase matches exactly, it creates the local intent/event directly; this is the fast, offline path (e.g., `fire`/`wind blowing`/`yeah` did not match exact strings; `Wind`/`Fire` were later recognized by AgentBase).

## 3. AgentBase — BERT + intent classifier

- `AgentBase` is a thread/client inside `ControllerVoice`; logs `AgentBase start/stop`, `AgentBase bert duration: <ms>`, `agentbase response code: {"code":0,"data":{"intent":"<name>","dis":<score>},"msg":"成功"}`, `AgentBase intent duration: <ms>`, `AgentBase curl_easy_perform stop requested`.
- It performs HTTP calls via libcurl; **exact endpoint/port is not logged/captured**. Timing observed: `bert` ~278–2,498 ms; `intent` ~514–2,335 ms; in one live session `intent` hit the ~2,000 ms timeout and was stopped (`AgentBase curl_easy_perform stop requested`), returning empty intent (`""`, dis 0).
- Observed outputs:
  - `Wind` (dis 0.9999) → `意图分析-嵌入式` → response event `风` → `Stop conversation`, `voice_com` `intent_id: r_42005`, TTS via Polly/Azure.
  - `Fire` (1.0), `Encourage` (0.989), `PlayDead` (1.0), `SayHello` (0.984) → corresponding response events (`控制狂喜（鼓励）`, `装死`, etc.).
  - Empty/no-match → `听不懂语控指令` / fallback `L_unknown_1` “Sorry, what did you say?” (intent_id `i_57`), or GPT fallback if `auto_gpt=1`.
- DataTracking `model_time` records `bert` and `intent` durations; `voice_com` records `{intent_id, type}`; `voice_gpt` records `{content, intent_id}`.

## 4. AgentIntent — `llama31-chat` router

- Prompt: 2,616-char `agentintent_system_0` in `14-prompts.md` / `raw/prompts/agentintent_system_0_24ead881eaaf.txt`.
- Request: `AgentIntent request data:` multi-line JSON; `model: "llama31-chat"`, `max_tokens: 100`, `temperature: 0.5`, system prompt + user transcript.
- Output: `AgentIntent response` OpenAI-compatible `chat.completion` object with `model: "llama31-chat"`; content `{"Best_agent":"<agent>","Tool_requirement":"<tool>"}`; logs `AgentIntent json_str`.
- Router rules:
  - Translate sentence to English; classify sharing/demand/instruction/opinion; choose agent from `charge_setting_agent` (auto-recharge settings), `chat_agent` (chat/Q&A), `draw_agent` (draw pictures), `assist_agent` (Loona usage/hardware/support issues), `close_agent` (end conversation / guide other interactions; mentioned in workflow but omitted from prompt's Do's list).
  - Tool: `visual_tool` if present-tense question/opinion needing visual info or pronouns like this/that/these/those; `none_tool` for past/future or non-visual/general questions.
- Observed decisions (8 routed utterances in logs):
  - `chat_agent` ×5 (`Tool_requirement: none_tool`) → `触发聊天agent` internal event; GPT/ChatMachine response; sometimes embedded intent also fires (`意图分析-嵌入式` → `风`, `控制狂喜（鼓励）`, `装死`, `听不懂语控指令`).
  - `draw_agent` ×2 (`none_tool`) → `意图分析-文图` event → `GPT解析文生图` response → state 49006 → `ImageAgent` (DalleLoona prompt); generated image; upload `gptcrtimg/updgptimg`.
  - `charge_setting_agent` ×1 (`none_tool`) → `GPT-回充设置` response → `switch_mode:400 state:40011`, `m_param_ext: "go to charging"`, stop `ControllerVoice` (voice controller torn down), sends app interaction codes.
  - `assist_agent`, `close_agent`, `visual_tool`: **not observed** in captured logs.
- Routing timing: `AgentIntent`/`AgentBase intent` ~0.5–2.3 s; often runs concurrently with GPT ChatMachine request and GPT streaming.

## 5. Chat / Storytelling / Image agents

### 5.1 Chat agent (`chat_agent` / ChatAssist / ChatMachine)
- `ChatAssist use proxy: https://euloona.keyirobot.cn:8500`; `ChatMachine` prompt logs `request data: {"messages":[...]}`; model `gpt-5-mini` via Azure proxy.
- Prompt: system `"You are an intelligent pet robot dog named loona."`; user message contains identity/personality, 11 emotions (`amusement`, `approval`, `caring`, `excitement`, `joy`, `angry`, `disapproval`, `sadness`, `confusion`, `curiosity`, `realization`), same-language rule, environment JSON (`Location`, `Time`, `Weather`), `conversation_record` (speaker labels can be `Your Buddy` after face recognition or `Stranger`).
- Response stream parsed into `gpt msg <emotion> - <text>` lines; `收到gpt响应的消息` events; TTS via Azure/Polly proxy (`azure.proxy` / `ssml.proxy`, voice `en-US-AvaNeural` or configured voice); `m_tone_2_ssml_style not find tone:<emotion>` logs when no SSML style for an emotion.
- `voice_gpt` DataTracking records content/intent (e.g., `make a face`→`r_88897`; `go to charging`→`r_49016`; empty fallback `i_57`).

### 5.2 StorytellingMachine
- Triggered via `TellStory` (101300) / `GPT-讲故事｜讲笑话｜read a book` response event and likely voice intent GPT; logs `StorytellingMachine start`, `StorytellingMachine use proxy: ...:8500`, `ChatGpt user_message_process in`, `StorytellingMachine request data` (7-chapter prompt in `14-prompts.md`), `StorytellingMachine response data is over`, `故事模式总结` with JSON summary.
- GPT stream arrives as `收到gpt响应的消息` with `讲故事模式收到gpt的文本: ...`; TTS streamed via `azure.proxy`/`ssml.proxy` (`stream size` chunks e.g. 58238/234800/428000); `mode_id:600` for TTS events; `ControllerStorytelling`.

### 5.3 ImageAgent / drawing (`draw_agent`)
- `意图分析-文图` → `GPT解析文生图` response event (rsp_id 4134/event 88897) → state 49006; `ImageAgent input: {"user_description":"...","user_info":...}`; `ImageAgent user_input: {"prompt":"You yourself are a GPT ... DalleLoona ..."}`; `X-target https://api.openai.com/v1/images/generations`; `gpt-image-1-mini`; `ImageAgent image_to_text duration` / result count; event `产生图片`; upload `https://euloona.keyirobot.cn/api/v1/gptcrtimg/updgptimg`.
- Generated image upload, not camera-image-to-GPT (see `15-models-and-proxy-bypass.md` §3b).

### 5.4 TTS / audio / voice controllers
- `ControllerVoice` subcomponents seen on teardown: `m_jack_player_tools`, `m_chatgpt_client`, `m_chat_machine`, `m_whisper_client`, `m_azure_client`, `m_azure_stt_client`, `m_chat_assist`, `m_image_agent`, `m_gemini_agent`, `AgentBase`.
- `m_gemini_agent` is destroyed in every `ControllerVoice` teardown (10/20 log mentions), but no activation/inference logs were observed; likely another/legacy agent client — unverified.
- `语控模式开始播放Polly语音流` + `azure.proxy服务器 返回`/`ssml.proxy 成功. received speech data`; TTS uses Azure/Polly proxy path `:8500`, voice list 15 locales (`tts_voices_cfg_1`); `Stop conversation`, `abort by user?`, `本段语音播完`, `全部语音播完` events.

## 6. Relevant settings/flags

- `100600/14` `auto_gpt` (current value `1` from `read info success. json:{"auto_gpt":1}`); `100600/18` `{"image_text":1,"image_text_chat":0}`; `100600/19` `{"auto_gpt":int,"image_text":int}`; `100600/13` `behavior_settings`; app docs [06-system-settings-100600.md](../app-protocol/06-system-settings-100600.md).
- `auto_gpt=1` lets unmatched/chat utterances fall back to GPT; `image_text_chat=0` means visual/image-to-text chat is off in current config (no visual_tool/image chat observed). `image_text=1` enabled for some image/text feature (untested).
- Face identity affects Chat prompt speaker label (`Your Buddy` vs `Stranger`) and conversation memory.

## 7. Concurrency, arbitration, and failure modes

- **Parallel pipeline:** one ASR transcript can start multiple concurrent branches:
  1. `ChatMachine` sends GPT chat request immediately (`request data` at 14:30:12.441);
  2. `AgentIntent` (llama31) starts routing;
  3. `AgentBase` BERT/intent starts embedding intent.
  The controller later processes whichever responses arrive; `AgentIntent`/`AgentBase` can trigger response events that override/stop the voice conversation (e.g., `风` → `Stop conversation`; `charge_setting_agent` → switch mode 400 and stop `ControllerVoice`; `draw_agent` → `意图分析-文图`/GPT解析文生图).
- **Timeout/fallback:** `AgentBase intent` hit ~2000 ms timeout (`AgentBase curl_easy_perform stop requested`) with empty intent; state 451/413 and `L_unknown_1` “Sorry, what did you say?”; GPT response may already have arrived/played; `user_gpt content ""`/`intent_id i_57` recorded. `m_tone_2_ssml_style not find tone:...` logs mean missing emotion-specific SSML style; robot still synthesized the sentence.
- **Local match vs LLM:** exact `intent.sqlite3` match is the deterministic fast path; AgentBase is semantic lookup; Premium/LLM routing is for unmatched/free-form utterances. `auto_gpt=0` would suppress the GPT fallback (unverified live).
- **Wake/KWS:** local KWS can trigger `语控唤醒`; `wakeauth` entitlement call; `hallucination` telemetry on wake thresholds. No evidence KWS uses the cloud.

## 8. Known unknowns

- Exact HTTP endpoint/host for `AgentBase` (BERT/intent/llama31 `AgentIntent`) was not printed in app logs and not captured in the network pcap; only model names/timings/responses are observed.
- `m_gemini_agent`: only teardown log entries; no activation/model evidence.
- `assist_agent`, `close_agent`, `visual_tool` paths not observed live.
- The `AgentIntent` prompt defines `close_agent` but prompt Do's restrict selection to four agents; model enforcement unknown.
- LocalEvent DB `type` semantics (type 0 vs 1) not proven.
- `auto_gpt=0` and `image_text_chat=1` behavior not tested live.
