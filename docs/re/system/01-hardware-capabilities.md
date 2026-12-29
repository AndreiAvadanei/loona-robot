# 18 — Robot Hardware Capabilities

**Snapshot date:** 2026-12-25  
**Method:** live read-only inspection over the persistent root SSH server (`ssh loona`, port `2222`) using `/proc`, `/sys`, `/dev`, `dmesg`, `df`, and `lsmod`.  
**Device software:** image `1.0.72.MII.image`, app `1.2.82.MII.program`, kernel `4.14.74` aarch64.

Evidence is **OBSERVED live** unless marked unknown.

---

## 1. Summary

| Capability | Value |
|---|---|
| SoC | Horizon Robotics **Hobot X3 SOC MP DVB** (`hobot,x3-soc`; kernel BSP paths reference `x3m_bsp`) |
| CPU | **4× ARM Cortex-A53**, ARMv8-A aarch64 |
| CPU clock | 240 / 500 / 800 / 1000 / 1200 MHz scaling; 1500 MHz boost listed; current max 1200 MHz |
| RAM | **2 GB** (`MemTotal: 2,037,388 kB`, no swap) |
| Storage | **7,471,104 KiB ≈ 7.13 GiB eMMC** (8 GB class) |
| Display | MIPI DSI panel **240×320** (driver output 256×320); framebuffer `256×320×32bpp` |
| 3D GPU | **No dedicated GPU driver or DRM render node exposed** in this firmware |
| AI acceleration | **2 BPU cores** (`bpu_core0`, `bpu_core1`) |
| Media acceleration | VPU, JPU, IPU, ISP, GDC, DWE, SIF, PYM |
| Camera | **BF2253L** sensor, 1600×1200, 10-bit, I²C `1-006d` |
| Audio | `hobotsnd0` playback/capture cards + speaker/mic soft-volume stack |
| Wi-Fi | Broadcom `bcmdhd` SDIO driver, `wlan0` |
| Bluetooth | Broadcom `hci0`; `bcm43013a.hcd` patchram on `ttyS1` |
| Battery | Li-ion `rk-bat` with CW2015 fuel gauge; 12.07 V at sample |
| Thermal | `soc-thermal` ≈ 43.7 °C; `rk-bat` ≈ 18.8 °C |
| OS | Linux `4.14.74` aarch64, glibc 2.17, BusyBox 1.29.2, Python 3.8.12 |

---

## 2. SoC and CPU

Device tree:

```text
/proc/device-tree/model:      Hobot X3 SOC MP DVB
/proc/device-tree/compatible: hobot,x3-soc
```

`/proc/cpuinfo` reports four processors:

```text
processor       : 0..3
CPU implementer : 0x41        (ARM)
CPU architecture: 8           (ARMv8)
CPU variant     : 0x0
CPU part        : 0xd03       (Cortex-A53)
CPU revision    : 4
Features        : fp asimd evtstrm crc32 cpuid
```

CPUFreq (`cpu0/cpufreq`, all four CPUs share the policy):

| Setting | Value |
|---|---|
| `scaling_available_frequencies` | `240000 500000 800000 1000000 1200000` kHz |
| `scaling_boost_frequencies` | `1500000` kHz |
| `scaling_max_freq` | `1200000` kHz |
| `scaling_min_freq` | `240000` kHz |
| `scaling_governor` | `ondemand` |
| `scaling_driver` | `cpufreq-dt` |
| `cpuinfo_cur_freq` at sample | `1000000` kHz |

Device-tree nodes also expose `cpu_opp_table`, `cpu_opp_table_dc`, `cpu_pd_reg_dc`, and `cnn0_opp_table_*` / `cnn1_opp_table_*` for the AI cores.

---

## 3. Memory

```text
MemTotal:        2037388 kB     (~1.94 GiB / 2 GB class)
MemAvailable:    1285888 kB     at sample
SwapTotal:             0 kB     (no swap)
```

Tmpfs mounts (e.g. `/run`, `/var/volatile`, `/media`) each show 994.8 MB capacity based on half of RAM.

---

## 4. Storage (eMMC)

