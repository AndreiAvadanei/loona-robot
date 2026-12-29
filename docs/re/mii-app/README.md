# 1.2.82.MII_app — Reverse Engineering Documentation

Target: `/app/MII/1.5.22.MII/1.2.82.MII_app` (on robot) / `system/rootfs/app/MII/1.5.22.MII/1.2.82.MII_app` (local dump).
SHA-256: `be60d12bf0939a61b3ef6bbc51a7bd5c51eca30d40508c6f2322f0ca53a22675`.
Method: static decompilation, plus ELF/symbol/string inspection for cross-checks.

## Document map

| File | Topic |
|---|---|
| [01-binary-overview.md](01-binary-overview.md) | ELF metadata, hardening, dependencies, build paths, symbol counts, source clues |
| [02-architecture.md](02-architecture.md) | NetManager/Controller architecture, controller modes, threads, IPC/services, startup |
| [03-ports-and-transports.md](03-ports-and-transports.md) | TCP/UDP listeners, TLS/certs, framing, discovery/broadcast, unresolved library sockets |
| [04-tcp-command-protocol.md](04-tcp-command-protocol.md) | All 41 TCP command IDs/classes, request/response handling, per-command details |
| [05-auth-binding-and-network-config.md](05-auth-binding-and-network-config.md) | TcpAuth/TcpBindLoona/TcpClearBind, TcpDistributeNetwork, host/config commands |
| [06-graphical-runtime.md](06-graphical-runtime.md) | TcpGraphic (101200), ControllerGraphic, TcpGraphicCodeServer (9679), local JSON API |
| [07-upgrade-version-ota.md](07-upgrade-version-ota.md) | TcpUpgrade, query version, VersionManager, OTA/update paths |
| [08-chat-voice-cloud.md](08-chat-voice-cloud.md) | TcpChatGpt, TcpVoice, AWS Lex/KVS, Azure Speech, Whisper, OpenAI, Agora, tokens/API endpoints |
| [09-games-and-interaction-commands.md](09-games-and-interaction-commands.md) | Game/activity command handlers (100000–102500), voice/error/task/add-path utilities |
| [10-raw-symbols-and-evidence.md](10-raw-symbols-and-evidence.md) | Key addresses, raw evidence files |
| [11-security-observations-and-unknowns.md](11-security-observations-and-unknowns.md) | Security-relevant behavior, gaps, unverified items |
| [12-decompilation-summary.md](12-decompilation-summary.md) | Analysis profile, decompiled function sets, artifact locations, decompiler limitations |
| [13-ai-dataflows/00-index.md](13-ai-dataflows/00-index.md) | Split verified objective docs: AI usage, local models, remote destinations, audio, video, pictures, other data, LAN scanning (analysis only) |
| [14-navigation/00-index.md](14-navigation/00-index.md) | Navigation full review: ToF, costmap, A*/Dijkstra, B-spline/MPC, tasks, path recording/relocalization, API integration (analysis only) |

Raw evidence extracted during this pass is stored in `../raw/`: `inspect_artifact.json`, `inspect.json`, `inspect_timeout_330s.json` (first timed-out attempt; analysis profile diagnostics), `dynsym_all_demangled.txt`, `tcp_symbols.txt`, `tcp_command_creators.txt`, `controller_modes_sorted.txt`, `zyre_command_creators.txt`, `strings_rodata.txt`, `needed_libs.txt`, `api_paths.txt`, `tcp_handler_strings.txt`, `key_function_addresses.tsv`, `key_class_symbols.txt`, plus decompiled outputs under `decompiled/`.

## Key findings at a glance

- Binary is a 23 MB aarch64 PIE C++ app with **19,571 procedures**, **14,307 defined FUNC dynsyms**, 52 NEEDED libraries, and readable exported C++ method names despite being marked stripped.
- `NetManager::init()` creates the robot protocol server `TcpServerSocket(9676)`, the AP/provisioning server `TcpAPServer(9677)`, UDP multicast `HelloService` (`239.168.1.16:9688`, type 888/889), LAN `BroadcastNetwork` (UDP 10001), plus `BotClient(host,5050)`, `AwsClient`, `ChatGpt`, `AzureClient`, `Whisper`, and `ZyreServer`.
- `ControllerGraphic` creates `TcpGraphicCodeServer(9679)`; `TcpGraphicCodeServer::bind()` binds **0.0.0.0:9679** with no TLS. The app-facing `TcpGraphic` (101200) uses subcommands 1/2/3 (enter/exit/URL fetch) and queues events `0x15f92`, `0x1637a`, `0x61bad`.
- **41 TCP command IDs** are registered through `Factory<TCP_COMMAND, ProcessBase>` (1–13, 405–407, 100000–102900, 200000, 999999); all **41 `process_msg` handlers** (plus 5 Zyre handlers and 2 BotClient functions) were decompiled (`raw/decompiled/process_msg/functions/`).
- **Auth gating:** only command 1 (`TcpAuth`) is accepted before authentication; `start_auth_timer()` uses a 10,000 ms alarm. `TcpServerSocket::verify_callback` explicitly accepts X.509 errors 9/10 (`CERT_NOT_YET_VALID`/`CERT_HAS_EXPIRED`).
- `TcpUpgrade` triggers `VersionManager::check()` and switches to `ControllerUpgrade` (mode 10000); `TcpQueryVersion` returns version + pre-host + face-call config; `TcpBindLoona` calls `LoonaBindCfg::set_cfg`; `TcpDistributeNetwork` queues `InnerEvent 0x48` for `ControllerDistributeNetwork` (mode 14000).
- Cloud/AI integrations include AWS SDK Lex v2 runtime, KVS WebRTC, Agora RTC, Azure Speech (via `AzureProxyClient`, `X-loona-token` header, peer verify disabled for proxy), OpenAI GPT/Whisper (`gpt-5-mini`, `gpt-5.1`, `whisper-1`), Google Gemini endpoint, JD JoyInside, and WeatherAPI (hardcoded key).
- Live listeners `13579`, `24680`, `49152` are not created by the visible `NetManager::init` server constructors; likely third-party SDK sockets (KVS/Agora/AWS/other) — unresolved.
