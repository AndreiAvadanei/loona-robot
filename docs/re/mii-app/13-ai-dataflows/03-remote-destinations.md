# 03 — What Is Sent Remotely and Where (Verified Only)

**Evidence labels:** `VERIFIED-STRING` = binary string/symbol/address in `raw/strings_rodata.txt` or `raw/dynsym_all_demangled.txt`; `VERIFIED-LOG` = line in dumped `system/rootfs/userdata/MII/log/MII_app*.log` (secret values redacted); `VERIFIED-CODE` = decompiled handler; `VERIFIED-LIVE` = prior live capture in `firmware/13-outbound-connections.md`; `NOT VERIFIED` = not established.

## 1. Configured hosts and destinations

- `/app/MII/1.5.22.MII/server_host` and `update_server_host`: `euloona.keyirobot.cn` (VERIFIED-FILE; firmware/01).
- Binary `.rodata` URLs (exact, `raw/verified_urls_paths.tsv`):
  - `https://loonaqrcode.keyirobot.cn/web/index/qrcode/wifi?` (`0x12276b0`)
  - `https://api.weatherapi.com` (`0x1230520`)
  - `https://factory.loonaai.com/loona/report` (`0x123c9f8`)
  - `https://joyinside.jd.com/auth/getToken` (`0x126e158`), `/auth/refreshToken` (`0x126e180`), `/device/register` (`0x126e1b0`), `/soulmate/chat/v1` (`0x126e1e0`)
  - `https://api.openai.com/v1/` (`0x126ea48`) and `https://api.openai.com/v1/chat/completions` (`0x1284048`)
  - `https://generativelanguage.googleapis.com/v1beta/models/` (`0x126ef98`)
  - `.tts.speech.microsoft.com/cognitiveservices/v1` (`0x1249968`; adjacent `https://` at `0x1249958`)
  - `http://192.168.1.99:8080` (`0x126dc78`, dev/local string)
  - `https://192.168.0.152:10088/api/v1/loona/hwstat` (`0x12825b8`, dev/local string)
  - `usloona.keyirobot.cn` (`0x1251f38`, compiled default host string); live config overrides with `euloona.keyirobot.cn`
  - host fragments: `amazonaws.com` (`0x121ca20`), `stun:stun.kinesisvideo.%s.%s:443` (`0x121ca30`), `:8701/loona/v2/kvsended` (`0x121b980`), `:8701/loona/v2/getremoteinfo` (`0x121d3f0`)
- Legacy/other hosts observed in dumped logs (not necessarily current): `bjloona.keyirobot.cn` (`loona/login`, `datapoint/loona`); `loonaotacdn.keyirobot.cn` OTA (see `firmware/13-outbound-connections.md`).

## 2. `euloona.keyirobot.cn` endpoints verified in dumped logs

Counts are occurrences of the exact URL in `MII_app.log` + `MII_app.1.log` (redacted secrets omitted):

| Port | Exact paths seen in logs (VERIFIED-LOG) | Observed caller/context |
|---:|---|---|
| 8001 | `/datapoint/loona` (697), `/ping` (385), `/check/loona` (34), `/loona/login` (26), `/aiJoyinside/key` (15), `/v2/key/gpt` (15), `/v2/key/microsoft` (15), `/datapoint/loonacount` (15), `/switch/hellollona` (14), `/tools/ip2region` (11), `/snapshot/need` (4), `/inference/stt` (25) | `DataTracking`, `WifiConnectMonitor`, `WakeupVoiceUpload`, `UploadImageManager`, `AzureSttClient`, login/key flows |
| 8500 | `/ping` (14); proxy target for `X-target` OpenAI chat/images | `WifiConnectMonitor`; `ChatAssist`/`StorytellingMachine`/`ImageAgent` use `Proxy https://euloona.keyirobot.cn:8500` |
| 10088 | `/api/v2/loona/wakeauth` (15) | wake/voice authorization POSTs |
| 443 | `/api/v1/novicetask/updnovicetask` (39), `/api/v1/robot/updssid` (18), `/api/v1/robotinfo/guideinfo` (15), `/api/v1/novicetask/updnovicetaskV2` (14), `/api/v1/robotinfo/ispaired` (14), `/api/v1/robotupdate/updtime` (2), `/api/v1/medal/unlockMedal` (2), `/api/v1/gptcrtimg/updgptimg` (2), `/api/v1/Loonavoicelog/voiceLog` (2), `/api/v1/user/binddata` (1), `/api/v1/videoverify/routelexjs` (1), `/api/v1/robot/robotSetVoiceLanguage` (1), `/api/v1/robotnps/updrobotnps` (1), `/api/v1/robotnps/updue` (1) | app/robot state, tasks, medals, voice log, image upload, NPS |
| 5050 | TCP persistent connection to `euloona.keyirobot.cn` (prior live capture; `BotClient` constructed with host and port 5050) | `firmware/13-outbound-connections.md`; no plaintext payload in logs; `BotClient::process_msg` decompiled handles cmd 2 wake string and cmd 4 heartbeat |
| 8701 | `:8701/loona/v2/getremoteinfo` (disassembly `0x121d3f0`, verified in `remoteControlCredentials::get_credentials_from_server` `0xd34c20.c` with `WorkDirUtils::get_https_host_abi_cxx11_` + path at `0xc34c40`/`0xc34c44`), `:8701/loona/v2/kvsended` (`0x121b980`) | no occurrences found in dumped `MII_app*.log`; effective URL = `get_https_host` + path |
| other strings | `/upload/check`, `/upload/slice`, `/upload/finish`; `/api/v1/Videoverify/cutests`; `/api/v1/fish/lockfish`; `/api/v1/robot/setvoicetimbre`; `/api/v2/loona/remotecontrol`; `/api/v1/videoverify/routelexjs`; `/ai/intent`, `/ai/faq`; `/loona/v2/...` | string evidence (`raw/verified_urls_paths.tsv`); `/upload/*` had zero occurrences in dumped logs; `/api/v2/loona/remotecontrol` zero occurrences in dumped logs; `/ai/intent`/`/ai/faq` zero log occurrences found |

