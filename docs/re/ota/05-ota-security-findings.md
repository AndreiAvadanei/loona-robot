# 05 — OTA Security Findings and Risks

Static findings from decompilation and OTA scripts; not dynamically exploited. Scope: local firmware OTA.

## Critical

### S1. `hrut_otaserver` unauthenticated root file/command service on TCP 51000

**Evidence:** `hrut_otaserver_fn_{main,create_socket,work_thread,run_cmd,send_file,recv_file,command_illegal}.json`, `hrut_otaserver_allow_cmds.json`; `scripts/S46_otaserver.sh`.

- `create_socket` binds `0.0.0.0:51000`, `listen(fd,5)`; `main` accepts and spawns one thread per connection; no authentication/token/TLS.
- `get <path>`: arbitrary file read as root.
- `put <path>`: arbitrary file write as root (`open` flags `0x41` = O_WRONLY|O_CREAT, mode `0755`, no `O_TRUNC`).
- `run <cmd>`: allow-list prefix check only for 9 strings (`ls`, `df`, `cat`, `hrut`, `tftp`, `md5sum`, `./mnt`, `touch`, `otaupdate`); allowed command runs via `popen("<cmd> 2>&1")`, so shell metacharacters in remainder allow command injection; disallowed returns `Illegal_order`.
- **Fallback path:** any first token other than `get`/`put`/`run` is passed to `pipe`/`fork`/`execvp(myargv[0], myargv)` with no allow-list. A client can simply send a shell command line to execute it.
- `work_thread` tokenizes into fixed `myargv[10]` without visible bounds check in the pseudocode; possible stack corruption with long command lines.
- **Reachability caveat:** in the dump and live snapshot, `hrut_otaserver` is not running; its boot script `/etc/rc5.d/S46_otaserver.sh` is mode `0644` (init service cannot exec directly), and no TCP 51000 listener appears in `/proc/net/tcp`. It becomes remotely exploitable if started manually, by another component, or if permissions are fixed. Treat presence as a latent root backdoor/service.
- `put`/`get` paths are arbitrary; `run` can invoke `otaupdate` (allowed) or arbitrary exec.

**Recommendation:** never expose port 51000; remove/disable binary or ensure service script non-executable; if any usage is needed, add authentication, path sandbox, and explicit command dispatch without shell/execvp fallback.

## High

### S2. OTA package signature verification is non-fatal

**Evidence:** `scripts/otaupdate:716-792`; `raw/cache/info`; `raw/ota_show.log`.

- `verify_rsa_signature` requires `disk.img` and `update.sh`; reads `signature.txt` and verifies files with `openssl dgst -verify /etc/pubkey.pem -sha256`.
- If `signature.txt` is missing or any signature fails, `flag=false` and warnings are printed, but the abort (`echo "2" >> $update_result; rm -rf $file; exit 1`) is **commented out**. Execution continues to `ota_img_write`.
- Cached `info` from the last successful update contains:
  `warning: file signature.txt not exist[OFNI_ATO]`
  `warning：rsa verify signature failed ![OFNI_ATO]`
  followed by `ota update all`, `update.sh 0`, `update_img success`, `reboot ...`.
- Only `disk.img` and `update.sh` presence are enforced; `signature.txt` is optional; package is accepted unsigned.

### S3. Package-provided `update.sh` executes as root

**Evidence:** `scripts/up_partition.sh:342-419`; `otaupdate` package handling.

- `up_partition.sh` moves `verify_tmp` to `tmpdir`/`tmpdir_all`, `chmod +x ${tmpdir}/update.sh`, and executes it with arguments (`part_id`, boot mode, upgrade path; for all: `ab_partition_status`, boot mode, upgrade path).
- `update.sh` can perform arbitrary root actions; because S2 is non-fatal, an unsigned/malicious package can run arbitrary code.
- `ota_deinit_app` also executes `/mnt/deinit.sh`, `/app/deinit.sh`, `/userdata/deinit.sh` as root before writing; writable paths can inject code into OTA flow.
- Golden `all` path does `umount /app; dd if=<file> of=/dev/mmcblk0 bs=512` (whole eMMC) then restores EEPROM; corruption risk from malformed package/update.sh.

### S4. Weak rollback/version checks

**Evidence:** `scripts/otaupdate:672-714`; `S9updatecheck.sh`; `up_partition.sh`.

- `verify_sys_version` parses version strings by stripping text before `20` and a trailing space, then compares package vs `/etc/version` strings with `[ "$pkg" \< "$sys" ]` (lexicographic). It skips checks for `app`/recovery or when `disk.img`/`all.zip` exists; no cryptographic anti-rollback.
- `verify_gpt_config` is skipped for `app`/recovery or `disk.img`/`all.zip`; `gpt.conf` is optional; low assurance.
- AB rollback logic depends on `upflag` bit3 and `partstatus`; if attacker can set flags via `hrut_otastatus`/`hrut_eeprom` (root/local) or update package `update.sh`, rollback/slot state can be manipulated.

