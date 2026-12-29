# 04 — OTA State, EEPROM (`veeprom`), and Partitions

Evidence: `hrut_otaserver_fn_veeprom_{init,read,write}.json`, `hrut_otastatus_fn_main.json`, `hrut_updateflag_fn_main.json`, `hrut_resetreason_fn_main.json`, `hrut_count_fn_main.json`, `hrut_eeprom_fn_main.json`, `hrut_boardid_fn_main.json`; scripts `hrut_veeprom_layout.sh`, `S9updatecheck.sh`, `otaupdate`, `up_partition.sh`, `1mkfs.sh`, `update`, `read_oem.sh`, `write_oem.sh`.

## 1. `veeprom` partition layout (`hrut_veeprom_layout.sh`)

The layout script reads `/dev/mmcblk0p1` on `boot_mode=0` (NOR uses `/dev/mtd0`, NAND `/dev/ubi10_0`) and displays these offsets:

| Offset (dec) | Size | Field | Meaning / bits |
|---:|---:|---|---|
| 2 | 6 | MAC address | 6-byte hardware MAC |
| 8 | 1 | **update flag** (`upflag`) | bit3 `update_success`, bit2 `write_storage`, bit1 `first_try`, bit0 `app_success` (from script bit extraction) |
| 9 | 8 | **reset reason** | e.g. `normal`, `recovery`, `uboot`, `boot`, `system`, `all`; also script branches for `app`, `userdata` |
| 17 | 4 | IP address | 4 bytes, printed as decimal dotted values |
| 21 | 4 | IP mask | 4 bytes |
| 25 | 4 | IP gateway | 4 bytes |
| 29 | 8 | **update mode** (`upmode`) | string `AB` or `golden` |
| 37 (`0x25`) | 1 | **AB partition status** (`partstatus`; script labels "AB mode") | bitmask (see §3) |
| 38 (`0x26`) | 1 | **fail boot count** (`count`) | uint8; `hrut_count` reads/writes |
| 39 | 1 | quad SOM ID | 1 byte |
| 40 | 16 | peripheral PLL | 16-byte string |
| 56–219 | 164 | empty | reserved |
| 220 | 32 | DUID | 32 bytes hex |
| 132 (`0x84`) | 4 | Board ID (not shown in layout script, but written by `hrut_boardid` and `S9updatecheck`) | 4 bytes in veeprom |

The layout script itself contains the bit definitions for `upflag` (`update_success` bit3, `write_storage` bit2, `first_try` bit1, `app_success` bit0) and uses `hexdump` on the boot device; it is a read-only diagnostic.

### Storage resolution (`veeprom_init`)

- `boot_mode=1` (NAND): `/dev/ubi10_0`; if absent attaches MTD named `boot` via `/dev/ubi_ctrl` (`ioctl 0x40186f40`) with UBI number 10.
- `boot_mode=5` (NOR): `/dev/mtd<N>` where MTD name is `veeprom` (scans `/sys/class/mtd/*/name`).
- default/eMMC: opens `/dev/mmcblk0`, reads 128 GPT entries at file offset `0x400`, converts UTF-16 partition names via `convert_partname`, finds `veeprom`, opens `/dev/mmcblk0p<index+1>`.
- `veeprom_read/write` (`0x402cbc` / `0x402fa0`): NAND does whole 0x800-byte block read/write with UBI ioctl `0x40084f00`; NOR/eMMC do sector-granular (512-byte) read-modify-write, with NOR erase ioctl `0x40084d02` (`start=0, length=0x10000`) before writing; returns 0 or -1. `hrut_resetreason`/`hrut_count` call `veeprom_setsync(1)` before writes.

## 2. CLI semantics recovered from the binaries

