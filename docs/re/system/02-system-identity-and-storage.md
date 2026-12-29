# 01 — System Identity, Hardware Platform, and Storage

Evidence: `system/meta/uname.txt`, `system/meta/df_mount.txt`, `system/meta/cpu_mem.txt`, `system/rootfs/etc/version`, `/etc/image_version`, `/etc/image_base_ver`, `/etc/manifest.xml`, live snapshot.

## 1. Identity

| Field | Value |
|---|---|
| Hostname | `loona` |
| OS | Linux (glibc 2.28, BusyBox v1.29.2 userland) |
| Kernel | `4.14.74` |
| Kernel build | `#5 SMP PREEMPT Tue Dec 16 17:01:00 CST 2025` |
| Compiler | `gcc 7.5.0 (Linaro GCC 7.5-2019.12)` |
| Architecture | `aarch64` (4 CPUs: 0–3) |
| Platform string | `Linux-4.14.74-aarch64` (glibc 2.28 verified from `/lib/libc.so.6` -> `libc-2.28.so`) |
| `/etc/version` | `loona_image_2025_12_16_164420 release` |
| `/etc/image_version` | `1.0.72.MII.image` |
| `/etc/image_base_ver` | `1.0.72.MII.image` |
| Robot app | `/app/MII/1.5.22.MII/1.2.82.MII_app` (also older `/app/MII/1.4.78.MII/1.2.53.MII_app`) |
| Python runtime | `/usr/bin/python3` 3.8.12 (GCC 8.2.0), running entry `/app/MII/1.5.22.MII/MII_python/main.py` when graphical mode is active |
| `root` account | `uid=0`, `gid=0`, full capabilities (`CapEff=3fffffffff`), `HOME` unset in graphical runtime, passwd home `/home/root`, shell `/bin/sh` |

### Kernel command line (OBSERVED)

```text
earlycon kgdboc=ttyS0 console=ttyS0,921600 raid=noautodetect
hobotboot.reson=POWER_RESET rootfstype=ext4 rw rootwait root=/dev/mmcblk0p9
video=hobot:x3sdb-mipi320p clk_ignore_unused
```

Key implications: serial console on `ttyS0` at 921600 (getty also enabled on ttyS0 in `/init.rc`), root ext4 on `mmcblk0p9`, display profile `hobot:x3sdb-mipi320p` (320×240 MIPI panel).

### Build manifest (`/etc/manifest.xml`)

Lists hbre components and revisions: `camera`, `diagnose`, `hbmgr`, `hbutils`, `hcp`, `hobotsdk`, `hrsom_utility`, `libalsa`, `libbpu`, `libdisp`, `libhapi`, `libhbipc`, `libion`, `libisp`, `liblog`, `libmm`, `libsecchip`, `libspi`, `libsysnotify`, `libtsn`, `libvio`, `procrank`, `viotool`, plus kernel/uboot/prebuilts. This is a Horizon Robotics (hobot) X3-class platform.

## 2. Storage layout and mounts

Live mounts:

| Device | Mount | FS / options | Size / used (live) |
|---|---|---|---|
| `/dev/root` (`mmcblk0p9`) | `/` | ext4 rw, relatime | 589.5M total / 460.4M used / 116.9M free |
| `/dev/mmcblk0p13` | `/app` | ext4 rw | 1.9G / 1.1G used / 807M free |
| `/dev/mmcblk0p14` | `/factory` | ext4 rw | 6.6M / 78K used |
| `/dev/mmcblk0p15` | `/userdata` | ext4 rw | 4.3G / 46M used / 4.0G free |
| `devtmpfs` | `/dev` | devtmpfs rw | 650.5M |
| `tmpfs` | `/run` | tmpfs rw, nosuid, nodev | 995M |
| `tmpfs` | `/var/volatile` | tmpfs rw | 995M (2.7M used at capture) |
| `tmpfs` | `/media` | tmpfs rw | 995M (empty) |
| `pstore` | `/sys/fs/pstore` | pstore | — |
| `devpts` | `/dev/pts` | devpts | — |
| `adb` | `/dev/usb-ffs/adb` | functionfs | — |

