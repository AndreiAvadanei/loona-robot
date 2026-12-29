# 07 — OTA CDN Package Download and `disk.img` Analysis

This completes the OTA-service route **without using the live robot**: the OTA CDN endpoint had already been recovered in local reverse-engineering notes, and the package was fetched directly from the public OTA CDN.

## 1. Local rev already had the endpoint

- `../firmware/13-outbound-connections.md` §3.2 documents `loonaotacdn.keyirobot.cn` (OTA CDN, Tencent COS) with paths:
  - `/robot/image/1.0.64.MII.image.zip`
  - `/robot/image/1.0.72.MII.image.zip`
  - plus program/material/mcu/powermcu/th1520 assets
- Log evidence: `../firmware/raw/outbound_log_context.txt` shows `开始下载:https://loonaotacdn.keyirobot.cn/robot/image/1.0.72.MII.image.zip` and `下载成功`.
- `../mii_app_re/docs/07-upgrade-version-ota.md` documents `VersionManager`, `FileDownload`, `TcpUpgrade`, `update_server_host`, and `UpgradeWidget`; it did not yet contain the CDN base URL, which was recovered separately in `firmware/13-outbound-connections.md`.
- No new live-device access was needed for this download.

## 2. HTTP/TLS probe

`HEAD https://loonaotacdn.keyirobot.cn/robot/image/1.0.72.MII.image.zip` (saved `evidence/ota_cdn_head_1.0.72.txt`):

```text
HTTP/1.1 200 OK
Last-Modified: Thu, 18 Dec 2025 06:34:43 GMT
Etag: "d0d0cdc838b44b14068cebeef31d3144"
Content-Type: application/zip
Server: tencent-cos
Content-Length: 193303826
Accept-Ranges: bytes
Access-Control-Allow-Origin: *
```

TLS certificate (`evidence/ota_cdn_leaf_cert.txt`):

- Subject: `C=CN, ST=BJ, O=KEYI, OU=KEYI, CN=loonaotacdn.keyirobot.cn`
- Issuer: `C=CN, ST=BeiJing, O=KEYI, CN=intermediateCA`
- Validity: `Nov 10 07:41:10 2023 GMT` → `Oct 17 07:41:10 2123 GMT`
- SAN: `DNS:loonaotacdn.keyirobot.cn`
- SHA-256 fingerprint: `EC:62:E6:00:E9:E6:E0:44:94:AD:B9:68:E2:A5:25:2F:1F:DD:B5:AF:F0:86:22:D2:58:2A:07:40:04:7A:38:2C`

The server presented only the leaf certificate and standard curl verification failed with `unable to get local issuer certificate` / OpenSSL verify error 60 (missing `intermediateCA`). The package was downloaded with `curl -k` to bypass this incomplete chain; the artifact was then inspected/hashed locally. This is a TLS-chain/verification finding to note; the package itself carries no signature file anyway (see §3).

## 3. Downloaded package

Saved at `downloads/1.0.72.MII.image.zip`:

| Item | Value |
|---|---|
| URL | `https://loonaotacdn.keyirobot.cn/robot/image/1.0.72.MII.image.zip` |
| HTTP status | `200 OK` (Tencent COS, Cache Hit) |
| Size | `193,303,826` bytes (184.3 MiB) |
| Last-Modified | `Thu, 18 Dec 2025 06:34:43 GMT` |
| ETag | `d0d0cdc838b44b14068cebeef31d3144` |
| SHA-256 | `2c152d29fd990b455876e6994f4c18d428baf7eb7b05b9908a0a4262893a75e3` |
| `unzip -t` | No errors detected |

ZIP members (`unzip -l`):

