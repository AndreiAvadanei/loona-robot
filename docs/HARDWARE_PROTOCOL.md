# Loona Hardware Protocol Specification

Source target: `/app/MII/1.5.22.MII/1.2.82.MII_app` (SHA-256 `be60d12bf0939a61b3ef6bbc51a7bd5c51eca30d40508c6f2322f0ca53a22675`).
All constants, struct offsets, framing rules, checksums, and device paths below were verified directly via decompilation and AArch64 disassembly (`llvm-objdump`).

---

## 1. Motion MCU Bus — NXP LPC54113 (SPI + Interrupt Signal)

### 1.1 Linux Device Setup (`main` @ `0x5f58a0`, `spi_transmission` @ `0xfaf4f0`–`0xfb1450`)
- **SPI Device:** `/dev/spidev2.0`
  - `SPI_IOC_WR_MODE32` (`0x40046b05`): `0` (`SPI_MODE_0`)
  - `SPI_IOC_WR_BITS_PER_WORD` (`0x40016b03`): `8`
  - `SPI_IOC_WR_MAX_SPEED_HZ` (`0x40046b04`): `2,000,000` Hz (`0x001e8480`)
  - `SPI_IOC_MESSAGE(1)` (`0x40206b00`): full-duplex `spi_ioc_transfer` with `cs_change = 1`
  - **14-Byte Chunking (`spi_transmission::transfer` @ `0xfae3e0`):** Every SPI transaction (TX or RX clock-out) is split into **≤ 14-byte (`0x0e`) chunks**, calling `SPI_IOC_MESSAGE(1)` with `cs_change = 1` per chunk to stay safely within the NXP LPC54113 Flexcomm 16-byte SPI slave FIFO.
- **Data-Ready Interrupt Driver:** `/dev/lpc54113`
  - Open with `open("/dev/lpc54113", O_RDWR)`. Holding the fd open registers the process with the kernel module so it delivers `SIGUSR1` (`10`) when the MCU has bytes ready to clock out.
  - Install `sigaction(SIGUSR1, &sa, nullptr)` with `SA_SIGINFO | SA_RESTART` (`0x10000004`).
  - Signal handler (`notify_read_lpc54113` @ `0xd84310`) posts a semaphore; the `notify_rx_oneshot_entry` thread pushes **256 bytes of `0xFF`** into the SPI TX queue to clock out incoming MCU frames.
  - In polling mode (`WorkMode == 0`), idle TX clocks out **32 bytes of `0xFF`**.

### 1.2 SPI Packet Framing (`msg::msg_packet` @ `0xfaea10`, `msg::msg_unpack`, `msg::crc16` @ `0xfae1b0`)

1. **Unescaped payload (`raw`):**
   ```text
   Offset  Size  Type       Field
   0       2     uint16 LE  cmd_id
   2       4     uint32 LE  msg_seq (monotonic counter for request/response matching)
   6       N     bytes      payload
   6+N     2     uint16 BE  crc16_ccitt_false(raw[0 .. 6+N-1])
   ```
   - **CRC-16:** CRC-16/CCITT-FALSE (`poly = 0x1021`, `init = 0xFFFF`, MSB-first, no final XOR).
   - Because CRC is appended **big-endian** (`crc >> 8`, `crc & 0xFF`), running `crc16()` over the entire unescaped buffer including the 2 CRC bytes yields `0x0000` on valid frames (verified in `msg::msg_unpack` line 191).

2. **Byte stuffing & framing (`wire`):**
   - Start delimiter: `0x7E` (`'~'`)
   - Escape prefix: `0x7A` (`'z'`)
   - End delimiter: `0x7C` (`'|'`)
   - **Escaped bytes:** `0x7A` (`'z'`), `0x7C` (`'|'`), `0x7E` (`'~'`), and `0xFF` (verified condition: `b == 0xFF || b == 0x7C || (b & 0xFB) == 0x7A`).
     - Encode: emit `0x7A`, then `(uint8_t)(b + 1)` (`0xFF` wraps to `0x00`).
     - Decode: after `0x7A`, emit `(uint8_t)(next_byte - 1)` (`0x00` wraps to `0xFF`).
   - **16-bit alignment padding:** if `wire.size()` is odd, append one trailing `0xFF` byte after `0x7C`.

