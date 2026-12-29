# Loona Robot App API — Detailed Reference

**Artifacts reviewed**

- Android: `Loona_3.0.1_APKPure.xapk` — package `com.keyitech.loona`, version 3.0.1, versionCode 77
- iOS: `loona.ipa` — bundle `com.keyitech.loona`, version 3.0.0, build 26092202


**Evidence labels**

- **OBSERVED** — directly present in the shipped artifacts (constants, strings, bytecode structure, manifest, resources).
- **INFERRED** — interpretation from callers, names, or control flow; consistent but not dynamically verified.
- **UNKNOWN** — not established by static analysis.

---

## 1. Bottom Line

### 1.1 Debug target recommendation

**Use Android for debugging.** Android has:

- ~5,817 unobfuscated `com.keyitech.*` classes (mostly `com.keyitech.cutedogbot`) in DEX plus `com.mvvm.lib` support classes.
- Readable Java/Kotlin control flow for the robot transport, command assembly, cloud signing, provisioning, and settings.
- A readable Flutter AOT `libapp.so` with 173 `package:flutter_module/...` source URIs.
- `adb`/`logcat`, Frida, repackaging, exported activities, and a hidden debug menu.

The iOS build is 3.0.0 (older than Android 3.0.1), consists of a stripped arm64 Mach-O plus Flutter AOT, and is much less convenient without macOS/Xcode or a jailbroken/decrypted device. Use iOS only for parity checks.

**Android install caveat:** the XAPK is split. The base APK has no `lib/`; native libraries including `lib/armeabi-v7a/libapp.so` are in `config.armeabi_v7a.apk`.

### 1.2 Protocol in one paragraph

The app discovers Loona on the LAN through mDNS `_MII._tcp.` (TXT record `did` must equal `SHA-256(SN)`), or through UDP multicast `239.168.1.16:9688` using commands `888`/`889`. It then opens a **mutual-TLS TCP connection to port `9676`** (`9677` for first-time provisioning) and exchanges frames of the form:

```text
4-byte LE total length | 4-byte LE command | payload
```

After a command `2` heartbeat, command `1` authenticates the app to the robot with JSON (`id`, `guide`, `host`). On success, the app sends timezone, system language, system-info request, version request, and recharge-path request. Robot state is reported through commands `3` (battery short), `4` (mode int), `5`/`15` (OS info), `8` (version JSON), `100600` (settings system with subcommands), `404` (error), and game-specific events. Cloud calls are form POSTs whose `param` field contains a signed JSON object (`app_token` + `arg`); the MD5 signing secret is hardcoded in the APK.

---

## 2. Documentation Map

