#include "loona_hal/sensor_filters.hpp"
#include "loona_hal/sysfs_hw.hpp"

#include <cerrno>
#include <chrono>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>

#ifdef __linux__
#include <linux/input.h>
#endif

namespace loona_hal {

namespace {

#ifdef __linux__
int64_t steady_now_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}
#endif

SensorEvent make_resp(int32_t code, std::vector<uint8_t> param = {}) {
    SensorEvent ev;
    ev.is_inner = false;
    ev.code = code;
    ev.param = std::move(param);
    return ev;
}

SensorEvent make_inner(int32_t code, std::vector<uint8_t> param = {}) {
    SensorEvent ev;
    ev.is_inner = true;
    ev.code = code;
    ev.param = std::move(param);
    return ev;
}

std::vector<uint8_t> le32_bytes(uint32_t v) {
    return {
        static_cast<uint8_t>(v & 0xFF),
        static_cast<uint8_t>((v >> 8) & 0xFF),
        static_cast<uint8_t>((v >> 16) & 0xFF),
        static_cast<uint8_t>((v >> 24) & 0xFF),
    };
}

} // namespace

// ============================================================================
// 1. TouchFlagFilter (exact match to 0xeba160..0xeba970)
// ============================================================================
void TouchFlagFilter::reset() {
    initialized_ = false;
    confirmed_state_ = 1;
    raw_state_ = 1;
    state_timer_armed_ = false;
    state_change_ms_ = 0;
    has_press_ = false;
    press_start_ms_ = 0;
    first_tap_ms_ = 0;
    tap_count_ = 0;
    is_patting_ = false;
    pat_timer_armed_ = false;
    pat_timer_due_ms_ = 0;
}

void TouchFlagFilter::tick(int64_t now_ms, std::vector<SensorEvent>& out) {
    // Petting / Long-touch debounce (callback_filter @ 0xeba3d0)
    if (state_timer_armed_ && confirmed_state_ != raw_state_) {
        const int64_t wait_ms = (confirmed_state_ == 1 && raw_state_ == 0) ? 500 : 1000;
        if (now_ms - state_change_ms_ >= wait_ms) {
            confirmed_state_ = raw_state_;
            state_timer_armed_ = false;
            if (confirmed_state_ == 0) {
                out.push_back(make_resp(EventCode::TOUCH));
            } else {
                out.push_back(make_resp(EventCode::STOP_TOUCH));
            }
        }
    }

    // Patting release timeout (callback_tap_timer @ 0xeba840: 1000 ms)
    if (is_patting_ && pat_timer_armed_ && now_ms >= pat_timer_due_ms_) {
        is_patting_ = false;
        pat_timer_armed_ = false;
        out.push_back(make_resp(EventCode::STOP_PAT_HEAD));
    }
}

