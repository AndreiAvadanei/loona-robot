#pragma once

#include "loona_hal/material_db.hpp"
#include "loona_hal/sensor_filters.hpp"

#include <algorithm>
#include <climits>
#include <cmath>
#include <cstdint>
#include <deque>
#include <functional>
#include <random>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace loona_hal {

// Verified Loona Controller Modes (ControllerManager + material.db mode table)
namespace ModeId {
constexpr uint32_t GROUND           = 1;
constexpr uint32_t FACE             = 2;
constexpr uint32_t VOICE            = 4;
constexpr uint32_t LOW_BATTERY      = 40;
constexpr uint32_t NOVICE_POSSESS   = 50;
constexpr uint32_t QUIET            = 60;
constexpr uint32_t ACCOMPANY        = 80;
constexpr uint32_t TEST             = 100;
constexpr uint32_t EAR_ABNORMAL     = 700;
constexpr uint32_t LAN_CONTROL      = 1000;
constexpr uint32_t IMU_CALIB        = 4000;
constexpr uint32_t DIR_CALIB        = 5000;
constexpr uint32_t UPGRADE          = 10000;
constexpr uint32_t RESTORE          = 11000;
constexpr uint32_t RESET_WIFI       = 15000;
constexpr uint32_t SLEEP            = 16000;
constexpr uint32_t WAKEUP           = 17000;
constexpr uint32_t CHARGE_FG        = 18000;
constexpr uint32_t POWEROFF         = 20000;
constexpr uint32_t FACTORY_TEST     = 60000;
constexpr uint32_t ERROR_MODE       = 93000;
} // namespace ModeId

// Exact LowBatteryCfg defaults from 0xfe2840
struct LowBatteryConfig {
    bool is_auto_recharge             = true;
    int recharge_priority             = 1;
    int recharge_battery              = 20;   // %
    bool is_no_inter_auto_recharge    = true;
    int recharge_minutes              = 35;   // -> 99995 after 35 min idle
    bool is_auto_drive_out            = false;
    int auto_exit_charge_max_battery  = 100;  // %
    bool is_hello_auto_drive_out      = false;
    int hello_exit_charge_max_battery = 70;   // %
    int not_disturb_start_sec         = 75600; // 21:00
    int not_disturb_end_sec           = 32400; // 09:00
};

struct BehaviorSnapshot {
    uint32_t mode_id         = 0;
    uint32_t last_mode_id    = 0;
    uint32_t state_id        = 0;
    int32_t state_type       = 0;
    uint64_t rsp_id          = 0;
    std::string rsp_name;
    int target_behavior      = 0;
    double wake_up_threshold = 0.9;
    bool is_mp4              = false;
    bool is_txt              = false;
    int32_t is_adjust_waist  = 0;
    bool powerkey_held       = false;
    int battery_pct          = 100;
    int charge_type          = 0;
    std::vector<AlgSpec> active_algs;
    uint64_t events_handled  = 0;
    uint64_t events_dropped  = 0;
    uint64_t transitions     = 0;
};

// Structured side effects emitted by BehaviorEngine on every step (consumed by hald / tests)
struct EngineCallbacks {
    std::function<void(uint32_t old_mode, uint32_t new_mode, const std::vector<uint8_t>& param)> on_mode_changed;
    std::function<void(const ResolvedRsp& prev_rsp, const ResolvedRsp* next_rsp)> on_stop_rsp;
    std::function<void(const ResolvedRsp& cur_rsp, const ResolvedRsp* prev_rsp,
                       const std::vector<OsTimelineEvent>& os_timeline)> on_play_rsp;
    std::function<void(const std::vector<AlgSpec>& to_stop, const std::vector<AlgSpec>& to_start)> on_alg_diff;
    std::function<void(bool fullspeed, float thresh)> on_th1520_mode;
    std::function<void(int16_t body_deg)> on_doa_turn;
    std::function<void(uint64_t comm_id, int32_t event_code)> on_comm;
    std::function<void(int32_t event_code, uint32_t state_id, uint32_t mode_id,
                       const std::vector<int32_t>& egroups)> on_taskline;
    std::function<void(int reason)> on_poweroff;
    std::function<void()> on_reboot_charge; // <2% while charging -> system("reboot charge")
    std::function<void(bool on)> on_display_power; // LCD backlight blank/wake (SLEEP, CHARGE_FG)
    std::function<void(int battery_pct, bool is_base_dock, bool screen_awake)> on_charge_ui;
    std::function<void(bool awaiting_release)> on_poweroff_ui;
    std::function<void(bool sleeping)> on_sleep_state; // MCU sleep 0x000d / wake + ear LEDs
    std::function<void(bool enable)> on_pick_fall_detect; // MCU pickup/fall detection (pick_fall_oper::open/close)
    std::function<void(bool enter)> on_imu_calib_hw;   // IMU_CALIB waist 300/wheel lock / exit unlock
    std::function<void()> on_lan_enter;                // LAN_CONTROL waist 400/400
    std::function<void()> on_lan_exit;                 // LAN_CONTROL exit: stop wheels + unlock waist
    std::function<void(int32_t inner_code, const std::string& payload)> on_ear_hint; // 411004..411006
    // Local voice brightness/volume controls (40006/40007/40009/40010, 400051..4000510, 400081..4000810)
    // is_abs=true: set directly to val_or_delta (10..100); is_abs=false: adjust by signed delta (+5 / -5, floor 10)
    std::function<void(int val_or_delta, bool is_abs)> on_voice_brightness;
    std::function<void(int val_or_delta, bool is_abs)> on_voice_volume;
};

