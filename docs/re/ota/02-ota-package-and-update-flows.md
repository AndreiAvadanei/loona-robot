# 02 — OTA Package Format and Update Flows

Line numbers refer to copies under `scripts/` (identical to originals under `../system/rootfs/`).

## 1. Package format (inferred from validators)

`otaupdate` requires a `.zip` file (suffix check at `scripts/otaupdate:232-244`). The ZIP must contain at least:

| Member | Requirement | Checked/used by |
|---|---|---|
| `disk.img` | **required** file in package | `otaupdate:727-736` (missing → error, result 2, exit 1) |
| `update.sh` | **required** file in package (unless `all_in_one` fallback; still required by signature verifier) | `otaupdate:738-746`, `up_partition.sh:342-419` |
| `signature.txt` | optional in practice; line format `...=<hex...> (<filename>)` | `otaupdate:748-781`; **absence only warning** |
| `warning.txt` | optional message/ETA shown to UI | `otaupdate:794-805`; cached as `/userdata/cache/warning` |
| `version` | optional version string | `otaupdate:672-714` |
| `gpt.conf` | optional partition table check file (`name:start:end:`) | `otaupdate:627-670` |
| `update.sh`, partition `.img` files (`uboot.img`, `vbmeta.img`, `boot.img`, `system.img`, `app.img`, `all.img`, or `*.img` per update.sh) | package-supplied script / images | `up_partition.sh:310-340`, `342-431` |

Observed last package path (from cache/logs): `/userdata/MII/1.5.22.MII_downloading/image/1.0.72.MII.image.zip`; cache `info` shows both `disk.img` and `update.sh` present, `signature.txt` missing.

Partition arguments accepted by `otaupdate` validation (`otaupdate:213`, `parse_part_and_image` lines 178-268): `uboot`, `boot`, `system`, `app`, `userdata`, `all` (usage text only mentions `uboot|boot|system|app|all`). Filename must match partition prefix unless partition is `all`; `_signed`/`_in_one` suffixes and `app` `_`/`-` suffix handling are stripped for comparison.

## 2. `update` script (staging/reboot entrypoint)

`scripts/update` (invoked with `$2` = image ZIP path; `IMAGE=$2`):

1. Creates `/userdata/MII/log/ota_show/ota_show.log`.
2. Verifies image exists; runs `unzip -l $IMAGE`; if invalid zip, logs, `sync; sleep 1; reboot`.
3. Computes free space on `/userdata`; requires `upgrade_file_size/1024 + 5*1024` KB; logs and reboots if insufficient.
4. Logs `begin to write $IMAGE`.
5. Calls `hrut_resetreason recovery` (veeprom offset 9), `write_oem.sh lcd`, `write_oem.sh reset recovery`, `write_oem.sh image $IMAGE`, `sync`, `reboot`.

No signature verification happens in `update`; it only records the recovery path and reboots.

## 3. `otaupdate` flow (run in recovery or manually)

Entrypoint `scripts/otaupdate:852-869`: `partition=$1`, `image=$2`, defaults `ota_upmode=AB`, `ota_bootmode=emmc`, `ota_logpath=/userdata/cache`, `upgrade_file_path=/tmp`; checks `hrut_otastatus`/`hrut_resetreason`/`hrut_count` exist; calls `all`:

1. `parameter_check` → `ota_get_boot_mode`, `mkdir_log_file`, `parse_part_and_image`.
   - `mkdir_log_file`: if not `nor_flash`, tries `/userdata/cache` if free >150 KB else `/tmp/cache` (deletes `/userdata/cache` in that fallback); initializes empty `progress`/`info`/`applog`, `result=0` (`otaupdate:64-121`).
   - `parameter_check` writes `commend` (`cpfile`) with `<partition>/<image>` (`otaupdate:123-132`, 309-310).