3. **Request/Response Dispatch (`SerialMessage::send_and_wait` @ `0xd93d70`, `msg::msg_process` @ `0xfb1b10`):**
   - Incoming valid frames first look up `seq = LE32(raw[2..5])` in the pending reply map (`msg::msg_push`).
   - On match, `SerialMessage::send_and_wait` strips the 6-byte header (`cmd_id` + `seq`) and 2-byte CRC trailer, returning only `raw[6 .. size-3]`.
   - Unmatched frames are dispatched as unsolicited MCU reports by `cmd_id = LE16(raw[0..1])`.

---

## 2. Verified LPC54113 Command Table (`cmd_id`)

### 2.1 Linux → MCU Commands

| `cmd_id` | Direction / Type | Payload Layout | Source Symbol |
|---:|---|---|---|
| `0x0001` | Send (no wait) | **22 bytes:** `11 × int16 LE` (`cols[2..12]` of `.txt` animation frame, 100 Hz / 10 ms period). **Stop line:** all zeros except `int16(99)` (`0x0063`) at byte offset `12` (`cols[8]`), sent twice 10 ms apart. | `SendScriptTool::send_line`, `send_stop_line` |
| `0x0005` | Query (`send_and_wait`, 50 ms) | Empty TX → RX `>= 12` bytes: `6 × int16 LE` raw IMU (`ax, ay, az, gx, gy, gz`) | `controller_imu_calibration::get_imu_data` |
| `0x0006` | Query (`send_and_wait`) | Empty TX → RX `>= 16` bytes: Motor & encoder telemetry (see §2.2) | `WheelLeft/Right`, `WaistLeft/Right`, `EarLeft/Right` |
| `0x0007` | Query (`send_and_wait`) | Empty TX → RX `>= 14` bytes: `LE16(rx[12..13])` posture status (`0`→normal/1, `1/2`→fallen/3, `3`→picked-up/4) | `TcpGraphicAcceptClient::get_cur_status` |
| `0x0009` | Send | Wheel target-angle turn packet (`WRITE_WHEEL_TURN`) | `NavigationWrite::write_entry` |
| `0x000e` | Heartbeat (`send_and_wait`, 20 ms, every 500 ms) | **1 byte:** `uint8` calibrated battery % (`1..100`) | `SpiHeartbeat::heartbeat_thread_entry` |
| `0x0011` | Send | **2 bytes:** `int16 LE` Left ear angle (`0..3000`, center `~1500`) | `EarLeft::set_angle` |
| `0x0012` | Send | **2 bytes:** `int16 LE` Right ear angle (`0..3000`, center `~1500`) | `EarRight::set_angle` |
| `0x0015` | Send | Direct wheel/motion control packet (`WRITE_COMMAND 38`) | `NavigationWrite::write` |
| `0x0016` | Query (`send_and_wait`, 100 ms) | Empty TX → RX `>= 2` bytes: `int16 LE` IMU yaw angle | `NavigationRead::read` (`READ_COMMAND 4`) |
| `0x001b` | Send | **2 bytes:** `int16 LE` signed body turn angle `(-180°..+180°]` (DOA orient) | `th1520` DOA orient helper (`0xf27910`) |
| `0x0021` | Send | **2 bytes:** `int16 LE` Left wheel speed (`-1024..+1023`, mapped from `±1.5 m/s` via `convert_wheel_real2dev` in `libNavigation_algorithm.so`) | `WheelLeft::set_speed` |
| `0x0022` | Send | **2 bytes:** `int16 LE` Right wheel speed (`-1024..+1023`) | `WheelRight::set_speed` |
| `0x0023` | Send | **2 bytes:** `int16 LE` Left waist/head-pitch angle (`0..1200`, level `~300..400`) | `WaistLeft::set_angle` |
| `0x0024` | Send | **2 bytes:** `int16 LE` Right waist/head-pitch angle (`0..1200`, level `~300..400`) | `WaistRight::set_angle` |
| `0x0025` | Send | **1 byte:** `uint8` Left wheel lock (`0`/`1`) | `WheelLeft::lock` |
| `0x0026` | Send | **1 byte:** `uint8` Right wheel lock (`0`/`1`) | `WheelRight::lock` |
| `0x0027` | Send / wait | **4 bytes:** `int16 LE` left ear + `int16 LE` right ear | `Ear::set_angle_until_complete` |
| `0x002a` | Send | **4 bytes:** `int16 LE` left waist + `int16 LE` right waist (controls head/body tilt symmetrically) | `Waist::set_angle_all` |
| `0x002d` | Send / wait | **2 bytes:** `int16 LE` right waist angle | `WaistRight::set_angle_until_complete` |
| `0x0045` | Query (`send_and_wait`, 15 ms, up to 3 retries) | **1 byte:** `{0x01}` → Unlock waist motors | `SendScriptTool::unlock_waist_motor` |
| `0x0048` | Query (`send_and_wait`) | Toggle cumulative odometry mode (`AlgTeleOperation`/`AlgExplorationDirection`) | `alg::AlgTeleOperation` |
| `0x0049` | Query (`send_and_wait`, 100 ms) | Empty TX → RX `>= 6` bytes: cumulative wheel odometry | `NavigationRead::read` (`READ_COMMAND 6`) |