// Exact stock 1.2.82.MII_app pick_fall_opener mode table (24 modes enabling MCU pickup/fall detection)
bool mode_enables_pick_fall(uint32_t mode_id);

// Exact AlgFish*Timing rhythm-window check (328=Easy 15w, 329=Med 17w, 330=Hard 18w; alg_nodes.clean.c:7780,14981)
bool is_fishing_window_open(uint32_t alg_id, int64_t elapsed_ms);

// Exact AlgCaller 2-bit alg_attr diffing utilities (0xf0f7f0, 0xf11cd0, 0xf12bc0)
//   - bit 0 (1,3) = continuous (kept running across consecutive rsps)
//   - bit 1 (2,3) = high-priority (start FIRST asc, stop LAST desc)
std::vector<AlgSpec> compute_alg_stop_order(const std::vector<AlgSpec>& cur_algs,
                                            const std::vector<AlgSpec>& next_algs);
std::vector<AlgSpec> compute_alg_start_order(const std::vector<AlgSpec>& cur_algs,
                                             const std::vector<AlgSpec>& prev_algs);

// Clean-room, deterministic, O(1) exact reimplementation of ControllerManager +
// ControllerRoleBase + ControllerBase + core mode controllers.
class BehaviorEngine {
public:
    explicit BehaviorEngine(const MaterialDb& db, uint32_t rng_seed = 0);

    void set_callbacks(EngineCallbacks cb) { cb_ = std::move(cb); }
    void set_personality(int behavior_0_1_2, int version_flag_0_1);
    int target_behavior() const { return behavior_ + (version_flag_ == 1 ? 10 : 0); }

    void set_low_battery_config(const LowBatteryConfig& cfg, int64_t now_ms = -1) {
        low_batt_cfg_ = cfg;
        if (now_ms >= 0 && cur_mode_ == ModeId::GROUND) {
            ground_enter_ms_ = now_ms;
            idle_99995_fired_ = false;
            idle_99995_next_retry_ms_ = INT64_MIN;
        }
    }
    const LowBatteryConfig& low_battery_config() const { return low_batt_cfg_; }

    // Optional Stage-2 KWS threshold (0.0 = stock material.db unmodified; 0.60..0.95 = user baseline when quiet).
    void set_kws_threshold_cap(double cap) {
        if (!std::isfinite(cap) || cap <= 0.0) {
            kws_threshold_cap_ = 0.0;
        } else {
            kws_threshold_cap_ = std::max(0.60, std::min(0.95, cap));
        }
    }
    double kws_threshold_cap() const { return kws_threshold_cap_; }
    double current_rsp_wake_up_threshold() const {
        return has_rsp_ ? cur_rsp_.info.wake_up_threshold : 0.9;
    }
    // Effective KWS threshold:
    // - kws_threshold_cap_ == 0.0: stock material.db wake_up_threshold (0.85..0.95, fallback 0.90).
    // - kws_threshold_cap_ > 0.0: user baseline threshold when quiet.
    // - own_audio_floor > 0.0 (recent speaker output): enforces the caller's energy-aware floor
    //   without unconditionally clamping moderate clips back up to 0.90..0.95.
    double effective_kws_threshold(double own_audio_floor = 0.0) const {
        const double rsp_t = has_rsp_ ? cur_rsp_.info.wake_up_threshold : 0.9;
        double t = (kws_threshold_cap_ > 0.0) ? kws_threshold_cap_ : rsp_t;
        if (own_audio_floor > 0.0 && own_audio_floor > t) {
            t = own_audio_floor;
        }
        return t;
    }

