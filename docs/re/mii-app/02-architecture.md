# 02 — Architecture, Controllers, and Networking Services

Evidence: dynamic symbols, `NetManager::init()` disassembly at `0xd94920–0xd94c50`, `Controller*` factory registrations, live process/thread snapshot (2026-12-25).

## 1. Core managers

`NetManager` (singleton/owned by app) creates the principal network clients/servers in `NetManager::init()`:

| Member (constructor order) | Evidence / address | Role |
|---|---|---|
| `TcpServerSocket(9676)` | `0xd9493c` → `bl TcpServerSocket::TcpServerSocket(int)` | Main robot TCP protocol server, port **9676** (TLS/mTLS) |
| `HelloService` | `0xd9496c` → `HelloService::HelloService()` | UDP multicast discovery (239.168.1.16, port 9688; 888/889 type) |
| `TcpAPServer(9677)` | `0xd94998` → `TcpAPServer::TcpAPServer(int)` | AP/provisioning mode TCP server, port **9677** (not listening in station mode live snapshot) |
| `WifiConnectMonitor` | `0xd949c8`; `start_wificheck_thread()` | Wi-Fi connectivity monitor |
| `BotClient(host, 5050)` | `0xd94a4c` (`mov w2,#0x13ba` = 5050), `WorkDirUtils::get_host` | Cloud/bot backend client to configured host on port 5050 |
| `AwsClient` | `0xd94aa4` | AWS SDK integration (Lex v2 runtime, etc.) |
| `ChatGpt` | `0xd94acc` | OpenAI GPT chat/whisper wrapper |
| `AzureClient` | `0xd94afc` | Azure Speech TTS/STT wrapper |
| `Whisper` | `0xd94b2c` | OpenAI Whisper STT client |
| `ZyreServer` | `0xd94b5c` | Zyre/CZMQ peer/LAN messaging server |

`ControllerManager` switches `CONTROLLER_MODE` controllers; 52 modes are registered (see §3). `WorkDirUtils` centralizes paths (host files, resources, config, logs, callbacks). `VersionManager`/`VersionNum` manage versions and OTA.

## 2. Live process/thread observations

At 2026-12-25 14:19 the `MII_app` process (PID 1929) had ~100+ threads (names partially custom):
- `RobotThreadPool` (multiple workers, e.g., PIDs 1015, 1017, 2090–2094, 29777–29782)
- `AwsEventLoop 1`, `AwsEventLoop 2` (AWS SDK)
- `SCTP iterator` (WebRTC/KVS or networking library)
- `ZACTOR` (CZMQ/Zyre actor threads)
- `thd-14000` (ControllerDistributeNetwork mode 14000), `thd-18000` (controller_charge_fg 18000), `thd-16000` (controller_sleep 16000), `thd-2` (ControllerFace 2), etc.
- Many unnamed threads display process comm `1.2.82.MII_app` (threads created with default name).

Live file descriptors showed sockets for listeners on 9676, 13579, 24680, 49152, UDP 9688/10001 and established connections; exact ownership of 13579/24680/49152 is not explained by `NetManager::init` (see [03-ports-and-transports.md](03-ports-and-transports.md)).

## 3. Registered controller modes (`CONTROLLER_MODE`)

From `Factory<CONTROLLER_MODE, ControllerBase>::DynamicCreator<...>` symbols (52):

| Mode | Controller | Mode | Controller |
|---:|---|---:|---|
| 1 | `ControllerGround` | 2 | `ControllerFace` |
| 4 | `ControllerVoice` | 6 | `ControllerDance` |
| 7 | `ControllerBullfight` | 8 | `ControllerHitHandGame` |
| 20 | `ControllerSticky` | 30 | `ControllerFaceToFace` |
| 31 | `ControllerPet` | 40 | `ControllerLowBattery` |
| 50 | `ControllerNovicePossess` | 51 | `ControllerNoviceBirth` |
| 52 | `ControllerNoviceListenName` | 53 | `ControllerNoviceTakePhoto` |
| 60 | `ControllerQuiet` | 70 | `ControllerLaserGame` |
| 80 | `ControllerAccompany` | 90 | `ControllerGuard` |
| 100 | `ControllerTest` | 200 | `ControllerChat` |
| 400 | `ControllerVoiceConfig` | 500 | `ControllerLangLearn` |
| 600 | `ControllerStorytelling` | 700 | `ControllerEarAbnormal` |
| 913 | `ControllerFeed` | 914 | `ControllerPhotoShare` |
| 915 | `ControllerTickle` | 916 | `ControllerMagic` |
| 917 | `ControllerSlingshot` | 921 | `ControllerTiger` |
| 922 | `ControllerMole` | 923 | `ControllerFishing` |
| 1000 | `ControllerLanConfig` | 2000 | `ControllerWanConfig` |
| 3000 | `ControllerGraphic` | 4000 | `controller_imu_calibration` |
| 5000 | `ControllerDirection` | 10000 | `ControllerUpgrade` |
| 11000 | `controller_restore` | 12000 | `ControllerRegeditFace` |
| 14000 | `ControllerDistributeNetwork` | 15000 | `controller_reset_wifi` |
| 16000 | `controller_sleep` | 17000 | `controller_wakeup` |
| 18000 | `controller_charge_fg` | 19000 | `ControllerAddPath` |
| 20000 | `controller_poweroff` | 22000 | `ControllerAPPOrder` |
| 60000 | `ControllerFactoryTest` | 93000 | `ControllerError` |

(Raw sorted list: `../raw/controller_modes_sorted.txt`.)

## 4. TCP command dispatch framework

- Each command ID maps to a `ProcessBase` subclass via `Factory<TCP_COMMAND, ProcessBase>::DynamicCreator<Class, (TCP_COMMAND)ID>`.
- Request path: `TcpServerSocket`/`TcpAPServer` accept TCP (TLS in `TcpServerSocket`/`TcpAPServer`; see §5) → `TcpAcceptClient`/`TcpAPClient` parse thread → dispatch `process_msg(TCP_COMMAND const&, iter begin, iter end)` → handler sends response via `SendUtils::send2app(...)` or `TcpServerSocket::send_message_to_client(...)`.
- Response/event types include `EVENT_RESPONSE_CODE`, plus per-handler structs (`DANCE_MESSAGE`, `VOICE_MSG`, etc.).
- `TcpFactory` (`999999`) handles factory test commands and FM1230 AES interactions; `TcpEventGenerator` (`200000`) emits synthetic events.

## 5. Transport/TLS pieces

- `TcpServerSocket` (port 9676) and `TcpAPServer` (port 9677) inherit/use `TcpServerBase` and create `TcpAcceptClient`/`TcpAPClient`; both perform TLS (`init_ssl`, `SSL_new`, `SSL_accept`, `SSL_CTX_new`, `SSL_CTX_load_verify_locations` / cert load) with client/server certificates.
- `TcpGraphicCodeServer` (port 9679) is a plain TCP server (`TcpServerBase`) created by `ControllerGraphic` for the Python runtime; `TcpGraphicAcceptClient` parses length-prefixed JSON-like requests.
- `HelloService` uses UDP multicast `239.168.1.16` and port `9688` (message type 888/889; reply 0x379=889).
- `BroadcastNetwork` binds UDP port `10001` (both wildcard and Wi-Fi IP seen live), broadcasts/receives LAN discovery data.
- `ZyreServer`/`ZyreClient` use libzyre/libczmq actor threads for peer/LAN messaging and handle `ZYRE_COMMAND` 10102/10103/10104/10107/10108.
- `BotClient` connects to configured host on port 5050 (TLS client; see cloud docs later).
