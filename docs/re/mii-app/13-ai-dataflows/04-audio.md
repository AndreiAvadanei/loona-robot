# 04 — Audio: Capture, Local Processing, Triggers, and Uploads (Verified Only)

**Evidence labels:** `VERIFIED-CODE` = decompiled pseudocode; `VERIFIED-STRING` = exact binary string/symbol; `VERIFIED-CONFIG` = local dumped config; `VERIFIED-LOG` = exact dumped log line; `VERIFIED-SCRIPT` = dumped script; `NOT VERIFIED` = not established.

## 1. Local audio path (VERIFIED-SCRIPT/STRING/LOG)

- `/etc/init.d/appinit.sh` line 140 (per `firmware/03-startup-scripts.md`) starts `jackd -d alsa -d default -i 1 -o 1 -r 16000 -p 320 -n 4 -S`; `/usr/sbin/init.sh` starts `/usr/sbin/loop2jack`; `loop2jack` starts `alsa_out -j ploop -dploop -q 1` and `alsa_in -j cloop -dcloop -q 1`.
- Audio format strings/symbols: `32 bit float mono audio` (string), `raw-16khz-16bit-mono-pcm`, `audio/l16; rate=16000; channels=1`, `audio/lpcm; sample-rate=8000; sample-size-bits=16; channel-count=1; is-big-endian=false`.
- Local playback class `JackPlayerTools` methods: `jack_play_finished_callback`, `start_jack_player(bool)`, `push_decoded_data(unsigned char const*, unsigned long, float)`, `clear_jack_buffer`, `stop_jack_player` (VERIFIED-STRING, `raw/dynsym_all_demangled.txt`).
- Local recorder class `SoundRecorder`: `SoundRecorder::record(char const*, int)`, `status_set(SoundState, int)`; strings `/userdata/record/` (`0x1222478`), `_p.wav` (`0x1222490`), `WAVE` (`0x12224a0`), `.wav` (`0x12224c0`), `/userdata/keyi-debug/voice_record` (`0x1222450`), `/tmp/audio.wav` (`0x124622f`), `/tmp/audio.ogg` (`0x1246460`). Symbol `ControllerBase::start_record()`/`stop_record()` exists. No local log occurrences of `SoundRecorder`, `start_record`, `/userdata/record` were found in the dumped `MII_app*.log` lines searched (NOT VERIFIED runtime use).
- `appinit.sh` audio setup and volume control are documented in `firmware/03/07/09`; `VoiceAudioPlayer` exists as a string (no class symbol found in `dynsym_all_demangled.txt`).

### Verified `ControllerVoice` runtime calls (VERIFIED-CODE, `raw/decompiled/verified/controller_voice/functions/`)

- `thread_start` (`0xe00c40.c`): calls `Whisper::start`, `AzureClient::start`, `AzureSttClient::start`, `ChatGpt::start`, `ImageAgent::start`, `JackPlayerTools::start_jack_player`, `LangManager::get_cur_lang`, `WifiConnectMonitor::check_sta_status_other`, `ControllerRoleBase::thread_start`.
- `process_inner_event` (`0xe05400.c`): calls `LocalEvent::create_event_from_local`, `AzureClient::send_text_to_azure`, `CustomAgent::judge_chat_effect`, `CustomAgent::judge_reasons_for_disliking`, `SimilarCalc::getRagFromServer`, `AgentBase::stop_request`, `JackPlayerTools::push_decoded_data`, `TcpVoice::send_to_app`, `DataTracking::send_data_to_server`, `VoiceAutoGptCfg::get_cfg`, `SsmlConfigurer::*`.
- `weather_report` (`0xe0ceb0.c`): calls `WorkDirUtils::get_mii_https_host_abi_cxx11_`, `HttpsMiiRequest::post`, `HttpsRequest::get`, `ChatGpt::ask_gpt`, and writes `g_city`/`g_lat`/`g_lon` (globals).

### Verified `ControllerAccompany` runtime calls (VERIFIED-CODE, `raw/decompiled/verified/controller_accompany/functions/`)

- `thread_start` (`0xe2d0b0.c`): calls `Whisper::start`, `AzureSttClient::start`, `ChatGpt::start`, `AzureClient::start`, `JackPlayerTools::start_jack_player`, `ImageAgent::start`, `StorytellingMachine::set_pe`.
- `process_inner_event` (`0xe30700.c`): calls `LocalEvent::create_event_from_local`, `AzureClient::send_text_to_azure`, `JackPlayerTools::push_decoded_data`, `VoiceAutoGptCfg::get_cfg`, `AgentBase::stop_request`.
- `pre_process_response_event` (`0xe2e110.c`): calls `AgentBase::stop_request`, `AzureClient::start/stop`, `AzureSttClient::stop_request`, `JackPlayerTools::clear_jack_buffer`, `PictureTools::resize_picture`, `TtpWidget::set_base_pic/start_timer`, `VoiceImageTextCfg::get_cfg`.
- `post_process_response_event` (`0xe32620.c`): calls `AzureClient::send_text_to_azure`, `ChatGpt::clear_message/get_gpt_model/set_custom_role`, `StorytellingMachine::push`, `VisionReadVideo::get_base64_abi_cxx11_`, `SsmlConfigurer`.