void TouchFlagFilter::update(int gpio_val, int64_t now_ms, std::vector<SensorEvent>& out) {
    if (gpio_val != 0 && gpio_val != 1) return;

    // First sample matches InputTouchKeyEvent::process_event @ 0xeb5030:
    // caches initial GPIO state without invoking TouchFlagFilter::filte or arming timers
    if (!initialized_) {
        initialized_ = true;
        raw_state_ = gpio_val;
        confirmed_state_ = 1;
        return;
    }

    // First process any timer expirations up to now_ms
    tick(now_ms, out);

    if (gpio_val == raw_state_) {
        return;
    }

    raw_state_ = gpio_val;

    // Update callback_filter debounce timer
    if (confirmed_state_ != raw_state_) {
        state_timer_armed_ = true;
        state_change_ms_ = now_ms;
    } else {
        state_timer_armed_ = false;
    }

    // Double-tap / patting path (TouchFlagFilter::filte @ 0xeba970)
    if (!is_patting_) {
        if (gpio_val == 0) {
            has_press_ = true;
            press_start_ms_ = now_ms;
            if (tap_count_ == 1 && (now_ms - first_tap_ms_) > 999) {
                tap_count_ = 0;
            }
        } else {
            // Released (0 -> 1): strict 1..299 ms check (requires observed 1->0 press edge!)
            if (has_press_) {
                has_press_ = false;
                const int64_t dur_ms = now_ms - press_start_ms_;
                if (dur_ms >= 1 && dur_ms <= 299) {
                    ++tap_count_;
                    if (tap_count_ == 1) {
                        first_tap_ms_ = now_ms;
                    } else if (tap_count_ >= 2) {
                        const int64_t gap_ms = now_ms - first_tap_ms_;
                        if (gap_ms >= 1 && gap_ms <= 999) {
                            tap_count_ = 0;
                            is_patting_ = true;
                            pat_timer_armed_ = true;
                            pat_timer_due_ms_ = now_ms + 1000;
                            out.push_back(make_resp(EventCode::PAT_HEAD));
                        } else {
                            // Gap expired (>999 ms): promote this valid tap as the new 1st tap!
                            tap_count_ = 1;
                            first_tap_ms_ = now_ms;
                        }
                    }
                } else if (dur_ms >= 300) {
                    // Long hold clears any stale single-tap state
                    tap_count_ = 0;
                }
            }
        }
    } else {
        // While patting is active: down stops release timer, up restarts 1000 ms timer
        if (gpio_val == 0) {
            pat_timer_armed_ = false;
        } else {
            pat_timer_armed_ = true;
            pat_timer_due_ms_ = now_ms + 1000;
        }
    }
}

// ============================================================================
// 2. LightShakeEarFilter (exact match to 0xebb810..0xebbd00)
// ============================================================================
void LightShakeEarFilter::reset() {
    state_ = State::Idle;
    deadline_ = 0;
}

void LightShakeEarFilter::tick(int64_t now_ms, std::vector<SensorEvent>& out) {
    if (state_ == State::WaitSecond && now_ms >= deadline_) {
        state_ = State::Idle;
    } else if (state_ == State::Active && now_ms >= deadline_) {
        state_ = State::Idle;
        out.push_back(make_resp(stop_code_));
    }
}

void LightShakeEarFilter::on_sample(int val, int64_t now_ms, std::vector<SensorEvent>& out) {
    tick(now_ms, out);
    if (val != 1) return;

    if (state_ == State::Idle) {
        state_ = State::WaitSecond;
        deadline_ = now_ms + 1000;
    } else if (state_ == State::WaitSecond) {
        state_ = State::Active;
        deadline_ = now_ms + 2000;
        out.push_back(make_resp(start_code_));
    } else if (state_ == State::Active) {
        deadline_ = now_ms + 2000;
    }
}

// ============================================================================
// 3. PowerKeyFilter + PowerKeyMonitor (exact match to 0xeb6270..0xeb6640)
// ============================================================================
void PowerKeyFilter::reset() {
    pressed_ = false;
    press_ms_ = 0;
    fired_3s_ = false;
    fired_7s_ = false;
}

void PowerKeyFilter::tick(int64_t now_ms, std::vector<SensorEvent>& out) {
    if (!pressed_) return;
    const int64_t held_ms = now_ms - press_ms_;
    if (!fired_3s_ && held_ms >= 3000) {
        fired_3s_ = true;
        out.push_back(make_inner(EventCode::INNER_POWERKEY_3S));
    }
    if (!fired_7s_ && held_ms >= 7000) {
        fired_7s_ = true;
        out.push_back(make_inner(EventCode::INNER_POWERKEY_7S));
    }
}