Exact log examples:
- `MII_app.log:1753` `get请求:https://api.weatherapi.com/v1/current.json?q=auto:ip&key=<redacted>`; `:1834` `get请求:https://api.weatherapi.com/v1/forecast.json?key=<redacted>&q=51.882999,17.017000&lang=en`.
- `MII_app.log:1459` `post请求:https://euloona.keyirobot.cn:8001/switch/hellollona` preceded at line 1458 by `request_upload`; line 1542 `request_upload m_allow_upload:false`.
- `MII_app.log:1748–1749` `询问服务器是否上传. url:https://euloona.keyirobot.cn:8001/snapshot/need body:{"sn":"<redacted SN>"}`; line 1772 response `t_res:{"code":7,"data":{},"msg":"invalid character 'p' looking for beginning of value"}`.
- `MII_app.log:1246` POST `aiJoyinside/key`; line 1305 config result `active:false` and line 1306 `Joyinside 未激活`.

## 3. Other verified destinations and data observed

| Destination | Verified evidence | Data observed/associated |
|---|---|---|
| `api.weatherapi.com` | `VERIFIED-LOG` current by IP and forecast by lat/lon+`lang=en` (lines 1753, 1834); **VERIFIED-CODE** `ControllerVoice::weather_report` (`0xe0ceb0.c`) calls `WorkDirUtils::get_mii_https_host_abi_cxx11_`, `HttpsMiiRequest::post`, `HttpsRequest::get`, writes globals `g_city`/`g_lat`/`g_lon`, then `ChatGpt::ask_gpt` | IP-based location query; coordinates, language; hardcoded API key in URL (redacted) |
| `api.openai.com` | `VERIFIED-LOG` `X-target https://api.openai.com/v1/chat/completions` and `/v1/images/generations`, followed by `Proxy https://euloona.keyirobot.cn:8500` (`MII_app.1.log:25151–25152`, `20751–20752`) | Chat/completion prompt data (`model: gpt-5-mini`) and image generation prompt via proxy; no direct OpenAI socket observed (`firmware/13`) |
| `joyinside.jd.com` | string URLs; dumped log `POST joyinside.jd.com/device/register` (count 11 in URL list); config `active:false` | Device registration attempt; chat URL strings present; active chat not observed |
| `factory.loonaai.com` | string + one log occurrence `POST /loona/report` | factory/device report; exact body not captured in local dump |
| `euloona.keyirobot.cn/api/v1/robot/updssid` | `VERIFIED-LOG` line 1263 body: fields `is_update`, `last_local_ip`, `last_ssid`, `net_type`, `user_id` (values redacted) | IP, SSID, user id, network type |
| `euloona.keyirobot.cn:8500` key fetch | `VERIFIED-LOG` line 1448 logs server response written to `/userdata/MII/config/openaikey` containing `apikey`, `gptModel`, `organization`, `proxy` (API key redacted); `VERIFIED-CODE` `GeminiAgent::request_server_get_key` (`0x11dffe0.c`) uses `get_mii_https_host` + `/key/google` (disassembly `0x10e0064`/`0x10e0068`) and writes `/userdata/MII/config/googlekey`; `IntentAgent::get_url`/`AgentEmbedding::get_url` use `get_mii_https_host` + `/inference/intent` (`0x11ee9c0.c`) / `/inference/resolveintent` (`0x1210980.c`) | API key/model/org/proxy downloaded; Google key path and inference endpoints verified in code; `AgentBase::callback` sends `X-loona-token`, `X-total-version`, `Content-Type: application/json` |
| `/api/v1/gptcrtimg/updgptimg` | `VERIFIED-LOG` lines 20821, 20856, 21992, 22030; binary fields `gpt_aticle`, `gpt_img`, `gpt_uuid` | Generated-image upload with text/image fields |
| `/api/v1/Loonavoicelog/voiceLog` | `VERIFIED-LOG` `MII_app.1.log:28430`, `:107003` | Voice log upload; exact payload not printed in log |
| `/switch/hellollona` | `VERIFIED-LOG` 14 occurrences; `request_upload m_allow_upload:false` immediately after response; `VERIFIED-CODE` `WakeupVoiceUpload::request_upload` (`0xf73cf0.c`) calls `HttpsMiiRequest::post`, parses JSON boolean into byte at `this+1`, logs `m_allow_upload:{}`; `WakeupVoiceUpload::upload` (`0xf72c60.c` lines 56–59) returns 0 when that byte is zero; `upload_task` (`0xf71620.c`) encodes PCM->Opus and calls `FileUpload::upload_file_chunk` | Wake-upload permission request verified; `m_allow_upload` was `false` in all captured lines, so `upload()` returned before queueing; no actual wake-audio upload observed in logs. The decompiled nonzero path calls `ControllerBase::get_audio_chunks()`, enqueues the tuple, and `upload_task` encodes OGG and calls `FileUpload::upload_file_chunk`; this path was not triggered in captured logs. |
| `/ai/intent` | **VERIFIED-STRING** `0x126dd60`; **VERIFIED-CODE** `SimilarCalc::getEventFromServer` (`0x10bdcb0.c`) uses `get_mii_https_host` + `/ai/intent` (disassembly `0xfbdd1c`/`0xfbdd20`), POST via `HttpsMiiRequest`, calls `LexV2Client::app_order_voice_intent` | Voice intent server call; zero log occurrences found |
| `/ai/faq` | **VERIFIED-STRING** `0x126df58`; **VERIFIED-CODE** `SimilarCalc::getRagFromServer` (`0x10bf1e0.c`) uses `get_mii_https_host` + `/ai/faq` (disassembly `0xfbf240`/`0xfbf244`), POST via `HttpsMiiRequest` | RAG/FAQ server call; zero log occurrences found |
| `/loonaLog/whisper` | **VERIFIED-STRING** `0x12464d8`; **VERIFIED-CODE** `Whisper::get_upload_flag_from_server` (`0xf28670.c`) uses `WorkDirUtils::get_mii_https_host_abi_cxx11_` + `/loonaLog/whisper`, calls `HttpsMiiRequest::post`, parses JSON boolean into `this+0x2b0`; zero log occurrences found | Whisper-related server flag request; caller/meaning of stored bool not fully verified |
| `/api/v1/Videoverify/cutests` | **VERIFIED-STRING** `0x12147d8`; **VERIFIED-CODE** `kvsCredentialProvider::m_get_keys_from_server` (`0xd1a9c0.c`) uses `WorkDirUtils::get_https_host_abi_cxx11_` + `/api/v1/Videoverify/cutests` (disassembly `0xc1aa10`/`0xc1aa14`), `HttpsAppRequest` + `HttpsRequest::post`; parses KVS credential fields | KVS credential request; zero log occurrences found in dumped logs |
| `/snapshot/need` | `VERIFIED-LOG` 4 occurrences, body contains `sn`; response error code 7 in captured line; `VERIFIED-CODE` `ask_server_if_upload` (`0x1273f10.c`) posts JSON to host + `/snapshot/need`, parses nested boolean into `this+0x31`; `UploadImageManager::start_storage_image`/`stop_storage_and_upload` call it and gate `hook::chargeStationImageDumpHook`; `receive_image_path_cb` queues upload at 100 images; `upload_image` (`0x1272f00.c`) tars paths and calls `FileUpload(path,2)` | Request/permission flow verified in code/log; `start_storage_image` did not log and no `upload snapshot:{}` success/failure line observed; actual snapshot upload not observed in captured logs |
| `192.168.0.152:10088/api/v1/loona/hwstat` | `VERIFIED-STRING` only (`0x12825b8`) | dev/local hwstat URL string; no log occurrence found |
| `192.168.1.99:8080` | `VERIFIED-STRING` only (`0x126dc78`) | dev/local HTTP URL string; caller not decompiled |