### 2.2 Motor & Encoder Telemetry Payload (`cmd_id = 0x0006` response)

| Byte Offset | Type | Field | Verified In |
|---:|---|---|---|
| `0..1` | `int16 LE` | `wheel_left_speed` | `WheelLeft::get_speed` |
| `2..3` | `int16 LE` | `wheel_right_speed` | `WheelRight::get_speed` |
| `4..5` | `int16 LE` | `waist_left_angle` | `WaistLeft::get_angle`, `SendScriptTool::get_whist_angle` |
| `6..7` | `int16 LE` | `waist_right_angle` | `WaistRight::get_angle`, `SendScriptTool::get_whist_angle` |
| `8..9` | `int16 LE` | `ear_left_angle` | `EarLeft::get_angle` |
| `10..11` | `int16 LE` | `ear_right_angle` | `EarRight::get_angle` |
| `12..13` | `int16 LE` | `wheel_left_location` (encoder) | `WheelLeft::get_location` |
| `14..15` | `int16 LE` | `wheel_right_location` (encoder) | `WheelRight::get_location` |

### 2.3 Unsolicited MCU → Linux Reports (`msg::msg_process`)

| `cmd_id` | Meaning |
|---:|---|
| `0x002f` | IMU register dump |
| `0x0030` | IMU calibration sample data |
| `0x0031` | Robot physical status (`up_down` pickup/putdown at payload byte `1` / frame offset `7`, fall/posture, ear rotation) |
| `0x0032` | IMU gyro stream (`x, y, z`) |
| `0x0033` | IMU status error |
| `0x0034` | IMU calibration factors |
| `0x0035` | Ear/Waist hardware error status (`t_ear`, `t_waist`) |
| `0x0038` | Ear cycles & angle diagnostics (`l_cycles, l_invalid, l_angle, r_cycles, r_invalid, r_angle`) |
| `0x0039` | `cmd_head_down_lowest_report` (`payload[0] == 1` → head at lowest stop) |

---

## 3. Sysfs / Input Peripherals

