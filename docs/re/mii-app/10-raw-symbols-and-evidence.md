# 10 — Key Addresses, Raw Evidence, and Reproduction

## 1. Key function addresses (from `.dynsym`)

| Address | Symbol | Notes |
|---:|---|---|
| `0x5f58a0` | `main` | App entry; initializes logging, AWS SDK, signals, ToF, LVGL, KVS, alarm clock, etc. |
| `0xbea84c` | `_start` | ELF entry point |
| `0xd94920–0xd94c50` | `NetManager::init()` | Constructs TcpServerSocket(9676), HelloService, TcpAPServer(9677), WifiConnectMonitor, BotClient(host,5050), AwsClient, ChatGpt, AzureClient, Whisper, ZyreServer |
| `0xd94110–0xd941c0` | `VersionNum::get_*` | App/git version getters |
| `0xcb9280` | `ControllerUpgrade::ControllerUpgrade()` | Upgrade controller (mode 10000) |
| `0xce7810` | `ControllerGraphic::ControllerGraphic()` | Creates TcpGraphicCodeServer(9679) at `0xce7c94` |
| `0xce7c94` | port 9679 immediate | `TcpGraphicCodeServer(9679)` construction |
| `0xce8150` | `ControllerGraphic::python_check_entry()` | Python process monitor |
| `0xce6fd0` | `ControllerGraphic::start_python_process()` | Starts `/usr/bin/python3 main.py` |
| `0xce6c30` | `ControllerGraphic::stop_python_process()` | Stops Python |
| `0xdb44e0` | `TcpServerSocket::TcpServerSocket(int)` | Main protocol server (9676) |
| `0xdb95c0` | `TcpGraphicCodeServer::TcpGraphicCodeServer(int)` | Local 9679 server |
| `0xdba0f0` | `TcpGraphicCodeServer::bind()` | Bind/listen setup |
| `0xdba250` | `TcpGraphicCodeServer::accept_cb(int,short,void*)` | Accept loop |
| `0xdbc930` | `TcpGraphicAcceptClient::inner_init()` | Client init |
| `0xdbdbc0` | `TcpGraphicAcceptClient::init_algo_map()` | Algorithm/command map setup |
| `0xdc10b0` | `TcpGraphicAcceptClient::parse_thread_entry()` | Local JSON request parser/handler |
| `0xdc0330` | `TcpGraphicAcceptClient::TcpGraphicAcceptClient(...)` | Local client ctor |
| `0xdafa80` | `TcpAcceptClient::TcpAcceptClient(...)` | TLS app client ctor |
| `0xdb0d80` | `TcpAcceptClient::parse_thread_entry()` | App command parser |
| `0xdb1c00` | `TcpAcceptClient::init_ssl()` | TLS setup |
| `0xdb54c0` | `TcpServerSocket::verify_callback(int,x509_store_ctx_st*)` | TLS verify callback |
| `0xdd86c0` | `TcpAuth::TcpAuth()` | Auth handler ctor |
| `0xdd9f20` | `TcpAuth::auth(std::string const&)` | Auth logic |
| `0xdd8700` | `TcpAuth::bind(std::string const&)` | Bind logic |
| `0xdd9fb0` | `TcpAuth::process_msg(...)` | Command 1 handler |
| `0xddb9f0` | `TcpBattery::process_msg(...)` | Command 3 |
| `0xddbf40` | `TcpClearBind::process_msg(...)` | Command 6 |
| `0xde0400` | `TcpDistributeNetwork::process_msg(...)` | Command 7 |
| `0xde0cb0` | `TcpQueryVersion::process_msg(...)` | Command 8 |
| `0xde1f20` | `TcpUpgrade::process_msg(...)` | Command 9 |
| `0xdeeff0` | `TcpErrorLog::process_msg(...)` | Command 10 |
| `0xe01590` | `TcpBindLoona::process_msg(...)` | Command 13 |
| `0xdf4040` | `TcpChangeHost::process_msg(...)` | Command 405 |
| `0xdf53a0` | `TcpGetHost::process_msg(...)` | Command 406 |
| `0xe5b360` | `TcpTaskLine::process_msg(...)` | Command 407 |
| `0xdf11c0` | `TcpGraphic::process_msg(...)` | Command 101200 |
| `0xdf09c0`, `0xdf0c90` | `TcpGraphic::send_to_app(...)` | 101200 responses |
| `0xde1e60` | `TcpUpgrade::send_to_app(TCPUPGRADERES)` | Upgrade response |
| `0xdea040` | `TcpLanControl::process_msg(...)` | Command 100900 |
| `0xdee8e0` | `TcpVoice::process_msg(...)` | Command 101300 |
| `0xdf82c0` | `TcpChatGpt::process_msg(...)` | Command 101800 |
| `0xe05350` | `TcpAddPath::process_msg(...)` | Command 102900 |
| `0xde76f0` | `TcpFactory::process_msg(...)` | Command 999999 |
| `0xde5860` | `TcpEventGenerator::process_msg(...)` | Command 200000 |
| `0xe086c0` | `HelloService::HelloService()` | UDP multicast discovery |
| `0xe090e0` | `HelloService::udp_recv_cb(...)` | Discovery receive callback (type 888/889) |
| `0xe0aa00` | `BroadcastNetwork::start_broadcast_event()` | Binds UDP 10001 |
| `0xe0acc0` | `BroadcastNetwork::BroadcastNetwork()` | LAN broadcast service |

Full addresses: `../raw/tcp_symbols.txt`, `../raw/dynsym_all_demangled.txt`.

## 2. Raw evidence files produced

- `raw/inspect_artifact.json` — artifact inventory summary (SHA-256 verified).
- `raw/inspect.json` — overview of the binary. The analyzers `GCC Exception Handlers`, `Decompiler Parameter ID` and `Call Convention ID` were disabled to fit the analysis time. Diagnostic outputs of earlier attempts are kept as `inspect_timeout_330s.json` and `inspect_cancelled.json`.
- `raw/dynsym_raw.txt`, `raw/dynsym_defined_demangled.txt`, `raw/dynsym_all_demangled.txt` — ELF dynamic symbols (raw/demangled).
- `raw/tcp_symbols.txt` — TCP/server class symbols with addresses.
- `raw/tcp_command_creators.txt` — factory registration mapping command IDs → classes.
- `raw/controller_modes_sorted.txt` — controller modes → classes.
- `raw/zyre_command_creators.txt` — Zyre command registrations.
- `raw/strings_all.txt` — all strings from binary.
- `raw/strings_rodata.txt` — clean `.rodata` strings with addresses.
- `raw/tcp_handler_strings.txt` — rodata strings grouped by handler class.
- `raw/needed_libs.txt` — NEEDED libraries.
- `raw/api_paths.txt` — extracted app/cloud API routes.
- `raw/build_source_paths.txt` — embedded source/build paths.
- `raw/decompiled/` — pseudocode of key functions.