| Member | Uncompressed size | SHA-256 | Notes |
|---|---:|---|---|
| `disk.img` | 812,371,968 bytes (774.7 MiB) | `3d43b520d76c0f0d5e23000d3fad891be9ae558b16fcbb854e722f530799c0d6` | Raw GPT disk image (base firmware only; see §4) |
| `update.sh` | 10,544 bytes | `d1b163f9ca805f3a299a304e1cef0fb8402cca3963681a5bd450318205930e59` | Package-supplied root update script |
| `warning.txt` | 82 bytes | `d53fb87f3014b03191543812f8b358271c29d29cce97fae1a205d45e6265915b` | `wait_before_query: 225`, `estimate: 225`, `msg: The update will take about 225 seconds!` |

Notably **no `signature.txt`**, no `version`, no `gpt.conf` — the real vendor package itself is unsigned by the `otaupdate` verifier, matching the non-fatal verification finding.

## 4. `disk.img` partition layout

Primary GPT at LBA 1; header valid (`EFI PART`, CRC checks passed). Header reports last usable LBA `14,598,144` (~7.0 GiB) and backup LBA `14,598,177`, but the actual `disk.img` file is only `1,586,664` sectors (812,371,968 bytes, LBAs 0–1,586,663). It covers partitions 1–11 completely and the first 2 sectors (1,024 zero bytes) of partition 12 (`oem`), stopping just before the OEM field area at OEM offset +1024 (`read_oem.sh` adds 1024). Partitions 13–15 and the backup GPT are outside the file. `disk.img` is therefore a **base-system partial disk image**, not a complete raw eMMC dump.

| # | Name | Start LBA | End LBA | Sectors | Size (bytes) | In disk.img? |
|---:|---|---:|---:|---:|---:|---|
| 1 | `veeprom` | 34 | 37 | 4 | 2,048 | yes |
| 2 | `sbl` | 38 | 1061 | 1,024 | 524,288 | yes |
| 3 | `ddr` | 1062 | 2085 | 1,024 | 524,288 | yes |
| 4 | `bl31` | 2086 | 3109 | 1,024 | 524,288 | yes |
| 5 | `uboot` | 3110 | 7205 | 4,096 | 2,097,152 | yes |
| 6 | `vbmeta` | 7206 | 7461 | 256 | 131,072 | yes |
| 7 | `boot` | 7462 | 27941 | 20,480 | 10,485,760 | yes |
| 8 | `recovery` | 27942 | 108661 | 80,720 | 41,328,640 | yes |
| 9 | `system` | 108662 | 1365861 | 1,257,200 | 643,686,400 | yes |
| 10 | `bpu` | 1365862 | 1570661 | 204,800 | 104,857,600 | yes |
| 11 | `logo` | 1570662 | 1586661 | 16,000 | 8,192,000 | yes |
| 12 | `oem` | 1586662 | 1586665 | 4 | 2,048 | **partial**: first 2 sectors (1,024 zero bytes) included; OEM field area at +1024..+2048 not included |
| 13 | `app` | 1586666 | 5682665 | 4,096,000 | 2,097,152,000 | **no** |
| 14 | `factory` | 5682666 | 5698665 | 16,000 | 8,192,000 | **no** |
| 15 | `userdata` | 5698666 | 14598144 | 8,899,479 | 4,556,533,248 | **no** |

### System partition verification

Extracting partition 9 (`system`, ext4, volume label `system`, UUID `da594c53-9beb-f85c-85c5-cedf76546f7a`) and reading with `debugfs`:

- `/etc/version`: `loona_image_2025_12_16_164420 release`
- `/etc/image_version`: `1.0.72.MII.image`
- `/etc/timezone`: `Universal`

This matches the dumped rootfs version (`/etc/version`, `/etc/image_version`), confirming the package is the 1.0.72 base image.

### Veeprom default state in `disk.img`

Raw partition 1 (`dd skip=34 count=4`):

- offset 8 (`upflag`): `0d` (13) — normal
- offset 9 (`resetreason`): `normal`
- offset 0x1d (`upmode`): `golden`

## 5. What the package's `update.sh` does

`downloads/1.0.72_extracted/update.sh` (347 lines; do not execute) is the package root script run by `up_partition.sh`:

