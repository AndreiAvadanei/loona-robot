# Loona Behavior Engine, Sensors & TH1520 KWS/DOA Specification

Verified specification extracted from `/app/MII/1.5.22.MII/1.2.82.MII_app`, `libtransition_generator.so`, and `material.db` (`1.2.70.MII.material`).
This document is the authoritative contract for `loona-hald` (Step 1).

---

## 1. `material.db` In-Memory Graph (`MaterialDb`)

Stock `1.2.82.MII_app` runs 10 SQLite queries across a 5-worker thread pool on every state and `rsp` transition.
`loona-hald` preloads all tables **once at startup** (read-only) into flat hash maps/vectors for **O(1) sub-microsecond** lookups and zero runtime disk I/O.

### 1.1 Personality (`rsp_type`) Resolution (2-Tier Only)
- Base personality `behavior` (`0` quiet, `1` chatty, `2` affectionate) + `+10` shift when `version_flag == 1` (`10/11/12` astronaut variants).
- Exact fallback order in `rsp`, `rsp_alg`, and `osg_os`:
  1. Exact match `rsp_type == target_behavior`
  2. Direct fallback `rsp_type == 0` (no intermediate `110->100` or `role` table fallback)
- If `rsp` lacks both `target_behavior` and `0`, `get_DBRsp()` returns `nullptr`. Missing `rsp_alg` or `osg_os` simply leaves those lists empty.

### 1.2 State Selection (`state_type` Fallback: `3 -> 2 -> 1`)
- **`state_type == 3` (boot-once):** eligible once per `mode_id` per process lifetime (tracked in `startup_done_modes_`). Falls through to `2` if absent or already run.
- **`state_type == 2` (enter):** uniform random among `state_type == 2` rows for `mode_id`. Falls through to `1` if absent.
- **`state_type == 1` (natural/idle):** uniform random among `state_type == 1` rows for `mode_id`, excluding `cur_state_id` when `count > 1`.
- Special explicit `state_type` queries:
  - `5`: wakeup state (mode `1` entry from `controller_wakeup`)
  - `6`: dock-charge wakeup state (`controller_charge_fg` -> mode `1`)
  - `11`: quiet-mode reason marker (`reason = 6` when switching to mode `60`)
- Note: `state.weighting` and `state.is_recession` columns exist in `material.db` schema but are **never queried** by stock `1.2.82.MII_app` (preserved in `MaterialDb` struct for optional future weighting, disabled by default to match stock 100%).

### 1.3 Strict Event Dispatch Pipeline (`ControllerRoleBase`)
For each incoming `ResponseEvent(event_code, param)`:
1. **Powerkey press mask:** While `KEY_POWER` is held (`InnerEvent 76`), drop all non-`10000` events.
2. **Stale mode-crossing `99999` drop:** Drop `99999` flagged as crossing a mode boundary.
3. **Snapshot `rsp_communication` BEFORE `ignore`:** Collect all `end_communication_id` matching `(cur_state, cur_rsp_id or 0, event_code)` (including `event_group` join when `egroup_code != 0`). Emitted in post-processing even if later dropped.
4. **`ignore` table:** If `(cur_state_id, event_code)` is in `ignore`, drop.
5. **`block` table:** Compute `elapsed_ms` since `cur_rsp` playback start (`play_srt_tp`). Parse `block_info` triplets `(ev_code, srt_ms, end_ms)`. If any matches `ev_code` with `srt_ms <= elapsed_ms <= end_ms`, drop.
6. **`accumulate` table (per `mode_id`, NOT `state_id`):**
   - Look up all rows in `accumulate` for `(cur_mode_id, event_code)`, shuffle with MT19937.
   - If ALL matching rows have `mode_out_clear != 0`, mark `event_code` for erasure on mode exit.
   - **Check cooldown BEFORE incrementing:** if `now_ms <= state.next_allowed_ms`, drop immediately without incrementing!
   - Increment `state.count` (`-1 -> 1`, else `count + 1`).
   - Find first shuffled row with `row.max_count == state.count`. If matched:
     - If `row.count_zero == 1`, reset `state.count = -1`.
     - Set `state.next_allowed_ms = now_ms + row.cool_down_time`.
     - Switch directly to `row.state_id` (`switch_state_plus` — in-mode or cross-mode) and mark handled.