| Peripheral | Linux Path | Format & Notes |
|---|---|---|
| Left Ear LED PWM | `/sys/devices/platform/ear_led_pwm/left_led_pwm_attr` | ASCII decimal `0`–`100` (`EarLeft::_set_brightness`) |
| Right Ear LED PWM | `/sys/devices/platform/ear_led_pwm/right_led_pwm_attr` | ASCII decimal `0`–`100` (`EarRight::_set_brightness`) |
| Battery Gauge (CW2015) | `/sys/class/i2c-dev/i2c-0/device/0-0062/cw2015_cur_percent` | Raw `0..100`; calibrated = `clamp(int(raw * 1.11f - 10.12f + 0.5f), 1, 100)` (`InputBatteryPowerEvent::converter`) |
| Charge Status | `/sys/devices/platform/soc/a5009000.i2c/i2c-0/0-0032/charge_status` | Integer status |
| Charge Type | `/sys/devices/platform/soc/a5009000.i2c/i2c-0/0-0032/charge_type` | Integer type (dock vs USB) |
| Head Touch / Petting | `/sys/class/gpio/gpio27/value` | **Active-low** digital GPIO (`0` = touched, `1` = idle/released), polled at 10 ms (`InputTouchKeyEvent` + `TouchFlagFilter` @ `0xeba3d0`/`0xeba970`: 500 ms hold = touch/petting `0x2714`, <300 ms release = tap, 2nd tap <1000 ms = double-tap `0x2ee4`) |
| Power Key | `/dev/input/event0` | Linux `input_event` |
| CPU Temperature | `/sys/class/thermal/thermal_zone0/temp` | Millidegrees Celsius |
| LCD Backlight | `/sys/devices/virtual/graphics/iar_cdev/iar_backlight` | ASCII decimal `0`–`100` |

---

## 4. Audio DSP — T-Head TH1520 (`/dev/ttyS3`)

- **UART:** `/dev/ttyS3`, **115200 baud**, 8N1, no flow control (`th1520::start` called from `main` with `0x1c200`).
- **Frame Layout (14-byte header + optional payload):**
  ```text
  Offset  Size  Type       Field
  0       4     ASCII      "IMIZ" (0x49, 0x4D, 0x49, 0x5A)
  4       2     uint16 LE  cmd
  6       2     uint16 LE  flags (0 or 1)
  8       2     uint16 LE  payload_len
  10      4     uint32 LE  TX (Linux->DSP): 0x00000000; RX (DSP->Linux): th1520_crc32(header[0..9])
  14      L     bytes      payload (length = payload_len)
  ```
- **TX vs RX Checksum Detail (verified at `0x1093ba0`, `0x1093350`, `0x10941b0`, `0x1095890`, `0x1097d00`):**
  - On **TX** (`connect`, `get_volume`, `set_volume`, `switch_to_static_scene`, `switch_to_dynamic_scene`), `1.2.82.MII_app` writes `0x00000000` into bytes `[10..13]` and sends the vector verbatim via `th1520::send` → `th1520::tx_thread_entry`.
  - On **RX** (`th1520::rx_thread_entry` @ `0x1097d00`), every incoming 14-byte header is validated against `th1520::crc32(header, 10)`.
- **CRC-32 (`th1520::crc32` @ `0x1092360`):**
  - Uses standard IEEE 802.3 reflected table (`0xEDB88320`), initial accumulator `0xFFFFFFFF`.
  - **Custom finalizer:** `return ((int32_t)acc < 0) ? ~acc : (acc + 1);` (verified against `.rodata` table at `0x137d848`).
- **Response mapping:** `rsp_cmd = send_cmd + 0x100`.
- **Key Commands:** `0x0190` (`connect`), `0x0111` (`get_volume`), `0x0112` (`set_volume`), `0x0130` (`switch_to_static_scene`), `0x0131` (`switch_to_dynamic_scene`), `0x0132` (`set_asr`), `0x0134` (`set_work_param` — live ARPABET wake phrases + threshold), `0x0135` (`get_work_param`), `0x0106` (`mic_switch_to_1_2`).