## 4. Outbound transport / class evidence

- `NetManager::init()` creates `BotClient(host,5050)` (symbols and prior decomp summary) plus cloud clients; `BotClient::process_msg` decompiled (`0x11c3050.c`) handles command `2` with string comparison -> `onwakeup()` and command `4` -> `receive HEARTBEAT`; command 2 string body is read and compared via `std::string::compare`, but the compared literal was not mapped in the decompiled snippet.
- TLS/HTTPS client strings: `HttpsRequest::request`, `curl_easy_perform`, `HttpsRequest::mime`, `CURLOPT_SSL_VERIFYPEER` usage; `AzureProxyClient`/`AzureClient` strings show `X-loona-token` and `Ocp-Apim-Subscription-Key` headers and (per `raw/strings_rodata.txt`) `CURLOPT_SSL_VERIFYPEER, 0L` string.
- `FileUpload` class methods `FileUpload::FileUpload(std::string const&, int)`, `FileUpload::upload_file_chunk(int)` and strings `/upload/check`, `/upload/slice`, `/upload/finish`, `fileMd5`, `chunkTotal`, `fileName`, `chunkIndex`, `chunkMd5`, `chunkSize`, `chunkDataSize` (VERIFIED-STRING); **VERIFIED-CODE** (`0x109bca0.c`, `0x109cbc0.c`) stores `get_mii_https_host_abi_cxx11_()` base, opens file, computes MD5/chunk count, uses POST requests with `/upload/check`, `/upload/slice`, `/upload/finish` endpoint strings and `ThreadUtils`; no occurrences of `/upload/` in dumped logs.
- `UploadImageManager` class methods and strings `/tmp/images/`, `/snapshot/need`, `upload snapshot. sn`, `tar -zcf /tmp/`, `upload_image_cb` command strings (VERIFIED-STRING); log `upload_image_cb. start` and `rm /tmp/images/* res:256` observed (lines 1746–1748); **VERIFIED-CODE** in `raw/decompiled/verified/upload/functions/` integrates `hook::chargeStationImageDumpHook`, queues upload at 100 images, tars `/tmp/images/` paths and calls `FileUpload(path,2)`.
- `WakeupVoiceUpload` class methods and strings `.ogg`, `/tmp/`, `anchor`, `th1520`, `/switch/hellollona`, `request_upload m_allow_upload:{}` (VERIFIED-STRING); log `WakeupVoiceUpload::start/stop`, `upload_task in/out`, `request_upload` and `m_allow_upload:false` observed; decompiled functions in `raw/decompiled/verified/wakeup_voice/functions/` (see `04-audio.md` §4): `request_upload` posts `/switch/hellollona` via `HttpsMiiRequest::post` and stores parsed boolean at `this+1`; `upload()` gates on that byte; `upload_task` uses `CodecUtils::pcm2opus` and `FileUpload::upload_file_chunk`.

