# 01 — Binary Overview

## 1. File and ELF identity

| Property | Value |
|---|---|
| Path | `/app/MII/1.5.22.MII/1.2.82.MII_app` |
| Size | 23,023,624 bytes (22 MiB) |
| SHA-256 | `be60d12bf0939a61b3ef6bbc51a7bd5c51eca30d40508c6f2322f0ca53a22675` |
| File type | ELF 64-bit LSB PIE, ARM aarch64, dynamically linked, stripped |
| Interpreter | `/lib/ld-linux-aarch64.so.1` |
| Entry point | `0xbea84c` (`_start`); `main` at `0x5f58a0` |
| Sections | `.text` `0x2b99b0` size `0xf56a74` (~15.4 MB); `.rodata` `0x1210440` size `0x13b8c8` (~1.2 MB); `.data.rel.ro` `0x15b0440`; `.data` `0x1604120`; `.bss` `0x1604760` |
| Hardening flags | PIE (`DYN`), `GNU_RELRO` present, `GNU_STACK` RW (non-executable stack); GNU_RELRO segment present; verify canary/BIND_NOW if needed |
| Dynamic symbols | 19,181 defined dynamic symbols; **14,307 defined FUNC dynsyms**; names are present in `.dynsym` even though file is marked stripped — C++ class/method names are available for RE |
| Analysis overview | `image_base 0x100000`, 31 segments, **19,571 procedures**, **27,954 defined strings** (`raw/inspect.json`); analysis profile disabled `GCC Exception Handlers`, `Decompiler Parameter ID`, `Call Convention ID` (see [10](10-raw-symbols-and-evidence.md)) |

Note: the file is marked stripped yet exports a very large dynamic symbol table, including many C++ class methods and factory registration symbols. This makes function identification much easier than a normal stripped binary.

## 2. Imported libraries (52 NEEDED)

From `readelf -d` / `../raw/needed_libs.txt`:

- **Network/crypto/HTTP:** `libssl.so.1.1`, `libcrypto.so.1.1`, `libevent_core-2.1.so.6`, `libevent_openssl-2.1.so.6`, `libevent_pthreads-2.1.so.6`, `libcurl.so.4`, `libuuid.so.1`, `libczmq.so.4`, `libzyre.so.2`
- **AWS/KVS/voice/cloud:** `libaws-cpp-sdk-core.so`, `libaws-cpp-sdk-lexv2-runtime.so`, `libaws-crt-cpp.so`, `libkvsWebrtcClient.so`, `libkvsWebrtcSignalingClient.so`, `libkvsCommonLws.so.1`, `libMicrosoft.CognitiveServices.Speech.core.so`, `libagora-rtc-sdk.so`, `libopus.so.0`, `libduilite-kewosi-x3m-1.54.1-4-20230525163308-Release.so`
- **Media/AI/robot libs (in `$ORIGIN/lib`):** `libvision_control.so`, `libtof_manager.so`, `libTof_algorithm.so`, `libopencv_world.so.3.4`, `libsqlite3.so.0`, `libNavigation_algorithm.so`, `libalgorithm_fastdds.so`, `libvivideyes.so`, `libIMUCorrection.so`, `libloona_game.so`, `libtransition_generator.so`, `libalgorithm_graphical.so`, `libhbmedia.so`, `libasound.so.2`, `libtinyalsa.so`, `libavformat.so.58`, `libavcodec.so.58`, `libavutil.so.56`, `libswscale.so.5`, `libswresample.so.3`, `libfreetype.so.6`, `libjack.so.0`, `libsamplerate.so.0`, `libyuv.so`
- **Other:** `libpthread.so.0`, `libpng16.so.16`, `libqrencode.so.4`, `libjpeg.so.62`, `libstdc++.so.6`, `libm.so.6`, `libgcc_s.so.1`, `libc.so.6`, `ld-linux-aarch64.so.1`

`RPATH` includes `$ORIGIN/lib`, `/workspace/embedded_software/MII_app/third_party/duilite_vad_lib`, `/workspace/embedded_software/MII_app/third_party/algorithm_lib/loona/external/lib`, `/workspace/.../nlopt`, `/usr/local/lib`.

## 3. Build/source path clues in `.rodata`

Only a few literal source paths remain (8 unique):
- `/workspace/embedded_software/MII_app/src/controllers/controller_feed.cpp`
- `controller_magic.cpp`, `controller_photo_share.cpp`, `controller_test.cpp`, `controller_tickle.cpp`
- `/workspace/embedded_software/MII_app/src/input_event/input_event_listern.cpp` (typo "listern" in source)
- `.../input_file_listern.cpp`
- `/workspace/embedded_software/MII_app/src/safe/fm1230.cpp`

Other build path fragments reference `x3m_bsp/yocto/x3m-build/...` (sqlitecpp, serial) and `/home/developer/work/repos/...`.

## 4. Symbol/factory registration overview

- **41 TCP command handlers** registered via `Factory<TCP_COMMAND, ProcessBase>::DynamicCreator<...>` (see [04-tcp-command-protocol.md](04-tcp-command-protocol.md)).
- **52 CONTROLLER_MODE handlers** registered via `Factory<CONTROLLER_MODE, ControllerBase>::DynamicCreator<...>` (see [02-architecture.md](02-architecture.md)).
- **5 ZYRE_COMMAND handlers**: `ZyreProcessComId` (10102), `ZyreProcessPeerOs` (10103), `ZyreProcessConfirmBind` (10104), `ZyreProcessRegisteInfo` (10107), `ZyreProcessUnregistrInfo` (10108).
- Numerous algorithm node factories (`ALG_CALLER_TYPE`) from `libalgorithm_graphical.so`/`MII_app` (e.g., approach/detect/follow/rotate/exploration nodes; not all in this binary).

Raw inventories: `../raw/tcp_command_creators.txt`, `../raw/controller_modes_sorted.txt`, `../raw/tcp_symbols.txt`, `../raw/dynsym_all_demangled.txt`, `../raw/strings_rodata.txt`.

## 5. Immediate observations

- Main binary is written in C++ (nlohmann::json, spdlog, libevent/OpenSSL, std::thread, moodycamel queues, SQLite wrappers).
- It embeds/handles many subsystems itself (networking, auth, upgrade, chat/TTS, LVGL UI widgets, game controllers) and links robot control/vision libs in `lib/`.
- **No separate config file** for most protocol logic: command IDs and many constants are compiled in; runtime config comes from `/app/MII/1.5.22.MII/...`, `/userdata/...`, `/etc/...`.
- Main `main()` at `0x5f58a0` initializes logging, AWS SDK, signals, ToF, LVGL display, KVS WebRTC, alarm clock, and many controllers/servers (full decompilation pending/in progress).
