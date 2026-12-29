# 01 — OTA Architecture and Inventory

Source: local firmware dump `../system/rootfs/`; evidence under `evidence/`; copied scripts under `scripts/`.

## 1. Component inventory

| Path | Type | Size | SHA-256 (short) | Role / evidence |
|---|---|---:|---|---|
| `/usr/bin/otaupdate` | POSIX shell script | 21,700 | `e8b13c6c8a55…` | Top-level package validation and dispatch; line refs in `scripts/otaupdate` |
| `/usr/bin/up_partition.sh` | POSIX shell script | 15,458 | `fa83ce699c82…` | Low-level partition writer; executes package `update.sh` or `dd`s images; `scripts/up_partition.sh` |
| `/usr/bin/hbota_utility` | POSIX shell script | 907 | `5303c93681b4…` | FIFO `/tmp/otapipe` worker; kills `hbipc-utilsd` for non-app; runs `up_partition.sh`; sleeps 3/20s |
| `/usr/sbin/update` | POSIX shell script | 1,231 | `e7aa9dba680d…` | App/cloud-side `update` entry: validates ZIP, writes OEM reset/image fields, reboots |
| `/etc/rcS.d/S9updatecheck.sh` | POSIX shell script | 12,508 | `7047afda6e7c…` | Boot-time OTA state machine, rollback/recovery, log/progress files |
| `/etc/rc5.d/S46_otaserver.sh` | shell script, **mode 0644** | 37 | `5397a66e9a56…` | Boot hook (`/usr/bin/hrut_otaserver &`); non-executable in dump |
| `/etc/init.d/1mkfs.sh` | shell script | 3,679 | `a9ee2548851d…` | Checks `hrut_otastatus g partstatus` (bit 4) to mount `app` vs `app_b`; handles `/app/system_restore.ini` userdata format |
| `/etc/init.d/x3dispinit.sh` (and `/etc/rc5.d/S80dispinit.sh`) | shell script | 1,175 | `cb3c99d2b47f…` | Recovery boot branch: `disp_update &`, reads OEM image path, runs `otaupdate all $IMAGE &` |
| `/usr/bin/hrut_otaserver` | ELF aarch64, debug_info, not stripped | 52,944 | `3bb6ec585c17…` | Unauthenticated TCP 51000 file/command server; `hrut_otaserver_analyze.json`, `hrut_otaserver_fn_*.json` |
| `/usr/bin/hrut_otastatus` | ELF aarch64, debug_info | 43,112 | `2a2318566423…` | CLI get/set `upflag`/`upmode`/`partstatus`; evidence `hrut_otastatus_*` |
| `/usr/bin/hrut_updateflag` | ELF aarch64, debug_info | 38,728 | `5c780350c73d…` | CLI get/set update flag (offset 8); `hrut_updateflag_*` |
| `/usr/bin/hrut_resetreason` | ELF aarch64, debug_info | 38,760 | `c325f08b882e…` | CLI get/set reset reason (offset 9, 8 bytes); `hrut_resetreason_*` |
| `/usr/bin/hrut_count` | ELF aarch64, debug_info | 38,712 | `a2aa662769cb…` | CLI get/set boot failure counter (offset 0x26); `hrut_count_*` |
| `/usr/bin/hrut_eeprom` | ELF aarch64, debug_info | 38,792 | `5e108ce62f4e…` | Raw EEPROM dump/clear/read/write CLI (`d`,`c`,`r`,`w`); `hrut_eeprom_*` |
| `/usr/bin/hrut_boardid` | ELF aarch64, debug_info | 45,440 | `a41cea3fbaf3…` | Board ID veeprom/bootinfo CLI (`g`,`s`,`G`,`S`,`C`,`c`); `hrut_boardid_*` |
| `/usr/sbin/ota_show` | ELF aarch64 PIE, not stripped, LVGL/FFmpeg/media deps | 2,319,288 | `9aa13492c40c…` | OTA progress display UI; reads `/userdata/cache/{result,progress}`, language file; `ota_show_analyze.json`, `ota_show_fn_main.json` |
| `/usr/sbin/ota_show_log` | shell script | 547 | `c79f12178a76…` | Log append helper used by `update` and `ota_show` |
| `/usr/bin/hrut_otaextrainfo` | shell script | 425 | `4ec4034550c3…` | Prints `/tmp/cache/warning` or `/userdata/cache/warning` (optional strip markers) |
| `/usr/bin/hrut_checkinfo` / `hrut_checksuccess` / `hrut_checkprogress` | shell scripts | 391/382/397 | — | Return last `/tmp/cache` or `/userdata/cache` `info`/`result`/`progress` line; success exits 0/1/2 |
| `/usr/bin/hrut_ispota` | shell script | 3,206 | `cf45f08397a5…` | Separate GW5200 ISP update via I2C `api_cmd` (I2C addr 0x6d, `--version`, `--update isp.rom`) |
| `/usr/bin/hrut_veeprom_layout.sh` | shell script | 2,357 | — | Prints veeprom field offsets/sizes from `/dev/mmcblk0p1` (or MTD/UBI) |
| `/usr/sbin/restore_system` | shell script | 116 | `fb5edb0500e5…` | Touches `/app/system_restore.ini`, removes `/userdata/factory.ini`; next `1mkfs` formats userdata |
| `/usr/bin/hrut_cleanuserdata` | shell script | 1,045 | — | Deletes all `/userdata` entries except whitelist / OTA package path |