### Verified `ControllerStorytelling` runtime calls (VERIFIED-CODE, `raw/decompiled/verified/storytelling/functions/`)

- `thread_start` (`0xe57110.c`): calls `Whisper::start`, `AzureSttClient::start`, `AzureClient::start`, `JackPlayerTools::start_jack_player`, `StorytellingMachine::set_pe`, `VisionReadFace::get_last_face_id`; `process_inner_event` (`0xe58490.c`) calls `AzureClient::send_text_to_azure`, `StorytellingMachine::push`, `JackPlayerTools::push_decoded_data`; `pre_process_response_event` (`0xe53c00.c`) calls `JackPlayerTools::clear_jack_buffer`, `AzureSttClient::stop_request`, `StorytellingMachine::stop_request`, `AgentBase::stop_request`, `AzureClient::start/stop`, `openai::_detail::OpenAI::setPerformStop`; `post_process_response_event` (`0xe56700.c`) pushes to `StorytellingMachine`.

### Verified `ControllerLangLearn` / `ControllerFace` runtime calls (VERIFIED-CODE)

- `ControllerLangLearn::thread_start` (`0xe4ca10.c`): calls `ChatGpt::start`, `AzureClient::start`, `Whisper::start`, `AzureSttClient::start`, `JackPlayerTools::start_jack_player`, `WorkDirUtils::get_vad_resource`, `Aws::Utils::UUID::RandomUUID`; `process_inner_event` (`0xe50c60.c`) calls `AzureClient::send_text_to_azure`, `SsmlConfigurer::set_voice`, `LearnHistoryHistory`; `post_process_response_event` (`0xe4d900.c`) calls `ChatGpt::set_custom_role`, `ChatGpt::clear_message`, `TcpVoice::send_to_app`.
- `ControllerFace::thread_start` (`0xd876b0.c`): calls `Whisper::start`, `AzureSttClient::start`, `ChatGpt::start`, `ImageAgent::start`, `AzureClient::start`, `StorytellingMachine::set_pe`, `JackPlayerTools::start_jack_player`; `process_inner_event` (`0xd8c860.c`) calls `LocalEvent::create_event_from_local`, `AzureClient::send_text_to_azure`, `JackPlayerTools::push_decoded_data`; `post_process_response_event` (`0xd8be50.c`) calls `VisionReadVideo::get_base64_abi_cxx11_`, `openai::_detail::OpenAI::setPerformStop`, `AzureClient::send_text_to_azure`; `pre_process_inner_event` (`0xd8e600.c`) calls `LexV2Client::app_order_voice_intent`, `SimilarCalc::get_user_words`, `VoiceImageTextCfg::get_cfg`.

### Verified controller mode IDs (`raw/controller_modes_sorted.txt`)

`2 ControllerFace`, `4 ControllerVoice`, `30 ControllerFaceToFace`, `53 ControllerNoviceTakePhoto`, `80 ControllerAccompany`, `200 ControllerChat`, `400 ControllerVoiceConfig`, `500 ControllerLangLearn`, `600 ControllerStorytelling`, `914 ControllerPhotoShare`, `1000 ControllerLanConfig`, `2000 ControllerWanConfig`, `12000 ControllerRegeditFace`, `19000 ControllerAddPath` (VERIFIED-FILE).

## 2. Local VAD / KWS / wake evidence (VERIFIED-FILE/LOG)

- VAD model path `/app/MII/1.5.22.MII/resource/vad_resource/vad_aihome_v0.12c_noDither.bin` is logged at `MII_app.log:1009` (and 3432, 4681, 6176, 13898); `VariableVAD stop in!` appears at `MII_app.log:12399`.
- `kws/workflow.json` defines input `spectrogram`, `KWSPredictMethod` using `kws_model.bin`, `KWSPostProcessMethod`; `kws_model.bin` is 526,153 bytes (VERIFIED-FILE, `02-local-model-usage.md`).
- Local log `*** KWS TRIGGERED! ***` lines in `MII_app.1.log`: 11396 (`474`), 11532 (`6`), 11663 (`7`), 15732 (`158`), 16135 (`6`), 16612 (`11`), 17398 (`10`), 18485 (`21`), 19649 (`26`), 21405 (`63`), 24503 (`186`), 47903 (`70`).
- `MII_app.log:1180`, `1608`, `9173` etc show `Wakeup!`; `MII_app.log:1517` `wake up threshold---> 0.85`; `MII_app.log:25385–25386` `thres ---> 0.85`, `set new threshold 0.85, now 0.85`.
- Config values (VERIFIED-FILE): `listen_actively_cfg` = `{listen_actively: 1}`; `voice_auto_gpt_cfg` = `{auto_gpt: 1}`; `voice_image_text_cfg` = `{image_text: 1, image_text_chat: 0}`.