7. **Stale `rsp_id` check on `99999`:** `99999` carries 8-byte LE `finished_rsp_id`. Drop if `finished_rsp_id != 0 && finished_rsp_id != cur_rsp_id`.
8. **Global `ControllerBase` overrides:**
   - `10000` (`KEY_POWER_TRIGGER`) -> sleep mode `16000` (or wake -> `17000` when in sleep/charge)
   - `10010` (`LINE_CHARGE`) / `10011` (`BASE_CHARGE`) -> charge mode `18000` (param `1` or `2`)
   - `40000` (`VC_AROUSAL`) -> voice mode `4` (unless excluded/blocked)
   - `10061` -> restore (`11000`); `91007`/`91012` -> IMU/dir calib (`4000`/`5000`, if battery >= 30%)
9. **Candidate transition lookup (`DBState::get_response`):**
   - Collect all `(srt_rsp_id == 0 || srt_rsp_id == cur_rsp_id)` rows for `event_code` across `rsp_mode` (`type=3`), `rsp_state` (`type=2`), `rsp_rsp` (`type=1`).
   - Shuffle uniformly with MT19937.
   - Apply **`handle_rsp_state_by_probability`** across `type == 2` entries:
     - Group `type == 2` candidates by distinct `probability` key (`0..100`).
     - If key `100` exists: deterministically pick a candidate from bucket `100`.
     - Else if > 1 distinct non-zero keys exist: sum **distinct keys ONCE** (`sum(k)`), draw `r ∈ [1, sum]`, pick first bucket with cumulative sum `>= r`, pick uniformly within that bucket.
   - **Strict priority:**
     - **P1 `rsp_mode` (`type == 3`)**: switch mode (`60` Quiet attaches reason `4` on `99995`, `6` on `state_type==11`, else `5`; `40` LowBattery attaches `2` on `10014`, else `3`).
     - **P2 `rsp_state` (`type == 2`)**: if `end_state_id == 0`, pick random `state_type == 1` idle state (excluding current); else `switch_state_plus(end_state_id)` (same-mode or cross-mode).
     - **P3 `rsp_rsp` (`type == 1`)**: stop old `rsp` and play `end_rsp_id`.
10. **Post-process:** Dispatch snapshotted `rsp_communication` IDs and `taskline_event_group` IPC notifications.

### 1.4 `alg_attr` (`0..3`) Continuity & Priority Diffing
`attr_id` is a 2-bit mask:
- **Bit 0 (`1`, `3`) = Continuous**: kept running across consecutive `rsp_id`s when both reference the same `alg_id`.
- **Bit 1 (`2`, `3`) = High-Priority**: started/inited **first** (ascending `alg_id`), stopped/deinited **last** (descending `alg_id`).
- `stop_set  = cur_algs \ { a ∈ next_algs | (a.attr & 1) != 0 }` -> execute `normal (desc) ++ high (desc)`.
- `start_set = new_algs \ { a ∈ prev_algs | (a.attr & 1) != 0 }` -> execute `high (asc) ++ normal (asc)`.

### 1.5 `osg_os` Inner-OS Scheduling
- On `rsp` load: pick 1 random `osg_id` from `rsp_osg`, load `(os_id, start_time, stop_time)` from `osg_os` (`target_behavior -> 0`).
- Build sorted timeline: `START(op=0)` at `start_time`; `STOP(op=1)` at `stop_time` only if no other `os_id` covers `stop_time` and no duplicate `STOP` exists at `stop_time`.
- On early preemption, immediately emit `STOP(op=1)`.

---

## 2. `PlayTool` & `TransitionGenerator` Contract

- **`PlayType` execution order:** `0=TXT`, `1=MP4`, `2=ALG` (sorted ascending on start; stopped in parallel on `do_stop`).
- **Exact waist handling in `SendScriptTool`:**
  - Query current MCU waist angles `(cur_l, cur_r)` (fallback `(300, 300)`).
  - **`is_adjust_waist == 1`:** Skip `TransitionGenerator`. Compute `delta = cur_l - script[0].waist_l`, add `delta` to BOTH `waist_l` (`col[4]`) and `waist_r` (`col[5]`) on frames `0 .. total-2` (NOT the final frame).
  - **`is_adjust_waist != 1`:** Run `TransitionGenerator` over first **`N = 20` frames** (`N = 50` in mode `80` `ControllerAccompany`), replacing frames `0 .. N-1` in-place so total script duration and `.mp4` A/V sync remain identical:
    - If `cur_l <= 1300 && cur_r <= 1300`: ramp `col[4..5]` from `(cur_l, cur_r)` to `(end_l, end_r)` where `end_x = (script[N-1][x] == 0 ? 300 : script[N-1][x])`.
    - Else fallback to last valid non-zero frame of previous script (or `300`).
    - Both exact stock integer-step (`step = abs(start - end) / (N - 2)`) and rounded linear modes supported (rounded eliminates final-frame truncation snap while matching start/end identically).