| File | Contents |
|---|---|
| [02-discovery-provisioning.md](02-discovery-provisioning.md) | Cloud region selection, mDNS `_MII._tcp.`, UDP multicast `888/889`, cached last IP, AP provisioning on port `9677`, command `7` Wi-Fi payload, cloud polling |
| [03-transport-framing.md](03-transport-framing.md) | mTLS/BKS setup, OkSocket options, exact frame encoding/decoding, heartbeat, queue priorities, connection states, timeouts |
| [04-auth-session.md](04-auth-session.md) | Command `1` auth JSON, `CertificationBean`, initialization sequence, mode/battery handling, connection-state UI behavior, error handling |
| [05-command-reference.md](05-command-reference.md) | Every `CommDataFactory` builder, command IDs, payload exact bytes, overloads, callers, raw-frame path |
| [06-system-settings-100600.md](06-system-settings-100600.md) | All `100600` subcommands (`1..20`), JSON schemas, robot system-info fields, settings viewmodels, response handlers |
| [07-games-modes-interactions.md](07-games-modes-interactions.md) | Game command table, native game viewmodels, Flutter game screens, guide modes, inner-world/AI/voice, face, multi-Loona, photo/record modes |
| [08-control-remote.md](08-control-remote.md) | `100900`/`102900` control subcommands, 7-int all-control payload, remote control over KVS WebRTC/Agora RTM, path-planning WebRTC |
| [09-cloud-api.md](09-cloud-api.md) | Cloud request signing, common `arg` fields, `SecureRequest`, response envelope, regional hosts, every robot endpoint with params/response, OTA cloud detail |
| [10-flutter-bridge.md](10-flutter-bridge.md) | Channel names/codecs, field↔string map, all 21 native Flutter listeners, raw binary frame bridge, native→Flutter payloads, JS bridge |
| [11-updates-ota.md](11-updates-ota.md) | Robot version (`8`) + update (`9`) flow, `RobotVersionInfoBean` fields, forced/full update logic, app update flow, remote update |
| [12-hidden-debug-security.md](12-hidden-debug-security.md) | Hidden `Debug` button/layout, `DebugActivity`, `DeBugAllActivity`, `photoDebug`, exported components, debug TCP tools, hardcoded secrets, network posture, local AndServer |
| [14-graphical-programming.md](14-graphical-programming.md) | `bac.zip` BlockPy editor, `graphical.py` generation, legacy `clicbot` samples, local AndServer delivery, `101200` upload flow, inferred robot execution |
| [15-robot-firmware-adb-lead.md](15-robot-firmware-adb-lead.md) | External/unverified lead on vendor ADB access, key-content comparison, and early-boot unbrick implications |
| [16-actions-and-career.md](16-actions-and-career.md) | Pre-defined action layers, career/growth path (4 stages), live 45-action library, 126 voice intents, mode/game action map, how to initiate |
| [18-hardware-capabilities.md](../system/01-hardware-capabilities.md) | Live hardware inventory: Horizon Hobot X3 SoC, 4× Cortex-A53, 2 GB RAM, 7.1 GiB eMMC, display, camera, BPU/VPU/JPU/ISP, Wi-Fi/BT, audio, battery/thermal, constraints |
| [appendix-a-command-constants.md](appendix-a-command-constants.md) | Every numeric constant from `CommDataFactory` |
| [appendix-b-cloud-endpoints.md](appendix-b-cloud-endpoints.md) | All 121 `ApiHelper` constants and method→URL mapping |
| [appendix-c-flutter-listeners.md](appendix-c-flutter-listeners.md) | Listener coverage table, `FlutterMessageChannelManager` field→channel-string map |
| [appendix-d-classes.md](appendix-d-classes.md) | Key class index and purpose |
| [appendix-e-voice-intents.md](appendix-e-voice-intents.md) | Bundled English voice-intent catalog (13 categories, 140 entries, 126 unique intents) |
| [appendix-f-action-list.md](appendix-f-action-list.md) | Live EU action library (`api/v1/Action/actionList`; 45 actions) |
| [appendix-g-career-os-keys.md](appendix-g-career-os-keys.md) | 43 career/growth task OS event keys |

---

## 3. Quick-Start: Normal LAN Session

| Step | What happens | Evidence |
|---:|---|---|
| 1 | App selects regional API host via `/api/v1/Appindex/getServerListV2`; persisted in MMKV | OBSERVED |
| 2 | App starts mDNS discovery for `_MII._tcp.` or UDP multicast `239.168.1.16:9688`; or tries cached `RobotInfoX.last_local_ip` | OBSERVED |
| 3 | mDNS result accepted only when `TXT.did == SHA-256(configured SN)`; service host/port used | OBSERVED |
| 4 | App opens mutual-TLS TCP (`app_socket.bks` client key, `server_socket.bks` trust store, password `123456`) to port `9676` (3 s cached path or 10 s discovery path) | OBSERVED |
| 5 | App sends command `1` JSON `{"id":"<userId>","guide":<finishGuide>,"host":"<cloud-host>"}` | OBSERVED |
| 6 | Robot answers command `1` JSON `{"res":true,"SN":"<sn>","model":"<model>"}` | OBSERVED |
| 7 | App sends `100600/11` (timezone), `100600/17` (`System_lang`), `100600/4` (GET_INFO), `8` (ASK_VERSION), `100600/20` (recharge paths) | OBSERVED |
| 8 | Heartbeat command `2` every 5 s; no response within 15 s causes disconnect | OBSERVED |
| 9 | Robot reports mode (`4`), battery (`3`), version (`8`), system info (`100600/4`), games (`100000+`), errors (`404`) | OBSERVED |
| 10 | App sends game/interaction commands from `CommDataFactory` or raw Flutter frames via `BinaryCodec` | OBSERVED |

---

## 4. Highest-Value Protocol Facts

