# 03 — Binary Analysis of OTA Components

All output evidence is saved under `evidence/`; see `evidence/INDEX.md`. All analyses were static; no binary was executed.

## 1. `/usr/bin/hrut_otaserver` (52,944 bytes; SHA-256 `3bb6ec585c17…`)

Evidence:
- `evidence/hrut_otaserver_analyze.json` (200 procedures, 266 strings, image base `0x400000`)
- `evidence/hrut_otaserver_procedures.json`
- `evidence/hrut_otaserver_fn_{main,create_socket,work_thread,thread_start,run_cmd,send_file,recv_file,command_illegal,parameter_check,is_parameter_valid,convert_partname,veeprom_init,veeprom_read,veeprom_write}.json`
- `evidence/hrut_otaserver_allow_cmds.json` (bytes at `0x4151d0`, length 144)
- `evidence/hrut_otaserver_mem_*.json` (protocol constants)
- raw `raw/hrut_otaserver_strings.txt`

### Function map (procedure search)

| Address | Function | Summary from pseudocode |
|---:|---|---|
| `0x401674` | `command_illegal` | Checks a command string against 9-entry `allow_cmds` table with prefix `strncmp`; returns 0 if allowed, 1 otherwise |
| `0x401700` | `create_socket` | `socket(AF_INET, SOCK_STREAM, 0)`, `SO_REUSEADDR`, `bind(0.0.0.0:51000)`, `listen(fd, 5)`; returns fd or -1 |
| `0x4017d0` | `send_file(fd, name)` | `get` implementation: opens arbitrary file, sends `ok#<size>`, waits for client `ok` prefix, then streams file in 8192-byte chunks |
| `0x401a30` | `recv_file(fd, name)` | `put` implementation: receives `ok#<size>` (sscanf `%d`), opens arbitrary `name` with `open(name,0x41,0x1ed)` (O_WRONLY\|O_CREAT, mode 0755), sends `ok`/`err`, writes 8192-byte chunks from client |
| `0x401c88` | `run_cmd(fd, cmd)` | `run` implementation: `strtok_r` first token, checks remainder with `command_illegal`; allowed → `popen("<remainder> 2>&1")`, sends `_ok`, `begin`, 0x2000-byte output chunks, `end`; illegal → `Illegal_order`; popen failure → `err` |
| `0x401f48` | `work_thread(arg)` | Per-connection parser: tokenizes up to 10 args; `get`→`send_file`; `put`→`recv_file`; `run`→`run_cmd`; **any other command** → `pipe`/`fork`/`dup2`/`execvp(myargv[0], myargv)` and returns `ok#<output>`; loops until recv ≤ 0 |
| `0x4022e4` | `thread_start(fd)` | `pthread_create` work_thread; returns 0 on success, -1 on error |
| `0x402334` | `main` | `create_socket()`; loop `accept()`; `thread_start(client_fd)`; never closes main socket; no auth |
| `0x4023b0`+ | `get_boot_mode`, `is_parameter_valid`, `get_mtdnum_partname`, `convert_partname`, `veeprom_*` | Copied from shared `veeprom.c`; not called by network handlers except maybe unused |

### Network service

- **Port:** TCP **51000** (`htons(51000)`), bind `INADDR_ANY` (`0.0.0.0`), backlog 5.
- **Authentication:** none; accepts plaintext protocol immediately; runs as root when launched from `/init.rc` (root) or manually.
- **Persistence:** daemon loop; each client handled by a pthread; no client limit beyond thread creation; connection exits when `recv` returns ≤ 0 (`one client over`).

### Protocol observed in the pseudocode

