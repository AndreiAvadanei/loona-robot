# OTA Reverse Engineering — Loona Firmware

Dedicated OTA analysis folder. Static analysis of the local firmware dump (`../system/rootfs/`) and direct reading of OTA shell scripts. No OTA was run on the live robot and no firmware/binaries were modified during this pass.

## TL;DR findings

1. **Update pipeline:** firmware OTA uses a ZIP package placed under `/userdata`, validated/flashed by shell tools (`update` → recovery → `otaupdate` → `up_partition.sh` via `hbota_utility` FIFO), with state stored in a dedicated `veeprom` GPT partition and OEM partition fields. Two modes exist: **`golden`** and **`AB`**.
2. **Signature verification is not enforced:** `otaupdate` requires `disk.img` and `update.sh` inside the ZIP, verifies files listed in `signature.txt` using `/etc/pubkey.pem`/SHA-256, but on failure only prints a warning and continues. The cached last update log explicitly says `warning: file signature.txt not exist` / `rsa verify signature failed !` and then flashes.
3. **Package `update.sh` runs as root:** `up_partition.sh` executes the package-provided `update.sh` with `part_id`, boot mode, and payload path. Combined with non-fatal signature verification, a crafted package can execute arbitrary code as root during OTA.
4. **Dangerous local service `hrut_otaserver`:** not running in the live snapshot, but if started it listens on **TCP 51000** with no authentication and supports `get <path>` (arbitrary file read), `put <path>` (arbitrary file write), `run <cmd>` (limited `popen` allow-list, but shell injection possible), and **any other command is `execvp`'d directly** (unauthenticated root RCE). Its boot hook `/etc/rc5.d/S46_otaserver.sh` is mode `0644` (non-executable), consistent with it not running in the live snapshot.
5. **State/flag tooling:** `hrut_otastatus`, `hrut_updateflag`, `hrut_resetreason`, `hrut_count`, `hrut_eeprom`, `hrut_boardid` read/write a `veeprom` partition found from GPT; offsets and flag bits were recovered from the binaries and match `hrut_veeprom_layout.sh`.
6. **OTA progress UI:** `/usr/sbin/ota_show` is an LVGL/framebuffer UI that reads `/userdata/cache/progress` and `/userdata/cache/result`, shows localized "Updating" progress, and uses `system()` to call `ota_show_log`; the scripts call `disp_update` (absent from the rootfs dump).
7. **OTA CDN package recovered:** local rev found `loonaotacdn.keyirobot.cn`; the unsigned public package `1.0.72.MII.image.zip` (193,303,826 bytes) was downloaded without the live robot and inspected. Its `disk.img` (812,371,968 bytes) contains GPT partitions 1–11 (veeprom, sbl, ddr, bl31, uboot, vbmeta, boot, recovery, system, bpu, logo) plus the first 1,024 zero bytes of `oem`; its system partition is 1.0.72. It has no `signature.txt`. See [07-ota-cdn-download-and-image.md](07-ota-cdn-download-and-image.md).

## Document map

| File | Contents |
|---|---|
| [01-ota-architecture-and-inventory.md](01-ota-architecture-and-inventory.md) | Components, boot/update lifecycle, modes, files, services, current cached state |
| [02-ota-package-and-update-flows.md](02-ota-package-and-update-flows.md) | Package format, signature/version/GPT checks, `otaupdate`/`up_partition.sh`/`S9updatecheck` flows, progress files |
| [03-ota-binary-analysis.md](03-ota-binary-analysis.md) | Evidence per OTA binary: functions, protocols, CLI behavior, evidence IDs |
| [04-ota-state-eeprom-partitions.md](04-ota-state-eeprom-partitions.md) | `veeprom` layout, `upflag` bits, modes, partition names, dual OEM/veeprom state |
| [05-ota-security-findings.md](05-ota-security-findings.md) | Security bugs/risks, exploitability, hardening notes |
| [06-open-questions-and-testing.md](06-open-questions-and-testing.md) | Unverified items, safe testing plan, next static-analysis targets |
| [07-ota-cdn-download-and-image.md](07-ota-cdn-download-and-image.md) | Local-rev OTA CDN endpoint, downloaded package, hashes, GPT/disk.img analysis, what is complete vs missing |
| [Regional firmware & `1.5.27.MII` analysis](../../FIRMWARE_REGIONS_AND_1.5.27.md) | Mainland China vs. EU/US/JP/AU OTA & GeoDNS CDN byte-for-byte comparison, regional `:8001` runtime differences, and `1.5.27.MII` vs. `1.5.22.MII` diff |

## Folder layout

- `scripts/` — read-only copies of OTA scripts/binaries for line references (originals under `../system/rootfs/`).
- `evidence/` — JSON evidence outputs (analysis, procedure/string searches, function pseudocode, `read-bytes`), OTA CDN HTTP/TLS evidence, and `INDEX.md`.
- `raw/` — extracted inventories, strings, last OTA cache files and `ota_show.log`.
- `downloads/` — downloaded `1.0.72.MII.image.zip` and extracted `disk.img`/`update.sh`/`warning.txt` from the public OTA CDN (see [07](07-ota-cdn-download-and-image.md)).
- `../system/rootfs/` — complete file-level firmware dump used as source.

## Safety warning

Do **not** start `hrut_otaserver` on a networked robot, and do **not** run `otaupdate`, `up_partition.sh`, `hrut_eeprom w`, `hrut_otastatus s`, `hrut_resetreason`, or `update` on the live robot without recovery media and explicit approval — they write raw block devices / EEPROM state and can brick or wipe userdata (`restore_system`, `hrut_cleanuserdata`). This analysis is static/local-only.