### S5. Raw EEPROM/partition tooling and destructive cleanup

**Evidence:** `hrut_eeprom`, `hrut_otastatus`, `hrut_updateflag`, `hrut_resetreason`, `hrut_count`, `hrut_boardid`; `scripts/restore_system`, `hrut_cleanuserdata`, `up_partition.sh`.

- `hrut_eeprom w` writes arbitrary bytes at arbitrary hex offsets; `hrut_otastatus s`/`hrut_updateflag`/`hrut_resetreason` set OTA flags/mode/reason; these are root CLIs with no auth (expected for local board tools, dangerous if exposed via app/script).
- `hrut_cleanuserdata` deletes everything in `/userdata` except whitelist/package dir via `xargs rm -rf`; `restore_system` triggers userdata format at next boot (`/app/system_restore.ini` → `1mkfs` `mkfs.ext4`). Accidental execution can wipe user data.
- Footer/script issue: `up_partition.sh` calls `set_resetreason` with `${partition%bak*}`; `hrut_resetreason` CLI only accepts `normal|recovery|uboot|boot|system|all` per the decompiled code, while scripts branch on `app`/`userdata` too — potential failure/legacy path; verify behavior.

### S6. OTA UI `ota_show` uses `system()` with file-derived text

**Evidence:** `evidence/ota_show_fn_main.json`; `raw/ota_show_strings_filter.txt`.

- `ota_show` reads `/app/MII/lasting_config/loona_language` and logs via `system("ota_show_log \"...lang buf: %s...\"")` (pseudocode shows `sprintf` with `lang_buf`, then `system`). If that file is writable by an attacker with root or via file-write vulnerability, shell metacharacters could inject commands (local/root-adjacent). The file currently contains `en`.
- `ota_show` reads `/userdata/cache/progress`/`result` to show progress; a malicious progress line only affects display parsing (not root), but UI status can be spoofed.
- `disp_update` mentioned by `x3dispinit.sh` is absent in dump; `ota_show` likely is the display updater in recovery image; verify.

## Medium / Informational

- **No authentication/signature in `update`:** `/usr/sbin/update` only checks zip validity and space, writes OEM/veeprom recovery state, reboots; expects package path from caller; anyone with root/app-level access can stage arbitrary package.
- **`update_server_host` / app:** `MII_app` contains `update_server_host` and `update ota` strings; cloud/OTA downloads rely on app/cloud TLS; firmware package install itself lacks enforced signature (S2/S3), so server compromise/MITM/root file write leads to unsigned package execution.
- **OTA service script mode:** `/etc/rc5.d/S46_otaserver.sh` 0644 vs `/init.rc` service `otaserver /etc/rc5.d/S46_otaserver.sh`; likely reason port 51000 not open in live snapshot. Verify Android init behavior/live process; do not rely on non-executability as security boundary.
- **`hrut_ispota`:** I2C ISP update script has no signature verification; enters recovery/loader via `api_cmd`; scope is sensor/ISP firmware, not main system image.
- **`hrut_eeprom`/`hrut_otastatus`/`hrut_updateflag`/`hrut_resetreason`/`hrut_count`/`hrut_boardid`:** all debug_info/not stripped, root-only CLIs; if any remote/local untrusted caller can invoke them, OTA state can be changed.
- **No authentication on `/tmp/otapipe`:** `hbota_utility` reads FIFO as root and executes `up_partition.sh` lines; if unprivileged local users can write FIFO (permissions/umask dependent), they could trigger OTA write; root/app code already has full access. Check FIFO mode if hardening.
- **Cached last update logs contain paths and update status** in `/userdata/cache` and `/userdata/MII/log/ota_show/ota_show.log`; not secrets but reveals update history.

## Hardening checklist (for future work; not applied)

1. Make `verify_rsa_signature` failure fatal and require `signature.txt` + signed manifest/hash chain; verify `update.sh` and all images before execution; do not execute package scripts unless signed (or eliminate package shell).
2. Remove/disable `hrut_otaserver` or bind loopback + auth + sandbox; eliminate `execvp` fallback and `popen` shell; validate paths.
3. Restrict permissions on OTA CLIs (`hrut_eeprom`, `hrut_otastatus`, `hrut_updateflag`, `hrut_resetreason`, `hrut_count`) and `/tmp/otapipe`; audit callers.
4. Pin version/GPT checks, disallow package `disk.img`/`update.sh` bypasses unless signed; add rollback protection in bootloader.
5. Review `/etc/rc5.d/S46_otaserver.sh` mode and init service; confirm no hidden 51000 listener on production firmware.
6. Review `update.sh`/deinit script execution paths and recovery flow with signed tests in a lab.