## 3. Cloud ASR / TTS paths (VERIFIED-LOG/STRING)

- **Azure-compatible ASR (`AzureSttClient`)**: log `MII_app.1.log:14899` `AzureSttClient ky-asr 服务器地址: https://euloona.keyirobot.cn:8001/inference/stt`; `MII_app.log:7831–7832` `AzureSttClient start ...`, `AzureSttClient 获取key和url成功`; response log `MII_app.1.log:15000` `azure asr 服务器返回. text: {"combinedPhrases":[{"text":"fire"}]}`; log around line 14889 triggers `检测到用户停止说话(小停顿)` then 14905 `检测到用户停止说话`, then 15002 `收到asr转录的消息`.
- **Whisper (`Whisper`)**: **VERIFIED-CODE** (`raw/decompiled/verified/whisper/functions/`): constructor (`0xf24160.c`) stores `/tmp/audio.wav`; `thread_callback` (`0xf276e0.c`) uses `WifiConnectMonitor::request_server_get_key`, `ServerTokensManager`, calls `openai::_detail::OpenAI::setToken/setProxy/setXTokens/setModel` with `whisper-1`; for non-empty audio it sets path `/tmp/audio.ogg`, calls `CodecUtils::pcm2opus`; if return != 0 it switches path to `/tmp/audio.wav` and writes a WAV header/data; then calls `ask_whisper`. `ask_whisper` (`0xf26520.c`) builds JSON with keys `file`, `model: whisper-1`, `temperature: 0.1` and calls `openai::_detail::CategoryAudio::transcribe`; logs `whisper duration:`, `asr request error`, `openai whisper return null`. `get_upload_flag_from_server` (`0xf28670.c`) uses `WorkDirUtils::get_mii_https_host` + `/loonaLog/whisper` (disassembly `0xe286ac`/`0xe286b0`) via `HttpsMiiRequest::post` and parses a JSON boolean into `this+0x2b0`; its caller/field use outside this function was not found in decompiled functions. Strings include `/tmp/audio.wav`, `/tmp/audio.ogg`, `whisper-1`, `file`, `temperature`, `whisper duration:`, `openai whisper return null`, `/loonaLog/whisper`. Logs: `MII_app.log:7830` `whisper start ...`, `:7833` `Whisper request_server_get_key success`, `:12441` `whisper stop ...`; `ControllerVoice` teardown `关闭 m_whisper_client start` (`MII_app.log:12440`). Actual Whisper transcript response was not found in dumped logs.
- **AWS Lex V2 (`LexV2Client`/`AwsClient`)**: symbols `LexV2Client::start/stop/audio_record/audio_start/audio_stop/recognize_text_async/recognize_utterance_async/start_conversation`; strings `Sending Audio To LEX ... ...`, `audio/l16; rate=16000; channels=1`, `audio-input`, `PlaybackCompletionEvent`, `DisconnectionEvent`, `lexv2-client`; logs `MII_app.log:1007` `AwsClient`, `:1008` `LexV2Client, region us-east-1`, `:12398` `AwsClient::stop`; `MII_app.1.log:15094–15095` `Stop Recognize Utterance Async 0`, `Recognize Utterance Asyncstopped!`. No `Sending Audio To LEX` line was found in dumped logs (NOT VERIFIED actual Lex audio send).
- **Azure TTS / proxy (`AzureClient`/`AzureProxyClient`)**: strings `.tts.speech.microsoft.com/cognitiveservices/v1`, `raw-16khz-16bit-mono-pcm`, `X-loona-token: `, `Ocp-Apim-Subscription-Key: `, SSML template `<speak version="1.0" ... xml:lang=...>`; logs `azure.proxy服务器 返回. cast time: 2013 ms` (`MII_app.1.log:20282`), `ssml.proxy 成功. received speech data.` (`:20284`), `语控模式开始播放Polly语音流` (`:20301`). Config `tts_voices_cfg_1` lists `voice_list` for 15 locales (en_US `en-US-AvaNeural`, zh_CN `zh-CN-XiaoshuangNeural`, etc.; VERIFIED-FILE).
- **Polly string**: string `Polly` (`0x1230185`), `m_polly_client start/over` (`0x1232a60–0x1232a78`, `0x123548e–0x12354ae`) and log `语控模式开始播放Polly语音流`; no `Polly` class symbol or AWS Polly endpoint string was found in `dynsym_all_demangled.txt`/`strings_rodata.txt` (implementation NOT VERIFIED).
- **App voice/chat handlers**: `TcpVoice::process_msg` decompiled (`0xeee8e0.c`): first int `2` -> switch mode `22000`, create/save `ResponseEvent 0x274e` and `InnerEvent 0x61bb7`, send `VOICE_MSG`; `TcpChatGpt::process_msg` decompiled (`0xef82c0.c`) handles subcommands 1/2/4/5 (see `01-ai-usage.md`).