- **Preemption vs Normal EOF:**
  - Normal EOF emits `ResponseEvent(99999)` with **8-byte LE `rsp_id`** payload.
  - Preemption suppresses `99999` and sends the 22-byte SPI stop line (`cmd_id = 0x0001`, `col[8] = 99`) **TWICE** separated by **10 ms**.
  - `.mp4` EOF emits `ResponseEvent(99998)`.

---

## 3. Sensors, Touch, PowerKey, Battery & MCU Events

### 3.1 Head Touch (`TouchFlagFilter`, GPIO27 Active-LOW, 10 ms / 100 Hz)
- `0` = touched, `1` = released.
- `10004` (`TOUCH`): held `0` continuously for **500 ms**.
- `11004` (`STOP_TOUCH`): after `10004`, held `1` continuously for **1000 ms** (lifts < 1000 ms keep petting active).
- `12004` (`PAT_HEAD`): **2 taps**, each lasting **`1..299 ms`**, with **`1..999 ms`** between 1st release and 2nd release.
- `13004` (`STOP_PAT_HEAD`): after `12004`, released for **1000 ms** (further taps reset the 1000 ms timer).

### 3.2 Ear Shake (`LightShakeEarFilter`, MCU `0x0031` payload `[4..5]`)
- Light shake (`val == 1`): 2 shakes within **1000 ms** -> `10018` (`LITTLE_LEFT_EAR_TWO`) / `10019` (`LITTLE_RIGHT_EAR_TWO`); quiet for **2000 ms** -> `10024` / `10025`.
- Large pull (`val == 2` / `3`): `10022`/`10026` (left), `10023`/`10027` (right).

### 3.3 Power Key (`/dev/input/event0`, `EV_KEY=1`, `KEY_POWER=116`)
- Press (`val != 0`): emits `InnerEvent(76)` + arms **3000 ms** (`InnerEvent(77)` -> poweroff) and **7000 ms** (`InnerEvent(78)` -> reset Wi-Fi / force poweroff) timers.
- Release (`val == 0`): cancels timers, emits `ResponseEvent(10000)` with `uint32_t LE hold_secs`.

### 3.4 Battery (CW2015, 3000 ms poll) & Charger (`charge_type`, 100 ms persistent-FD `pread`)
- Calibration: `raw > 100 ? 100 : clamp((int)(raw * 1.11f - 10.12f + 0.5f), 1, 100)`.
- `pct <= 1%`: not charging -> `InnerEvent(80)` (low-battery shutdown); charging -> reboot charge.
- `pct <= recharge_battery` (default `20%`, when enabled): `ResponseEvent(10014)` (`LOW_BATTERY_20`).
- Rising edge `prev <= 49% && pct >= 50%`: `ResponseEvent(10013)` (`HIGH_BATTERY_50`).
- No-interaction idle timer (default `35 min`): `ResponseEvent(99995)`.
- Charger transitions on `charge_type`: `1` -> `10010` (`LINE_CHARGE`), `2` -> `10011` (`BASE_CHARGE`), `0` -> `11010` (`END_LINE`, emitted on BOTH USB and dock unplug).

### 3.5 MCU Unsolicited `0x0031` & `0x0038` & Polled `0x0007`
- `0x0007[12..13]` and `0x0031[1]`: `0` = upright (`11002` `RIGHT_POSE`), `1` or `2` = fallen/tipped (`10003` `FALL`), `3` = picked up (`10002` `PICK_UP`).
- `0x0031[0]`: bit 0 -> `11005` (`BREAK_LEFT_EAR`), bit 1 -> `10005` (`BREAK_RIGHT_EAR`).
- `0x0031[2] == 1`: emits BOTH `31010` (`SUCCESSFUL_GIVE_ME_FIVE`) AND `10031` (`PUSH_LEAVE`).
- `0x0031[3] != 0`: `10017` (`PUSH_BODY`).
- `0x0031[6] != 0`: `10028` (`SUCCESS_ROTATE`); `[7] != 0`: `91011` (`DIRECTION_WRONG`); `[8]`: `0->10030`, `1->10029`.
- `0x0038` multi-turn ear cycles: `10060` (`EAR_ABNORMAL`) + `10050..10059` (`L/R_EAR_CCW/CW/NORMAL`).

---

## 4. TH1520 Hardware KWS + DOA Protocol (`/dev/ttyS3 @ 115200 8N1`)