`hrut_otaextrainfo` is script; `hrut_ota*` other scripts include `hrut_check*` noted above. `hrut_resetreason`/`hrut_count`/`hrut_eeprom`/`hrut_boardid` are part of the same `veeprom.c` tool family with identical `veeprom_*` helpers (procedure lists).

## 2. Update lifecycle (as implemented in scripts)

```text
App/cloud or /usr/sbin/update with ZIP:
  /usr/sbin/update <something> <image.zip>
    - checks zip/unzip -l, free space on /userdata
    - hrut_resetreason recovery
    - write_oem.sh lcd / write_oem.sh reset recovery / write_oem.sh image <path>
    - sync; reboot
        │
        ▼
Recovery boot branch:
  x3dispinit.sh sees OEM resetreason=recovery
    - disp_update & (binary absent from dump)
    - backlight setup
    - IMAGE=$(read_oem.sh image)
    - otaupdate all $IMAGE &
        │
        ├─ otaupdate validates package, signature (non-fatal), GPT/version checks
        ├─ ota_img_write -> writes "/usr/bin/up_partition.sh <part> <image> <path>" to /tmp/otapipe
        ├─ hbota_utility reads FIFO, kills hbipc-utilsd (unless part=app), sleeps 3s, runs line
        └─ up_partition.sh moves verify_tmp -> tmpdir/tmpdir_all, sets flags/partstatus,
           executes package update.sh (if present) or dd-images, then sets upflag 14 / 13,
           sync, reboot (or app success path)
        │
        ▼
Next normal boot:
  /etc/rcS.d/S9updatecheck.sh (init service updatecheck)
    - initializes boardid/count/upmode/resetreason
    - check_otaflag or entry_recovery_mode (rollback via bak partitions or golden command)
```

The scripts also support direct manual `otaupdate <partition> <zip>` from shell (e.g., `otaupdate all /path/pkg.zip`), as recorded in the cached `commend`/`info` files from the last update.

## 3. Boot modes and update modes

`otaupdate`/`up_partition.sh`/`S9updatecheck.sh` read `/sys/class/socinfo/boot_mode`:

| Value | `ota_bootmode` | Notes |
|---:|---|---|
| 0 | `emmc` | Loona current target; OTA uses `/dev/mmcblk0*` and GPT |
| 1 | `nand_flash` | UBI path; `up_partition.sh` uses `/dev/ubi*`? (scripts branch) |
| 5 | `nor_flash` | MTD path; `up_partition.sh` uses `flashcp -A -v`; logs to `/tmp/cache` |
| 2 | `ap` | recognized in scripts |
| 3 | `uart` | recognized in scripts |

