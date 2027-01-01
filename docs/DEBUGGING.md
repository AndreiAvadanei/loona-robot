# Debugging guide

How to check every subsystem, offline with `--mock-hw` / `--mock-perception` and sanitizers, or live on the robot.

`ssh loona` below stands for your own SSH alias of the robot. Set `LOONA_ROBOT_HOST` (or `--robot`) to use another name
with the scripts. `$HAL` stands for the installed programs, `/userdata/loona_hal/bin`; `loona-hald-poc` is not installed,
`scripts/run_on_robot.sh` puts it in `/tmp`.

> **Safety:** never modify `/app` or `/init.rc`. To give the robot back to the stock app use
> `scripts/install_permanent_on_robot.sh --disable` (next boot) or `--uninstall` (now).

> **BusyBox:** do not use `ps | grep "[M]II_app"` in an `ssh loona '...'` one-liner: BusyBox `ps` also matches its own
> `sh -c` line and the session kills itself. Use `pidof`.

---

## 0. Start and stop

```bash
ssh loona '/userdata/loona_hal/stop_stack.sh'       # stop the installed stack
ssh loona '/userdata/loona_hal/start_stack.sh'      # start it again
bash scripts/install_permanent_on_robot.sh --status # what is installed and running

bash scripts/run_full_stack_on_robot.sh             # try the current code from /tmp; Ctrl+C restores the installed one
bash scripts/run_daemons_on_robot.sh                # only the two C++ daemons
bash scripts/run_on_robot.sh -- sensors --watch     # only the diagnosis tool
```

Logs are in `/userdata/loona_hal/logs`: `hald.log`, `perceptiond.log`, `intentd.log`, `webapp.log`, `wifi_boot.log`,
`intent_metrics.jsonl`.

### Live monitor

```bash
ssh loona 'python3 /userdata/loona_hal/app/tools/loona_monitor.py'          # live events and state
ssh loona 'python3 /userdata/loona_hal/app/tools/loona_monitor.py --once'   # one snapshot
ssh loona 'python3 /userdata/loona_hal/app/tools/loona_monitor.py --log /tmp/run.jsonl --duration 60'
```

### Talking to a daemon

All three daemons take one JSON object per line on a Unix socket: `/tmp/loona_hald.sock`, `/tmp/loona_perceptiond.sock`,
`/tmp/loona_intentd.sock`. The examples below use this helper:

```bash
rpc() {  # rpc <hald|perceptiond|intentd> '<json>'
  ssh loona "python3 -c '
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(\"/tmp/loona_%s.sock\" % sys.argv[1])
s.sendall(sys.argv[2].encode() + b\"\\n\")
print(s.makefile().readline().strip())' $1 '$2'"
}
rpc hald '{"cmd":"get_state"}'
```

---

## 1. ABI, dynamic linker and vendor libraries

The programs run without `LD_LIBRARY_PATH` (`DT_RPATH` only), every symbol resolves with `RTLD_NOW`, and
`workflow.json` keeps `display.on == false` (no WebSocket plugin).

```bash
bash scripts/run_on_robot.sh -- --self-test
bash scripts/run_on_robot.sh -- --check-hbmedia
bash scripts/run_on_robot.sh -- --check-jack
ssh loona '/userdata/loona_hal/bin/loona-perceptiond --check-vendor-libs /app/MII/1.5.22.MII/lib'
```

Healthy output: `SELF-TEST PASS`, `libhbmedia.so` 16/16 VOT symbols plus `libiar.so`, `libjack.so.0` 13/13 symbols, and
all 7 vendor libraries `OK` (`ALL PASS`).