## 5. NOT VERIFIED

- Payload bodies of most TLS requests are not in logs; no decryption was performed. Only URLs, log messages, and explicitly logged JSON fields above are verified.
- Actual existence/contents of TCP 5050 traffic is encrypted; protocol beyond decompiled `BotClient::process_msg` cmd 2/4 is not verified.
- Whether `/switch/hellollona` ever returns allow-upload true in this device/region is not verified from captured logs (all captured lines showed false); decompiled nonzero path calls `ControllerBase::get_audio_chunks()`, enqueues the tuple, and `upload_task` encodes OGG and calls `FileUpload::upload_file_chunk` (not triggered in captured logs), but exact response JSON key names and FileUpload base URL were not recovered/observed.
- Whether `/snapshot/need` ever returns allow-upload true was not observed in captured logs (only error response code 7 captured); decompiled code uses `FileUpload` when permitted, but exact response JSON keys were not recovered.
- Exact runtime hostname for `/upload/*` and `GeminiAgent` external requests was not observed in logs; decompiled builders show host prefixes from `WorkDirUtils::get_mii_https_host_abi_cxx11_()` for `/key/google`, `/inference/intent`, `/inference/resolveintent`, and `WorkDirUtils::get_https_host_abi_cxx11_()` + `:8701/loona/v2/getremoteinfo` for remote credentials.

## 6. Persistent vs temporary connections (verified)

### Verified persistent outbound connection