void PowerKeyFilter::on_key_event(bool pressed, int64_t now_ms, std::vector<SensorEvent>& out) {
    if (pressed) {
        // Ignore duplicate press / evdev autorepeat while already held (still advance hold timers)
        if (pressed_) {
            tick(now_ms, out);
            return;
        }
        pressed_ = true;
        press_ms_ = now_ms;
        fired_3s_ = false;
        fired_7s_ = false;
        out.push_back(make_inner(EventCode::INNER_POWERKEY_DOWN));
    } else {
        // Exact match to InputPowerKeyEvent::process_event @ touch_power_kws.clean.c:1012:
        // cancel hold timers FIRST on release so releasing past 3s never fires BOTH 77 and 10000!
        if (!pressed_) return;
        pressed_ = false;
        const int64_t held_ms = now_ms - press_ms_;
        const uint32_t hold_secs = (held_ms > 0) ? static_cast<uint32_t>(held_ms / 1000) : 0U;
        out.push_back(make_resp(EventCode::KEY_POWER_TRIGGER, le32_bytes(hold_secs)));
    }
}

PowerKeyMonitor::~PowerKeyMonitor() {
    stop();
}

bool PowerKeyMonitor::start(EventCallback cb, const std::string& evdev_path) {
    stop();
#ifndef __linux__
    (void)cb;
    (void)evdev_path;
    return false;
#else
    fd_ = ::open(evdev_path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
    if (fd_ < 0) return false;
    path_ = evdev_path;
    cb_ = std::move(cb);
    filter_.reset();
    running_.store(true, std::memory_order_release);
    thr_ = std::thread(&PowerKeyMonitor::loop, this);
    return true;
#endif
}

void PowerKeyMonitor::stop() {
    if (running_.exchange(false, std::memory_order_acq_rel)) {
        if (thr_.joinable()) thr_.join();
    }
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

void PowerKeyMonitor::loop() {
#ifdef __linux__
    try {
    std::vector<SensorEvent> evs;
    evs.reserve(4);
    while (running_.load(std::memory_order_acquire)) {
        struct pollfd pfd { fd_, POLLIN, 0 };
        int pr = ::poll(&pfd, 1, 100);
        const int64_t now_ms = steady_now_ms();
        evs.clear();
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr > 0 && (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) && !(pfd.revents & POLLIN)) {
            break;
        }
        if (pr > 0 && (pfd.revents & POLLIN)) {
            struct input_event ie {};
            while (::read(fd_, &ie, sizeof(ie)) == static_cast<ssize_t>(sizeof(ie))) {
                if (ie.type == EV_KEY && ie.code == KEY_POWER && (ie.value == 0 || ie.value == 1)) {
                    filter_.on_key_event(ie.value == 1, now_ms, evs);
                }
            }
        }
        // Always tick timers even if non-powerkey evdev traffic (EV_SYN etc.) kept poll() busy
        filter_.tick(now_ms, evs);
        if (cb_) {
            for (const auto& e : evs) {
                try { cb_(e); } catch (...) {}
            }
        }
    }
    } catch (...) {}
#endif
}

// ============================================================================
// 4. BatteryChargerFilter (exact match to 0xeb1100, 0xeb1460, 0xeaeb50)
// ============================================================================
void BatteryChargerFilter::evaluate_power_thresholds(int pct, std::vector<SensorEvent>& out) {
    if (pct < 2) {
        if (!is_charging()) {
            // Exact match to InputBatteryPowerEvent::save_power_event @ 0xeb1100: 0-byte InnerEvent(80)
            out.push_back(make_inner(EventCode::INNER_LOW_BATT_OFF));
        } else {
            // Exact match to 0xeb1100: <2% while charging calls system("reboot charge"), NOT POWEROFF(3)!
            out.push_back(make_inner(EventCode::INNER_REBOOT_CHARGE));
        }
        return;
    }
    // Exact match to InputBatteryPowerEvent::save_power_event @ sensors_input.clean.c:2524-2568:
    // mutually exclusive if / else if; charging suppression comes from cur_mode == CHARGE_FG (!= 1)
    const bool mode_ok = (cfg_.recharge_priority != 1) || (current_mode_ == 1);
    if (cfg_.auto_recharge_enable && mode_ok && !is_charging() && pct <= cfg_.recharge_battery) {
        out.push_back(make_resp(EventCode::LOW_BATTERY_20));
    } else if (cached_pct_ >= 0 && cached_pct_ <= 49 && pct >= 50) {
        out.push_back(make_resp(EventCode::HIGH_BATTERY_50));
    }
}

void BatteryChargerFilter::update_battery_raw(uint16_t raw_pct, std::vector<SensorEvent>& out) {
    const int pct = static_cast<int>(calibrate_battery_percent(raw_pct));
    const std::vector<uint8_t> pct_le16 = {
        static_cast<uint8_t>(pct & 0xFF),
        static_cast<uint8_t>((pct >> 8) & 0xFF)
    };
    if (cached_pct_ < 0) {
        cached_pct_ = pct;
        evaluate_power_thresholds(pct, out);
        out.push_back(make_inner(EventCode::INNER_BATTERY_CHANGED, pct_le16));
        return;
    }
    if (pct != cached_pct_) {
        evaluate_power_thresholds(pct, out);
        cached_pct_ = pct;
        out.push_back(make_inner(EventCode::INNER_BATTERY_CHANGED, pct_le16));
    }
}

void BatteryChargerFilter::update_charge_type(int ct, std::vector<SensorEvent>& out) {
    if (ct < 0) return;
    if (charge_type_ < 0) {
        charge_type_ = ct;
        return;
    }
    if (ct == charge_type_) return;
    charge_type_ = ct;
    if (ct == 1) {
        out.push_back(make_resp(EventCode::LINE_CHARGE));
        if (cached_pct_ >= 0 && cached_pct_ < 2) {
            out.push_back(make_inner(EventCode::INNER_REBOOT_CHARGE));
        }
    } else if (ct == 2) {
        out.push_back(make_resp(EventCode::BASE_CHARGE));
        if (cached_pct_ >= 0 && cached_pct_ < 2) {
            out.push_back(make_inner(EventCode::INNER_REBOOT_CHARGE));
        }
    } else if (ct == 0) {
        // Exact match to InputBatteryChargingEvent::process_event @ 0xeaeb50:
        // Both USB (1->0) and Dock (2->0) unplug emit 11010 (END_LINE)
        out.push_back(make_resp(EventCode::END_LINE));
    }
}

// ============================================================================
// 5. McuEventDecoder (exact match to msg::msg_process @ 0xfb1b10)
// ============================================================================
McuEventDecoder::McuEventDecoder()
    : left_ear_filter_(EventCode::LITTLE_LEFT_EAR_TWO, EventCode::STOP_LITTLE_LEFT_EAR),
      right_ear_filter_(EventCode::LITTLE_RIGHT_EAR_TWO, EventCode::STOP_LITTLE_RIGHT_EAR) {}

void McuEventDecoder::reset() {
    has_0031_ = false;
    prev_b0_ = 0;
    prev_up_down_ = 0; // matches .bss 0 in msg::msg_process (no spurious boot RIGHT_POSE)
    prev_b2_ = 0;
    prev_b3_ = 0;
    prev_b4_ = 0;
    prev_b5_ = 0;
    prev_b6_ = 0;
    prev_b7_ = 0;
    prev_b8_ = 0; // matches .bss 0 in msg::msg_process (no spurious boot LARGER_ANGLE_10)
    has_0038_ = false;
    prev_l_cyc_ = 0;
    prev_r_cyc_ = 0;
    left_ear_filter_.reset();
    right_ear_filter_.reset();
}

void McuEventDecoder::tick(int64_t now_ms, std::vector<SensorEvent>& out) {
    left_ear_filter_.tick(now_ms, out);
    right_ear_filter_.tick(now_ms, out);
}

void McuEventDecoder::decode_0031(const std::vector<uint8_t>& pl,
                                  int64_t now_ms,
                                  std::vector<SensorEvent>& out) {
    if (pl.size() < 2) return;
    const uint8_t b0 = pl[0];
    const uint8_t b1 = pl[1];

    // Byte 0: right/left ear rotate rising edges (exact msg_process order: bit 1 before bit 0)
    if ((b0 & 0x02) && (!has_0031_ || !(prev_b0_ & 0x02))) {
        out.push_back(make_resp(EventCode::BREAK_RIGHT_EAR));
    }
    if ((b0 & 0x01) && (!has_0031_ || !(prev_b0_ & 0x01))) {
        out.push_back(make_resp(EventCode::BREAK_LEFT_EAR));
    }
    prev_b0_ = b0;

    // Byte 1: up_down posture (0=RIGHT_POSE, 1/2=FALL, 3=PICK_UP)
    if (static_cast<int>(b1) != prev_up_down_) {
        prev_up_down_ = static_cast<int>(b1);
        if (b1 == 0) {
            out.push_back(make_resp(EventCode::RIGHT_POSE));
        } else if (b1 == 1 || b1 == 2) {
            out.push_back(make_resp(EventCode::FALL));
        } else if (b1 == 3) {
            out.push_back(make_resp(EventCode::PICK_UP));
        }
    }

    // Byte 2: fist-bump / push-leave (emits BOTH 31010 and 10031)
    if (pl.size() > 2 && pl[2] != prev_b2_) {
        prev_b2_ = pl[2];
        if (prev_b2_ == 1) {
            out.push_back(make_resp(EventCode::SUCCESSFUL_GIVE_FIVE));
            out.push_back(make_resp(EventCode::PUSH_LEAVE));
        }
    }

    // Byte 3: push body
    if (pl.size() > 3 && pl[3] != prev_b3_) {
        prev_b3_ = pl[3];
        if (prev_b3_ != 0) {
            out.push_back(make_resp(EventCode::PUSH_BODY));
        }
    }

    // Byte 4: left ear pull/shake — edge-gated on b4 != prev_b4_ (matches 0xfb1b10!)
    if (pl.size() > 4 && pl[4] != prev_b4_) {
        prev_b4_ = pl[4];
        if (prev_b4_ == 1) left_ear_filter_.on_sample(1, now_ms, out);
        else if (prev_b4_ == 2) out.push_back(make_resp(EventCode::LARGE_LEFT_EAR));
        else if (prev_b4_ == 3) out.push_back(make_resp(EventCode::STOP_LARGE_LEFT_EAR));
    }

    // Byte 5: right ear pull/shake — edge-gated on b5 != prev_b5_
    if (pl.size() > 5 && pl[5] != prev_b5_) {
        prev_b5_ = pl[5];
        if (prev_b5_ == 1) right_ear_filter_.on_sample(1, now_ms, out);
        else if (prev_b5_ == 2) out.push_back(make_resp(EventCode::LARGE_RIGHT_EAR));
        else if (prev_b5_ == 3) out.push_back(make_resp(EventCode::STOP_LARGE_RIGHT_EAR));
    }

    // Byte 6: target-angle rotate complete
    if (pl.size() > 6 && pl[6] != prev_b6_) {
        prev_b6_ = pl[6];
        if (prev_b6_ != 0) out.push_back(make_resp(EventCode::SUCCESS_ROTATE));
    }

    // Byte 7: heading calibration error
    if (pl.size() > 7 && pl[7] != prev_b7_) {
        prev_b7_ = pl[7];
        if (prev_b7_ != 0) out.push_back(make_resp(EventCode::DIRECTION_WRONG));
    }

    // Byte 8: waist angle 10 deg threshold
    if (pl.size() > 8 && static_cast<int>(pl[8]) != prev_b8_) {
        prev_b8_ = static_cast<int>(pl[8]);
        if (prev_b8_ == 0) out.push_back(make_resp(EventCode::LARGER_ANGLE_10));
        else if (prev_b8_ == 1) out.push_back(make_resp(EventCode::SMALL_ANGLE_10));
    }

    has_0031_ = true;
}

void McuEventDecoder::decode_0038(const std::vector<uint8_t>& pl, std::vector<SensorEvent>& out) {
    // Exact match to msg::msg_process @ 0xfb1b10 (L7400-7788):
    // Non-zero ear cycle errors ALWAYS emit EAR_ABNORMAL + L/R_EAR_*;
    // return-to-normal (0) edge-checks prev != 0.
    if (pl.size() >= 1) {
        const int8_t l_cyc = static_cast<int8_t>(pl[0]);
        if (l_cyc == 0) {
            if (has_0038_ && prev_l_cyc_ != 0) {
                out.push_back(make_resp(EventCode::L_EAR_NORMAL));
            }
        } else if (l_cyc == -2) {
            out.push_back(make_resp(EventCode::EAR_ABNORMAL));
            out.push_back(make_resp(EventCode::L_EAR_CCW_2));
        } else if (l_cyc == -1) {
            out.push_back(make_resp(EventCode::EAR_ABNORMAL));
            out.push_back(make_resp(EventCode::L_EAR_CCW_1));
        } else if (l_cyc == 1) {
            out.push_back(make_resp(EventCode::EAR_ABNORMAL));
            out.push_back(make_resp(EventCode::L_EAR_CW_1));
        } else if (l_cyc == 2) {
            out.push_back(make_resp(EventCode::EAR_ABNORMAL));
            out.push_back(make_resp(EventCode::L_EAR_CW_2));
        }
        prev_l_cyc_ = l_cyc;
    }

    if (pl.size() >= 5) {
        const int8_t r_cyc = static_cast<int8_t>(pl[4]);
        if (r_cyc == 0) {
            if (has_0038_ && prev_r_cyc_ != 0) {
                out.push_back(make_resp(EventCode::R_EAR_NORMAL));
            }
        } else if (r_cyc == -2) {
            out.push_back(make_resp(EventCode::EAR_ABNORMAL));
            out.push_back(make_resp(EventCode::R_EAR_CCW_2));
        } else if (r_cyc == -1) {
            out.push_back(make_resp(EventCode::EAR_ABNORMAL));
            out.push_back(make_resp(EventCode::R_EAR_CCW_1));
        } else if (r_cyc == 1) {
            out.push_back(make_resp(EventCode::EAR_ABNORMAL));
            out.push_back(make_resp(EventCode::R_EAR_CW_1));
        } else if (r_cyc == 2) {
            out.push_back(make_resp(EventCode::EAR_ABNORMAL));
            out.push_back(make_resp(EventCode::R_EAR_CW_2));
        }
        prev_r_cyc_ = r_cyc;
    }

    if (pl.size() >= 1) {
        has_0038_ = true;
    }
}

void McuEventDecoder::decode_frame(const SpiFrame& frame,
                                   int64_t now_ms,
                                   std::vector<SensorEvent>& out) {
    tick(now_ms, out);
    if (frame.cmd_id == static_cast<uint16_t>(McuCmd::ReportRobotStatus)) {
        decode_0031(frame.payload, now_ms, out);
    } else if (frame.cmd_id == static_cast<uint16_t>(McuCmd::ReportEarCycles)) {
        decode_0038(frame.payload, out);
    } else if (frame.cmd_id == static_cast<uint16_t>(McuCmd::ReportHeadDownLowest)) {
        // Exact match to msg::msg_process @ 0xfadd70: payload[0]==1 -> ON, else (incl. empty) -> OFF
        const bool is_on = (!frame.payload.empty() && frame.payload[0] == 1);
        out.push_back(make_inner(is_on ? EventCode::INNER_HEAD_LOWEST_ON
                                       : EventCode::INNER_HEAD_LOWEST_OFF));
    } else if (frame.cmd_id == static_cast<uint16_t>(McuCmd::ReportImuError)) {
        // Exact match to msg::msg_process @ spi_protocol.clean.c:5863-5916:
        // MCU 0x0033 triggers ModeId::ERROR_MODE (93000) with LE16 error code {7, 0}
        out.push_back(make_inner(EventCode::INNER_IMU_HW_ERROR, {7, 0}));
    }
}

} // namespace loona_hal