- Framing: `"IMIZ"` + `cmd` (LE16) + `flags` (LE16) + `len` (LE16) + `crc32` (LE32: `0` on TX, `abs((int32_t)(~ieee_crc32(hdr[0..9])))` on RX) + `payload`.
- Key KWS/DOA TX commands:
  - `0x0104` (`flags=1`): `oneway` (sleep/charge low-power KWS)
  - `0x0105` (`flags=1`): `fullspeed` (active 6-mic KWS + DOA)
  - `0x0132` (`flags=1`): `set_ASR`
  - `0x0133` (`flags=1`): `set_BF1`
  - `0x0134` (`flags=1`): `set_work_param` — ASCII payload `"words=hh ah l ow l uw n ah;thresh=%f;major=1;\n"` (`0.6f` fullspeed, `0.85f` oneway, `0.945f` record)
  - `0x0135` (`flags=1`): `get_work_param` -> `float LE`
- Unsolicited DSP RX frames:
  - `0x0220`: Wakeup start -> `voa_clear()`
  - `0x0221`: DOA `uint16_t LE` (`0..359°`) -> `voa_set(raw)`
  - `0x0222`: KWS confidence `float LE` -> `InnerEvent(400110)` (`0x61aee`)
- **Stage-2 Software Threshold (`rsp.wake_up_threshold`, default `0.9`):**
  - `uint32_t((score + 5e-5f) * 10000.0f) >= uint32_t((thresh + 5e-5f) * 10000.0f)` -> emit `ResponseEvent(40000)` (`VC_AROUSAL`).
  - In sleep/charge modes (`oneway` @ `0.85f`), `0x0222` emits `40000` directly.
- **Exact DOA Angle Conversion & Body Turn:**
  - `int16_t angle = (int16_t)(raw - 45); if (angle > 180) angle = (int16_t)(raw - 405);` (signed `(-180°, +180°]`).
  - Send `int16_t LE angle` to MCU `cmd_id = 0x001b` (`TurnToAngle`).

---

## 5. `loona-hald` Unix Domain Socket IPC Protocol

Default socket: `/tmp/loona_hald.sock` (`AF_UNIX`, `SOCK_STREAM`, newline-delimited JSON / NDJSON).
Zero network sockets, multi-client non-blocking `poll()`, sub-millisecond dispatch.

- **Requests (`client -> loona-hald`):**
  - `{"id":1,"cmd":"ping"}` -> status, mode, state, rsp, uptime
  - `{"id":2,"cmd":"get_state"}` -> full `BehaviorEngine` snapshot + sensor snapshot + active `alg_id`s
  - `{"id":3,"cmd":"subscribe"}` -> streams events (`state_changed`, `alg_diff`, `sensor`, `kws`, `doa`, `comm`, `os`, `motor_read`, `motor_write`)
  - `{"id":4,"cmd":"inject_event","event_code":10004,"param_hex":""}` -> injects `ResponseEvent` into `BehaviorEngine`
  - `{"id":5,"cmd":"inject_inner","inner_code":400110,"score":0.95,"doa_raw":90}` -> injects `InnerEvent` (KWS/PowerKey/etc.)
  - `{"id":6,"cmd":"switch_mode","mode_id":1}` -> forces `ControllerManager` mode switch
  - `{"id":7,"cmd":"play_rsp","rsp_id":1001}` -> plays a specific `rsp_id` from `material.db`
  - `{"id":8,"cmd":"set_personality","behavior":1,"version_flag":0}` -> updates `rsp_type`
  - `{"id":9,"cmd":"mcu_read","read_cmd":1}` -> low-latency `NavigationRead` (`1`=motors/waist 8B, `4`=IMU yaw `0x16` 2B, `6`=odom `0x49` 6B)
  - `{"id":10,"cmd":"mcu_write","write_cmd":1,"data_hex":"6400"}` -> low-latency `NavigationWrite` (`1..4,13,14,18,38,45,46`)
  - `{"id":11,"cmd":"set_motors","wheel_l":0,"wheel_r":0,"waist_l":-1,"waist_r":-1,"ear_l":-1,"ear_r":-1}`
  - `{"id":12,"cmd":"set_leds","left":50,"right":50}`
  - `{"id":13,"cmd":"stop"}` -> immediate safe motor stop + preempt playback
  - `{"id":14,"cmd":"vivideyes_frame","width":320,"height":240,"nv12_b64":"..."}` (or SHM ring `/dev/shm/loona_vivideyes_nv12`) -> direct NEON CW90 render to `HB_VOT`
  - `{"id":15,"cmd":"mock_sensor",...}` -> (when `--mock-hw`) overrides battery, charge_type, touch_gpio, posture, waist, imu