Update mode comes from `hrut_otastatus g upmode` (`upmode` field):
- **`AB`**: dual-slot mode; `otaupdate` requires `boot_b` partition; `up_partition.sh` enters/exits with `update_flag 10`/`14`, flips `partstatus` bits, writes `*bak` targets for `uboot`/`boot`/`system` depending on current status; `S9updatecheck` handles rollback/recovery.
- **`golden`**: single-slot/recovery-style mode; `up_partition.sh` writes directly; `otaupdate` logs `check update mode golden success`; on success `set_count 23`, `update_flag 14`; `S9updatecheck` recovery path runs `up_partition.sh` for `commend` when `update_flag == 13`.

Observed cached info from last update says `get ota_upmode golden`; `commend` contains `all//userdata/MII//1.5.22.MII_downloading//image/1.0.72.MII.image.zip`.

## 4. Current state in the dump (evidence of last known OTA)

- `/userdata/cache/commend`: `all//userdata/MII//1.5.22.MII_downloading//image/1.0.72.MII.image.zip`
- `/userdata/cache/info`: shows validation, `verify_tmp/disk.img verify ok`, `verify_tmp/update.sh verify ok`, **`warning: file signature.txt not exist`**, **`rsa verify signature failed !`**, then `update_img success`, `set_count 23`, `golden mode`, `reboot ...`.
- `/userdata/cache/progress`: `5,10,15,20,30,90,95,100%` entries; `/userdata/cache/result`: lines `0` then `1` (last success).
- `/userdata/MII/log/ota_show/ota_show.log`: previous update log showing `1.5.22.MII_downloading/image/1.0.72.MII.image.zip`, `ota_show` progress 5→100%, `set fake progress`, and an earlier `1.0.64.MII.image.zip`.
- `/userdata/MII/config/update_time`: text `Network request timeout / please restart` (stale UI/network status).
- Live snapshot (2026-12-25): no `hrut_otaserver` process and no TCP 51000 listener; `hbota_utility` running (PID 1488) as part of boot scripts; OTA server boot script is mode `0644` (not executable), consistent with it not being started by `/init.rc` as-is.

## 5. Services and file locations

| Location | Purpose |
|---|---|
| `/userdata/cache/` | OTA state/log dir on persistent userdata: `commend`, `info`, `progress`, `result`, `applog`, `warning`, `verify_tmp/`, `tmpdir/`, `tmpdir_all/`, `minirootfs/` |
| `/tmp/cache/` | Fallback OTA log dir (used when `/userdata` low/free or `nor_flash`); same filenames |
| `/tmp/otapipe` | FIFO between `otaupdate` and `hbota_utility`; line format `<script> <partition> <image> <upgrade_file_path>` |
| `/userdata/MII/log/ota_show/ota_show.log` | OTA UI/log helper output (rotates by deleting first 200 lines at 2 MB) |
| `/userdata/MII/*_downloading/image/*.zip` | App/cloud download staging path pattern seen in logs/cache |
| `/etc/pubkey.pem` | RSA public key used by `otaupdate` `openssl dgst -sha256 -verify` |
| `/etc/version` | Local image version compared with package `verify_tmp/version` |
| `/etc/rcS.d/S9updatecheck.sh` | Init service `updatecheck` (`init.rc` class `defaultip_ready`, console) |
| `/etc/rc5.d/S46_otaserver.sh` | Init service `otaserver` (`init.rc` class `popvol_ready`, oneshot) — non-executable file in dump |
| `/usr/sbin/ota_show` | LVGL progress UI; expects `/userdata/cache/{result,progress}`, `/app/MII/lasting_config/loona_language` |

## 6. Notes on scripts calling missing `disp_update`

`x3dispinit.sh` and `S80dispinit.sh` call `disp_update &` in recovery mode, and `ota_show` exists as a display process reading OTA progress; however **no `disp_update` binary/symlink exists anywhere in the dumped rootfs**. It may live in the initramfs/recovery image, be created at runtime, or be missing/broken in this dump. This is recorded as an open question in [06-open-questions-and-testing.md](06-open-questions-and-testing.md).
