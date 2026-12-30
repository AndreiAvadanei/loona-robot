# Stock Loona Reverse-Engineering Archive

This directory documents how the stock Loona pet robot (`Horizon Robotics X3M`, Linux `4.14.74`, firmware `1.0.72.MII.image` / app `1.5.22.MII` / `1.2.82.MII_app` / `material.db` `1.2.70.MII.material`) works under the hood — from hardware buses and eMMC partitions to the on-robot BPU models, navigation stack, OTA updater, cloud/privacy dataflows, and phone-to-robot mTLS protocol.

All documents here are sanitized technical notes derived from static analysis (decompilation, binary/symbol inspection, APK/IPA inspection) and protocol observation. **No vendor binaries, firmware images, decompiled C source, private keys, or personal device identifiers are included.**

> **Disclaimer:** Provided **"AS IS"** for educational, security research, and interoperability purposes on hardware you own. The authors accept no responsibility or liability for how this documentation is used.

---

## Verified Contracts (Used Directly by `loona-robot`)

Before diving into the raw stock-system surveys below, start with the three clean-room hardware and ABI specifications that `loona-hald` and `loona-perceptiond` implement:

| Specification | Scope |
|---|---|
| [`../HARDWARE_PROTOCOL.md`](../HARDWARE_PROTOCOL.md) | NXP LPC54113 SPI bus (14-byte chunks, `0x7E/0x7A/0x7C` stuffing, CRC-16/CCITT-FALSE, full `cmd_id` table), sysfs peripherals (CW2015 battery, GPIO27 touch, LED PWM, backlight), TH1520 UART `"IMIZ"` protocol + custom CRC-32, `.txt`/`.mp4` playback, and `HB_VOT` MIPI display pipeline. |
| [`../BEHAVIOR_ENGINE_SPEC.md`](../BEHAVIOR_ENGINE_SPEC.md) | Complete `material.db` state machine (`rsp_type`, `state_type`, `ignore`/`block`/`accumulate`, probability bucketing, 2-bit `alg_attr` diffing, `osg_os` timelines), `TransitionGenerator` waist ramps, sensor debounce filters, TH1520 two-stage KWS/DOA, and `loona-hald` Unix socket IPC. |
| [`../PERCEPTION_AND_NAV_SPEC.md`](../PERCEPTION_AND_NAV_SPEC.md) | Zero-cloud vendor `.so` ABI contract (`libvision_control.so`, `libNavigation_algorithm.so`, `libvivideyes.so`, `libalgorithm_fastdds.so`), `CLONE_NEWNET` ZMQ containment, `RTLD_DEEPBIND` linker invariants, and the complete 100-entry algorithm registry (`alg_id` `1..901`). |

---

## Stock System Reverse-Engineering Sections

| Section | Contents |
|---|---|
| **[`system/`](system/README.md)** | Hardware capabilities (Horizon X3M 4×A53, 2 GB RAM, dual BPU, BF2253L, VL53L5CX, 320×240 MIPI), eMMC storage layout, `/init.rc` boot chain, services & ports, config files (`distribute.json` XOR `0x65`), audio/JACK/camera media, `MII_python` graphical runtime, outbound cloud calls, local BPU model inventory/workflows/provenance, and autonomous behavior/voice routing. |
| **[`mii-app/`](mii-app/README.md)** | Deep binary reverse engineering of `/app/MII/1.5.22.MII/1.2.82.MII_app`: ELF & controller architecture, 41 TCP command handlers, binding/auth, graphical runtime (`127.0.0.1:9679`), OTA triggers, plus two dedicated multi-chapter audits:<br>• **[`mii-app/13-ai-dataflows/`](mii-app/13-ai-dataflows/00-index.md)** — verified privacy & cloud telemetry audit (every outbound endpoint, audio/video/picture upload path, wake-audio gate, LAN scan, and cloud dependency matrix).<br>• **[`mii-app/14-navigation/`](mii-app/14-navigation/00-index.md)** — complete stock navigation stack deep dive (`libNavigation_algorithm.so`, `libexploration.so`, VL53L5CX ToF, `Costmap_2d`, A*/Dijkstra, B-Spline/NLopt, MPC, path recording & visual relocalization). |
| **[`ota/`](ota/README.md)** | Firmware OTA architecture, `otaupdate` / `up_partition.sh` / `S9updatecheck.sh` flows, `hrut_otaserver` / `hrut_otastatus` / `veeprom` binary analysis, exact 15-partition GPT map (`mmcblk0p1..p15`, A/B vs `golden` flags), CDN `disk.img` structure, OTA security findings, and the [regional comparison & `1.5.27.MII` analysis](../FIRMWARE_REGIONS_AND_1.5.27.md). |
| **[`app-protocol/`](app-protocol/README.md)** | Phone app ↔ robot protocol from Android & iOS analysis: mDNS `_MII._tcp` & UDP `239.168.1.16:9688` discovery, SoftAP `192.168.14.1:9677` provisioning, mTLS (`app_socket.bks`/`server_socket.bks`) & little-endian wire framing on TCP `9676`, command `1` auth, exhaustive `CommDataFactory` command/settings/games/WebRTC reference, cloud API architecture, BlockPy `101200` graphical programming execution (basis for [`tools/bootstrap_ssh.py`](../../tools/bootstrap_ssh.py)), `adbd` TCP `5555` static analysis, and appendices A–G (command IDs, endpoints, voice intents, action list, career OS keys). |