| Symptom | Cause | What to do |
|---|---|---|
| `undefined symbol: _ZN4Json5ValueaSERKS0_` | `libNavigation_algorithm.so` leaves `libjsoncpp.so.25` out of `DT_NEEDED` | Check the preload of `libjsoncpp.so.25` (`RTLD_NOW \| RTLD_GLOBAL`) in `src/perception_runtime.cpp` |
| `corrupted double-linked list`, or eyes at 0 fps | `jsoncpp` 1.8.x (`libsmartplugin.so`) clashes with 1.9.5 (`libjsoncpp.so.25`) | `libvision_control.so`, `libvivideyes.so`, `libloona_game.so`, `libalgorithm_graphical.so` must be loaded with `RTLD_DEEPBIND` |
| `cannot open shared object file` | Built without `DT_RPATH` | `readelf -d build/aarch64/loona-perceptiond \| grep RPATH` |

---

## 2. Motion MCU (LPC54113): SPI, encoders, IMU, posture, motors

Devices: `/dev/spidev2.0` (2 MHz, 14-byte chunks, `cs_change=1`) and `/dev/lpc54113` (heartbeat, wake and sleep).

With the installed stack stopped:

```bash
bash scripts/run_on_robot.sh -- sensors --watch --interval-ms 200
# Small bench movements; each one stops by itself
bash scripts/run_on_robot.sh -- move --ears 1300 1300 --ms 500
bash scripts/run_on_robot.sh -- move --waist 450 450 --ms 500
bash scripts/run_on_robot.sh -- move --wheels 50 -50 --ms 300
```

```text
  MOTORS: enc=(L:707, R:899) spd=(L:0, R:0) waist=(L:739, R:740) ear=(L:1528, R:1493)
  IMU:    acc=(72, -7, 1004) gyro=(-1050, 280, -210)
  STATUS: posture_raw=0 mapped=1 | spi_rx_ok=4 crc_err=0 | uns_rx=0 up_down=0
```

`crc_err` must stay 0. If `IMU` or `MOTORS` shows `<timeout>`:

1. Another process may hold `/dev/spidev2.0`: `pidof 1.2.82.MII_app loona-hald`.
2. The MCU may still be in `SLEEP` (`0x000d`): reopen `/dev/lpc54113`, or switch `loona-hald` to `WAKEUP` (17000).
3. `az` is about +1000 when she stands (`waist` about 740); `ax` is negative when she leans (`waist < 0`).

While `loona-hald` runs, read through it (1 = motors, 4 = yaw, 6 = odometry, 4150 = corrected IMU):

```bash
rpc hald '{"cmd":"mcu_read","read_cmd":4}'
```

---

## 3. Battery, charger, touch, LEDs, backlight, temperature

These reads are safe while anything runs:

```bash
ssh loona '
  echo "Battery %     : $(cat /sys/bus/i2c/devices/0-0062/cw2015_cur_percent)"
  echo "Charge type   : $(cat /sys/devices/platform/soc/a5009000.i2c/i2c-0/0-0032/charge_type) (0=none, 1=USB, 2=dock)"
  echo "Charge status : $(cat /sys/devices/platform/soc/a5009000.i2c/i2c-0/0-0032/charge_status)"
  echo "Touch GPIO27  : $(cat /sys/class/gpio/gpio27/value) (0=touched, 1=free)"
  echo "LCD standby   : $(cat /sys/devices/virtual/graphics/iar_cdev/iar_panel_standby)"
  echo "LCD backlight : $(cat /sys/devices/virtual/graphics/iar_cdev/iar_backlight)"
  echo "CPU temp (mC) : $(cat /sys/class/thermal/thermal_zone0/temp)"
'
bash scripts/run_on_robot.sh -- led-demo --cycles 1
```

Touch is active-low. `TouchFlagFilter` needs 500 ms of contact for `10004` (touch) and 1000 ms of release for `11004`
(end of touch); two quick taps (each under 300 ms, less than 1000 ms apart) give `12004` (pat on the head).

---

## 4. Audio DSP (TH1520, `/dev/ttyS3`): wake word, direction, volume, scenes