2. `recovery_mode_check` (`otaupdate:424-447`): if `upmode != AB`, checks `recovery` partition exists and first 8 bytes are `ANDROID!`; otherwise error.
3. `ota_config_logpath_and_upgradepath` (`otaupdate:383-422`): checks free space via `unzip -l`; if insufficient calls `hrut_cleanuserdata $image` and rechecks; if log path and upgrade path differ, copies state files and removes old dir.
4. `check_update_mode` (`otaupdate:488-509`): `upmode` must be `AB` or `golden`; `AB` only on `emmc`; requires `boot_b` partition for AB.
5. **`verify_rsa_signature $image`** (`otaupdate:716-792`):
   - Unzips package to `${upgrade_file_path}/verify_tmp` (`unzip -q`); requires `disk.img` and `update.sh`.
   - Reads `signature.txt`; for each line: derives filename from text after `(` up to `)`, signature hex after `=`; writes signature bytes with `printf "\x${s1}"`; runs `openssl dgst -verify /etc/pubkey.pem -sha256 -signature $binary $update_file`.
   - On verify failure or missing `signature.txt`: sets `flag=false`, prints warning; **the failure branch has `echo "2" >> $update_result`, `rm -rf $file`, `exit 1` commented out** (lines 783-787) → execution continues. On success prints `rsa verify signature success !`.
6. `verify_gpt_config` (`otaupdate:627-670`): unless partition `app`/recovery or package has `disk.img`/`all.zip`, reads `verify_tmp/gpt.conf`, parses `part:start:end:`, validates LBA start/end against GPT entries read from `/dev/mmcblk0` at offset `(part_id*128+928)`; failure → result 2, remove temp, exit 1.
7. `verify_sys_version` (`otaupdate:672-714`): unless app/recovery or `disk.img`/`all.zip`, compares package `version` and `/etc/version` after stripping up to `20` and space; rejects only if package string is lexicographically `<` system string (weak rollback check).
8. `extract_warning_info` (`otaupdate:794-805`): copies `warning.txt` into `${ota_logpath}/warning` wrapped with OTA markers.
9. `ota_init_status` (`otaupdate:531-547`): AB reads `partstatus`; reads `upflag`; if `upflag != 13` logs warning and sets `upflag` to `13`.
10. `ota_img_write` (`otaupdate:562-598`):
    - AB: for `uboot`/`boot`/`system`, computes bit index `abstatus_to_number` (order `spl uboot boot system app userdata`), reads `partstatus` bit; if flag `0` sets `up_partition=${partition}bak`; writes `/usr/bin/up_partition.sh <partition> <image> <upgrade_file_path>` to FIFO `/tmp/otapipe`.
    - Golden: prints info, starts `hbota_utility &` if FIFO missing; writes same line to `/tmp/otapipe`.
11. `sync`; exit.

## 4. `hbota_utility` FIFO worker

`scripts/hbota_utility`:

- Creates `/tmp/otapipe` FIFO if missing; loops `read line <$pipe`.
- Parses first token `$val` and second `$partition`.
- If `$val` is `up_partition.sh` or `/usr/bin/up_partition.sh`:
  - If `$partition != app`, kills `hbipc-utilsd` (`killall -9`).
  - `sleep 3`, prints line, executes `$line` (shell word splitting: script, partition, image path, upgrade path), `sleep 20`.
- Any other line: `sleep 1` and loop.

## 5. `up_partition.sh` flow (actual flashing)

Entrypoint `scripts/up_partition.sh:557-591`: `partition=$1`, `image=$2`, `upgrade_file_path=$3`; picks log path `/userdata/cache` unless boot_mode != 0 or dir missing → `/tmp/cache`; ensures binaries; `ota_get_boot_mode`; if `upgrade_file_path` empty, uses `ota_logpath` and prefixes image path; `all`:

1. `parameter_init` (`up_partition.sh:174-211`): reads `commend`; if image suffix `zip`, moves `verify_tmp` to `tmpdir` (or `tmpdir_all` for `all`); gets AB `partstatus`, `upmode`, boot mode; prints progress 30%.
2. If partition != `app`, `ota_deinit_app` (`up_partition.sh:454-476`): executes `/mnt/deinit.sh`, `/app/deinit.sh`, `/userdata/deinit.sh` if present (root).
3. `ota_update_flag_front` (`up_partition.sh:109-132`):
   - `update_flag 10` (via `hrut_otastatus s upflag 10`);
   - `set_resetreason ${partition%bak*}` (e.g. `all`, `uboot`, `boot`, `system`, `app`, `userdata`);
   - AB: if `partition=all`, `partstatus ^= 0x1E`; else if not `app`/`userdata`, flips bit for partition; writes via `hrut_otastatus s partstatus`.