- Entry: `part_status=$1`, `ota_bootmode=$2`, `upgrade_file_path=$3`; defaults `upgrade_file_path=/userdata/cache`.
- `update_all` → `get_upmode`, `parameter_check`; if `disk.img` exists calls `upgrade_disk`, else updates individual `uboot`/`boot`/`app`/`system` zip packages.
- `upgrade_disk`: remounts `/` read-only, rejects `nor_flash`, calls `upgrade_disk_in_minirootfs disk.img`.
- `upgrade_disk_in_minirootfs` builds `/tmp/minirootfs` with busybox/dd/sh/rm/fdisk/grep/awk, libc/pthread/m/i/resolv/uuid/blkid, `hrut*`, `write_oem.sh`, flash tools; bind-mounts `/dev`, `/proc`, `/userdata`, `/tmp`, `/sys`; generates a chroot `update.sh` that:
  1. saves current `hrut_eeprom d` value;
  2. `busybox dd if=${file_img} of=/dev/mmcblk0 bs=512` (writes base image from offset 0, leaving partitions 12–15 intact);
  3. writes eeprom value back via `hrut_eeprom w 0 ${eeprom_value}`;
  4. `hrut_otastatus s upflag 14`, `hrut_count 23`, `hrut_resetreason all`;
  5. removes `tmpdir`/`tmpdir_all`; `busybox sync`; `write_oem.sh reset normal`;
  6. reboot line is commented out (`# busybox reboot -f`); chroot exits.
- For NOR/NAND branch (`upgrade_disk_in_minirootfs`), it would generate `flashcp` or `flash_erase`+`nandwrite` commands, but `upgrade_disk` rejects `nor_flash`.
- No signature/hash check of `disk.img`/`update.sh` in this script.

Package `update.sh` is executed as root by `up_partition.sh`; the package has no `signature.txt`; the cached last update log (`../ota-re/raw/cache/info`) confirms the verifier warning and continued execution.

## 6. What we now have vs full eMMC

| Region | Source | Status |
|---|---|---|
| GPT primary + partitions 1–11 (veeprom, sbl, ddr, bl31, uboot, vbmeta, boot, recovery, system, bpu, logo) | OTA 1.0.72 `disk.img` | **Recovered raw** locally (`downloads/1.0.72_extracted/disk.img`) |
| `system` rootfs contents | disk.img p9 + existing `../system/rootfs` | **Recovered** (files + raw p9 inside disk.img) |
| `app`/`factory`/`userdata` logical contents | existing `../system/rootfs` dump | **Recovered file-level** (raw p13–p15 not in OTA package) |
| `oem` p12 | OTA `disk.img` includes first 1,024 zero bytes only; OEM field area (+1024..+2048) missing; not in rootfs file dump | **Field area missing** (reset reason/image/lcd/lang fields at +1024) |
| Raw p13–p15 / backup GPT / whole 7 GB eMMC | not in OTA package | **Not recovered**; would need live/partition dump (not requested here) |

So the OTA service route successfully recovered the complete **base firmware image** (boot chain, kernel/boot, recovery, system, BPU, logo, partition table) without touching the live robot; combined with the earlier file-level `/app`/`/factory`/`/userdata` dump, almost the whole firmware is now local. Only `oem` partition and raw p13–p15 blocks (and backup GPT) remain outside the OTA package.

## 7. Other known OTA CDN assets (not downloaded)

From `../firmware/13-outbound-connections.md` / logs, the same CDN hosts:

- `/robot/image/1.0.64.MII.image.zip` (older)
- `/robot/program/1.2.82.MII/1.2.53_TO_1.2.82/1.2.82.MII.program.zip`, `/robot/program/1.2.82.MII/1.2.81_TO_1.2.82/1.2.82.MII.program.zip`
- `/robot/material/1.2.70.MII/1.2.51_TO_1.2.70/1.2.70.MII.material.zip`
- `/robot/mcu/1.1.98.MII.mcu.zip`, `/robot/powermcu/1.0.16.MII.powermcu.zip`, `/robot/th1520/1.1.26.MII.th1520.zip`

Could be fetched the same way if needed; not done here.