---

## 5. Animation Assets (`.txt` + `.mp4`) & MIPI 320×240 Display (`HB_VOT`)

### 5.1 `.txt` Motor + LED Script (`SendScriptTool::send_script_by_line` @ `0xf0a670`)
- Each line contains **13 whitespace-separated `int16` integers** (`cols[0..12]`), played at **100 Hz (10 ms exact `steady_clock` period)**:
  - `cols[0]`: Left Ear LED brightness (`0..100`) → written to `left_led_pwm_attr`
  - `cols[1]`: Right Ear LED brightness (`0..100`) → written to `right_led_pwm_attr`
  - `cols[2..12]`: `11 × int16 LE` (22 bytes) → sent directly via SPI `cmd_id = 0x0001`.
- Stopping an animation sends the 22-byte stop line (`cols[8] = 99`, all other shorts `0`) twice, 10 ms apart.

### 5.2 `.mp4` Display & Audio (`lv_port_disp_init` @ `0x11d8c20`, `lv_port_disp_vot_send_yuv` @ `0x11d8f70`)
- Material `.mp4` files are **H.264 320×256 `yuv420p` @ 24 fps** + **AAC 16 kHz stereo**.
- **Important:** The robot's CLI `/usr/bin/ffmpeg` binary (4.2.2) is compiled with `--disable-everything` (no `pipe:`, no `-vf scale`, no `s16le`), so playback MUST link directly against the robot's `/usr/lib/libav{format,codec,util}.so*`, `libsw{scale,resample}.so*`, and `libasound.so.2` (exactly as `1.2.82.MII_app` does).
- Physical MIPI panel (`iar_xj3_mipi320p.json`) is **240×320 portrait**; VOT channel 0 expects **256×320 NV12** (`0x1e000` = 122,880 bytes, cropped to `240×320`). `lv_port_disp_vot_send_yuv` rotates `(x, y)` → `(x' = 255 - y, y' = x)` (**90° clockwise**).
- Hardware output symbols live in `/lib/hbmedia/libhbmedia.so`:
  - **Important (`dlopen` dependency order):** `libhbmedia.so` does not declare `libiar.so` or `libtinyalsa.so` in its `DT_NEEDED`, even though `HB_VOT_*` calls `hb_set_video_bufaddr`/`hb_disp_stop`/`hb_disp_close` from `libiar.so` (which in turn calls `buf_dequeue` in `libvio.so` and `pow` in `libm.so.6`). When loading via `dlopen`, preload `libm.so.6`, `libvio.so`, `libiar.so`, `libtinyalsa.so` with `RTLD_LAZY | RTLD_GLOBAL` before `dlopen("libhbmedia.so", RTLD_NOW)`.
  - `HB_VOT_SetPubAttr(0, &pub_attr)` (`0x13fabe8`) — calls `iar_global_init()`, must run before any `HB_VOT_Disable*` in a fresh process.
  - `HB_VOT_Enable(0)`
  - `HB_VOT_SetVideoLayerAttr(0, &layer_attr)` (`0x13fac20`)
  - `HB_VOT_EnableVideoLayer(0)`
  - `HB_VOT_SetChnAttr(0, 0, &chn_attr)` (`0x13fac88`: `256×320`)
  - `HB_VOT_SetChnCrop(0, 0, &chn_crop)` (`0x13faca8`: `240×320`)
  - `HB_VOT_EnableChn(0, 0)` / `HB_VOT_HideChn(0, 2)` / `HB_VOT_ShowChn(0, 0)`
  - `HB_VOT_SendFrame(0, 0, &vot_frame, -1)` where `vot_frame` is `{ void* addr; void* addr1; uint32_t size; }`.
- Audio plays at 16 kHz S16_LE mono via ALSA (`AudioDevicePlay::init_pcm` opens `"default"`, with period `256`; `/etc/asound.conf` also defines `"loop2jack"` for JACK routing).