`/proc/partitions` reports `mmcblk0` as `7471104` KiB ≈ **7.13 GiB** (8 GB-class eMMC), plus `mmcblk0boot0`, `mmcblk0boot1`, `mmcblk0rpmb`, and `ram0`–`ram15`.

Mounted filesystems at snapshot:

| Device | Mount | Size | Used | Avail | Use |
|---|---|---:|---:|---:|---:|
| `/dev/root` | `/` | 589.5 MB | 460.4 MB | 116.9 MB | 80% |
| `/dev/mmcblk0p13` | `/app` | 1.9 GB | 1.1 GB | 807.3 MB | 58% |
| `/dev/mmcblk0p14` | `/factory` | 6.6 MB | 78 KB | 5.9 MB | 1% |
| `/dev/mmcblk0p15` | `/userdata` | 4.3 GB | 50.3 MB | 4.0 GB | 1% |
| tmpfs | `/run` | 994.8 MB | 64 KB | 994.8 MB | 0% |
| tmpfs | `/var/volatile` | 994.8 MB | 1.7 MB | 993.1 MB | 0% |
| tmpfs | `/media` | 994.8 MB | 0 | 994.8 MB | 0% |

---

## 5. Graphics, Display, and Media Accelerators

### 5.1 3D GPU

No dedicated 3D GPU driver or device node is exposed in this firmware:

- `lsmod` contains no Mali, PowerVR, Adreno, or galcore module.
- `/sys/class/drm` contains only `version` (`drm 1.1.0 20060810`); no `card0`/`renderD*` nodes.
- There is no `/dev/dri` device.
- dmesg shows no GPU driver probe.

If the SoC has a 3D GPU block, it is not enabled/visible to Linux in this image.

### 5.2 Display

| Item | Value |
|---|---|
| Controller | IAR display pipeline (`iar`, `iar_cdev`, `iar_mmap`, `hobot_fb`), output `OUTPUT_MIPI_DSI` |
| Panel | MIPI DSI LCD, driver config **240×320** (`video_240x320`) |
| Driver output size | **256×320** |
| Framebuffer | `/dev/fb0`, name `x2-fb`; `virtual_size 256,320`; `32 bpp`; stride `1024`; mode `U:256x320p-213` |
| Pixel clock | ~13,714,286 Hz |
| Backlight | `/sys/devices/virtual/graphics/iar_cdev/iar_backlight` (brightness setting) |
| Other display devices | `/dev/iar_cdev`, `/dev/iar_channel_0..3` |

### 5.3 Accelerators

| Block | Kernel modules / devices | Notes |
|---|---|---|
| **BPU (AI)** | `bpu`, `bpu_core0`, `bpu_core1`; `bpu_cores`, `bpu_framework`; DT `cnn0_pd`, `cnn1_pd`, `cnn*_opp_table_*` | **2 BPU cores** exposed; TOPS not reported via sysfs |
| **VPU** | `hobot_vpu`, dmesg `[VPUDRV]` | Hardware video codec block (exact codec/profile support not enumerated) |
| **JPU** | `/dev/jpu`, `hobot_jpu`, dmesg `[JPUDRV]` | Hardware JPEG codec |
| **ISP** | `hobot_isp`, `hobot_isp_log`, V4L2 nodes | Camera ISP, 1600×1200 10-bit path |
| **IPU** | `hobot_ipu`, `/dev/ipu_s0`, `/dev/ipu_us`, `/dev/ipu_ds0..4` | Image processing unit |
| **GDC** | `hobot_gdc`, `/dev/gdc0`, `/dev/gdc1` | Geometric distortion correction |
| **DWE** | `hobot_dwe`, `/dev/dwe_sbuf0..7` | Dewarp engine |
| **PYM** | `hobot_pym` | Pyramid processing |
| **SIF** | `hobot_sif`, `/dev/sif_ddr_input` | Sensor interface |

### 5.4 Camera