| Command | Offset / operation | Details |
|---|---|---|
| `hrut_otastatus g upflag` | read 1 byte @8 | prints decimal; `s upflag <n>` parses via `strtol` (base 0), writes, read-back verifies |
| `hrut_otastatus g upmode` | read 8 bytes @0x1d | prints string; `s upmode AB|golden` only accepts those two, writes, verifies |
| `hrut_otastatus g partstatus` | read 1 byte @0x25 | prints decimal; `s partstatus <n>` parses, writes, verifies |
| `hrut_updateflag g` / `s <value>` | read/write 1 byte @8 | `parameter_check` allows characters `0x30..0x66`; uses `atoi`; writes and verifies |
| `hrut_resetreason` | read/write 8 bytes @9 | CLI accepts `normal`, `recovery`, `uboot`, `boot`, `system`, `all`; writes 8-byte string and verifies |
| `hrut_count` | read/write 1 byte @0x26 | no args prints count; one arg sets; `parameter_check` allows `0x30..0x66` then `atoi` |
| `hrut_eeprom d` | dump | `veeprom_dump` |
| `hrut_eeprom c` | clear/format | `veeprom_format` |
| `hrut_eeprom r <hex_addr> [size]` | raw read | reads sequential bytes from offset; prints `0xADDR: 0xNN` groups |
| `hrut_eeprom w <hex_addr> <byte>...` | raw write | writes hex-valued bytes sequentially at offset; prints `EEPROM Write Done !` |
| `hrut_boardid g/s/G/S/C/c` | board ID | `s <hex>` writes 4 bytes @0x84; `g` reads and syncs from `/sys/class/socinfo/board_id` if zero/mismatch; `c` zeros; `G/S/C` use bootinfo-specific paths (not allowed on flashes) |

## 3. Flag / status semantics

### `upflag` (offset 8)

From `hrut_veeprom_layout.sh` and `S9updatecheck.sh`:

| Bit | Mask | Name | Meaning |
|---:|---:|---|---|
| 0 | 0x01 | `app_success` | set (`|=1`) on non-app successful boot check |
| 1 | 0x02 | `first_try` | cleared (`&=0xd`) after app/userdata reset path |
| 2 | 0x04 | `write_storage` | checked for `resetreason=app`: if 1, treat as success and clear first_try; if 0, error |
| 3 | 0x08 | `update_success` | checked by `update_partstatus`; if 0 → rollback/result 2; if 1 → result 1 |
| 4–7 | — | — | not referenced in scripts |

Observed values / transitions in scripts:
- `13` (`0x0D`): normal/initialized/app-success value (`S9updatecheck` treats `upflag == 13` as normal boot and returns 0; `up_partition` sets `13` on app success or write failure; `S9updatecheck` `veeprom_init` sets 13).
- `10` (`0x0A`): set at start of `up_partition` write (`update_flag 10`).
- `14` (`0x0E`): set after successful non-app write before reboot (`update_flag 14`).
- `upflag != 13` in `otaupdate` `ota_init_status` triggers warning and writes `13` before flashing.
- Cached last update `info` shows `update flag 10 success !` then `update flag 14 success !`; `result` last line `1`; `S9updatecheck` on next boot would set/verify bit0/bit3 and clear/reset reason normal.

### `resetreason` (offset 9)

- Values accepted by `hrut_resetreason`: `normal`, `recovery`, `uboot`, `boot`, `system`, `all`.
- Scripts additionally branch on `app` and `userdata` (`S9updatecheck.sh:369-385`; `up_partition.sh` calls `hrut_resetreason` with `${partition%bak*}`); note potential inconsistency: the decompiled `hrut_resetreason` CLI rejects `app`/`userdata` as illegal. Either another writer sets these values or the app/userdata branches are legacy/unreachable with this binary; verify before relying on them.
- `update` writes `recovery` via `hrut_resetreason recovery` and also `write_oem.sh reset recovery`; `x3dispinit` reads OEM reset reason; `S9updatecheck` reads veeprom reset reason. Dual bookkeeping (OEM vs veeprom) can diverge if one write fails.
- `up_partition` sets reset reason to partition name before flashing; `S9updatecheck` sets `normal` after processing.

### `upmode` (offset 29)

- `AB` or `golden`; `otaupdate` requires one of these; `S9updatecheck` initializes EEPROM to `golden` if neither (via raw `hrut_eeprom w 0x1d ... "golden"`).
- Observed cached last update: `golden`.

### `partstatus` (offset 37 / `0x25`)

Scripts define bit index order `spl=0, uboot=1, boot=2, system=3, app=4, userdata=5` (`abstatus_to_number` in `otaupdate`/`S9updatecheck`/`up_partition`):

