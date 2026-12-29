# 03 — Ports and Transports

## 1. Listeners opened by MII_app itself

Evidence: `NetManager::init()` disassembly, `ControllerGraphic` constructor disassembly (`0xce7c94`), live `/proc/net/{tcp,udp}` and `netstat`.

| Protocol | Port | Owner/class | Evidence | Notes |
|---|---:|---|---|---|
| TCP | **9676** | `TcpServerSocket` via `NetManager::init()` (`0xd9493c`) | disassembly + live listener | Main robot protocol; TLS/mTLS (`TcpAcceptClient::init_ssl`, `SSL_accept`, `SSL_CTX_new`), auth timer (`TcpAcceptClient::start_auth_timer`) |
| TCP | **9677** | `TcpAPServer` via `NetManager::init()` (`0xd94998`) | disassembly; not listening live | AP/provisioning mode server (used when Wi-Fi AP `MibaoHot` is active; live robot is station mode) |
| TCP | **9679** | `TcpGraphicCodeServer` via `ControllerGraphic::ControllerGraphic()` (`0xce7c94`) | disassembly (`TcpGraphicCodeServer::bind` at `0xdba0f0` sets `sin_addr=0`, so **0.0.0.0:9679**), Python source | Plain TCP graphical bridge, **no TLS**, binds all interfaces while graphical mode is active; accepts Python runtime connections; length-prefixed JSON protocol. Idle live snapshot had no 9679 listener. |
| UDP | **9688** | `HelloService` | `HelloService::thread_entry` (`movk w3,#0xd825` = htons(9688)) | Multicast 239.168.1.16; request type 888, reply type 889; discovery/hello protocol |
| UDP | **10001** (bind `0.0.0.0` and Wi-Fi IP) | `BroadcastNetwork` | `BroadcastNetwork::start_broadcast_event` (`0x1127` htons = 10001) | LAN broadcast/receive service; live sockets on 0.0.0.0:10001 and <ROBOT_IP>:10001 |

## 2. Live listeners not attributed to a MII_app server class

Live snapshot 2026-12-25 showed MII_app also bound:
- TCP `0.0.0.0:13579`
- TCP `0.0.0.0:24680`
- TCP `<ROBOT_IP>:49152`

These are **not** created by `NetManager::init()`'s visible server constructors (`9676`, `9677`), nor by `ControllerGraphic` (`9679`). They most likely come from linked third-party libraries (candidates include KVS WebRTC, Agora RTC SDK, AWS CRT, or Zyre/other SDKs) or code not yet decompiled. Live FD mapping showed socket inodes 6810/6811/34555 for these listeners; thread names include `SCTP iterator`, `AwsEventLoop`, `ZACTOR` (libczmq/zyre). **Unverified.**

Other live MII_app sockets included UDP `9688` and `10001`; established TCP connections to remote hosts (e.g., AWS/cloud endpoints) and loopback connections.

## 3. Listener startup and lifecycle

- `NetManager::init` constructs the server/client objects (and replaces previous instances). Actual `start_thread()`/`bind()` calls are triggered elsewhere in app startup/controller transitions; `TcpServerBase::bind`, `TcpServerBase::thread_entry`, `TcpServerSocket::accept_cb`, `TcpGraphicCodeServer::bind`, `TcpGraphicCodeServer::accept_cb` contain the listen/accept loops.
- `TcpServerSocket` supports one active client (`new_client_set`, `new_client_unset`, `get_client_addr`, `is_connected_client`, `disconnet_client`), with per-client send/parse threads and a client mutex.
- `TcpGraphicCodeServer` tracks multiple accepted clients (`accept_cb`, `TcpGraphicAcceptClient`), forwarding events/commands between Python clients and algorithm/event caches.
- Port 9679 listener is created with `ControllerGraphic` (mode 3000) and can be stopped/restarted by `TcpGraphicCodeServer::stop_graphic()`/`stop_thread()`; idle live snapshot did not show 9679 when graphical mode was not active, but graphical PoCs worked when active.

## 4. TCP framing on the app protocol (9676/9677)

From earlier live protocol analysis and source-level strings/symbols:
- Frame header: `LE32(4 + payload_len)` followed by `LE32(command)` and payload (outer command wrappers; e.g., heartbeat payload is 4 bytes command=2).
- Handlers receive a `TCP_COMMAND` object plus begin/end iterators into the payload buffer and return via `SendUtils::send2app`.
- TLS: `TcpServerSocket::init_ssl`, `verify_callback`, `SSL_CTX_new`, `SSL_new`, `SSL_accept`; cert/key files referenced in `.rodata`: `/mii_key.pem`, `/mii_pubkey.pem`, `/mii_cert.der`, `/intermediate_cert.der`, `/root_cert.der`; also `../cert/cert.pem` for KVS credential provider. Exact cert loading paths are being confirmed from decompilation (see [04-tcp-command-protocol.md](04-tcp-command-protocol.md) and the decompiled outputs).
- Auth timer (disassembly `0xdaf840`): `start_auth_timer()` arms `AlarmClock` for **10,000 ms**; `auth_cb()` handles expiry. `filter_msg_read` (`0xdaf800`) allows only command 1 (`TcpAuth`) when the authenticated flag is false and allows all commands after authentication; `filter_msg_send` returns the auth flag.
- TLS verify callback caveat (`TcpServerSocket::verify_callback` at `0xdb54c0`): when OpenSSL preverify fails, it explicitly returns success (1) for error codes 9 and 10 (`X509_V_ERR_CERT_NOT_YET_VALID` / `X509_V_ERR_CERT_HAS_EXPIRED`), i.e. it accepts expired/not-yet-valid certificates; other errors log and fail.

## 5. Discovery protocols

- **HelloService (UDP multicast 239.168.1.16:9688)**: `HelloService::udp_recv_cb` handles discovery requests; strings show `HelloService t_did:`, `HelloService replyMessage type:`, `889` (0x379) reply type; app side sends 888 and robot replies 889.
- **BroadcastNetwork (UDP 10001)**: `BroadcastNetwork::start_broadcast_event`, `receive_callback`, `broadcast_callback`, `send_broadcast_msg`, logs `Broadcast BroadcastNetwork service started`, `online`; likely LAN online/presence broadcast.
- **Zyre/CZMQ**: `ZyreServer`/`ZyreClient` actor threads (`ZACTOR`), `LoonaBindCfg::Info` topic, commands 10102/10103/10104/10107/10108; multi-robot LAN messaging/binding.
