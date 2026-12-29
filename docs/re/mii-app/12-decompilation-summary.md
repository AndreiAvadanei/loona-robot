# 12 — Decompilation Summary and Artifacts

## 1. Target and profile

- Target: `system/rootfs/app/MII/1.5.22.MII/1.2.82.MII_app` (SHA-256 `be60d12...`).
- Disabled analyzers: `GCC Exception Handlers`, `Decompiler Parameter ID`, `Call Convention ID`. A first attempt with them enabled timed out at 330 s; its output is `raw/inspect_timeout_330s.json`.
- Output: `raw/inspect.json` (overview: **19,571 procedures**, **27,954 defined strings**, image base `0x100000`, 31 segments).

## 2. Decompiled function sets

### A. All `process_msg` handlers

Result: **48 functions written** (`raw/decompiled/process_msg/functions/*.c`), covering:
- All 41 registered TCP command handlers (`TcpAuth` through `TcpFactory`),
- 5 Zyre command handlers (`ZyreProcessComId`, `ZyreProcessPeerOs`, `ZyreProcessConfirmBind`, `ZyreProcessRegisteInfo`, `ZyreProcessUnregistrInfo`),
- `BotClient::process_msg` and `BotClient::process_msg_entry`.

The journal (`decompile-journal.jsonl`) records address/name/range/sha256/status per function. Addresses in this output are offset by `+0x100000` from the ELF `.dynsym` virtual addresses (image base), e.g. `TcpAuth::process_msg` is `0xdd9fb0` in ELF and `0xed9fb0` in the decompiled output.

### B. TcpGraphic family

A second pass targets `TcpGraphic`, `TcpGraphicCodeServer`, `TcpGraphicAcceptClient` functions; it completed with **50 functions written** to `raw/decompiled/tcp_graphic/functions/`, including `TcpGraphicAcceptClient::parse_thread_entry` (`0xec10b0.c`), `get_cur_status`, `init_algo_map`, `TcpGraphicCodeServer::bind`, `accept_cb`, `TcpGraphic::process_msg`/`send_to_app`. See `raw/decompiled/tcp_graphic/decompile-journal.jsonl`.

## 3. Decompiler limitations observed

- `Call Convention ID` was disabled to fit analysis time; the pseudocode sometimes shows `/* WARNING: Unknown calling convention */` and mis-typed register/parameter usage (`in_x3`, `param_1`/`param_2`/`param_3` shifts). Treat raw pseudocode as semantic hints; cross-check addresses/strings/symbols.
- `GCC Exception Handlers` disabled → C++ exception cleanup paths are not annotated and pseudocode is verbose for functions using nlohmann::json/fmt/spdlog.
- txt output is pseudocode, not original source; non-contiguous function bodies are recorded in headers/journal.
- `Decopmiler Switch Analysis` and other analyzers still ran; `Stack Variable Analyzer`/`Constant Propagation` accounted for most analysis time.
- Larger third-party library code (AWS SDK, Agora, KVS WebRTC, LVGL, OpenCV, FastDDS, etc.) was not decompiled; focus was the proprietary `MII_app` handlers/controllers.

## 4. Where to find decompiled evidence

- `raw/decompiled/process_msg/functions/` — 48 pseudocode files.
- `raw/decompiled/process_msg/decompile-journal.jsonl` — manifest/hashes/ranges.
- `raw/decompiled_process_msg_index.md` — Markdown table of all 48 decompiled functions (address, name, status, ranges, file).
- `raw/decompiled/tcp_graphic/` — 50 TcpGraphic family functions + `decompile-journal.jsonl`.
- `raw/decompile_all_process_msg.json`, `raw/decompile_all_process_msg.err` — CLI result.