- Sensor driver/device: **`bf2253l`** at I²C address `0x6d` (`/sys/bus/i2c/devices/1-006d/name`).
- dmesg: `camera_i2c_open come in sensor_name bf2253l sensor_addr 0x6d`; active **1600×1200**, 10-bit, MCLK 24 MHz.
- Eight V4L2 nodes `/dev/video0`–`/dev/video7` (`isp_v4l2-vid-cap`), plus ISP/lens/sensor subdevices.

---

## 6. Audio

- ALSA cards:
  - `0 [hobotsnd0]` — main audio card
  - `1 [Loopback]` — ALSA loopback
- PCM/control devices: `/dev/snd/controlC0`, `pcmC0D0p/c`, `pcmC0D1p/c`, `controlC1`, `pcmC1D0p/c`, `pcmC1D1p/c`, `timer`.
- Kernel modules: `hobot_snd_96`, `hobot_cpudai`, `hobot_dma`, `snd_soc_th1520`, `snd_aloop`.
- Userspace: `spk_softvol`, `mic_softvol`, `jackd` (ALSA default, 16 kHz, period 320, 4 periods), `loop2jack`.
- Dedicated speaker/microphone hardware controlled through ALSA mixer and the robot audio daemons.

---

## 7. Connectivity and Buses

### 7.1 Wi-Fi and Bluetooth

| Interface | Details |
|---|---|
| Wi-Fi | `wlan0`; Broadcom `bcmdhd` SDIO driver; cfg80211; firmware loaded by `dhd` |
| Bluetooth | `hci0`; `brcm_patchram_plus` loads `/etc/firmware/bcm43013a.hcd` on `ttyS1` (921600 baud), indicating Broadcom BCM43013A-series Bluetooth |
| Network config | `wpa_supplicant` on `wlan0`, `udhcpc`, `mdnsd` |

### 7.2 USB

- USB gadget stack: `libcomposite`, `usb_f_fs` (ADB), `usb_f_ecm`, `usb_f_rndis`, `u_ether`.
- `/dev/usb-ffs/adb` mount, `adbd` running; TCP listener on `5555` and `5037` localhost.

### 7.3 Low-speed I/O

| Bus / device | Details |
|---|---|
| I²C | 4 adapters (`i2c-0`, `i2c-1`, `i2c-4`, `i2c-5`); devices `0-0032 power_mcu`, `0-0062 cw2015`, `1-006d bf2253l` |
| UART | `ttyS0` console/getty, `ttyS1` Bluetooth HCI, `ttyS3` |
| SPI | `hobot_spidev`, SPI master/slave classes, `spidev` |
| GPIO/PWM | `gpiochip0`, `pwm`, `ear_led_pwm` module for ear LEDs |
| Other | `watchdog`/`watchdog0`, `rtc0`, `pinctrl`, `regulator`, `extcon`, `pmsg`, `hmipc` |

---

## 8. Sensors, Power, and Thermal

### 8.1 Power and battery

- `power_supply` device: `rk-bat` (battery).
- Fuel gauge: **CW2015** at I²C `0-0062`; driver `cw2015_battery`.
- Power/control MCU: **NXP LPC54113** (`lpc54113`, `power_mcu` at I²C `0-0032`).
- Snapshot `rk-bat` uevent:

```text
POWER_SUPPLY_NAME=rk-bat
POWER_SUPPLY_CAPACITY=99
POWER_SUPPLY_STATUS=Discharging
POWER_SUPPLY_HEALTH=Good
POWER_SUPPLY_PRESENT=1
POWER_SUPPLY_VOLTAGE_NOW=12072000   (12.072 V)
POWER_SUPPLY_TIME_TO_EMPTY_NOW=118  (minutes)
POWER_SUPPLY_TECHNOLOGY=Li-ion
POWER_SUPPLY_TEMP=188               (1.88 °C? 18.8 °C depending scale)
```

> Note: battery percentage readings varied during the live session: protocol GET_INFO reported 72%, and init logs showed 51%→47%→42% earlier, while sysfs `rk-bat` later reported 99%. Treat the fuel-gauge/sysfs value as approximate until characterized; the pack is Li-ion around 12 V nominal (likely 3S).

### 8.2 Thermal and input