    // True when current local time falls inside the configured Do Not Disturb window (start != end)
    bool in_not_disturb_time() const;

    // True when dock auto-drive-out is enabled, outside DND, and battery_pct meets the threshold
    bool should_wake_for_dock_full(int battery_pct) const {
        return low_batt_cfg_.is_auto_drive_out &&
               battery_pct >= low_batt_cfg_.auto_exit_charge_max_battery &&
               !in_not_disturb_time();
    }

    // True when TH1520 voice wake during CHARGE_FG is allowed to leave the dock
    // (requires dock charging, hello-drive-out enabled, battery >= threshold, and outside DND)
    bool should_wake_for_charge_voice(int charge_type, int battery_pct) const {
        return charge_type == 2 &&
               low_batt_cfg_.is_hello_auto_drive_out &&
               battery_pct >= low_batt_cfg_.hello_exit_charge_max_battery &&
               !in_not_disturb_time();
    }

    // Optional override of local seconds-since-midnight [0..86399] for deterministic DND testing (-1 = wall clock)
    void set_local_sec_of_day(int sec_0_86399_or_neg1) { local_sec_override_ = sec_0_86399_or_neg1; }

    // Update live environmental state used by guard conditions
    void set_battery_state(int pct, int charge_type);
    void set_low_batt_no_dock_timeout_ms(int64_t timeout_ms) { low_batt_no_dock_timeout_ms_ = timeout_ms; }
    // Mode 2 (FACE) idle stare watchdog: exit state 211 (F_stare_at_1) to GROUND after timeout_ms (0=disabled)
    void set_face_idle_timeout_ms(int64_t timeout_ms) { face_idle_timeout_ms_ = timeout_ms; }
    // Suppress passive GROUND -> FACE face-recognition re-entry (31005/32005..36005) for duration_ms
    void set_face_reentry_cooldown(int64_t duration_ms, int64_t now_ms) {
        face_reentry_cooldown_until_ms_ = (duration_ms > 0) ? (now_ms + duration_ms) : INT64_MIN;
    }
    // Latch latest TH1520 DOA body angle for AlgYawAngle (alg_id=304) turn
    void latch_doa_angle(int16_t body_deg, int64_t now_ms);

    // Boot / enter a mode (defaults to Ground = 1, skipping OTA Upgrade = 10000 unless requested)
    bool start(uint32_t initial_mode = ModeId::GROUND, int64_t now_ms = 0);
    bool switch_mode(uint32_t next_mode,
                     const std::vector<uint8_t>& param = {},
                     int64_t now_ms = 0);
    // Jump directly to a known material.db state_id (cross-mode via switch_state_plus)
    bool switch_state_direct(uint32_t target_state_id, int64_t now_ms = 0) {
        return switch_state_plus(target_state_id, now_ms);
    }

    // Force-play a specific rsp_id (useful for IPC testing / remote triggers)
    bool force_play_rsp(uint64_t rsp_id, int64_t now_ms = 0);
    // Stop current playback & clear active_rsp cleanly (synchronized with IPC stop)
    void stop_active_rsp();

    // Dispatch ResponseEvent or InnerEvent at timestamp now_ms. Returns true if handled.
    bool handle_response_event(int32_t event_code,
                               const std::vector<uint8_t>& param,
                               int64_t now_ms,
                               bool is_old_mode = false);
    bool handle_inner_event(int32_t inner_code,
                            const std::vector<uint8_t>& param,
                            int64_t now_ms,
                            bool has_doa = false,
                            int16_t doa_body_deg = 0,
                            double kws_own_audio_floor = 0.0);
    bool handle_sensor_event(const SensorEvent& ev, int64_t now_ms);

    // Convenience helper to notify normal .txt completion (emits 99999 with 8-byte LE rsp_id)
    bool notify_txt_finished(uint64_t finished_rsp_id, int64_t now_ms);
    bool notify_mp4_finished(int64_t now_ms, uint64_t finished_rsp_id = 0);

    // Periodic timer tick (handles 35-min no-interaction idle timer -> 99995)
    void tick(int64_t now_ms);

    BehaviorSnapshot snapshot() const;
    const ResolvedRsp* current_rsp() const { return has_rsp_ ? &cur_rsp_ : nullptr; }

private:
    struct AccuRuntimeState {
        int32_t count           = -1;
        int64_t next_allowed_ms = INT64_MIN;
    };

