# 06 — Open Questions, Limits, and Safe Testing Plan

## 1. What is proven vs inferred

### Proven from local firmware + static analysis

- `hrut_otaserver` static behavior: TCP 51000, protocol, allow list, fallback `execvp`, arbitrary file read/write (function pseudocode + `read-bytes` constants).
- `hrut_otastatus`/`hrut_updateflag`/`hrut_resetreason`/`hrut_count`/`hrut_eeprom`/`hrut_boardid` CLI semantics and veeprom offsets (main/veeprom pseudocode; `hrut_veeprom_layout.sh` confirms layout).
- `veeprom` storage selection from GPT `veeprom` partition / NOR MTD / NAND UBI (`veeprom_init`).
- `otaupdate` signature failure is non-fatal in source; cached `info` proves it happened in the last real update; `update.sh` from package is executed by `up_partition.sh`.
- `ota_show` UI behavior (LVGL, progress/result polling, language file, `system()` logging) from `main`.
- Boot hooks and script flow (`S9updatecheck`, `x3dispinit`, `hbota_utility`, `up_partition`, `update`, `1mkfs`, `restore_system`, `hrut_cleanuserdata`, `hrut_ispota`).

### Not verified / unknown

1. **Actual OTA ZIP sample:** now obtained from public OTA CDN (`loonaotacdn.keyirobot.cn`) — see [07-ota-cdn-download-and-image.md](07-ota-cdn-download-and-image.md). It contains `disk.img`, `update.sh`, `warning.txt` and no `signature.txt`; `disk.img` covers GPT partitions 1–11 only. The `oem` field area (after the 1,024-byte padding included in `disk.img`) and raw p13–p15 remain missing from the OTA package.
2. **`update.sh` package script:** executed as root; obtained and inspected in [07](07-ota-cdn-download-and-image.md#5-what-the-packages-updatesh-does); it has no signature/hash check and rewrites `disk.img` to `/dev/mmcblk0`.
3. **`disp_update`:** referenced by `x3dispinit.sh`/`S80dispinit.sh`, absent in rootfs dump and live snapshot; likely in recovery/initramfs or broken; `ota_show` appears to be the OTA progress UI but no direct caller found in rootfs scripts. Not in OTA `disk.img` partition list as a standalone path (inside system rootfs still absent).
4. **`hrut_otaserver` live behavior:** not running in live snapshot; `S46_otaserver.sh` mode 0644; no port 51000 observed. Dynamic confirmation of init behavior and whether other code starts it was not performed.
5. **App-side OTA:** `MII_app` strings include `update_server_host` and `update ota`; its full cloud OTA protocol/command path was not reversed in this pass (large stripped binary). `docs/loona-api` has app protocol notes; combine later.
6. **Exact GPT partition table:** not extracted; partition labels/modes are inferred from scripts (`uboot`, `ubootbak`, `boot`, `boot_b`, `system`, `systembak`, `app`, `app_b`, `userdata`, `factory`, `recovery`, `rootfs`, `vbmeta`, `spl`, `veeprom`). Need `fdisk -l` or GPT dump from robot/recovery image for exact indices/sizes.
7. **Real current veeprom values:** cache/logs show last update mode `golden`, upflag transitions `10→14`, result `1`; current live veeprom not read (avoid writing raw EEPROM; reading with `hrut_otastatus g` would be read-only but not done in this static pass).
8. **`hrut_resetreason` vs app/userdata:** the decompiled CLI rejects `app`/`userdata`, while `S9updatecheck`/`up_partition` branch/call them; need dynamic/version check or inspect other writers.
9. **`/etc/pubkey.pem` provenance:** 451-byte RSA public key; fingerprint/subject not embedded; could verify against known vendor keys if available.
10. **`hrut_ispota` target:** GW5200 ISP update via I2C address `0x6d`; `/usr/bin/failsafefw.bin` exists in the dump (62,432 bytes, mode 0755), but actual hardware/usage was not tested.
11. **AB backup semantics:** script bit logic has special cases (`app` not suffixing, uboot sector 1024 backup copy); real partition behavior/update.sh expectations need lab verification.
12. **`ota_show` invocation and `ota_show_log` injection:** language-file `system()` content observed statically; actual writable paths/permissions on live robot not rechecked in this OTA pass.

## 2. Safe testing plan (future, with explicit approval)

Never run OTA/EEPROM writes on the live robot without recovery ability. Suggested lab-only sequence:

1. **Offline package inspection:** real `1.0.72` package is now in `ota-re/downloads/1.0.72.MII.image.zip` and extracted to `ota-re/downloads/1.0.72_extracted/`; use read-only inspection, never execute `update.sh` or dd `disk.img` to a real device. No live device writes performed.
2. **Isolated emulation:** if testing `hrut_otaserver`, run binary under QEMU user-mode/host or a disposable network namespace on a copy, never on the robot/LAN; verify protocol text commands and confirm `execvp`/`popen` behavior; then terminate.
3. **Read-only robot checks (if needed):** `hrut_otastatus g upflag/upmode/partstatus`, `hrut_resetreason`, `fdisk -l`, `cat /proc/net/tcp` (no writes). Avoid `s`/`w` commands and `hrut_otaserver` start.
4. **Lab OTA rig:** use a spare/recoverable robot or full eMMC backup; install test package signed/unsigned only in controlled recovery; verify flag transitions, rollback, `update.sh` logging, and recovery paths before any production-like test.
5. **Before any live update:** verify `/etc/pubkey.pem` signing chain, package source, and that recovery image/hardware watchdog works.

## 3. Next static analysis targets

- Extract/capture a real OTA ZIP if available from `/userdata/MII/*_downloading/` or vendor update server (authorized); inspect `update.sh`, `signature.txt`, `disk.img` layout, `version`, `gpt.conf`.
- If allowed, analyze `MII_app` OTA-related functions (search for `update_server_host`, `update ota`, version manager) to document cloud-triggered update path; requires a long decompilation session.
- Recover full GPT partition table from live robot/recovery image and map exact partition numbers/backup slots to `partstatus` bits and `up_partition` paths.
- Verify `disp_update` presence in recovery/initramfs; inspect `ota_show` callers there.
- Check `/usr/bin/failsafefw.bin` and `hrut_ispota` device path; document ISP OTA if relevant.
- Review `MII_app` or system code that writes `/userdata/cache/commend`/invokes `update` to confirm trust boundary and whether app/cloud supplies package path only or package itself.