- Thermal zones:
  - `thermal_zone0`: `soc-thermal` — **43.7 °C** at snapshot
  - `thermal_zone1`: `rk-bat` — **18.8 °C** at snapshot
- IIO device: `iio:device0` → `a1009200.pvt_vm` (SoC process/voltage/temperature monitor).
- Input devices: only `power_key` (`/devices/virtual/input/input0`, handler `kbd event0`).
- Ear LED PWM: `ear_led_pwm` module.

---

## 9. OS and Runtime Context

| Item | Value |
|---|---|
| Hostname | `loona` |
| Kernel | `Linux 4.14.74 #5 SMP PREEMPT Tue Dec 16 17:01:00 CST 2025 aarch64` |
| Userland | glibc 2.17, BusyBox v1.29.2 |
| Python | 3.8.12 (`/usr/bin/python3`) |
| App entry | `/app/MII/1.5.22.MII/MII_python/main.py` |
| Working dir | `/app/MII/1.5.22.MII` |
| Init | Android-style `/init.rc` services, PID 1 `/sbin/init --second-stage` |
| Persistent access | Key-based OpenSSH 7.8p1 on port `2222` (`ssh loona`), auto-started via `/etc/init.d/loona_sshd` + `/etc/init.d/appinit.sh` hook |

---

## 10. Practical Implications

- **No hardware 3D GPU path** is available to applications in this firmware; UI/graphics are drawn through the IAR framebuffer/display pipeline (256×320×32bpp).
- **AI/BPU acceleration exists** (2 cores) and may be usable from robot firmware/services, but is not exposed through the standard graphical-programming `module.Module()` API.
- **VPU/JPU/IPU/ISP** provide hardware video/JPEG/camera acceleration; the camera pipeline is 1600×1200, while the display is only 240×320, so preview/UI feeds are downscaled.
- **2 GB RAM** is shared with the large MII app (~1–2 GB virtual, hundreds of MB RSS observed); avoid memory-heavy workloads.
- **Only ~4.0 GB free on `/userdata`** and ~807 MB free on `/app`, ~117 MB free on `/`; large test bundles/logs should go to `/userdata` or be cleaned up.
- **Power:** Li-ion pack, CW2015 gauge, LPC54113 power MCU; thermal `soc-thermal` was ~44 °C at idle-ish test conditions but init logs earlier showed CPU temps ~87–92 °C under load, so sustained heavy workloads/charging should be monitored.

---

## 11. Unknowns / Not Exposed

- Exact BPU TOPS/clock/architecture and VPU codec/profile capabilities are not reported in sysfs and were not verified from firmware binaries.
- Whether a 3D GPU exists in the SoC silicon but is disabled in this image.
- Exact Wi-Fi chip model (driver is Broadcom `bcmdhd`; Bluetooth patchram file is `bcm43013a.hcd`).
- Battery capacity (mAh/Wh) and exact cell configuration; voltage ~12 V suggests 3S Li-ion, not confirmed by pack data.
- Exact audio codec hardware details beyond `snd_soc_th1520` and `hobot_snd_96`.
- Full sensor inventory beyond I²C `power_mcu`, `cw2015`, `bf2253l`, and `pvt_vm` IIO.

---

## 12. Evidence Commands Used

```text
cat /proc/device-tree/model /proc/device-tree/compatible
cat /proc/cpuinfo
cat /proc/meminfo
df -h; cat /proc/partitions
lsmod; ls /dev; ls /sys/class/drm
cat /sys/devices/system/cpu/cpu0/cpufreq/*
cat /sys/class/graphics/fb0/{name,virtual_size,bits_per_pixel,stride,modes}
dmesg | grep -iE 'gpu|mali|vpu|jpu|bpu|ipu|gdc|isp|iar|dhd|bcmdhd|brcm|isp_drv|JPUDRV|VPUDRV'
ls /sys/bus/i2c/devices; cat /sys/bus/i2c/devices/*/name
cat /proc/asound/cards; ls /dev/snd
cat /sys/class/power_supply/rk-bat/uevent
cat /sys/class/thermal/thermal_zone*/type /sys/class/thermal/thermal_zone*/temp
```