    bool handle_response_event_once(int32_t event_code,
                                    const std::vector<uint8_t>& param,
                                    int64_t now_ms,
                                    bool is_old_mode);
    bool try_charge_fg_auto_drive_out(int64_t now_ms);
    bool is_fishing_timing_open(int64_t now_ms) const;
    bool enter_role_mode(uint32_t mode_id, const std::vector<uint8_t>& param, int64_t now_ms);
    bool switch_state(uint32_t state_id, int64_t now_ms);
    bool switch_state_plus(uint32_t target_state_id, int64_t now_ms);
    bool play_rsp_id(uint64_t rsp_id, int64_t now_ms);
    void stop_current_rsp(const ResolvedRsp* next_rsp);

    uint32_t pick_startup_state(uint32_t mode_id);
    uint32_t pick_natural_state(uint32_t mode_id, uint32_t exclude_state_id);
    bool is_event_blocked_by_time(int32_t event_code, int64_t now_ms) const;
    int  handle_accumulate(int32_t event_code, int64_t now_ms); // 0=none, 1=dropped/triggered
    void apply_rsp_state_probability(std::vector<TransitionEdge>& candidates);

    const MaterialDb& db_;
    EngineCallbacks cb_;
    std::mt19937 rng_;

    int behavior_     = 0;
    int version_flag_ = 0;
    double kws_threshold_cap_ = 0.0;
    LowBatteryConfig low_batt_cfg_;
    int battery_pct_  = 80;
    int charge_type_  = 0; // 0=none, 1=USB, 2=dock

    uint32_t cur_mode_   = 0;
    uint32_t last_mode_  = 0;
    uint32_t cur_state_  = 0;
    int32_t cur_state_type_ = 0;
    bool has_rsp_        = false;
    ResolvedRsp cur_rsp_;
    int64_t rsp_play_start_ms_ = 0;
    std::vector<AlgSpec> active_algs_;

    bool powerkey_held_ = false;
    bool poweroff_awaiting_release_ = false;
    bool mcu_sleeping_ = false;
    bool pick_fall_enabled_ = false;
    bool charge_fg_is_base_ = false;
    bool charge_screen_awake_ = true;
    int64_t charge_screen_blank_due_ms_ = INT64_MAX;
    int64_t sleep_enter_ms_ = INT64_MIN;
    bool sleep_2h_fired_ = false;
    int8_t ear_l_cycles_ = 0;
    int8_t ear_r_cycles_ = 0;
    int abnormal_state_ = 1; // 1=RIGHT_POSE, 3=PICK_UP, 4=FALL, 5=OBSTACLE (matches ControllerBase::m_abnormal_state)
    int low_batt_dock_retries_ = 0;
    int local_sec_override_ = -1;
    int64_t ground_enter_ms_ = 0;
    int64_t last_kws_no_doa_ms_ = INT64_MIN;
    bool pending_doa_304_valid_ = false;
    int16_t pending_doa_304_deg_ = 0;
    int64_t pending_doa_304_ms_ = INT64_MIN;
    bool idle_99995_fired_ = false;
    int64_t idle_99995_next_retry_ms_ = INT64_MIN;
    int64_t state1_enter_ms_ = INT64_MIN;
    int64_t state_enter_ms_  = INT64_MIN;
    int64_t sticky_last_reset_ms_ = INT64_MIN;
    int64_t guard_last_reset_ms_ = INT64_MIN;
    bool mode_timeout_fired_ = false;
    int64_t low_batt_cooldown_until_ms_ = INT64_MIN;
    int64_t low_batt_search_start_ms_ = INT64_MIN;
    int64_t low_batt_no_dock_timeout_ms_ = 300000LL; // 5 min searching with no dock found -> clean POWEROFF/SLEEP
    int64_t face_idle_timeout_ms_ = 90000LL;         // 90s continuous FACE standby (211 F_stare_at_1) -> GROUND
    int64_t face_reentry_cooldown_until_ms_ = INT64_MIN;
    int mole_score_ = 0;
    int mole_rounds_ = 0;
    int shell_misses_ = 0;
    int shell_rights_ = 0;
    int novice_voice_cnt_ = 0;

    std::unordered_set<uint32_t> startup_done_modes_; // DBControl+0x10
    // Exact per-(mode_id, event_code) accumulator map matching s_mode_acc_infos @ 19691
    std::unordered_map<uint32_t, std::unordered_map<int32_t, AccuRuntimeState>> accu_by_mode_;
    std::unordered_set<int32_t> clear_accu_on_mode_exit_;
    std::deque<std::pair<int32_t, std::vector<uint8_t>>> pending_synthetic_;

    uint64_t events_handled_ = 0;
    uint64_t events_dropped_ = 0;
    uint64_t transitions_    = 0;
};

} // namespace loona_hal