| Client request | Server behavior | Response / notes |
|---|---|---|
| `get <path>` | `send_file(fd, argv[1])`; opens path | If missing: `err` (3 bytes). If present: `ok#<file_size>` then waits for client `ok` (prefix), then streams file; if client not `ok`, closes. |
| `put <path>` | `recv_file(fd, argv[1])`; expects client initial message `ok#<size>` | Sends `ok` (2 bytes) if open success, `err` otherwise; then writes raw chunks until client closes; no completion ack (prints `file upload succeed!` on server stdout). File opened `0755`, truncating? `0x41` = `O_WRONLY|O_CREAT` (no `O_TRUNC`), so writes at offset 0 and leaves trailing data if existing file larger. |
| `run <cmd...>` | `run_cmd(fd, raw line)` | **Allowed first token prefixes** (`command_illegal` table read at `0x4151d0`): `ls`, `df`, `cat`, `hrut`, `tftp`, `md5sum`, `./mnt`, `touch`, `otaupdate`. Sends `legal_order_t` (13 bytes) before execution; sends `_ok` (3), `begin` (5), lines each padded to 8192 bytes, `end` (3). If first token not allowed: sends `Illegal_order` (13 bytes). Uses `popen("<rest> 2>&1")`; shell metacharacters in the remainder can inject commands if prefix matches. If popen fails: `err`. |
| Any other first token, e.g. `id`, `sh -c ...` | `work_thread` fallback path | `pipe`/`fork`; child `dup2` stdout+stderr to pipe; `execvp(myargv[0], myargv)`; parent waits, reads pipe up to 0xffc bytes, prefixes `ok#`, sends back. **No command allow-list.** |

Constants verified in the binary:
- `0x403850`: `"err"`, `0x403880`: `"ok"`, `0x4038f8`: `"%d"`, `0x403a00`: `"_ok"` + `"begin"`, `0x403a30`: `"end"`.

### Implementation/security observations (static)

- Arbitrary file read (`get`) and write (`put`) as root; no path validation.
- Unauthenticated arbitrary command execution via fallback `execvp` for any command other than `get`/`put`/`run`.
- `run` allow-list uses prefix comparison (`strncmp(cmd, allow_cmds[i], strlen(allow_cmds[i]))`), so e.g. `run cat /etc/passwd; id` passes and is executed by `popen` shell; `run otaupdate ...` also passes (could trigger OTA).
- `work_thread` tokenization writes into fixed `myargv[10]` without visible bounds check in decompiler output (possible stack overflow with many tokens); 256-byte `recv` buffer; no null termination concern checked.
- `recv_file` `sscanf(buff+3,"%d",&size)` but does not enforce `size` against disk space; server loops until client closes; `open` lacks `O_TRUNC`; may leave trailing bytes in existing file.
- Boot hook `/etc/rc5.d/S46_otaserver.sh` (mode `0644`) is not executable, and no `hrut_otaserver` process/listener appeared in live snapshot; however direct/manual execution (or fixing mode) exposes the service on all interfaces.

## 2. `hrut_otastatus` (43,112 bytes; SHA-256 `2a2318566423…`)

Evidence: `evidence/hrut_otastatus_analyze.json`, `hrut_otastatus_procedures.json`, `hrut_otastatus_fn_main.json`, `hrut_otastatus_fn_help.json`.

Recovered: `main`, `help`, `veeprom_init` and shared EEPROM helpers. Semantics:

```text
hrut_otastatus g upflag        -> read 1 byte at veeprom offset 8, print decimal
hrut_otastatus g upmode        -> read 8 bytes at offset 0x1d, print "AB"/"golden"
hrut_otastatus g partstatus    -> read 1 byte at offset 0x25, print decimal
hrut_otastatus s upflag <n>    -> parse strtol, write 1 byte at offset 8, read back + verify
hrut_otastatus s upmode <AB|golden> -> write 8 bytes at offset 0x1d, verify string
hrut_otastatus s partstatus <n> -> parse, write 1 byte at offset 0x25, verify
```

- Requires `argc >= 3`; calls `veeprom_init()` (GPT partition `veeprom`); invalid/other args call `help()`.
- `upmode` accepts only `AB` or `golden`; invalid logs error/help.
- Writes are verified by immediate `veeprom_read`; mismatch prints `verify failed` and returns -1.
- `g` output for `upflag`/`partstatus` uses `%d`; `upmode` uses `puts`.

## 3. `hrut_updateflag` (38,728 bytes; SHA-256 `5c780350c73d…`)

Evidence: `evidence/hrut_updateflag_analyze.json`, `hrut_updateflag_procedures.json`, `hrut_updateflag_fn_main.json`, `hrut_updateflag_fn_help.json`.

