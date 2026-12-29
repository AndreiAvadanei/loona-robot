# 16 — AI Calls and Owning Binaries / Services

Evidence: live process maps (`/proc/1929/maps`), `ps`, live `MII_app.log` / `MII_app.1.log`, `vision-log.txt`, existing [13-outbound-connections.md](11-outbound-connections.md), `14-prompts.md`, `15-models-and-proxy-bypass.md`. No binary reverse engineering.

## 1. Bottom line: one process owns all AI

All observed AI/ML orchestration runs inside the single root process:

```text
/app/MII/1.5.22.MII/1.2.82.MII_app   (PID 1929)
```

It links every AI/voice/vision library and makes all AI HTTP calls itself (`libcurl`; `HttpsRequest`, `post请求`, `curl_easy_perform`). No separate AI service daemon was found.

Process-map evidence (PID 1929):
- LLM/cloud SDKs: `libcurl.so.4.8.0`, `libwebsockets.so.19`, AWS SDK chain (`libaws-cpp-sdk-core.so`, **`libaws-cpp-sdk-lexv2-runtime.so`**, `libaws-crt-cpp.so`, `libaws-c-*`).
- Robot AI/vision: `libvision_control.so`, `libsmartplugin.so`, `libvioplugin.so`, `libstreamerplugin.so`, `libvisualplugin.so`, `libwebsocketplugin.so`, `libalgorithm_fastdds.so`, `libalgorithm_graphical.so`, `libfastrtps.so.2.11`.
- Local inference/media: `/dev/shm/libcnn`, `/lib/hbbpu/libcnn_intf.so.1.3.1`, `/lib/libbpu_predict.so`, `/lib/hbmedia/libhbmedia.so`, `/lib/hbmedia/libvio.so.2`.
- Voice/DUI: `libduilite-kewosi-x3m-1.54.1-4-20230525163308-Release.so`.

No other process owned AI libraries in the ` /proc/[0-9]*/maps` scan.

## 2. AI call inventory (cloud)

| AI function | Endpoint / target | Model / auth | Owner / caller | Evidence / status |
|---|---|---|---|---|
| GPT chat / ChatAssist / ChatGpt | `POST https://euloona.keyirobot.cn:8500/` with `X-target: https://api.openai.com/v1/chat/completions` | `gpt-5-mini` (Azure OpenAI Sweden Central, `gpt-5-mini-2025-08-07`); auth `X-loona-token`; `openaikey.apikey` not required | `1.2.82.MII_app` | Logs `request data: {messages...model: gpt-5-mini}`, `ChatAssist use proxy`; captured live request; works |
| StorytellingMachine | Same `:8500` proxy + chat target | `gpt-5-mini`; `stream: true`, `reasoning_effort: minimal` | `1.2.82.MII_app` | Live TellStory verified; story text + TTS; prompts in `14-prompts.md` |
| ImageAgent / DalleLoona (draw) | `X-target: https://api.openai.com/v1/images/generations` via `:8500` proxy | `gpt-image-1-mini` | `1.2.82.MII_app` | `MII_app.1.log:20751`/`21928` show X-target; DataTracking model_time `gpt-image-1-mini`; generated image uploaded to `https://euloona.keyirobot.cn/api/v1/gptcrtimg/updgptimg` |
| AgentIntent / AgentBase (intent router, BERT/intent) | Endpoint not logged/captured; uses `libcurl` (`AgentBase curl_easy_perform`) | `llama31-chat` (`max_tokens:100`, temp `0.5`); DataTracking model_time types `bert`, `intent` | `1.2.82.MII_app` | `AgentIntent request data`/`AgentIntent response` logs; not served by captured Azure chat route (`model llama31-chat not found`); exact host unknown |
| Speech-to-text (Whisper / Azure STT) | Key fetch `https://euloona.keyirobot.cn:8001/v2/key/microsoft`; ASR upload `https://euloona.keyirobot.cn:8001/inference/stt` | Keywords: `whisper`, `AzureSttClient`, `ky-asr`; key/url from backend | `1.2.82.MII_app` | Logs `whisper start`, `Whisper request_server_get_key success`, `AzureSttClient 获取key和url成功`, `ky-asr 服务器地址`; audio uploaded to `/inference/stt` |
| Text-to-speech (Azure neural voices) | `POST https://euloona.keyirobot.cn:8500/` proxy (requests logged as `azure.proxy服务器 返回`, `ssml.proxy 成功. received speech data`) | Azure Neural TTS voices; 15 locales in `tts_voices_cfg_1` | `1.2.82.MII_app` | `ssml.proxy` / `azure.proxy` logs; audio stream chunks (e.g., 58 KB, 234 KB, 428 KB) |
| Voice/wake authorization | `https://euloona.keyirobot.cn:10088/api/v2/loona/wakeauth` | Backend token/voice auth | `1.2.82.MII_app` | Periodic/occasional logs; AI-adjacent voice entitlement/auth check |
| JD JoyInside voice AI | Config fetch `https://euloona.keyirobot.cn:8001/aiJoyinside/key`; registration `https://joyinside.jd.com/device/register` | JD JoyInside (`active:false`, empty credentials) | `1.2.82.MII_app` | `Joyinside 未激活`; registration attempt returns `400 unauthorized`; disabled/not configured |
| AWS Lex V2 cloud voice client | AWS Lex V2 runtime SDK; `LexV2Client, region us-east-1` | AWS Lex (legacy/fallback/cloud voice) | `1.2.82.MII_app` | Logs `AwsClient`, `LexV2Client, region us-east-1`, `AwsClient::stop`, `m_cloud_client`; no AWS endpoint traffic observed in outbound logs — initialized but active usage unconfirmed |

