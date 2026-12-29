# 06 — Graphical Programming Runtime (MII_app side)

Evidence: symbols for `TcpGraphic`, `ControllerGraphic`, `TcpGraphicCodeServer`, `TcpGraphicAcceptClient`, `GraphicEventCache`/`GraphicManualEventCache`, `GraphicSendScript`, `AlgorithmGraphical`; `.rodata` strings; disassembly of `ControllerGraphic` ctor (`0xce7810`, `0xce7c94`); Python source already analyzed under `/app/MII/1.5.22.MII/MII_python/`.

## 1. Components

| Component | Address / symbol | Role |
|---|---|---|
| `TcpGraphic` (command 101200) | `0xdf11c0` `process_msg`; `0xdf09c0`/`0xdf0c90` `send_to_app(TCPGRAPHICCOMMAND, ...)` | App-facing graphical programming command handler |
| `ControllerGraphic` (CONTROLLER_MODE 3000) | ctor `0xce7810`; methods `switch_to_mode`, `start_python_process`, `stop_python_process`, `python_check_entry`, `process_inner_event`, `process_response_event` | Starts/stops Python runner and manages graphical session state |
| `TcpGraphicCodeServer` | ctor `0xdb95c0`; ctor call `0xce7c94` with port `#0x25cf` (9679); `bind`, `accept_cb`, `stop_graphic`, `thread_start_init` | Plain TCP server; `bind()` at `0xdba0f0` zeroes `sin_addr`, so it binds **0.0.0.0:9679** while active (no TLS) |
| `TcpGraphicAcceptClient` | ctor `0xdc0330`; `parse_thread_entry` `0xdc10b0`; `send_thread_entry`; `init_algo_map` `0xdbdbc0`; `get_cur_status`; `send_message_to_client(json)` | Handles a local Python connection; parses commands and maps to algorithm/graphics |
| Event caches | `GraphicEventCache`, `GraphicManualEventCache` (symbols near `0x123e6a0`) | Event/state cache passed between app events and graphical client |
| `GraphicSendScript` | symbol near `0x123ee50` | Graphic send-script thread/object |
| `AlgorithmGraphical` | in `libalgorithm_graphical.so` + binary symbols (`AlgorithmGraphical::init/exit/detected`) | Algorithm backend for graphical commands |

## 2. Startup/run sequence (from strings/symbols; exact pseudocode pending)

`ControllerGraphic` methods/strings and disassembly (`start_python_process` at `0xce6fd0`) show:
- Creates `TcpGraphicCodeServer(9679)` in its constructor (`0xce7c94`).
- `start_python_process` calls `fork()`, redirects child output via `freopen` to `/tmp/MII_python_error.log`, obtains `WorkDirUtils::get_graphic_lib_path()`, and calls `execl` with `/usr/bin/python3` and `main.py` (strings at `0x122da50`–`0x122dbe8`: `/tmp/MII_python_error.log`, `main.py`, `python3`, `/usr/bin/python3`, `/tmp/graphic/`, `code/`, `Python crashed:`). `python_check_entry` monitors the process; `stop_python_process` stops it.
- Decompiled `TcpGraphic::process_msg` (`0xef11c0.c`): reads a 4-byte sub-command from payload: `1` → queues `ResponseEvent` `0x15f92`; `2` → queues `ResponseEvent` `0x1637a`; `3` → converts remaining payload to string, parses JSON and extracts a string field (URL), creates `InnerEvent` `0x61bad` with the bytes, saves to `EventQueue`; other values just return 1. This matches earlier live protocol analysis (`1` enter, `3` `{"url": ...}` sync/fetch bundle, `2` exit). `TcpGraphic::send_to_app(TCPGRAPHICCOMMAND, ...)` sends typed responses.
- `TcpGraphicAcceptClient` parses local Python JSON requests; strings show fields `command`, `type`, `switch`, `distance`, `angle`, `is_end`, `speed`, `wheel_type`, `path`; special/legacy keys `G_stand_1`, `NULL,`; `TcpGraphicAcceptClient::init_algo_map` initializes algorithm mapping.
- Local Python client `MII_python/net/tcp_client.py` sends `struct.pack("@I", len(json))` + JSON to `127.0.0.1:9679` and waits for response with matching `"command"`; methods in `module.py` map to `GRAPHIC_MODULE_TPYE` enum 1–38.

## 3. App-facing `TcpGraphic` (101200) known protocol details

From earlier live analysis (app ↔ robot):
- `101200` request payload includes subtype/command ID; subtypes observed:
  - `1` = enter graphical mode (robot returns status `0` on success)
  - `3` = sync/upload bundle URL `{"url": "http://<host>:<port>/..."}` (status `0` = success)
  - `2` = exit graphical mode