- `hrut_updateflag g` → read byte at veeprom offset `8`, print decimal.
- `hrut_updateflag s <value>` → `parameter_check` allows chars in `0x30..0x66` (digits and a–f); `atoi`, `veeprom_write(8, &id, 1)`, read-back verify; prints value.
- No `argc` check beyond help; `veeprom_init` required. Same offset 8 as `hrut_otastatus upflag`.

## 4. `hrut_resetreason` (38,760 bytes; SHA-256 `c325f08b882e…`)

Evidence: `evidence/hrut_resetreason_analyze.json`, `hrut_resetreason_procedures.json`, `hrut_resetreason_fn_main.json`, `hrut_resetreason_fn_help.json`.

- Calls `veeprom_init()`, `veeprom_setsync(1)`.
- With one argument: allowed strings `normal`, `recovery`, `uboot`, `boot`, `system`, `all`; writes 8 bytes at veeprom offset `9` via `veeprom_write(9, vid, 8)`, reads back.
- `h` prints help; no args → reads 8 bytes at offset 9 and `puts(id)`.
- Invalid argument prints `Error: the parameter %s is illegal !` and returns -1.

## 5. `hrut_count` (38,712 bytes; SHA-256 `a2aa662769cb…`)

Evidence: `evidence/hrut_count_analyze.json`, `hrut_count_procedures.json`, `hrut_count_fn_main.json`.

- `veeprom_init()`, `veeprom_setsync(1)`.
- No args: read 1 byte at offset `0x26` (38), print decimal.
- One numeric arg (parameter_check allows `0-9a-f`, `atoi`): write to offset `0x26` and verify; prints result.
- More than one arg or `h`: help/exit -1. Used as boot failure counter (`fail boot count` per layout script).

## 6. `hrut_eeprom` (38,792 bytes; SHA-256 `5e108ce62f4e…`)

Evidence: `evidence/hrut_eeprom_analyze.json`, `hrut_eeprom_procedures.json`, `hrut_eeprom_fn_main.json`.

- `hrut_eeprom d` → `veeprom_init()`, `veeprom_dump()`, exit.
- `hrut_eeprom c` → `veeprom_format()` (clear/format EEPROM; prints `EEPROM Clear Done !`).
- `hrut_eeprom r <hex_addr> [size]` → read bytes from offset; prints addresses/bytes; if size omitted, prints one byte to stdout.
- `hrut_eeprom w <hex_addr> <byte> [byte...]` → write hex byte values to sequential offsets; prints `w 0x%x@%d`; after write `veeprom_exit()`, `EEPROM Write Done !`.
- Raw unbounded offset/size CLI (subject to `veeprom_read/write` `is_parameter_valid`); runs as root; scripts use `hrut_eeprom w 0x9 ...`, `w 0x1d ...`, `w 0x93 ...`, `w 0 ...`.

## 7. `hrut_boardid` (45,440 bytes; SHA-256 `a41cea3fbaf3…`)

Evidence: `evidence/hrut_boardid_analyze.json`, `hrut_boardid_procedures.json`, `hrut_boardid_fn_main.json`, `hrut_boardid_fn_get_board_id_from_sysfs.json`, `hrut_boardid_fn_get_mmc_board_id_bootinfo.json`, `hrut_boardid_fn_set_board_id_bootinfo.json`.

- Reads/writes board ID at veeprom offset `0x84` (132), 4 bytes; `g` reads/prints and auto-syncs from sysfs if zero/different; `s <hex>` writes; `c` clears to 0; `G`/`S`/`C` access bootinfo board id via flash-specific helpers (not supported on NAND/NOR per messages); `StrToHex`/`IsHexChar`/`CharToValue` helpers.
- `veeprom_init` and boot mode branch; `get_board_id_from_sysfs` likely reads `/sys/class/socinfo/board_id`; `set_board_id_bootinfo` writes mmc bootinfo; used by `S9updatecheck` at every boot.

## 8. Shared `veeprom` storage layer (`hrut_otaserver_fn_veeprom_*.json`)