```bash
bash scripts/run_on_robot.sh -- th1520                                  # version, volume, wake word setup
bash scripts/run_on_robot.sh -- th1520 --scene static --scene dynamic   # acoustic scenes
```

```text
[th1520] version(0x0114): 1.1.26.MII.th1520
[th1520] current volume: 33
[th1520] KWS init: set_asr=OK fullspeed=OK work_param=OK
```

- `Connect` (`0x0190`) is answered only after a cold start of the DSP. When it already runs it ignores `0x0190` but
  answers `0x0114` (version), `0x0111` (volume), `0x0132` (`SetAsr`), `0x0105` (`Fullspeed`), `0x0134` (`SetWorkParam`).
- The wake word has two stages. The DSP (0.60 at full speed, 0.85 one-way while sleeping) sends `0x0222` (score, float32)
  and `0x0221` (raw direction 0..359, turned into body degrees with `raw - 45`). `BehaviorEngine` then compares the score
  with `cur_rsp.wake_up_threshold`.

Wake her without speaking (score 0.96, straight ahead):

```bash
rpc hald '{"cmd":"inject_inner","inner_code":400110,"param_hex":"8fc2753f","doa_raw":45}'
```

Inspect or switch active language, TinyASR models, and live TH1520 wake phrases:

```bash
rpc intentd '{"cmd":"get_language"}'
rpc intentd '{"cmd":"set_language","default_language":"pl","ui_language":"auto"}'
rpc intentd '{"cmd":"stt_models_status"}'
rpc hald '{"cmd":"set_wake_phrases","phrases":[{"phonemes":"hh ah l ow l uw n ah","thresh_offset":0.0,"major":1},{"phonemes":"hh ey l uw n ah","thresh_offset":-0.05,"major":1}]}'
```

---

## 5. Screen (`HB_VOT`), sound (JACK and ALSA), animations

```bash
M=/app/MII/1.5.22.MII/resource/material
bash scripts/run_on_robot.sh -- --bench-mp4 $M/AST_F_heart_1/AST_F_heart_1.mp4   # decoding only, screen untouched
ssh loona 'jack_lsp -c && amixer cget numid=4'                                    # JACK ports, ALSA volume
bash scripts/run_on_robot.sh -- play G_starting_up_2_1                            # screen, sound, motors, LEDs
bash scripts/run_on_robot.sh -- play AST_F_heart_1 --no-motors                    # safe on a desk
rpc hald '{"id":1,"cmd":"audio_status"}'
```

- Healthy playback ends with `Video finished: N frames rendered, 0 dropped` and `Motors/LEDs finished: M / M frames`.
- With `loona-hald` running, `jack_lsp -c` shows both `loona_hald_audio:output_loona_hald_audio -> system:playback_1` and
  `system:capture_1 -> loona_hald_audio:input_loona_hald_audio`.
- Black screen: `iar_panel_standby` must be 0 and `iar_backlight` above 0.
- No sound: `jackd` must run at 16000 Hz and `amixer cget numid=4` must be above 0 (at most 255).

---

## 6. Behaviors (`BehaviorEngine`, `material.db`)

Every transition is an event (`mode_changed`, `play_rsp`, `alg_diff`, `doa_turn`, `comm`, `taskline`, `tof_sleep`,
`charge_status`, `send_os`); the live monitor shows them. State and manual control:

```bash
rpc hald '{"cmd":"get_state"}'
rpc hald '{"cmd":"switch_mode","mode_id":2}'          # 2 face, 16000 sleep, 17000 wake up, 18000 charging
rpc hald '{"cmd":"play_rsp","rsp_id":912311}'
rpc hald '{"cmd":"inject_event","event_code":10004}'  # 10004 touch, 20008 cliff
rpc hald '{"cmd":"stop"}'                             # stops playback and wheels at once
```

The same thing offline, repeatable, on any computer that has the unpacked robot file system (see the README):

```bash
MAT=../system/rootfs/app/MII/resource/material/1.2.70.MII.material
./build/host/loona-hald --mock-hw --seed 42 --db $MAT/material.db --materials $MAT
```