- `NetManager::init()` constructs `BotClient(host, 5050)` (`mii_app_re/docs/02-architecture.md`, address `0xd94a4c`); host is read from `WorkDirUtils::get_host` (`server_host` live value: `euloona.keyirobot.cn`).
- Live `/proc/net/tcp` sampling on 2026-12-25 (`firmware/raw/live_outbound_sample.txt`) shows `<ROBOT_IP>:38910 -> 18.156.21.8:5050 ESTABLISHED` in **38/38 samples** over ~75 s, always owned by `MII_app` (PID 1929, inode 8323); recheck at 14:37:41 still `ESTABLISHED` in `firmware/13-outbound-connections.md`.
- Dumped `MII_app.log` shows `connect to remote wakeup-server success` (e.g., line 1897) followed by `heartbeat send over` (line 1900) and `receive HEARTBEAT` (line 1905); later `receive HEARTBEAT` lines occur at ~3-minute intervals (09:34:42, 09:37:42, 09:40:42; lines 9724, 11297, 13730). `heartbeat_thread_entry send cmd_heartbeat error` lines occur when the socket is not established (e.g., boot lines 58–118).
- `BotClient::process_msg` (`raw/decompiled/process_msg/functions/0x11c3050.c`) parses a 4-byte command:
  - command `4`: logs `receive HEARTBEAT`.
  - command `2`: converts remaining bytes to string, compares it, and calls `onwakeup()` on match.
  - other values: ignored by this function.
- `BotClient` symbols include `connect`, `manage_thread_entry`, `heartbeat`, `event_cb(bufferevent*, short, void*)`, `read_cb(bufferevent*, void*)`, `data_timeout(bool)`, `disconnected()`, `onconnected()`, `request_token`, `report_enable_wan_to_server`, `bot_stat_upload`. The binary imports libevent/OpenSSL symbols `bufferevent_socket_new`, `bufferevent_openssl_socket_new`, `bufferevent_setcb`, `bufferevent_set_timeouts`, `event_base_dispatch`, `event_new`. This is a raw TCP/bufferevent client, not a WebSocket client; exact TLS setup/reconnect timer inside `BotClient::connect`/`manage_thread_entry` was not decompiled in this pass.

### WebSocket / other session-based transports

- No `ws://`, `wss://`, `Sec-WebSocket`, `libwebsockets`, or `lws_` strings/symbols were found in `1.2.82.MII_app` `strings_rodata.txt`/`dynsym_all_demangled.txt`; `libwebsockets.so.19` is loaded in the live process map alongside `libkvsCommonLws.so.1` and `libkvsWebrtcSignalingClient.so` (prior live capture, `firmware/16-ai-calls-and-owners.md`).
- KVS signaling classes `signalingClientKvs`/`signalingClientLocal`/`signalingClientLocalAP` use `createSignalingClientSync`, `signalingClientConnectSync`, `signalingClientSendMessageSync`; `kvsVideoControl` and `agoraVideoControl` are created/reset by `ControllerWanConfig`/`ControllerLanConfig`/`ControllerAddPath` strings (`p_kvs_video_control.reset()`), and no `kvsVideoControl`/`agoraVideoControl`/remote-monitor log lines appeared in dumped logs. These are session/controller-scoped transports, not an observed always-on WebSocket.
- Temporary HTTP connections observed in `firmware/13-outbound-connections.md` include `euloona.keyirobot.cn:8001` (~12 s ESTABLISHED then FIN_WAIT2 and a new local port later), `:8500`, `:443`, `:10088`, `api.weatherapi.com:443`, and OTA CDN; these are not persistent associations in the sampled capture.

### Local persistent listeners (not outbound cloud connections)

- `MII_app` local listeners: TCP `9676` TLS app protocol, TCP `9677` AP provisioning server when AP mode active, TCP `9679` graphical server when graphical mode active; UDP `9688` `HelloService` multicast, UDP `10001` `BroadcastNetwork`; Zyre actor threads (`ZACTOR`) and `mdnsd` mDNS socket. These are LAN/local listeners or discovery sockets, verified in `mii_app_re/docs/03-ports-and-transports.md` and `firmware/02-services-and-ports.md`.
- Inbound remote-access listeners observed in the firmware audit: `adbd` TCP 5555/5037 (USB) and our added `sshd` on 2222; these are local management services, not cloud-initiated persistent channels.

**NOT VERIFIED:** exact TLS parameters, heartbeat/reconnect interval logic, and full payload protocol of `BotClient` TCP 5050 (requires decompiling `BotClient::connect`, `manage_thread_entry`, `heartbeat`, `request_token`, etc.); whether any KVS WebSocket is opened only during a remote-control session (not observed live); whether `libwebsockets` is used anywhere outside KVS/AWS libraries.