4. `update_img` (`up_partition.sh:342-431`):
   - `all`: uses `tmpdir_all/update.sh` if present (chmod +x; execute `$file $ab_partition_status $ota_bootmode $upgrade_file_path`); otherwise `all_in_one_img_write` loops `uboot vbmeta boot system app all` and writes `tmpdir_all/<part>.img` via `update_partition_img`.
   - `nor_flash`: uses `tmpdir/update.sh` if present, else `update_nor_partition_img` (`flashcp -A -v`) on `${partition%bak*}.img`.
   - `emmc` non-all: if `tmpdir/update.sh` exists, chmod +x and execute with `part_id`, boot mode, upgrade path; else dd `tmpdir/${partition%bak*}.img`.
   - `update_partition_img` (`up_partition.sh:243-308`):
     - `nor_flash`: `flashcp -A -v file mtd_device` (golden only; AB errors).
     - `golden`: `all` → `umount /app`, read `hrut_eeprom d`, `dd if=file of=/dev/mmcblk0 bs=512` (whole disk!), restore eeprom with `hrut_eeprom w 0 <value>`; `uboot` → dd count=1024 to `mmcblk0p<id>`; else full dd to `mmcblk0p<id>`.
     - `AB`: computes `part_status = ((ab_partition_status >> suffix) ^ 1)`; if `part_status == 0` and partition != `app`, uses `${partition}bak`; ubootbak writes count=1024 `seek=1024` to uboot partition (backup); uboot writes count=1024; else full dd to chosen partition.
   - On write error: sets `update_flag 13`, returns failure; logs error, `set_resetreason normal`, result 2.
5. On success:
   - `app`: `set_app_upgrade_flag` → `update_flag 13`, `set_resetreason normal`, progress 100%, result `1`; clears tmp; does not reboot.
   - non-app: `update_flag 14`, progress 95%, logs, `ota_update_flag_rear` (if `all`, `set_count 23`; `clear_update_file` removes tmpdir/tmpdir_all), progress 100%, `sync; sleep 2; reboot`.

### `update.sh` from package

`up_partition.sh` explicitly executes `tmpdir/update.sh` or `tmpdir_all/update.sh` as root after `chmod +x`. Its arguments:
- non-all emmc: `$file $part_id $ota_bootmode $upgrade_file_path`
- all: `$file $ab_partition_status $ota_bootmode $upgrade_file_path`
- nor flash: `$file NULL $ota_bootmode $upgrade_file_path`

No sandboxing/verification beyond the non-enforced ZIP signature.

## 6. `S9updatecheck.sh` boot-time state machine

Entrypoint `scripts/S9updatecheck.sh:465-486` sets defaults and runs `all`.

`all()` (`S9updatecheck.sh:430-463`):
- `ota_get_boot_mode`; `set_count 0`; writes board ID (`hrut_boardid s $(cat /sys/class/socinfo/board_id)`); starts `hbota_utility &`; gets `upmode`, `resetreason`; `mkdir_log_file` (`/userdata/cache` or `/tmp/cache`; sets `progress`/`info`/`result`/`applog`; requires `/userdata` or `/tmp` >150 KB); if `resetreason=recovery` → `entry_recovery_mode`, else `check_otaflag`.

### Normal boot `check_otaflag` (`S9updatecheck.sh:356-397`)

- Reads `upflag`; `upflag == 13` → normal exit (no temp cleanup beyond what already happened; `exit 0`).
- `resetreason == app`: checks bit2 (`flash_flag=(upflag>>2)&1`); if 1: clears first_try bits (`upflag &= 0xd`), result 1, progress 100%; else result 2 error.
- `resetreason == userdata`: clears first_try (`&0xd`), result 1, progress 100%.
- otherwise (`rootfs`/boot etc): sets `app_success` bit (`upflag |= 1`), calls `update_partstatus`:
  - writes progress 100%;
  - AB: reads `partstatus`; checks bit3 (`update_success`); if 0: if `resetreason=all`/`normal` leaves partstatus else flips bit for `resetreason`; writes partstatus; sets `updateflag |= 8`; result 2 (failed, roll back); if success bit3=1 result 1.
  - golden: checks bit3; if 0 result 2 "reboot verify failed / backup system recovery"; else result 1.