- **Ports:** `9676` normal robot TCP/TLS; `9677` provisioning/hotspot; UDP multicast `9688`; local AndServer `23031` (observed `http://` URL; TLS wiring in `CoreService` appears stubbed/dead).
- **TLS:** mutual TLS using BKS keystores; password `123456`.
- **Framing:** `LE32(4 + payload_len) | LE32(command) | payload`; all ints and shorts little-endian.
- **Heartbeat:** 8-byte frame `04 00 00 00 02 00 00 00`.
- **Auth response JSON keys:** `res`, `SN` (uppercase), `model`.
- **Settings envelope:** command `100600` with 4-byte LE subcommand; subcommands `1,2,3,4,8,9,10,11,12,13,14,15,17,18,19,20` are known.
- **Cloud envelope:** form field `param` = `{"app_token":"<md5>","arg":"<json string>"}`; MD5 over `timestamp + secret + timestamp + arg`.
- **Hardcoded cloud signing secret:** `<REDACTED_APK_SIGNING_SECRET>`.
- **Flutter bridge:** `com.loona.MethodChannel`, `JSONMessageCodec`, `BinaryCodec`; Flutter can tunnel raw robot frames through `BinaryCodec`.
- **Hidden debug:** login layout has a `GONE` `Debug` button; `DebugActivity` can switch robot server with command `405` and toggle `photoDebug`; 24 activities are exported.

---

## 5. Source-of-Truth Files and Build-Specific Facts

| Fact | Value |
|---|---|
| Android package | `com.keyitech.loona` |
| Android version | 3.0.1 (77) |
| iOS bundle/version | `com.keyitech.loona`, 3.0.0 (26092202) |
| Flutter AOT snapshot hash | `97ff04a728735e6b6b098bdf983faaba` |
| `libapp.so` SHA-256 | `514785ecbbc110a4dd5884db3082bb512801f256be6227146c05aaba4c0ae033` |
| `libflutter.so` build ID | `c0a1a0fab68827722facc8717860dca17f305ad6` |
| App classes | 5,817 `com.keyitech.*` classes in `classes4.dex` |
| Native split | `config.armeabi_v7a.apk` (contains all `lib/` entries) |

---

## 6. How to Read the Command Docs

- `05-command-reference.md` is the exhaustive **builder** reference: every `send*` method in `CommDataFactory`, exact command ID and byte payload.
- `06-system-settings-100600.md` is the detailed **settings subcommand** reference and response JSON.
- `07-games-modes-interactions.md` maps gameplay/feature screens to command IDs and shows how responses are routed.
- `08-control-remote.md` covers the large `100900`/`102900` control families and remote WebRTC/Agora transport.
- `09-cloud-api.md` covers signing, auth headers, and every robot cloud endpoint; `appendix-b-cloud-endpoints.md` lists all 121 API paths.
- `10-flutter-bridge.md` and `appendix-c-flutter-listeners.md` cover the native↔Flutter protocol and every listener class.
- `14-graphical-programming.md` covers the BlockPy/Blockly editor, `graphical.py` generation, legacy bundled samples, and the `101200` program-upload/execution flow.
- `18-hardware-capabilities.md` documents the live robot hardware inventory (SoC, CPU, RAM, eMMC, display, camera, media/BPU accelerators, wireless, audio, power/thermal, and practical constraints).
- `16-actions-and-career.md` covers the career/growth path, live action library, voice intents, and every mode/game action entry point.

---

## 7. Companion Test Harness

A Python implementation of the discovery, TLS protocol client, graphical-program upload flow, mock robot, and session logging is in `../../loona_lab/README.md`. Live EU cloud query outputs are summarized in `../../cloud_samples/README.md`. Hardware capabilities are documented in [18-hardware-capabilities.md](../system/01-hardware-capabilities.md). Packaged pre-defined action/voice/career catalogs and send helpers are documented in [16-actions-and-career.md](16-actions-and-career.md) and `loona_lab/catalog.py`.

The complete robot host-system dump (2026-12-25, chunked download) is documented in [../system/README.md](../system/README.md): extracted files in `system/rootfs/`, complete archive `system/rootfs.complete.tar.gz`, chunk hashes/parts in `system/parts/`, and metadata snapshots in `system/meta/` (includes `/var/volatile` and `/media`).