- App's local HTTP server (AndServer in test harness, phone port 23031) serves the generated `graphical.py` bundle; robot downloads/places under `/tmp/graphic/code/`.
- `TcpGraphic::process_msg` exact JSON/binary fields and status codes are in `../raw/decompiled/` once decompilation finishes.

## 4. Local 9679 API (MII_app side)

- Transport: TCP port 9679, **bound to 0.0.0.0** (`TcpGraphicCodeServer::bind` zeroes `sin_addr`), no TLS in `TcpGraphicCodeServer` (created via `TcpGraphicCodeServer`, not `TcpServerSocket`); prefixed JSON framing (4-byte length, native endian) from Python client. Python client connects to `127.0.0.1:9679`, but the listener is reachable from other hosts while active.
- Server is started with ControllerGraphic (mode 3000), stopped on leaving graphical mode; not listening in idle snapshot (live PoCs worked while graphical mode active).
- Request fields (local client side): `"command"` (enum 1–38), plus fields such as `type`, `switch`, `count`, `pos`, `angle`, `is_end`, `speed`, `dis`, `wheel_type`, `path`, `name`, `is_end`. `.rodata` near `TcpGraphicAcceptClient::parse_thread_entry` (`0x123eae0`–`0x123ed38`) confirms literal JSON keys `command`, `switch`, `type`, `distance`, `angle`, `is_end`, `speed`, `wheel_type`, `path`, plus strings `G_stand_1` and `NULL,`.
- Response: JSON with `"command"` and `"result"` (plus potentially error/status fields); `TcpGraphicAcceptClient::get_cur_status`, `send_message_to_client`, `GraphicEventCache`/`GraphicManualEventCache` handle state/event delivery.
- `TcpGraphicAcceptClient::init_algo_map()` (`0xdbdbc0`) constructs five `AlgorithmGraphical` instances in a map keyed by `AlgorithmGraphicalOptions` values 0-4 (disassembly stores keys 0,1,2,3,4 in the map); local commands select one of these algorithm contexts. Exact command-name/map table and option semantics from decompilation are pending.

## 5. Decompiled local 9679/parser details (`raw/decompiled/tcp_graphic/functions/`)

- `TcpGraphicAcceptClient::parse_thread_entry` (`0xec10b0.c`, 3,244 lines): switches on incoming JSON `command` with explicit cases `1`–`15` (`0x1`–`0xf`), `17`–`19` (`0x11`–`0x13`), and `21`–`38` (`0x15`–`0x26`); cases `16` and `20` are not explicit in the decompiled switch (may fall through/default or be handled elsewhere). It builds a JSON response and calls `send_message_to_client(...)`.
  - Cases `5`, `6`, `8` call `get_cur_status()` and set boolean results `status == 3`, `status == 4`, `status == 1` respectively.
  - Case `7` references the string `G_stand_1`.
  - Case `0x19` (25) calls `GraphicPlayTool::stop(...)` and `Wheel::graphic_algorithm_ctl(...)` after reading bounded integer fields (clamped 0–100) and a boolean `type==1`.
- `TcpGraphicAcceptClient::get_cur_status()` (`0xebefa0.c`): calls `SerialMessage::send_and_wait(..., 7, ...)`, requires >=14 response bytes, reads little-endian short at offsets `0x0c`/`0x0d`, maps `0→1`, `1→2→3` (`1` and `2` both →3), `3→4`; other values log `get status case fail!` and return 0.
- `TcpGraphicAcceptClient::init_algo_map()` (`0xebdbc0.c`): constructs five `AlgorithmGraphical` objects into the `m_algorithm_graphics` map for options `0..4`.
- `TcpGraphicCodeServer::bind()` (`0xeba0f0.c`): `socket(AF_INET, SOCK_STREAM, 0)`, port from object field +0x10 swapped to network order, `sin_addr` zero → **0.0.0.0**; logs `listener is {}` / `tcp bind error`.
- `TcpGraphic::send_to_app(cmd, uint/json)` (`0xef09c0.c`, `0xef0c90.c`): `number_2_uint8` encodes `TCPGRAPHICCOMMAND` and data (JSON `.dump()` for json overload), then `SendUtils::send2app(0x18b50 /*101200*/, bytes)`.
- `TcpGraphic::process_msg` (`0xef11c0.c`): subtype `1` → `ResponseEvent 0x15f92`; subtype `2` → `ResponseEvent 0x1637a`; subtype `3` → JSON string field extraction + `InnerEvent 0x61bad` with bytes; unknown returns 1.
