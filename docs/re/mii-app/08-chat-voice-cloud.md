# 08 — Chat, Voice, Cloud, and AI Services

Evidence: clean `.rodata` strings, dynamic symbols, API path extraction. Function-level details from decompilation are added below as available.

## 1. Network/cloud clients created by `NetManager::init()`

- `BotClient(host, 5050)` — constructed with `WorkDirUtils::get_host()` and port 5050; connects to configured robot/bot backend host (files `server_host`, `update_server_host`; compiled default host string `usloona.keyirobot.cn`; live config uses `euloona.keyirobot.cn`).
- `AwsClient` — AWS SDK wrapper; linked against `libaws-cpp-sdk-core`, `libaws-cpp-sdk-lexv2-runtime`, `libaws-crt-cpp`.
- `ChatGpt` — OpenAI GPT/chat/whisper integration (`ChatGpt::memory_processor`, `Whisper`).
- `AzureClient` — Microsoft Cognitive Services Speech TTS/STT via `AzureProxyClient`.
- `Whisper` — OpenAI Whisper STT client (`whisper-1`, `/tmp/audio.wav`, `/tmp/audio.ogg`, `/loonaLog/whisper`).
- `ZyreServer` — LAN peer messaging (see architecture).

Additional libraries: `libkvsWebrtcClient.so`, `libkvsWebrtcSignalingClient.so`, `libkvsCommonLws.so.1` (AWS Kinesis Video Streams WebRTC), `libagora-rtc-sdk.so` (Agora RTC), `libMicrosoft.CognitiveServices.Speech.core.so`, `libduilite-kewosi-x3m-...so` (DUI voice engine/VAD), `libopus.so.0`.

## 2. Cloud/API endpoints observed in `.rodata` / strings

| URL / path | Context |
|---|---|
| `https://loonaqrcode.keyirobot.cn/web/index/qrcode/wifi?` | QR code Wi-Fi provisioning URL |
| `https://api.weatherapi.com` | Weather API; paths `/v1/current.json?q=auto:ip&key=...`, `/v1/forecast.json?key=...&q=`; a hardcoded API key is embedded in `.rodata` (third-party WeatherAPI key, redacted in docs; see `../raw/strings_rodata.txt`) |
| `https://factory.loonaai.com/loona/report` | Factory/report endpoint |
| `http://192.168.1.99:8080` | Local test/debug server endpoint |
| `https://192.168.0.152:10088/api/v1/loona/hwstat` | Local hardware stats/test endpoint |
| `https://joyinside.jd.com/auth/getToken`, `/auth/refreshToken`, `/device/register`, `/soulmate/chat/v1` | JD JoyInside integration (token/device/chat) |
| `https://api.openai.com/v1/` and `/v1/chat/completions` | OpenAI API; model strings `gpt-5-mini`, `gpt-5.1`; Whisper model `whisper-1` |
| `https://generativelanguage.googleapis.com/v1beta/models/` | Google Generative Language/Gemini endpoint |
| `.tts.speech.microsoft.com/cognitiveservices/v1` (prefixed with `https://`) | Azure TTS endpoint; SSML with `mstts:express-as`, voices/styles |
| `usloona.keyirobot.cn` | Compiled default host string; runtime overridden by `server_host`/`update_server_host` files (`euloona.keyirobot.cn` live) |
| `/v2/key/gpt`, `/v2/key/microsoft`, `/v2/loona/remotecontrol`, `/v2/loona/wakeauth` | Cloud key/token/auth endpoints |
| `/inference/stt`, `/inference/intent`, `/inference/resolveintent`, `/ai/intent`, `/ai/faq` | STT/intent/FAQ endpoints (Azure/Lex proxies) |
| `/api/v1/robot/updssid`, `/api/v1/robotinfo/guideinfo`, `/api/v1/robotinfo/ispaired`, `/api/v1/robot/robotSetVoiceLanguage`, `/api/v1/robot/setvoicetimbre` | Robot configuration/cloud state endpoints |
| `/api/v1/fish/lockfish`, `/api/v1/medal/unlockMedal`, `/api/v1/novicetask/updnovicetask(V2)`, `/api/v1/robotnps/updrobotnps`, `/api/v1/robotnps/updue`, `/api/v1/robotupdate/updtime`, `/api/v1/user/binddata`, `/api/v1/Videoverify/cutests`, `/api/v1/videoverify/routelexjs`, `/api/v1/Loonavoicelog/voiceLog`, `/api/v1/gptcrtimg/updgptimg` | Feature/telemetry/cloud APIs (extracted list in `../raw/api_paths.txt`) |
| `/upload/check`, `/upload/slice`, `/upload/finish`, `/check/loona`, `/loona/login`, `/loona/v2/getremoteinfo`, `/loona/v2/kvsended`, `/loonareport` | Upload/check/remote-control/KVS endpoints |