AI-adjacent external context: `api.weatherapi.com` weather (not a model) is queried by MII_app and injected into Chat prompts/environment JSON.

## 3. Local/on-device AI (same process)

All local models under `/app/MII/1.5.22.MII/solution_configs` are consumed by `1.2.82.MII_app` through the BPU/CNN/vision libraries loaded in its own address space (see `07-capabilities-and-hardware.md`):

- Face/person/gesture/object/charge/icon/SuperPoint models (`faceID`, `faceMultitask`, `faceAgeGender`, `faceMask`, `faceQuality`, `gestureDet*`, `handLMKs`, `yolov5n...`, `objects.bin`, `chargepoints.bin`, etc.).
- Voice/wake: `kws_model.bin`, `vad_aihome_v0.12c_noDither.bin`, `libduilite-kewosi` DUI library.
- Vision logs `vision-log.txt` (`MODEL PREDICT ACTION`, `PERSONDET`) are generated by local inference in MII_app; no network image calls found.

`MII_python` / graphical runtime (`/app/MII/1.5.22.MII/MII_python/main.py`) is an on-demand child runtime that calls MII_app's local TCP `127.0.0.1:9679` JSON API; it does not itself make cloud AI calls. Other processes (`chronyd`, `mdnsd`, `sshd`, `wifi_daemon`, `key_monitor`, `adbd`) have no AI libraries or AI network calls.

## 4. Ownership summary

| Component | Role in AI |
|---|---|
| `/app/MII/1.5.22.MII/1.2.82.MII_app` (root, PID 1929) | Sole owner of all AI calls, model loading, STT/TTS, GPT/Image/AgentIntent, weather context |
| `libcurl` / `libwebsockets` / `libaws-cpp-sdk-lexv2-runtime` (loaded in MII_app) | HTTP proxy, persistent/cloud channels, AWS Lex v2 client |
| `libvision_control`, plugins, `libcnn`/`libbpu_predict`/`libhbmedia`, `libduilite-kewosi` (loaded in MII_app) | Local vision/BPU inference and voice/wake engine |
| MII_python (on-demand) | Graphical-program runtime; uses local 9679 API → MII_app |
| Other daemons (`chronyd`, `mdnsd`, `adbd`, `sshd`, Wi-Fi/Bluetooth) | Not AI callers |

## 5. Gaps

- `AgentIntent`/AgentBase (`llama31-chat`, `bert`, `intent`) exact HTTP endpoint/port was not logged or captured; it is done by MII_app.
- AWS Lex V2 client is loaded/initialized but no AWS network flow was observed; whether it is legacy/dormant or used under specific voice modes is unverified.
- All other cloud calls are TLS-encrypted; payload details rely on MII_app debug logs and the captured proxy request.