- Writes `updateflag`, sets reset reason `normal`, `clear_update_file`.

### Recovery boot `entry_recovery_mode` (`S9updatecheck.sh:225-297`)

- Prints recovery banner; sets reset reason `normal`; reads `upflag`.
- Reads `/tmp/cache/commend` or `/userdata/cache/commend`; format `<partition>/<path>`.
- If `upmode == golden`:
  - if `upflag == 13`: `image=${name##*/}`, file `/userdata/cache/${image}`; if exists runs `/usr/bin/up_partition.sh <up_partition> <image> &`; else prints "forced into recovery mode" and exits.
- Else (AB/emmc): if boot mode not emmc → cannot automatic recover; sets `upflag 13`, clears tmp, exit. If no `boot_b` → single partition cannot recover; sets `upflag 13`, clear, exit. Otherwise `recovery_system $up_partition`:
  - `recovery_partition`: `uboot` does `dd if=/dev/mmcblk0p<id> of=/dev/mmcblk0p<id> bs=512 count=1024 skip=1024 seek=0`; other partitions copy `<partition>bak` → `<partition>` with `dd bs=512`;
  - sets `upflag 13`, logs, `clear_update_file`, `reboot`.
- `veeprom_init()` (`S9updatecheck.sh:399-428`) initializes EEPROM if `upmode` is not AB/golden: writes board ID, count 0, `upflag 13`, `partstatus 0`, and raw EEPROM strings at 0x9 (`normal`), 0x1d (`golden`), 0x93 (`on`).

## 7. Progress/state file formats

- Info: lines `[OTA_INFO]<message>[OFNI_ATO]` in `info` and stdout.
- Progress: lines `[OTA_PROGRESS]<n>%[SSERGORP_ATO]` in `progress`.
- Result: appended lines `0` (initial/unknown), `1` (success), `2` (failure); `hrut_checksuccess` exits 0/1/2 based on last line.
- Warning: optionally `[OTA_INFO]<warning.txt>[OFNI_ATO]` in `warning`, printed by `hrut_otaextrainfo`.
- `commend`: `<partition>/<image path>`; `ota_show` reads `/userdata/cache/result`, `/userdata/cache/progress` (`ota_show` evidence).

## 8. `restore_system`, `hrut_cleanuserdata`, and `1mkfs` interactions

- `restore_system`: `touch /app/system_restore.ini`; removes `/userdata/factory.ini`; sync. On next boot `1mkfs` checks `/app/system_restore.ini` → removes `/app/etc` and formats userdata (`mkfs.ext4 -L userdata`).
- `hrut_cleanuserdata <otapackage>`: lists `/userdata`, removes entries except `userdata_whitelist` entries and the top-level directory containing the OTA package; `xargs rm -rf`; called by `otaupdate` when free space is insufficient.
- `1mkfs` uses `hrut_otastatus g partstatus` bit 4 to choose `app` vs `app_b` (`tmp=$(((abstatus >> 4) & 1)); if 1 app_b else app`), mounts/fsck ext4, and checks `/app/system_restore.ini` before formatting userdata.

## 9. Separate ISP OTA (`hrut_ispota`)

`hrut_ispota` is not system OTA; it updates GW5200 ISP firmware over I2C (`i2c_slave_addr=0x6d`, `api_cmd -I -a ...`): `--version` sends 0x01 `max`; `--update isp.rom` enters recovery state (0x12), loads failsafe bootloader (`i2c_bootloader /usr/bin/failsafefw.bin`) if needed, checks 0x10 status, disables NOR read-only (0x19 `AD`), downloads via 0x84 (spec 1.0/0.9 variants); `--jbf` unimplemented. No signature verification in script.