- `1mkfs.sh`: bit 4 (`(partstatus >> 4) & 1`) chooses `app_b` if 1 else `app`.
- `otaupdate`/`up_partition`: for partition `all` in AB, XOR `0x1E` (bits 1–4: uboot, boot, system, app) to toggle; for specific non-app/userdata partitions flip bit for that partition; app/userdata are not toggled by this path.
- `up_partition.update_partition_img` AB: computes `part_status = ((partstatus >> suffix) ^ 1)`; if result 0 and partition != app → writes `${partition}bak`; else writes target partition name. (`ubootbak` writes count=1024 at `seek=1024` into `mmcblk0p<uboot>`; `uboot` writes count=1024 at offset 0.)
- `S9updatecheck.update_partstatus`: if `update_success` bit3 == 0, toggles bit for resetreason (unless all/normal) and writes `upflag |= 0x8`, result 2; if success, result 1.

## 4. OEM partition fields (separate from veeprom)

`read_oem.sh` / `write_oem.sh` read/write an `oem` partition (base offset +1024 in the script; `dd bs=1 skip=$offset` where offset includes +1024):

| Field | Offset in script (+1024) | Size | Used by |
|---|---:|---:|---|
| SN | 0 | 30 | (comment: not used for Loona) |
| reset reason | 50 | 20 | `update` writes `recovery`; `x3dispinit` checks `recovery` |
| image path | 100 | 200 | `update` writes ZIP path; `x3dispinit` reads and passes to `otaupdate all` |
| LCD backlight | 300 | 10 | `appinit` / `x3dispinit` brightness |
| lang version | 310 | 10 | `set_lang_ver.sh` |

`update` writes both OEM (`write_oem.sh reset/image`) and veeprom (`hrut_resetreason recovery`); recovery boot path in `x3dispinit.sh` uses OEM fields; normal boot `S9updatecheck.sh` uses veeprom fields. Document both as OTA state.

## 5. Partition names referenced by scripts

Scripts reference these GPT partition labels (not a full GPT dump; names inferred from script lookups):

- `veeprom` — OTA state storage; found by GPT scan in `veeprom_init` (eMMC: `/dev/mmcblk0p1` per layout script; actual index found from GPT).
- `spl` (bit 0), `uboot` (bit 1), `boot` (bit 2), `system` (bit 3), `app` (bit 4), `userdata` (bit 5).
- A/B backup names: `uboot` + `ubootbak` (or `ubootbak` written into `mmcblk0p<uboot>` sector offset 1024), `boot_b`, `systembak`, `app_b`/`app_bak` (from `1mkfs` / `otaupdate` checks; exact label set may vary by image).
- `factory` (`1mkfs` mounts `/factory`), `recovery` (`otaupdate` checks magic `ANDROID!` in non-AB mode), `rootfs` (`S9updatecheck` recovery list includes `rootfs` in `recovery_system`), `vbmeta` (`up_partition` `all` loop includes `vbmeta`).
- `all` in scripts means package payload with all images/`update.sh`, not a partition.

### Modes summary

| Mode | Selection | Flashing behavior |
|---|---|---|
| `golden` | `upmode=golden`, `boot_mode` emmc/nor/nand | direct dd/flashcp; `all` golden writes whole disk `dd if=file of=/dev/mmcblk0 bs=512` then restores EEPROM via `hrut_eeprom w 0`; `S9updatecheck` golden recovery uses `commend` file + `up_partition.sh` when `upflag==13` |
| `AB` | `upmode=AB`, emmc only | requires `boot_b`; toggles `partstatus` bits / writes `*bak`; `S9updatecheck` recovery copies backup partition to active on failure; `otaupdate` requires recovery partition magic `ANDROID!` when not AB |
| `nor_flash` | `boot_mode=5` | `flashcp -A -v` to MTD; logs `/tmp/cache`; AB/most non-golden errors |
| `nand_flash` | `boot_mode=1` | UBI/veeprom path; `up_partition` branch handles NAND via boot mode checks; scripts not deeply tested in dump |

## 6. Cached state in dump (`/userdata/cache`)

- `commend`: `all//userdata/MII//1.5.22.MII_downloading//image/1.0.72.MII.image.zip` (format `<partition>/<image>`; parser in `S9updatecheck` uses `${name%%/*}` and `/${name#*/}`).
- `info`: golden mode; `verify_tmp/disk.img verify ok`; `verify_tmp/update.sh verify ok`; `signature.txt not exist` → `rsa verify signature failed !`; `ota update all`; `update flag 10` → `14`; `set_count 23`; `reboot ...`.
- `progress`: 5/10/15/20/30/90/95/100%.
- `result`: `0` then `1` (last success).
- `warning`: `[OTA_INFO]wait_before_query: 225 / estimate: 225 / msg: The update will take about 225 seconds![OFNI_ATO]`.
- `applog`: single space.