- `veeprom_init` (`0x40282c`) selects storage by boot mode:
  - `1` (NAND): `/dev/ubi10_0`; if absent attach UBI mtd named `boot` via `/dev/ubi_ctrl` (`ioctl 0x40186f40`).
  - `5` (NOR): `/dev/mtd<N>` where N is mtd name `veeprom` found via `/sys/class/mtd/*/name`.
  - default/emmc: opens `/dev/mmcblk0`, reads GPT entries at offset `0x400` (128 × 128 bytes), converts partition names from UTF-16 (`convert_partname`), finds `veeprom` and opens `/dev/mmcblk0p<N>`.
  - open flags `0x101002` (O_RDWR plus large-file?); sets globals `start_sector`/`end_sector` (the analysis shows 0; `is_parameter_valid` bounds `(end-start+1)*512`).
- `veeprom_read` (`0x402cbc`) / `veeprom_write` (`0x402fa0`): NAND branch reads/writes 0x800-byte block via UBI ioctl `0x40084f00`; other modes read-modify-write 512-byte sectors (`lseek`/`read`/`write` multiples of 0x200), preserving surrounding bytes; NOR mode erases via ioctl `0x40084d02` with `start=0,length=0x10000` before write. Returns 0/-1.
- `veeprom_format`/`veeprom_dump`/`veeprom_setsync`/`veeprom_exit` also present; `hrut_resetreason`/`hrut_count` call `veeprom_setsync(1)` before writing.

## 9. `/usr/sbin/ota_show` (2,319,288 bytes; SHA-256 `9aa13492c40c…`)

Evidence: `evidence/ota_show_analyze.json` (1,865 procedures, 2,382 strings; 32 segments), `ota_show_procedures_relevant.json`, `ota_show_fn_main.json` (main at `0x1068d0`; large 1.9 MB Evidence), `raw/ota_show_strings_filter.txt`.

Static behavior from `main` pseudocode:
- Links LVGL, `libhbmedia`, `libiar`, `libisp`, `libtinyalsa`, FFmpeg (`libavformat/libavcodec/libavutil/libswscale`), `libyuv`; PIE entry `0x7480`.
- Initializes LVGL display (`lv_init`, `lv_port_disp_init`), creates two labels and a progress bar (`lv_bar`, range 0–100), GIF (`ota`), timer `fake_prgrs_bar` with 1500 ms period.
- Reads language file `/app/MII/lasting_config/loona_language`; supports `zh` (Chinese), `en` (English), `ja` (Japanese), else default English; logs via executing shell command `ota_show_log "<message>"` via `system()` (many string-formatting branches).
- Displays `"Updating. Don't shut down."` / localized equivalent and `"Unable to connect with app during update"`; checks `/userdata/cache/result` and `/userdata/cache/progress`, parses last line containing `[OTA_PROGRESS]` to set progress; logs `last_row`, `ota progress: %d`, `set fake progress: %d`; timer sets incremental fake progress when real progress stalls; `show_ota_progress failed`/`ota progress exception`.
- Calls `system()` with a command string containing `lang_buf` contents (`ota_show_log "lang buf: %s, len: %lu\n"`); if `/app/MII/lasting_config/loona_language` is attacker-writable, shell metacharacters could inject root commands (local condition; file currently `en`).
- `ota_show_log` helper is `/usr/sbin/ota_show_log`; logs to `/userdata/MII/log/ota_show/ota_show.log`.

## 10. Scripts analyzed (not native binaries)

- `hrut_ispota`: I2C ISP update via `api_cmd`; see [02 §9](02-ota-package-and-update-flows.md#9-separate-isp-ota-hrut_ispota).
- `hrut_otaextrainfo`, `hrut_checkinfo`, `hrut_checksuccess`, `hrut_checkprogress`, `ota_show_log`, `restore_system`, `hrut_cleanuserdata`: copied in `scripts/` and described in [02](02-ota-package-and-update-flows.md).

## 11. Evidence integrity

- Each evidence JSON includes `subject.digest.sha256` for the exact analyzed binary; file sizes/hashes listed in `raw/ota_file_inventory.txt`.
- `hv` evidence includes the limitations of the analysis (decompiler pseudocode is not source; ephemeral project; no execution). See `evidence/INDEX.md` for every output file/evidence ID.