## 3. Tokens, keys, and config files

| Path / class | Role |
|---|---|
| `/userdata/MII/config/openaikey` | JSON containing `apikey`, `gptModel`, `organization`, `proxy` (observed in firmware) |
| `/userdata/MII/config/googlekey` | Google API key config path |
| `/userdata/MII/config/lex-debug` / `/userdata/keyi-debug/aws_log_switch` | AWS/Lex debug controls |
| `/userdata/keyi-debug/voice_record` | Voice debug recording path |
| `/tmp/audio.wav`, `/tmp/audio.ogg`, `/tmp/tts_*.?` | Temporary ASR/TTS audio |
| `ServerTokensManager::getTokenFromServer`, `calculateAccessSign`, `getTokens`, `getJoyinsideToken`, `initJoyinsideConfig`, `refreshJoyinsideToken`, `regeditJoyinsideDevice`, `update_local_token_force` | Token manager: fetches/refreshes tokens from backend and caches them for cloud requests |
| `AzureProxyClient` | Uses headers `X-loona-token` and `Ocp-Apim-Subscription-Key` to call Azure Speech through configured proxy; request format `raw-16khz-16bit-mono-pcm`; disables peer verify (`CURLOPT_SSL_VERIFYPEER, 0L`) for the proxy request |
| `UserDataGptAuth`, `UserDataLanguage`, `UserDataAccessLLMError`, `UserDataModelTime` | Persistent data classes for GPT auth/errors/language/timing |

## 4. ChatGPT / Whisper behavior (from strings/symbols; decompilation pending)

- `ChatGpt` builds system/user prompts with sections `Identity`, `Your Basic Information`, `User's Preferences`, `Matters`, `Recent Status`, `Recent Memories About the User`, `Your Current Chat Environment`; supports image input via base64 JPEG data URLs (`data:image/jpeg;base64,`); model default strings include `gpt-5-mini` and `gpt-5.1`; uses `reasoning_effort` (`minimal`), `important_events`, `memory_summary`, `token` counting/limits, and proxy config.
- `Whisper` sends recorded `/tmp/audio.wav` or `/tmp/audio.ogg` with model `whisper-1`, uses `temperature`, and requests tokens from `ServerTokensManager`.
- `AzureClient` synthesizes SSML with language/voice/style, pushes audio output chunks, enforces timeouts/retries (`SpeakSsmlAsync`, `PushAudioOutputStreamSampleCallback`), and falls back to `AzureProxyClient` on certain failures.
- `TcpChatGpt` (101800) decompiled: builds prompt strings (` please reply to me in `), calls `ChatGpt::set_custom_role` / `set_qa_role`, saves `ResponseEvent 0x1117a` and `InnerEvent 0x61bb1`, and sends `CHAT_MASSAGE` via `send_to_app`. `TcpVoice` (101300) checks `ControllerManager::get_current_mode()`, saves `ResponseEvent 0x274e`, can switch controller mode to `22000` (`ControllerAPPOrder`), queues `InnerEvent 0x61bb7` with payload, and sends `VOICE_MSG` via `send_to_app`. See [04](04-tcp-command-protocol.md) and decompiled outputs under `../raw/decompiled/process_msg/functions/`.