With `--mock-hw` the extra command `mock_sensor` simulates touch, battery, dock, pick-up, fall and ear shake.

---

## 7. Perception: camera (BF2253L), BPU, distances (VL53L5CX), navigation, eyes

```bash
rpc perceptiond '{"cmd":"status"}'
ssh loona '
  tail -n 30 /userdata/MII/log/algorithm/vivideyes_log.txt
  tail -n 30 /userdata/MII/log/algorithm/FastddsDomainSHM.log
  ls -la /tmp/loona_vivideyes_nv12.bin /dev/shm/fastrtps_*'
```

| Symptom | Check | Fix |
|---|---|---|
| The camera does not start | `gpio51` and `mipi_host0..3/param/stop_check_instart` | `echo 0 > /sys/class/gpio/gpio51/value` and `echo 1 > /sys/class/vps/mipi_host{0..3}/param/stop_check_instart` |
| The distance sensor does not answer | `vl53l5cx_is_alive` in `perceptiond.log` | `devmem 0xA60041b8 32 0xc7; devmem 0xA60040c4 32 0x10F`, then pulse `gpio50` 1 to 0 |
| FastDDS does not connect publisher and subscriber | `FastddsDomainSHM.log` | `rm -f /dev/shm/fastrtps_*` before starting |
| No eye frames although `vivideyes_log.txt` is fine | `/tmp/loona_vivideyes_nv12.bin` must be 230400 bytes; `readlink -f /tmp` | `libvivideyes.so` needs `RTLD_DEEPBIND`; `loona-hald` must accept `realpath("/tmp")` |
| `HUMAN_FOLLOW_*` fills the vendor log | Normal while tracking | `grep -v HUMAN_FOLLOW` |

---

## 8. Network isolation, memory, CPU

```bash
ssh loona '
  H=$(pidof loona-hald); P=$(pidof loona-perceptiond)
  netstat -tulnp | grep -E "hald|perceptiond" || echo "no ports open"
  ls -la /proc/$H/ns/net /proc/$P/ns/net    # must differ
  for p in $H $P; do grep -E "^(Name|Threads|VmRSS):" /proc/$p/status | tr "\n" " "; echo; done'
```

Measured: `loona-hald` about 150 MB, `loona-perceptiond` about 90 MB, no TCP or UDP port in either.

---

## 9. Conversation (`loona-intentd`)

```bash
rpc intentd '{"id":1,"cmd":"status"}'                                       # connections, counters, latencies
rpc intentd '{"id":2,"cmd":"utterance","text":"how much battery is left"}'  # as if she heard it
rpc intentd '{"id":3,"cmd":"say","text":"Hello!"}'                          # speaks through the configured voice
ssh loona 'tail -n 20 /userdata/loona_hal/logs/intent_metrics.jsonl'
```

Without a robot and without API keys: `python3 intent/loona_intentd.py --mock-providers --text-cmd "tell me a joke"`
(needs `loona-hald --mock-hw` running), or the whole loop in `tests/test_intent_loop.py`.

---

## 10. Before a deployment

```bash
make -j4 EXTRA_CXXFLAGS="-Werror" test

make -j4 BUILD_DIR=build/asan \
  EXTRA_CXXFLAGS="-O1 -g -fsanitize=address,undefined -fno-omit-frame-pointer -Werror" \
  EXTRA_LDFLAGS="-fsanitize=address,undefined" test

make -j4 BUILD_DIR=build/tsan \
  EXTRA_CXXFLAGS="-O1 -g -fsanitize=thread -fno-omit-frame-pointer -Werror" \
  EXTRA_LDFLAGS="-fsanitize=thread" test

for t in tests/test_*.py; do python3 "$t" || echo "FAILED: $t"; done
bash scripts/build_all_aarch64.sh
bash tests/rehearse_install.sh
```