## 4. Wake audio upload path (VERIFIED-CODE/LOG/STRING)

- Class `WakeupVoiceUpload` methods: `get_instance`, `upload_task`, `upload(int, CONTROLLER_MODE, WakeupSrc)`, `upload(tuple)`, `start`, `stop`, `request_upload` (VERIFIED-STRING).
- Strings near this class: `upload_task in`/`out`, `request_upload`, `request_upload m_allow_upload:{}`, `anchor`, `th1520`, `.ogg`, `/tmp/`, `/switch/hellollona` (`0x12500e0`), `json`.
- Dumped log sequence (`MII_app.log`):
  - line 1199 `WakeupVoiceUpload::start`; 1200 `stop`; 1202 `start done`; 1203 `upload_task in`.
  - line 1458 `request_upload`; line 1459 `post请求:https://euloona.keyirobot.cn:8001/switch/hellollona`; line 1460 `HttpsRequest::request curl_easy_perform begin`; line 1540 end/return; line 1542 `request_upload m_allow_upload:false`.
  - Same pattern repeats at lines 3863–3936, 5096–5169, 6604–6702, 14275–14284, 25420–25461, 26153–26250; all captured `m_allow_upload` lines show `false`.
  - `upload_task in/out` appears at lines 1203/14458, 3630, 4871, 6365, 14114, 24978/25362, 25777 (and older log).
- **Verified decompiled flow (`raw/decompiled/verified/wakeup_voice/functions/`):**
  - `0xf73cf0.c` `WakeupVoiceUpload::request_upload`: logs `request_upload`; calls `WorkDirUtils::get_mii_https_host_abi_cxx11_()`, appends path, constructs `HttpsMiiRequest`, calls `HttpsMiiRequest::post`; on false logs `request_upload `; on response parses JSON, indexes two nested fields, checks a boolean and stores it into byte at `this+1`; logs `request_upload m_allow_upload:{}` (lines 108–114, 291–383). The observed URL log line 1459 is `https://euloona.keyirobot.cn:8001/switch/hellollona`; exact JSON field names were not recovered from the decompiler output.
  - `0xf72c60.c` `WakeupVoiceUpload::upload(int, CONTROLLER_MODE, WakeupSrc)`: first checks byte at `this+1`; if zero returns 0 (lines 56–57); otherwise calls `ControllerBase::get_audio_chunks()` (line 59) and enqueues a tuple `(int, CONTROLLER_MODE, WakeupSrc, unique_ptr<vector<float>>)` into the concurrent queue (lines 191–459); returns 1. Separate overload `0xf733e0.c` enqueues a provided tuple similarly.
  - `0xf71620.c` `WakeupVoiceUpload::upload_task`: waits on semaphore/queue (`sem_wait` lines 221–226), dequeues tuple, builds filename under `/tmp/` using `settings::get_sn()` (with `/` replaced by `_`) and a tag string selected from `th1520`, `anchor`, or fallback `llm` (lines 640–737); calls `CodecUtils::pcm2opus` (line ~800) and then constructs `FileUpload(path, 3)` and calls `FileUpload::upload_file_chunk` (lines ~809–816); logs `upload_task in/out`.
  - Thus the captured `m_allow_upload:false` logs prevent enqueueing (`upload()` returns 0); no actual wake OGG upload was observed in captured logs. When allowed, decompiled code shows PCM->Opus OGG encoding and chunk upload through `FileUpload`.

## 5. NOT VERIFIED

- Which exact audio path (Whisper vs AzureSttClient vs Lex) handles a given voice mode; no single decompiled controller dispatch verified yet.
- Exact observed Whisper HTTP request/response in captured logs; decompiled code shows `openai::_detail::CategoryAudio::transcribe` with `file`/`model: whisper-1`/`temperature: 0.1` and `/tmp/audio.ogg` or `/tmp/audio.wav`; actual host/proxy selected at runtime by `setProxy`/`setToken`.
- Whether Lex sends audio in any observed mode; no `Sending Audio To LEX` log found.
- Exact JSON field names in the `/switch/hellollona` response and exact `FileUpload` base URL for wake OGG upload; not recovered/observed.
- Runtime use of local WAV recording paths; no log occurrences found.
- Whether any captured `m_allow_upload:true` case occurs in other firmware/region runs; not observed in this dump.
