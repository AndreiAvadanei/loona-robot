# 13 — AI Usage and Dataflows: Per-Objective Verified Analysis

**Analysis only. No robot, firmware, or code changes were made.**

This directory replaces the earlier single-file `13-ai-dataflows-remote-dependencies.md`. Each objective has its own file; statements are backed by exact evidence and unverified behavior is explicitly listed as `NOT VERIFIED` (no inferred conclusions are stated as facts).

## Objective files

| Objective | File |
|---|---|
| AI usage (cloud services, endpoints, triggers, agents) | [01-ai-usage.md](01-ai-usage.md) |
| Local model usage (models, workflows, logs) | [02-local-model-usage.md](02-local-model-usage.md) |
| What is sent remotely and where (URLs, paths, payload evidence) | [03-remote-destinations.md](03-remote-destinations.md) |
| Audio (capture, VAD/KWS, ASR/TTS, wake upload, recordings) | [04-audio.md](04-audio.md) |
| Video (local camera, KVS/Agora streaming, recordings) | [05-video.md](05-video.md) |
| Pictures (local tools, GPT/Gemini/ImageAgent, snapshot/upload, photo share) | [06-pictures.md](06-pictures.md) |
| Other relevant data (telemetry, logs, configs, databases) | [07-other-data.md](07-other-data.md) |
| Local network scanning and discovery | [08-local-network-scanning.md](08-local-network-scanning.md) |
| Endpoint/function dependency matrix | [09-dependency-matrix.md](09-dependency-matrix.md) |

## Evidence conventions

- `VERIFIED-CODE`: decompiled pseudocode from `1.2.82.MII_app` (files under `mii_app_re/raw/decompiled/`).
- `VERIFIED-STRING`: exact string/symbol in `raw/strings_rodata.txt`, `raw/dynsym_all_demangled.txt`, or `raw/verified_urls_paths.tsv`.
- `VERIFIED-FILE`: inspected local dump file/config/model/database.
- `VERIFIED-LOG`: exact line in dumped `system/rootfs/userdata/MII/log/MII_app*.log` or `vision-log.txt`.
- `VERIFIED-LIVE`: prior captured live log/socket evidence documented in `firmware/` (cited where used).
- `NOT VERIFIED`: not established by evidence gathered in this pass; listed explicitly rather than inferred.

## Verification notes

- Secrets/API keys and full serial numbers are redacted in examples; raw logs/configs remain in the private firmware dump.
- The earlier single-file analysis is superseded; this directory is the current verified split.
- Deeper decompilation outputs under `mii_app_re/raw/decompiled/verified/`:
  - `wakeup_voice/` — completed: 37 functions incl. `WakeupVoiceUpload::request_upload`, `upload`, `upload_task`.
  - `upload/` — completed: 62 functions incl. `UploadImageManager` and `FileUpload`.
  - Verified: `UploadImageManager` integrates `hook::chargeStationImageDumpHook`, calls `/snapshot/need`, queues upload at 100 images, tars images under `/tmp/`, then uses `FileUpload` (see `06-pictures.md`).
  - Verified: `FileUpload` computes MD5/chunk count, uses `/upload/check`, `/upload/slice`, `/upload/finish` with `HttpsMiiRequest`/`ThreadUtils`.
  - `chat/` — completed: 95 functions incl. `ChatGpt`, `ChatMachine`, `ChatAssist`, `ControllerChat`.
  - `agent/` — completed: 77 functions incl. `ImageAgent`, `GeminiAgent`, `IntentAgent`, `AgentEmbedding`, `AgentBase`.
  - `controller_voice/` — completed: 26 functions incl. `ControllerVoice` and `ControllerVoiceConfig`.
  - `photo/` — completed: 21 functions incl. `ControllerPhotoShare`, `ControllerNoviceTakePhoto`, `TcpPhotoShare`.
  - `whisper/` — completed: 14 functions incl. `Whisper::ask_whisper`, `thread_callback`, `get_upload_flag_from_server`.
  - `similar_calc/` — completed: 15 functions incl. `getEventFromServer` (`/ai/intent`), `getRagFromServer` (`/ai/faq`), `getVectorWithEmbedding` (`openai_key`, `text-embedding-ada-002`).
  - `server_tokens/` — completed: 11 functions incl. `getTokenFromServer`, `getTokens`, `getJoyinsideToken`, `refreshJoyinsideToken`, `regeditJoyinsideDevice`, `initJoyinsideConfig`.
  - `controller_wan/`, `controller_lan/` — completed: `ControllerWanConfig`, `ControllerLanConfig` (credential getters, KVS/Agora construction, mode switches, app events).
  - `kvs/`, `agora/` — completed: `kvsCredentialProvider`, `kvsVideoControl`, `agoraVideoControl`, `agoraRtm`, credential getters.
  - `wifi/`, `network/` — completed: `WifiConnectMonitor` (incl. scanning/config/ping endpoints) and `ControllerDistributeNetwork`/`BroadcastNetwork`.
  - `controller_accompany/`, `controller_langlearn/`, `controller_face/` — completed: corresponding controllers' AI/audio/vision call graph.
  - `remote_credentials/` — completed: 22 functions incl. `remoteControlCredentials::get_credentials_from_server` (`WorkDirUtils::get_https_host` + `:8701/loona/v2/getremoteinfo`).
  - `storytelling/` — completed: `StorytellingMachine` + `ControllerStorytelling` (`api.openai.com/v1/chat/completions`, proxy headers, audio/ASR starts).
  - Remaining targets after this pass: `ControllerAddPath`, `signalingClientKvs` specifics, `CustomAgent`, `AzureSttClient`, `AzureClient`, `LexV2Client`, `HelloService`/`Zyre` specifics; see per-file `NOT VERIFIED` sections.
- Key verified connection finding: the only persistent outbound connection observed is `BotClient` TLS/TCP to `euloona.keyirobot.cn:5050` (live 38/38 samples ESTABLISHED, ~3-minute heartbeat logs); other HTTPS/API requests are temporary and KVS/Agora WebRTC/signaling is session-scoped. See `03-remote-destinations.md` §6.
- Key verified wake-audio finding: `request_upload` parses `/switch/hellollona` JSON into byte `this+1` (`m_allow_upload`); `upload()` returns early when that byte is 0; all captured log lines show `m_allow_upload:false`. When nonzero, decompiled code collects `ControllerBase::get_audio_chunks()`, encodes PCM->Opus OGG in `/tmp/`, and calls `FileUpload::upload_file_chunk`. See `04-audio.md` §4.