- `/tmp` is a symlink to `/var/tmp` (under `/var/volatile`, i.e. tmpfs).
- `/app/etc` is a symlink to `/userdata/configs` (created/used by `appinit.sh`).
- `/app/MII` contains:
  - `1.5.22.MII/` — current app (`1.2.82.MII_app`, `MII_python`, `lib`, `resource`, `solution_configs`, `root-CA.crt`, `server_host`, `update_server_host`)
  - `1.4.78.MII/` — previous version (`1.2.53.MII_app`, own libs/configs/resources)
  - `lasting_config/loona_language`, `resource/material` symlink
- `/factory` — factory files only (`tof_calib.txt`, lost+found).
- `/userdata` — runtime state: `MII/config`, `MII/log`, `configs`, `cache`, `tof_repair`, logs and our test-created files.
- `lost+found` directories exist on `/app`, `/userdata`, and `/factory`; there is no `/lost+found` in the dumped root directory.

### Boot-mode specifics from `/etc/init.d/1mkfs.sh`

- Script supports eMMC boot (`/sys/class/socinfo/boot_mode == 0`): mounts `app`/`factory` partitions, checks A/B OTA partitions (`hrut_otastatus g partstatus`), runs `fsck.ext4`, mounts `/app` and `/factory`; creates `/userdata` (crypttab/FDE support if present).
- NOR/UBI boot modes exist (`boot_mode` 1/5) for other board variants; Loona uses eMMC mode in current firmware.
- `load_ko.sh` loads Horizon kernel modules from `/lib/modules/4.14.74` (BPU, ISP/VIO, audio, Wi-Fi, display, ToF, sensors, etc. — see [07-capabilities-and-hardware.md](07-hardware-drivers-and-peripherals.md)).

## 3. Runtime state / identity

- Live boot used `/sbin/init --second-stage` (PID 1), `/sbin/init -> /sbin/init-ad`.
- `/init` is a tiny shell script: mounts `devtmpfs` on `/dev`, redirects stdio to `/dev/console`, `exec /sbin/init $@`.
- `/etc/inittab` exists (SysV-style default runlevel 5, `si::sysinit:/etc/init.d/rcS`, getty on ttyS0), but services actually run via `/init.rc` (Android-style service graph) — see [03-startup-scripts.md](04-startup-scripts-and-init.md).
- No systemd. `/etc/init.d/rcS`/`rc` scripts and `/etc/rc?.d` symlinks are mostly legacy; some services are launched from `/init.rc` by calling `/etc/init.d/<script>`.
- Time zone: static `/etc/timezone` contains `Universal`; runtime `/etc/loona_env` sources `/userdata/MII/config/timezone` (`export TZ=<ROBOT_TZ>`), and live date is `+02`. `/etc/localtime` is the 554-byte zone file.

## 4. Other identity/config details

- `/etc/service.json` (`V0.1.0`): Horizon service configuration (enables fw/ts/can_extra, four SPI devices: one `spi_slave` enabled, types 0–3).
- `/etc/spi_dev.json`: maps `spidev_0..3` to `/dev/hobot_spidev0.0`, `/dev/hobot_spidev2.0`, `/dev/hobot_master_spidev0.0`, `/dev/hobot_master_spidev2.0`.
- `/etc/issue` / `/etc/issue.net`: from `/etc/issue` (same 65-byte banner).
- `/verity_key`: 524-byte verity key file at root (not `/etc/verity_key`).
- `/etc/fstab`, `/etc/userfstab`: filesystem table entries (system mounts are managed by init scripts).
- `/app/MII/1.5.22.MII/root-CA.crt`: Amazon Root CA 1 certificate (used for outbound HTTPS, e.g., AWS/cloud).
- `server_host` and `update_server_host` both contain `euloona.keyirobot.cn` (EU cloud/OTA host).
