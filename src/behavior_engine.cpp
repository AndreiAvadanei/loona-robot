#include "loona_hal/behavior_engine.hpp"
#include "loona_hal/rotating_logger.hpp"
#include "loona_hal/th1520_client.hpp"

#include <algorithm>
#include <cstring>
#include <ctime>
#include <map>
#include <unordered_set>

namespace loona_hal {

namespace {

uint64_t read_u64_le(const std::vector<uint8_t>& p) {
    if (p.size() < 8) return 0;
    uint64_t v = 0;
    for (int i = 0; i < 8; ++i) {
        v |= (static_cast<uint64_t>(p[static_cast<size_t>(i)]) << (i * 8));
    }
    return v;
}

uint32_t read_u32_le(const std::vector<uint8_t>& p) {
    if (p.size() < 4) return 0;
    return static_cast<uint32_t>(p[0]) |
           (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) |
           (static_cast<uint32_t>(p[3]) << 24);
}

std::vector<uint8_t> make_u32_le(uint32_t v) {
    return {
        static_cast<uint8_t>(v & 0xFF),
        static_cast<uint8_t>((v >> 8) & 0xFF),
        static_cast<uint8_t>((v >> 16) & 0xFF),
        static_cast<uint8_t>((v >> 24) & 0xFF),
    };
}

std::vector<uint8_t> make_u64_le(uint64_t v) {
    std::vector<uint8_t> out(8);
    for (int i = 0; i < 8; ++i) {
        out[static_cast<size_t>(i)] = static_cast<uint8_t>((v >> (i * 8)) & 0xFF);
    }
    return out;
}

bool is_vc_arousal_global_excluded(uint32_t mode_id) {
    // Exact bitmask & mode exclusions from ControllerBase::pre_process_response_event @ 0xc68b90,
    // plus non-voice calibration/system/error modes that must never be hijacked into ModeId::VOICE:
    if (mode_id == 14000 || mode_id == 80 || mode_id == 1000 ||
        mode_id == 2000 || mode_id == 700 || mode_id == 19000 ||
        mode_id == ModeId::IMU_CALIB || mode_id == ModeId::DIR_CALIB ||
        mode_id == ModeId::UPGRADE || mode_id == ModeId::RESTORE ||
        mode_id == ModeId::RESET_WIFI || mode_id == ModeId::FACTORY_TEST ||
        mode_id == ModeId::ERROR_MODE) {
        return true;
    }
    if (mode_id < 54) {
        return ((0x003c010000100012ULL >> mode_id) & 1ULL) != 0;
    }
    return false;
}

bool is_role_mode_in_db(const MaterialDb& db, uint32_t mode_id) {
    // Non-role utility modes handled directly by specialized controllers
    if (mode_id == ModeId::SLEEP || mode_id == ModeId::WAKEUP ||
        mode_id == ModeId::CHARGE_FG || mode_id == ModeId::POWEROFF ||
        mode_id == ModeId::UPGRADE || mode_id == ModeId::RESTORE ||
        mode_id == ModeId::RESET_WIFI || mode_id == ModeId::TEST ||
        mode_id == ModeId::FACTORY_TEST || mode_id == ModeId::ERROR_MODE) {
        return false;
    }
    return !db.get_states_by_type(mode_id, 1).empty() ||
           !db.get_states_by_type(mode_id, 2).empty() ||
           !db.get_states_by_type(mode_id, 3).empty();
}

bool is_doa_allowed_mode(uint32_t mode_id) {
    return mode_id != ModeId::SLEEP &&
           mode_id != ModeId::CHARGE_FG &&
           mode_id != ModeId::POWEROFF &&
           mode_id != ModeId::DIR_CALIB &&
           mode_id != ModeId::IMU_CALIB &&
           mode_id != ModeId::LAN_CONTROL &&
           mode_id != ModeId::EAR_ABNORMAL &&
           mode_id != ModeId::UPGRADE &&
           mode_id != ModeId::RESTORE &&
           mode_id != ModeId::RESET_WIFI &&
           mode_id != ModeId::ERROR_MODE &&
           mode_id != ModeId::FACTORY_TEST;
}

struct FishWindow {
    int32_t start_ms;
    int32_t end_ms;
};

// Exact stock rhythm-window ms tables from alg_nodes.clean.c:7780-7852 & 14981-15000
constexpr FishWindow kFishEasyWindows[] = {
    {667, 1375}, {2458, 2833}, {3625, 4000}, {4917, 5458}, {6583, 7167},
    {8458, 9083}, {10333, 10833}, {12167, 12917}, {14500, 15292}, {16917, 17750},
    {19083, 19542}, {20958, 21792}, {23583, 24542}, {26208, 26917}, {28583, 29208},
};
constexpr FishWindow kFishMediumWindows[] = {
    {500, 750}, {1917, 2292}, {3250, 3458}, {4625, 5042}, {6333, 6542},
    {7583, 7792}, {9500, 10083}, {11958, 12375}, {13875, 14250}, {16042, 16667},
    {18458, 18875}, {20042, 20292}, {21708, 22208}, {24042, 24542}, {26083, 26375},
    {27625, 27958}, {29167, 29458},
};
constexpr FishWindow kFishHardWindows[] = {
    {667, 833}, {1958, 2042}, {2958, 3083}, {4458, 4667}, {6042, 6250},
    {7708, 7917}, {9250, 9417}, {10875, 11083}, {12750, 12958}, {14708, 15000},
    {16333, 16458}, {17375, 17458}, {19208, 19542}, {21458, 21667}, {23417, 23667},
    {25250, 25458}, {27250, 27542}, {29167, 29375},
};

} // namespace

bool mode_enables_pick_fall(uint32_t mode_id) {
    // Exact 24 stock 1.2.82.MII_app controllers that invoke pick_fall_oper::open()
    switch (mode_id) {
        case ModeId::GROUND:      // 1
        case ModeId::FACE:        // 2
        case ModeId::VOICE:       // 4
        case 6:                   // TALENT_SHOW
        case 7:                   // BULLFIGHT
        case 8:                   // HIT_HAND
        case 20:                  // STICKY
        case 31:                  // PET
        case ModeId::LOW_BATTERY: // 40
        case 51:                  // NOVICE_BIRTH
        case 52:                  // NOVICE_LISTEN_NAME
        case ModeId::QUIET:       // 60
        case 70:                  // LASER_GAME
        case 90:                  // GUARD
        case 400:                 // VOICE_CONFIG
        case 500:                 // LANG_LEARN
        case 600:                 // STORYTELLING
        case 911:                 // SHELL_GAME
        case 912:                 // GAMEBALL
        case ModeId::LAN_CONTROL: // 1000
        case 2000:                // WAN_CONTROL
        case 3000:                // GRAPHIC
        case ModeId::DIR_CALIB:   // 5000
        case 19000:               // ADD_PATH
            return true;
        default:
            return false;
    }
}

bool is_fishing_window_open(uint32_t alg_id, int64_t elapsed_ms) {
    if (elapsed_ms < 0) return false;
    const FishWindow* arr = nullptr;
    size_t count = 0;
    if (alg_id == 328) {
        arr = kFishEasyWindows;
        count = sizeof(kFishEasyWindows) / sizeof(kFishEasyWindows[0]);
    } else if (alg_id == 329) {
        arr = kFishMediumWindows;
        count = sizeof(kFishMediumWindows) / sizeof(kFishMediumWindows[0]);
    } else if (alg_id == 330) {
        arr = kFishHardWindows;
        count = sizeof(kFishHardWindows) / sizeof(kFishHardWindows[0]);
    } else {
        return false;
    }
    for (size_t i = 0; i < count; ++i) {
        if (elapsed_ms >= arr[i].start_ms && elapsed_ms <= arr[i].end_ms) {
            return true;
        }
    }
    return false;
}

// Exact match to AlgCaller::split_high_algs @ 0xf0f7f0 & call_alg_stop @ 0xf12bc0:
// Stop cur_algs \ { a in next_algs | (a.attr & 1) != 0 } (subtract by alg_id); order: normal(desc) ++ high(desc).
std::vector<AlgSpec> compute_alg_stop_order(const std::vector<AlgSpec>& cur_algs,
                                            const std::vector<AlgSpec>& next_algs) {
    std::unordered_set<uint32_t> keep_continuous;
    for (const auto& a : next_algs) {
        if ((a.attr_id & 1U) != 0) {
            keep_continuous.insert(a.alg_id);
        }
    }
    std::vector<AlgSpec> normal;
    std::vector<AlgSpec> high;
    for (const auto& a : cur_algs) {
        if (keep_continuous.count(a.alg_id) != 0) continue;
        if ((a.attr_id & 2U) != 0) high.push_back(a);
        else normal.push_back(a);
    }
    auto desc = [](const AlgSpec& x, const AlgSpec& y) { return x.alg_id > y.alg_id; };
    std::sort(normal.begin(), normal.end(), desc);
    std::sort(high.begin(), high.end(), desc);
    normal.insert(normal.end(), high.begin(), high.end());
    return normal;
}

// Exact match to AlgCaller::split_high_algs @ 0xf0f7f0 & call_alg_start @ 0xf11cd0:
// Start cur_algs \ { a in prev_algs | (a.attr & 1) != 0 } (subtract by alg_id); order: high(asc) ++ normal(asc).
std::vector<AlgSpec> compute_alg_start_order(const std::vector<AlgSpec>& cur_algs,
                                             const std::vector<AlgSpec>& prev_algs) {
    std::unordered_set<uint32_t> already_continuous;
    for (const auto& a : prev_algs) {
        if ((a.attr_id & 1U) != 0) {
            already_continuous.insert(a.alg_id);
        }
    }
    std::vector<AlgSpec> normal;
    std::vector<AlgSpec> high;
    for (const auto& a : cur_algs) {
        if (already_continuous.count(a.alg_id) != 0) continue;
        if ((a.attr_id & 2U) != 0) high.push_back(a);
        else normal.push_back(a);
    }
    auto asc = [](const AlgSpec& x, const AlgSpec& y) { return x.alg_id < y.alg_id; };
    std::sort(high.begin(), high.end(), asc);
    std::sort(normal.begin(), normal.end(), asc);
    high.insert(high.end(), normal.begin(), normal.end());
    return high;
}

BehaviorEngine::BehaviorEngine(const MaterialDb& db, uint32_t rng_seed)
    : db_(db), rng_(rng_seed == 0 ? std::random_device{}() : rng_seed) {}

void BehaviorEngine::set_personality(int behavior_0_1_2, int version_flag_0_1) {
    behavior_ = std::max(0, std::min(2, behavior_0_1_2));
    version_flag_ = (version_flag_0_1 == 1) ? 1 : 0;
}

void BehaviorEngine::set_battery_state(int pct, int charge_type) {
    battery_pct_ = pct;
    charge_type_ = charge_type;
}

void BehaviorEngine::latch_doa_angle(int16_t body_deg, int64_t now_ms) {
    pending_doa_304_valid_ = true;
    pending_doa_304_deg_ = body_deg;
    pending_doa_304_ms_ = now_ms;
}

bool BehaviorEngine::is_fishing_timing_open(int64_t now_ms) const {
    if (!has_rsp_) return false;
    const int64_t elapsed = now_ms - rsp_play_start_ms_;
    for (const auto& a : cur_rsp_.algs) {
        if ((a.alg_id == 328 || a.alg_id == 329 || a.alg_id == 330) &&
            is_fishing_window_open(a.alg_id, elapsed)) {
            return true;
        }
    }
    return false;
}

bool BehaviorEngine::in_not_disturb_time() const {
    // Exact match to controller_charge_fg::is_in_not_disturb_time @ behavior_engine.clean.c:37115-37120
    const int srt = low_batt_cfg_.not_disturb_start_sec;
    const int end = low_batt_cfg_.not_disturb_end_sec;
    if (srt == end) return false;
    int cur_sec = local_sec_override_;
    if (cur_sec < 0) {
        std::time_t now_t = std::time(nullptr);
        struct tm lt {};
        if (localtime_r(&now_t, &lt) == nullptr) return false;
        cur_sec = lt.tm_hour * 3600 + lt.tm_min * 60 + lt.tm_sec;
    }
    if (srt < end) {
        return cur_sec >= srt && cur_sec <= end;
    }
    // Overnight wrap (e.g. 21:00 = 75600 .. 09:00 = 32400)
    return cur_sec >= srt || cur_sec <= end;
}

bool BehaviorEngine::try_charge_fg_auto_drive_out(int64_t now_ms) {
    // Exact match to controller_charge_fg::is_base_charge_auto_quit_charge @ 37084-37142
    if (cur_mode_ == ModeId::CHARGE_FG &&
        charge_fg_is_base_ &&
        charge_type_ == 2 &&
        low_batt_cfg_.is_auto_drive_out &&
        battery_pct_ >= low_batt_cfg_.auto_exit_charge_max_battery &&
        !in_not_disturb_time()) {
        auto s6 = db_.get_states_by_type(ModeId::GROUND, 6);
        return switch_mode(ModeId::GROUND, s6.empty() ? std::vector<uint8_t>{} : make_u32_le(s6[0]), now_ms);
    }
    return false;
}

bool BehaviorEngine::start(uint32_t initial_mode, int64_t now_ms) {
    if (!db_.is_loaded()) return false;
    stop_current_rsp(nullptr);
    if (!active_algs_.empty()) {
        auto to_stop = compute_alg_stop_order(active_algs_, {});
        if (!to_stop.empty() && cb_.on_alg_diff) cb_.on_alg_diff(to_stop, {});
        active_algs_.clear();
    }
    cur_mode_ = 0;
    last_mode_ = 0;
    cur_state_ = 0;
    cur_state_type_ = 0;
    has_rsp_ = false;
    powerkey_held_ = false;
    poweroff_awaiting_release_ = false;
    mcu_sleeping_ = false;
    pick_fall_enabled_ = false;
    charge_fg_is_base_ = false;
    charge_screen_awake_ = true;
    charge_screen_blank_due_ms_ = INT64_MAX;
    sleep_enter_ms_ = INT64_MIN;
    sleep_2h_fired_ = false;
    ear_l_cycles_ = 0;
    ear_r_cycles_ = 0;
    abnormal_state_ = 1;
    low_batt_dock_retries_ = 0;
    ground_enter_ms_ = now_ms;
    last_kws_no_doa_ms_ = INT64_MIN;
    pending_doa_304_valid_ = false;
    pending_doa_304_deg_ = 0;
    pending_doa_304_ms_ = INT64_MIN;
    idle_99995_fired_ = false;
    idle_99995_next_retry_ms_ = INT64_MIN;
    state1_enter_ms_ = INT64_MIN;
    state_enter_ms_ = INT64_MIN;
    sticky_last_reset_ms_ = INT64_MIN;
    guard_last_reset_ms_ = INT64_MIN;
    mode_timeout_fired_ = false;
    low_batt_cooldown_until_ms_ = INT64_MIN;
    face_reentry_cooldown_until_ms_ = INT64_MIN;
    mole_score_ = 0;
    mole_rounds_ = 0;
    shell_misses_ = 0;
    shell_rights_ = 0;
    novice_voice_cnt_ = 0;
    startup_done_modes_.clear();
    accu_by_mode_.clear();
    clear_accu_on_mode_exit_.clear();
    pending_synthetic_.clear();
    return switch_mode(initial_mode, {}, now_ms);
}

uint32_t BehaviorEngine::pick_startup_state(uint32_t mode_id) {
    // Exact fallback order from DBControl::get_DBState_by_state_type @ 0xef81f0: 3 -> 2 -> 1
    if (startup_done_modes_.count(mode_id) == 0) {
        auto s3 = db_.get_states_by_type(mode_id, 3);
        if (!s3.empty()) {
            startup_done_modes_.insert(mode_id);
            std::shuffle(s3.begin(), s3.end(), rng_);
            return s3[0];
        }
    }
    auto s2 = db_.get_states_by_type(mode_id, 2);
    if (!s2.empty()) {
        std::shuffle(s2.begin(), s2.end(), rng_);
        return s2[0];
    }
    return pick_natural_state(mode_id, 0);
}

uint32_t BehaviorEngine::pick_natural_state(uint32_t mode_id, uint32_t exclude_state_id) {
    auto s1 = db_.get_states_by_type(mode_id, 1);
    if (s1.empty()) return 0;
    if (s1.size() == 1) return s1[0];
    // Avoid repeating exclude_state_id when count > 1 (matches get_natural_DBState @ 0xef86a0)
    std::uniform_int_distribution<size_t> dist(0, s1.size() - 1);
    for (int tries = 0; tries < 32; ++tries) {
        uint32_t cand = s1[dist(rng_)];
        if (cand != exclude_state_id) return cand;
    }
    for (uint32_t cand : s1) {
        if (cand != exclude_state_id) return cand;
    }
    return s1[0];
}

void BehaviorEngine::stop_current_rsp(const ResolvedRsp* next_rsp) {
    if (!has_rsp_) return;
    const ResolvedRsp prev = cur_rsp_;
    if (cb_.on_stop_rsp) {
        cb_.on_stop_rsp(prev, next_rsp);
    }
    if (!next_rsp && !active_algs_.empty()) {
        const auto to_stop = compute_alg_stop_order(active_algs_, {});
        if (!to_stop.empty() && cb_.on_alg_diff) {
            cb_.on_alg_diff(to_stop, {});
        }
        active_algs_.clear();
    }
    has_rsp_ = false;
}

bool BehaviorEngine::play_rsp_id(uint64_t rsp_id, int64_t now_ms) {
    ResolvedRsp next;
    if (!db_.resolve_rsp(rsp_id, target_behavior(), next, cur_state_)) {
        return false;
    }

    // Keep live BPU face identification (alg_id=1 "facerec") active during Face Mode states
    // that already run camera persondet (alg_id=2), matching rsp 27012 (F_stare_at_1), so Loona
    // identifies who is in front of her (and notices when family members join or swap places)
    // without waiting for a wake-word transition into Mode 4.
    if (cur_mode_ == ModeId::FACE) {
        bool has_body_det = false;
        bool has_face_rec = false;
        for (const auto& a : next.algs) {
            if (a.alg_id == 2U) has_body_det = true;
            if (a.alg_id == 1U) has_face_rec = true;
        }
        if (has_body_det && !has_face_rec) {
            next.algs.insert(next.algs.begin(), AlgSpec{1U, 0U});
        }
    }

    const bool had_prev = has_rsp_;
    const ResolvedRsp prev = cur_rsp_;

    // When the exact same rsp_id replays itself with an identical algorithm set (e.g. Mode 2
    // state 211 F_stare_at_1 looping on 99999), keep the running perception/nav algorithms
    // alive instead of tearing them down and restarting them every 30s (which reset alg_id=405's
    // face-disappear timer and triggered false alg_id=4 objdet STUCK=20012 spikes!).
    const bool same_rsp_algs = had_prev &&
                               prev.info.rsp_id == next.info.rsp_id &&
                               active_algs_.size() == next.algs.size() &&
                               std::equal(active_algs_.begin(), active_algs_.end(), next.algs.begin(),
                                          [](const AlgSpec& a, const AlgSpec& b) {
                                              return a.alg_id == b.alg_id && a.attr_id == b.attr_id;
                                          });
    const auto to_stop = same_rsp_algs ? std::vector<AlgSpec>{}
                                       : compute_alg_stop_order(active_algs_, next.algs);
    const auto to_start = same_rsp_algs ? std::vector<AlgSpec>{}
                                        : compute_alg_start_order(next.algs, active_algs_);

    if (had_prev && cb_.on_stop_rsp) {
        cb_.on_stop_rsp(prev, &next);
    }
    if ((!to_stop.empty() || !to_start.empty()) && cb_.on_alg_diff) {
        cb_.on_alg_diff(to_stop, to_start);
    }

    // Exact stock AlgYawAngle (alg_id=304) @ 0xf17ca0/0xf27910: execute MCU 0x1b turn toward latched
    // speaker DOA if not already turned during INNER_WAKEUP_CON (e.g. wakeup from SLEEP or Voice entry)!
    if (pending_doa_304_valid_ && is_doa_allowed_mode(cur_mode_) && !powerkey_held_) {
        bool has_304 = false;
        for (const auto& a : to_start) {
            if (a.alg_id == 304) { has_304 = true; break; }
        }
        if (has_304) {
            const int64_t age = now_ms - pending_doa_304_ms_;
            pending_doa_304_valid_ = false;
            if (age >= 0 && age <= 3000 && cb_.on_doa_turn) {
                cb_.on_doa_turn(pending_doa_304_deg_);
            }
        }
    }

    // Build SendOs timeline if rsp_osg exists
    std::vector<OsTimelineEvent> os_timeline;
    if (!next.osg_ids.empty()) {
        auto osgs = next.osg_ids;
        std::shuffle(osgs.begin(), osgs.end(), rng_);
        const auto* pairs = db_.get_osg_pairs(osgs[0], target_behavior());
        if (pairs) {
            os_timeline = MaterialDb::build_os_timeline(*pairs);
        }
    }

    cur_rsp_ = std::move(next);
    has_rsp_ = true;
    rsp_play_start_ms_ = now_ms;
    active_algs_ = cur_rsp_.algs;
    ++transitions_;

    if (cb_.on_play_rsp) {
        cb_.on_play_rsp(cur_rsp_, had_prev ? &prev : nullptr, os_timeline);
    }
    return true;
}

bool BehaviorEngine::force_play_rsp(uint64_t rsp_id, int64_t now_ms) {
    return play_rsp_id(rsp_id, now_ms);
}

void BehaviorEngine::stop_active_rsp() {
    stop_current_rsp(nullptr);
}

bool BehaviorEngine::switch_state(uint32_t state_id, int64_t now_ms) {
    if (state_id == 0) {
        const uint32_t excl = (cur_state_type_ == 1) ? cur_state_ : 0;
        state_id = pick_natural_state(cur_mode_, excl);
        if (state_id == 0) return false;
    }
    const StateNode* st = db_.get_state(state_id);
    if (!st) return false;

    const uint32_t prev_state = cur_state_;
    const int32_t prev_state_type = cur_state_type_;
    const int64_t prev_state1_ms = state1_enter_ms_;
    const int64_t prev_state_ms = state_enter_ms_;
    const bool prev_timeout_fired = mode_timeout_fired_;
    cur_state_ = st->state_id;
    cur_state_type_ = st->state_type;
    // Preserve state_enter_ms_ across identical state self-loops (e.g. 611->611, 211->211)
    // and preserve state1_enter_ms_ across continuous state_type==1 standby loops (e.g. 721->722,
    // 211->211, 91231->91232) so standby watchdogs accumulate real idle duration instead of resetting!
    if (cur_state_ != prev_state || state_enter_ms_ == INT64_MIN) {
        state_enter_ms_ = now_ms;
    }
    mode_timeout_fired_ = false;
    if (cur_state_type_ == 1) {
        if (prev_state_type != 1 || state1_enter_ms_ == INT64_MIN) {
            state1_enter_ms_ = now_ms;
        }
    } else {
        state1_enter_ms_ = INT64_MIN;
    }

    // Look up state entry rsp_id: srt_rsp_id == 0, event_code == 0
    auto eit = st->transitions.find(0);
    if (eit == st->transitions.end()) {
        stop_current_rsp(nullptr);
        return true; // state exists but has no entry rsp
    }
    std::vector<uint64_t> entry_rsps;
    for (const auto& edge : eit->second) {
        if (edge.type == 1 && edge.srt_rsp_id == 0) {
            entry_rsps.push_back(edge.target_id);
        }
    }
    if (entry_rsps.empty()) {
        stop_current_rsp(nullptr);
        return true;
    }
    std::shuffle(entry_rsps.begin(), entry_rsps.end(), rng_);
    for (uint64_t rid : entry_rsps) {
        if (play_rsp_id(rid, now_ms)) return true;
    }
    // Restore ALL previous state & timer fields if no entry rsp resolved!
    cur_state_ = prev_state;
    cur_state_type_ = prev_state_type;
    state1_enter_ms_ = prev_state1_ms;
    state_enter_ms_ = prev_state_ms;
    mode_timeout_fired_ = prev_timeout_fired;
    return false;
}

bool BehaviorEngine::switch_state_plus(uint32_t target_state_id, int64_t now_ms) {
    if (target_state_id == 0) {
        return switch_state(0, now_ms);
    }
    const StateNode* st = db_.get_state(target_state_id);
    if (!st) return false;
    if (st->mode_id == cur_mode_) {
        return switch_state(target_state_id, now_ms);
    }
    // Cross-mode state switch: pass 4-byte LE state_id as SWITCH_DATA.param (0xc7adc0)
    return switch_mode(st->mode_id, make_u32_le(target_state_id), now_ms);
}

bool BehaviorEngine::enter_role_mode(uint32_t mode_id,
                                     const std::vector<uint8_t>& param,
                                     int64_t now_ms) {
    // Ground guard: if charging and not coming from ChargeFg, redirect to ChargeFg
    if (mode_id == ModeId::GROUND && charge_type_ != 0 && last_mode_ != ModeId::CHARGE_FG) {
        const uint8_t is_usb = (charge_type_ == 1) ? 1 : 0;
        return switch_mode(ModeId::CHARGE_FG, {is_usb}, now_ms);
    }

    uint32_t init_state = 0;
    if (param.size() == 4) {
        const uint32_t req_state = read_u32_le(param);
        const StateNode* s = db_.get_state(req_state);
        if (s && s->mode_id == mode_id) {
            init_state = req_state;
        }
    }
    if (init_state == 0 && mode_id == ModeId::GROUND && abnormal_state_ == 4 && db_.get_state(191)) {
        // Robot is still overturned (e.g. fell during LAN_CONTROL/spatial) -> stand up immediately
        init_state = 191;
    }
    if (init_state == 0) {
        init_state = pick_startup_state(mode_id);
    }
    if (init_state == 0) return true;
    return switch_state(init_state, now_ms);
}

bool BehaviorEngine::switch_mode(uint32_t next_mode,
                                 const std::vector<uint8_t>& param,
                                 int64_t now_ms) {
    // Non-DB utility/factory modes registered in ControllerManager Factory (even if absent from DB mode table)
    const bool is_sys_mode = (next_mode == ModeId::SLEEP || next_mode == ModeId::WAKEUP ||
                              next_mode == ModeId::CHARGE_FG || next_mode == ModeId::POWEROFF ||
                              next_mode == ModeId::UPGRADE || next_mode == ModeId::RESTORE ||
                              next_mode == ModeId::RESET_WIFI || next_mode == ModeId::TEST ||
                              next_mode == ModeId::FACTORY_TEST || next_mode == ModeId::ERROR_MODE);
    if (next_mode == 0 || (!is_sys_mode && !db_.has_mode(next_mode))) {
        return false;
    }
    // Exact ControllerError::is_enable_switch() @ 0xd1c730: ERROR_MODE (93000) ONLY allows
    // transitioning to POWEROFF (20000), RESET_WIFI (15000), or staying in ERROR_MODE.
    if (cur_mode_ == ModeId::ERROR_MODE &&
        next_mode != ModeId::POWEROFF &&
        next_mode != ModeId::RESET_WIFI &&
        next_mode != ModeId::ERROR_MODE) {
        return false;
    }
    if (next_mode == cur_mode_ && cur_mode_ != 0 && param.empty()) {
        return true;
    }

    const uint32_t prev_mode = cur_mode_;
    powerkey_held_ = false; // new mode controller always starts with m_powerkey_down = false
    poweroff_awaiting_release_ = false;
    pending_synthetic_.clear(); // prevent old-mode synthetic events (e.g. 39951) leaking across mode switch!

    // Exit old mode: stop active playback, stop all active rsp algs, & clear mode_out_clear accus
    if (has_rsp_) {
        if (cb_.on_stop_rsp) cb_.on_stop_rsp(cur_rsp_, nullptr);
        has_rsp_ = false;
    }
    if (!active_algs_.empty()) {
        const auto to_stop = compute_alg_stop_order(active_algs_, {});
        if (!to_stop.empty() && cb_.on_alg_diff) {
            cb_.on_alg_diff(to_stop, {});
        }
        active_algs_.clear();
    }
    auto mit_accu = accu_by_mode_.find(prev_mode);
    if (mit_accu != accu_by_mode_.end()) {
        for (int32_t ev : clear_accu_on_mode_exit_) {
            mit_accu->second.erase(ev);
        }
    }
    clear_accu_on_mode_exit_.clear();
    if (prev_mode == ModeId::LOW_BATTERY || prev_mode == ModeId::QUIET) {
        low_batt_dock_retries_ = 0;
    }
    if (prev_mode == ModeId::LOW_BATTERY && next_mode != ModeId::LOW_BATTERY) {
        // Exact ControllerLowBattery::thread_end() @ 0xc98240: 30s re-entry cooldown
        low_batt_cooldown_until_ms_ = now_ms + 30000LL;
    }
    if (prev_mode != next_mode && (prev_mode == 922 || next_mode == 922)) {
        mole_score_ = 0;
        mole_rounds_ = 0;
    }
    if (prev_mode != next_mode && (prev_mode == 911 || next_mode == 911)) {
        shell_misses_ = 0;
        shell_rights_ = 0;
    }
    if (prev_mode != next_mode && (prev_mode == 52 || next_mode == 52)) {
        novice_voice_cnt_ = 0;
    }
    if (prev_mode == ModeId::IMU_CALIB && cb_.on_imu_calib_hw) {
        cb_.on_imu_calib_hw(false);
    }
    if (prev_mode == ModeId::LAN_CONTROL && cb_.on_lan_exit) {
        cb_.on_lan_exit();
    }
    const bool want_pick_fall = mode_enables_pick_fall(next_mode);
    if (pick_fall_enabled_ && !want_pick_fall) {
        pick_fall_enabled_ = false;
        if (!mcu_sleeping_ && cb_.on_pick_fall_detect) {
            cb_.on_pick_fall_detect(false);
        }
    }
    const bool entering_sleep_family = (next_mode == ModeId::SLEEP ||
                                        next_mode == ModeId::CHARGE_FG ||
                                        next_mode == ModeId::WAKEUP ||
                                        next_mode == ModeId::POWEROFF);
    bool woke_mcu_now = false;
    if (mcu_sleeping_ && !entering_sleep_family) {
        mcu_sleeping_ = false;
        woke_mcu_now = true;
        if (cb_.on_sleep_state) cb_.on_sleep_state(false);
        if (cb_.on_display_power) cb_.on_display_power(true);
    }

    last_mode_ = prev_mode;
    cur_mode_ = next_mode;
    cur_state_ = 0;
    cur_state_type_ = 0;
    charge_screen_awake_ = true;
    charge_screen_blank_due_ms_ = INT64_MAX;
    sleep_enter_ms_ = INT64_MIN;
    sleep_2h_fired_ = false;
    // Exact match to LowBatteryCfg::update_recharge_timer @ 0xfe3250:
    // starts fresh timer ONLY on mode transition into GROUND; stopped when leaving GROUND.
    ground_enter_ms_ = now_ms;
    idle_99995_fired_ = false;
    idle_99995_next_retry_ms_ = INT64_MIN;
    state1_enter_ms_ = INT64_MIN;
    state_enter_ms_ = INT64_MIN;
    mode_timeout_fired_ = false;
    if (next_mode == ModeId::FACE) {
        face_reentry_cooldown_until_ms_ = INT64_MIN;
    }
    sticky_last_reset_ms_ = (next_mode == 20) ? now_ms : INT64_MIN;
    guard_last_reset_ms_  = (next_mode == 90) ? now_ms : INT64_MIN;
    low_batt_search_start_ms_ = (next_mode == ModeId::LOW_BATTERY) ? now_ms : INT64_MIN;

    if (cb_.on_mode_changed) {
        cb_.on_mode_changed(prev_mode, next_mode, param);
    }

    // Specialized non-role system modes (exact rules from controller_sleep/wakeup/charge_fg/poweroff)
    if (next_mode == ModeId::SLEEP) {
        if (charge_type_ != 0) {
            const uint8_t is_usb = (charge_type_ == 1) ? 1 : 0;
            return switch_mode(ModeId::CHARGE_FG, {is_usb}, now_ms);
        }
        sleep_enter_ms_ = now_ms;
        sleep_2h_fired_ = false;
        mcu_sleeping_ = true;
        abnormal_state_ = 1; // MCU re-evaluates posture fresh after wake_mcu()
        if (cb_.on_th1520_mode) cb_.on_th1520_mode(false, kTh1520ThreshOneway);
        if (cb_.on_sleep_state) cb_.on_sleep_state(true);
        if (cb_.on_display_power) cb_.on_display_power(false);
        return true;
    }

    if (next_mode == ModeId::CHARGE_FG) {
        // Exact match to controller_charge_fg @ 23556 / 0xcd21a0:
        // param[0]==1 is USB, !=1 is base/dock; check auto-drive-out BEFORE sleeping MCU or blanking!
        charge_fg_is_base_ = (param.empty() ? (charge_type_ == 2) : (param[0] != 1));
        if (try_charge_fg_auto_drive_out(now_ms)) {
            return true;
        }
        charge_screen_awake_ = true;
        charge_screen_blank_due_ms_ = now_ms + 3000;
        if (cb_.on_th1520_mode) cb_.on_th1520_mode(false, kTh1520ThreshOneway);
        if (!mcu_sleeping_) {
            mcu_sleeping_ = true;
            abnormal_state_ = 1; // MCU re-evaluates posture fresh after wake_mcu()
            if (cb_.on_sleep_state) cb_.on_sleep_state(true);
        }
        // Render charge UI frame BEFORE turning LCD backlight on (eliminates stale-frame flash)
        if (cb_.on_charge_ui) cb_.on_charge_ui(battery_pct_, charge_fg_is_base_, true);
        if (cb_.on_display_power) cb_.on_display_power(true);
        return true;
    }

    if (next_mode == ModeId::WAKEUP) {
        const uint8_t src = param.empty() ? 0 : param[0];
        if (src == 2 || src == 3 || charge_type_ != 0) {
            const uint8_t is_usb = (src == 3) ? 0 : ((src == 2 || charge_type_ == 1) ? 1 : 0);
            return switch_mode(ModeId::CHARGE_FG, {is_usb}, now_ms);
        }
        if (cb_.on_th1520_mode) cb_.on_th1520_mode(true, kTh1520ThreshFullspeed);
        // Route to Ground with state_type == 5 (wakeup state) if available
        auto wake_states = db_.get_states_by_type(ModeId::GROUND, 5);
        std::vector<uint8_t> gparam;
        if (!wake_states.empty()) {
            gparam = make_u32_le(wake_states[0]);
        }
        return switch_mode(ModeId::GROUND, gparam, now_ms);
    }

    if (next_mode == ModeId::POWEROFF) {
        const int reason = param.empty() ? 0 : static_cast<int>(param[0]);
        if (reason == 0) {
            // Exact match to controller_poweroff::thread_start @ 0xcce390:
            // PowerKey 3s shows prompt & waits for release (10000 -> poweroff) OR 7s hold (78 -> RESET_WIFI 15000)!
            poweroff_awaiting_release_ = true;
            if (cb_.on_poweroff_ui) cb_.on_poweroff_ui(true);
            if (cb_.on_display_power) cb_.on_display_power(true);
            return true;
        }
        if (cb_.on_poweroff_ui) cb_.on_poweroff_ui(false);
        if (cb_.on_display_power) cb_.on_display_power(true);
        if (cb_.on_poweroff) cb_.on_poweroff(reason);
        return true;
    }

    // Specialized active controllers hardware hooks (IMU_CALIB 4000, LAN_CONTROL 1000)
    if (next_mode == ModeId::IMU_CALIB && cb_.on_imu_calib_hw) {
        cb_.on_imu_calib_hw(true);
    } else if (next_mode == ModeId::LAN_CONTROL && cb_.on_lan_enter) {
        cb_.on_lan_enter();
    }

    // Entering an active role mode from sleep/charge (or boot) restores TH1520 fullspeed (0.6f)
    if ((woke_mcu_now && prev_mode != ModeId::WAKEUP) ||
        prev_mode == ModeId::SLEEP || prev_mode == ModeId::CHARGE_FG || prev_mode == 0) {
        if (cb_.on_th1520_mode) cb_.on_th1520_mode(true, kTh1520ThreshFullspeed);
    }

    // Enable MCU pickup/fall detection BEFORE starting role animations (skip if GROUND will redirect to CHARGE_FG)
    const bool ground_charge_redirect =
        (next_mode == ModeId::GROUND && charge_type_ != 0 && prev_mode != ModeId::CHARGE_FG);
    if (want_pick_fall && !pick_fall_enabled_ && !ground_charge_redirect) {
        pick_fall_enabled_ = true;
        if (cb_.on_pick_fall_detect) {
            cb_.on_pick_fall_detect(true);
        }
    }

    if (is_role_mode_in_db(db_, next_mode)) {
        return enter_role_mode(next_mode, param, now_ms);
    }
    return true;
}

bool BehaviorEngine::is_event_blocked_by_time(int32_t event_code, int64_t now_ms) const {
    if (!has_rsp_) return false;
    auto it = cur_rsp_.block_intervals.find(event_code);
    if (it == cur_rsp_.block_intervals.end()) return false;
    const int64_t elapsed = now_ms - rsp_play_start_ms_;
    for (const auto& iv : it->second) {
        if (iv.srt_ms <= elapsed && elapsed <= iv.end_ms) {
            return true;
        }
    }
    return false;
}

int BehaviorEngine::handle_accumulate(int32_t event_code, int64_t now_ms) {
    // Exact match to ControllerRoleBase::handle_accu_event_new @ 0xc7d060
    const auto* rules_ptr = db_.get_accu_rules(cur_mode_, event_code);
    if (!rules_ptr || rules_ptr->empty()) return 0;

    auto rules = *rules_ptr;
    std::shuffle(rules.begin(), rules.end(), rng_);

    bool all_clear = true;
    for (const auto& r : rules) {
        if (!r.mode_out_clear) {
            all_clear = false;
            break;
        }
    }
    if (all_clear) {
        clear_accu_on_mode_exit_.insert(event_code);
    }

    auto& st = accu_by_mode_[cur_mode_][event_code];
    // CRITICAL detail: check cooldown BEFORE incrementing!
    // Use strict '<' so cool_down_time == 0 rules (5 of 11 rows in material.db) allow same-ms triggers.
    if (now_ms < st.next_allowed_ms) {
        return 1; // dropped silently in cooldown
    }

    if (st.count == -1) {
        st.count = 1;
    } else if (st.count < INT32_MAX) {
        ++st.count;
    }

    for (const auto& r : rules) {
        if (r.max_count == st.count) {
            if (r.count_zero) {
                st.count = -1;
            }
            st.next_allowed_ms = (r.cool_down_time > 0) ? (now_ms + r.cool_down_time) : INT64_MIN;
            if (switch_state_plus(r.state_id, now_ms)) {
                return 2; // triggered & handled
            }
            return 0;
        }
    }
    return 0;
}

void BehaviorEngine::apply_rsp_state_probability(std::vector<TransitionEdge>& candidates) {
    // Exact match to DBState::handle_rsp_state_by_probability @ 0xf016a0:
    // - Find first type==2 index
    // - Group type==2 indices by distinct probability key (map ascending)
    // - If key 100 exists: deterministically swap first entry of bucket 100 into first_idx
    // - Else if > 1 distinct keys and not all 0: sum distinct keys ONCE, draw [1, sum],
    //   pick bucket where cum >= r, shuffle that bucket, swap [0] into first_idx.
    size_t first_idx = candidates.size();
    std::map<uint8_t, std::vector<size_t>> buckets;
    for (size_t i = 0; i < candidates.size(); ++i) {
        if (candidates[i].type == 2) {
            if (first_idx == candidates.size()) first_idx = i;
            buckets[candidates[i].probability].push_back(i);
        }
    }
    if (buckets.size() <= 1) return;

    bool any_nonzero = false;
    for (const auto& kv : buckets) {
        if (kv.first != 0) {
            any_nonzero = true;
            break;
        }
    }
    if (!any_nonzero) return;

    auto it100 = buckets.find(100);
    if (it100 != buckets.end() && !it100->second.empty()) {
        std::swap(candidates[first_idx], candidates[it100->second[0]]);
        return;
    }

    uint64_t total_sum = 0;
    for (const auto& kv : buckets) {
        total_sum += kv.first; // distinct key summed ONCE!
    }
    if (total_sum == 0) return;

    std::uniform_int_distribution<uint64_t> dist(1, total_sum);
    const uint64_t r = dist(rng_);
    uint64_t cum = 0;
    for (auto& kv : buckets) {
        cum += kv.first;
        if (cum >= r) {
            std::shuffle(kv.second.begin(), kv.second.end(), rng_);
            std::swap(candidates[first_idx], candidates[kv.second[0]]);
            return;
        }
    }
}

bool BehaviorEngine::handle_inner_event(int32_t inner_code,
                                        const std::vector<uint8_t>& param,
                                        int64_t now_ms,
                                        bool has_doa,
                                        int16_t doa_body_deg,
                                        double kws_own_audio_floor) {
    if (inner_code == EventCode::INNER_POWERKEY_DOWN) {
        // Exact match to ControllerRoleBase @ 21741 + special_process_inner_powerkey_down NO-OPs
        // in DANCE (6), NOVICE_* (50..53), LAN_CONTROL (1000), GRAPHIC (3000), DIR_CALIB (5000), & sys modes
        if (cur_mode_ != ModeId::SLEEP && cur_mode_ != ModeId::CHARGE_FG &&
            cur_mode_ != ModeId::POWEROFF && cur_mode_ != ModeId::DIR_CALIB &&
            cur_mode_ != ModeId::IMU_CALIB &&
            cur_mode_ != ModeId::RESET_WIFI && cur_mode_ != ModeId::UPGRADE &&
            cur_mode_ != ModeId::RESTORE && cur_mode_ != ModeId::FACTORY_TEST &&
            cur_mode_ != ModeId::ERROR_MODE &&
            cur_mode_ != 6 && cur_mode_ != 50 && cur_mode_ != 51 &&
            cur_mode_ != 52 && cur_mode_ != 53 &&
            cur_mode_ != ModeId::LAN_CONTROL && cur_mode_ != 3000) {
            powerkey_held_ = true;
            stop_current_rsp(nullptr);
        }
        return true;
    }
    if (inner_code == EventCode::INNER_POWERKEY_3S) {
        if (cur_mode_ == ModeId::POWEROFF) return false;
        return switch_mode(ModeId::POWEROFF, {0}, now_ms);
    }
    if (inner_code == EventCode::INNER_POWERKEY_7S) {
        // Exact match to controller_poweroff::process_inner_event @ 0xccd658:
        // 7s hold transitions to RESET_WIFI (15000) ONLY while POWEROFF awaits release or in ERROR_MODE!
        if ((cur_mode_ == ModeId::POWEROFF && poweroff_awaiting_release_) ||
            cur_mode_ == ModeId::ERROR_MODE) {
            poweroff_awaiting_release_ = false;
            return switch_mode(ModeId::RESET_WIFI, {}, now_ms);
        }
        return false;
    }
    if (inner_code == EventCode::INNER_BATTERY_CHANGED) {
        if (param.size() >= 2) {
            battery_pct_ = static_cast<int>(static_cast<uint16_t>(param[0]) |
                                            (static_cast<uint16_t>(param[1]) << 8));
        } else if (param.size() == 1) {
            battery_pct_ = static_cast<int>(param[0]);
        }
        if (try_charge_fg_auto_drive_out(now_ms)) {
            return true;
        }
        if (cur_mode_ == ModeId::CHARGE_FG && cb_.on_charge_ui) {
            cb_.on_charge_ui(battery_pct_, charge_fg_is_base_, charge_screen_awake_);
        }
        return true;
    }
    if (inner_code == EventCode::INNER_LOW_BATT_OFF) {
        // Ignore duplicate low-battery triggers if shutdown is already executing
        if (cur_mode_ == ModeId::POWEROFF && !poweroff_awaiting_release_) return false;
        // Exact match to InputBatteryPowerEvent @ 0xeb1100 -> POWEROFF_SRC = 2 (LowBattery) or explicit reason (e.g. 5=2h sleep)
        const uint8_t reason = param.empty() ? 2 : param[0];
        return switch_mode(ModeId::POWEROFF, {reason}, now_ms);
    }
    if (inner_code == EventCode::INNER_REBOOT_CHARGE) {
        // Exact match to InputBatteryPowerEvent @ 0xeb1100: <2% while charging -> system("reboot charge")
        if (cb_.on_reboot_charge) cb_.on_reboot_charge();
        return true;
    }
    if (inner_code == EventCode::INNER_IMU_HW_ERROR) {
        if (cur_mode_ == ModeId::POWEROFF && !poweroff_awaiting_release_) return false;
        // Exact match to msg::msg_process 0x0033 -> ModeId::ERROR_MODE (93000) with LE16 {7, 0}
        return switch_mode(ModeId::ERROR_MODE, param.empty() ? std::vector<uint8_t>{7, 0} : param, now_ms);
    }
    if (inner_code == EventCode::INNER_TEST_MODE) {
        if (cur_mode_ == ModeId::POWEROFF && !poweroff_awaiting_release_) return false;
        return switch_mode(ModeId::TEST, {1}, now_ms);
    }
    if (inner_code == EventCode::INNER_COMM_POWEROFF) {
        if (cur_mode_ == ModeId::POWEROFF) {
            if (!poweroff_awaiting_release_) return false;
            poweroff_awaiting_release_ = false;
            if (cb_.on_poweroff_ui) cb_.on_poweroff_ui(false);
            if (cb_.on_poweroff) cb_.on_poweroff(0);
            return true;
        }
        const uint8_t reason = (cur_mode_ == ModeId::FACE) ? 5 : 6;
        return switch_mode(ModeId::POWEROFF, {reason}, now_ms);
    }
    // ControllerLanConfig (1000) exact C++ inner-event exits (0xcf9700)
    if (cur_mode_ == ModeId::LAN_CONTROL) {
        if (inner_code == EventCode::INNER_LAN_EXIT_1 || inner_code == EventCode::INNER_LAN_EXIT_2) {
            return switch_mode(ModeId::GROUND, {}, now_ms);
        }
        if (inner_code == EventCode::INNER_LAN_TO_CHARGE) {
            const uint8_t is_usb = (charge_type_ == 1) ? 1 : 0;
            return switch_mode(ModeId::CHARGE_FG, {is_usb}, now_ms);
        }
        if (inner_code == EventCode::INNER_LAN_TO_SLEEP) {
            return switch_mode(ModeId::SLEEP, {}, now_ms);
        }
    }
    // ControllerEarAbnormal (700) TTS/audio hint inner events (411004/411005/411006 from AlgRotateEar)
    if (inner_code == EventCode::INNER_EAR_HINT_TTS ||
        inner_code == EventCode::INNER_EAR_HINT_PLAY ||
        inner_code == EventCode::INNER_EAR_HINT_STOP) {
        if (cb_.on_ear_hint) {
            cb_.on_ear_hint(inner_code, std::string(param.begin(), param.end()));
        }
        return true;
    }
    // ControllerAutomaticRecharge (40/60) libIMUCorrection.so notifications (400314/400315/400316)
    if (inner_code == EventCode::INNER_IMU_CORR_540 ||
        inner_code == EventCode::INNER_IMU_CORR_180 ||
        inner_code == EventCode::INNER_IMU_CORR_NO_DATA) {
        if (cb_.on_comm) cb_.on_comm(static_cast<uint64_t>(inner_code), inner_code);
        return true;
    }
    if (inner_code == EventCode::INNER_WAKEUP_START) {
        // Explicit early-stop hook (NOT emitted on TH1520 0x0220 which would wipe wake_up_threshold!):
        // Refuse during powerkey hold, non-voice/calibration/system modes, picked-up/fallen, or ignored/blocked 40000.
        if (powerkey_held_ || !is_doa_allowed_mode(cur_mode_)) {
            return false;
        }
        if ((cur_mode_ == ModeId::GROUND || cur_mode_ == ModeId::LOW_BATTERY || cur_mode_ == ModeId::QUIET) &&
            (abnormal_state_ == 3 || abnormal_state_ == 4)) {
            return false;
        }
        const StateNode* st = db_.get_state(cur_state_);
        if ((st && st->ignored_events.count(EventCode::VC_AROUSAL) != 0) ||
            is_event_blocked_by_time(EventCode::VC_AROUSAL, now_ms)) {
            return false;
        }
        stop_current_rsp(nullptr);
        return true;
    }

    // Exact Stage-2 TH1520 KWS threshold check (ControllerRoleBase::pre_process_inner_event @ L20802)
    if (inner_code == EventCode::INNER_WAKEUP_CON) {
        float score = 0.0f;
        if (param.size() >= 4) {
            std::memcpy(&score, param.data(), sizeof(score));
        }
        // In Sleep/ChargeFg, TH1520 is already locked to stricter "oneway" 0.85f -> emit 40000 directly
        bool pass = (cur_mode_ == ModeId::SLEEP || cur_mode_ == ModeId::CHARGE_FG);
        if (!pass) {
            const double thresh = effective_kws_threshold(kws_own_audio_floor);
            pass = th1520_kws_passes_threshold(score, thresh);
        }
        if (pass) {
            const StateNode* cur_st_doa = db_.get_state(cur_state_);
            const bool vc_suppressed = (cur_st_doa && cur_st_doa->ignored_events.count(EventCode::VC_AROUSAL) != 0) ||
                                       is_event_blocked_by_time(EventCode::VC_AROUSAL, now_ms);
            const bool allow_doa = !powerkey_held_ &&
                                   is_doa_allowed_mode(cur_mode_) &&
                                   !vc_suppressed;
            if (allow_doa) {
                if (has_doa && cb_.on_doa_turn) {
                    last_kws_no_doa_ms_ = INT64_MIN;
                    pending_doa_304_valid_ = false;
                    cb_.on_doa_turn(doa_body_deg);
                } else if (!has_doa) {
                    last_kws_no_doa_ms_ = now_ms;
                }
            } else if (has_doa) {
                // Latch DOA for AlgYawAngle (304) after waking from SLEEP/CHARGE_FG into VOICE
                latch_doa_angle(doa_body_deg, now_ms);
            }
            return handle_response_event(EventCode::VC_AROUSAL, {}, now_ms);
        }
        ++events_dropped_;
        return false;
    }

    // Delayed 0x0221 DOA arriving shortly (<=150ms) after a passing 0x0222 KWS event
    if (inner_code == EventCode::INNER_DELAYED_DOA) {
        const StateNode* cur_st_doa = db_.get_state(cur_state_);
        const bool vc_suppressed = (cur_st_doa && cur_st_doa->ignored_events.count(EventCode::VC_AROUSAL) != 0) ||
                                   is_event_blocked_by_time(EventCode::VC_AROUSAL, now_ms);
        if (has_doa && !powerkey_held_ && last_kws_no_doa_ms_ != INT64_MIN &&
            now_ms >= last_kws_no_doa_ms_ && (now_ms - last_kws_no_doa_ms_) <= 150 &&
            is_doa_allowed_mode(cur_mode_) && !vc_suppressed) {
            last_kws_no_doa_ms_ = INT64_MIN;
            if (cb_.on_doa_turn) cb_.on_doa_turn(doa_body_deg);
            return true;
        }
        return false;
    }

    return false;
}

bool BehaviorEngine::handle_sensor_event(const SensorEvent& ev, int64_t now_ms) {
    if (ev.is_inner) {
        return handle_inner_event(ev.code, ev.param, now_ms);
    }
    return handle_response_event(ev.code, ev.param, now_ms);
}

bool BehaviorEngine::notify_txt_finished(uint64_t finished_rsp_id, int64_t now_ms) {
    return handle_response_event(EventCode::TXT_FINISHED, make_u64_le(finished_rsp_id), now_ms);
}

bool BehaviorEngine::notify_mp4_finished(int64_t now_ms, uint64_t finished_rsp_id) {
    std::vector<uint8_t> param;
    if (finished_rsp_id != 0) {
        param = make_u64_le(finished_rsp_id);
    }
    if (handle_response_event(EventCode::MP4_FINISHED, param, now_ms)) {
        return true;
    }
    // MP4-only animations (e.g. 915311/915321/915331 PH_tickle_wait_1..3 with is_mp4=1, is_txt=0)
    // transition on 99999 in material.db; bridge MP4 EOF -> 99999 so they never hang!
    if (has_rsp_ && cur_rsp_.info.is_mp4 && !cur_rsp_.info.is_txt &&
        (finished_rsp_id == 0 || finished_rsp_id == cur_rsp_.info.rsp_id)) {
        return notify_txt_finished(cur_rsp_.info.rsp_id, now_ms);
    }
    return false;
}

void BehaviorEngine::tick(int64_t now_ms) {
    // LowBatteryCfg 35-min Ground auto-recharge / quiet timer -> emits 99995 (exact match to 0xfe3250)
    if (low_batt_cfg_.is_no_inter_auto_recharge &&
        cur_mode_ == ModeId::GROUND &&
        !idle_99995_fired_ &&
        low_batt_cfg_.recharge_minutes > 0) {
        const int64_t idle_limit_ms = static_cast<int64_t>(low_batt_cfg_.recharge_minutes) * 60000LL;
        if (now_ms - ground_enter_ms_ >= idle_limit_ms && now_ms >= idle_99995_next_retry_ms_) {
            if (handle_response_event(EventCode::NO_INTERACTION_IDLE, {}, now_ms)) {
                idle_99995_fired_ = true;
            } else {
                // Current Ground state may lack a 99995 edge (15 of 91 states); retry once/sec
                idle_99995_next_retry_ms_ = now_ms + 1000;
            }
        }
    }
    // controller_sleep 2-hour (0x6ddd00 = 7,200,000 ms) auto-poweroff timer -> POWEROFF(5) (0xc5ee60)
    if (cur_mode_ == ModeId::SLEEP && !sleep_2h_fired_ &&
        sleep_enter_ms_ != INT64_MIN && (now_ms - sleep_enter_ms_) >= 7200000LL) {
        sleep_2h_fired_ = true;
        switch_mode(ModeId::POWEROFF, {5}, now_ms);
        return;
    }
    // controller_charge_fg 3000 ms screen-blank timer (0xcd21a0)
    if (cur_mode_ == ModeId::CHARGE_FG && charge_screen_awake_ &&
        now_ms >= charge_screen_blank_due_ms_) {
        charge_screen_awake_ = false;
        charge_screen_blank_due_ms_ = INT64_MAX;
        if (cb_.on_display_power) cb_.on_display_power(false);
        if (cb_.on_charge_ui) cb_.on_charge_ui(battery_pct_, charge_fg_is_base_, false);
    }
    // Check is_base_charge_auto_quit_charge (e.g. when Do-Not-Disturb window ends while docked at 100%)
    try_charge_fg_auto_drive_out(now_ms);

    // LOW_BATTERY (Mode 40) no-dock failsafe: if Loona searches continuously for 5 min without
    // spotting the charging dock, protect the battery via clean POWEROFF(2) (<=15%) or SLEEP (>15%).
    if (cur_mode_ == ModeId::LOW_BATTERY && low_batt_no_dock_timeout_ms_ > 0 &&
        low_batt_search_start_ms_ != INT64_MIN &&
        (now_ms - low_batt_search_start_ms_) >= low_batt_no_dock_timeout_ms_) {
        const int64_t waited = now_ms - low_batt_search_start_ms_;
        low_batt_search_start_ms_ = INT64_MIN;
        if (battery_pct_ <= 15) {
            LOONA_LOGW("hald.beh", "LOW_BATTERY (40) no dock found after %lldms at bat=%d%% -> POWEROFF(2)",
                       static_cast<long long>(waited), battery_pct_);
            switch_mode(ModeId::POWEROFF, {2}, now_ms);
        } else {
            LOONA_LOGI("hald.beh", "LOW_BATTERY (40) no dock found after %lldms at bat=%d%% -> SLEEP",
                       static_cast<long long>(waited), battery_pct_);
            switch_mode(ModeId::SLEEP, {}, now_ms);
        }
        return;
    }

    // Exact stock mode auto-timeouts + comprehensive dead-end standby watchdogs (never wedge!)
    if (!mode_timeout_fired_) {
        if ((cur_mode_ == 7 || cur_mode_ == 8 || cur_mode_ == 70) &&
            cur_state_type_ == 1 && state1_enter_ms_ != INT64_MIN &&
            (now_ms - state1_enter_ms_) >= 120000LL) {
            const int32_t ev = (cur_mode_ == 7) ? 72000 : ((cur_mode_ == 8) ? 72001 : 72002);
            LOONA_LOGI("hald.beh", "Game mode %u standby timeout (120s) -> ev=%d", cur_mode_, ev);
            if (handle_response_event(ev, {}, now_ms)) {
                mode_timeout_fired_ = true;
            } else {
                mode_timeout_fired_ = true;
                switch_mode(ModeId::GROUND, {}, now_ms);
            }
            return;
        }
        if (cur_mode_ == 912 && cur_state_type_ == 1 && state1_enter_ms_ != INT64_MIN &&
            (now_ms - state1_enter_ms_) >= 30000LL) {
            // Note: 35027 does not exist in material.db 1.2.70; real exit edge on 91231..91233 is 71004!
            LOONA_LOGI("hald.beh", "Gameball (912) standby timeout (30s) -> trying 35027/71004/GROUND");
            mode_timeout_fired_ = true;
            if (!handle_response_event(35027, {}, now_ms) &&
                !handle_response_event(71004, {}, now_ms)) {
                switch_mode(ModeId::GROUND, {}, now_ms);
            }
            return;
        }
        // ShellGame (911), Slot (921), WhackAMole (922), Fishing (923), and Photo/Prop modes (913..917):
        // standby states loop forever without phone app commands -> exit cleanly to GROUND after 90s.
        if ((cur_mode_ == 911 || cur_mode_ == 921 || cur_mode_ == 922 || cur_mode_ == 923 ||
             (cur_mode_ >= 913 && cur_mode_ <= 917)) &&
            cur_state_type_ == 1 && state1_enter_ms_ != INT64_MIN &&
            (now_ms - state1_enter_ms_) >= 90000LL) {
            LOONA_LOGI("hald.beh", "App-driven mode %u standby timeout (90s) -> GROUND", cur_mode_);
            mode_timeout_fired_ = true;
            switch_mode(ModeId::GROUND, {}, now_ms);
            return;
        }
        // Mode 2 (FACE) boredom exit: state 211 (F_stare_at_1) is the sole state_type==1 in Mode 2
        // and loops forever whenever a human stays in camera view. After face_idle_timeout_ms_ (90s)
        // of continuous uninterrupted staring, return to Mode 1 (GROUND) with a 45s passive-face
        // re-entry cooldown so Loona actually explores/sings instead of snapping straight back!
        if (cur_mode_ == ModeId::FACE && cur_state_type_ == 1 &&
            face_idle_timeout_ms_ > 0 && state1_enter_ms_ != INT64_MIN &&
            (now_ms - state1_enter_ms_) >= face_idle_timeout_ms_) {
            LOONA_LOGI("hald.beh", "FACE mode (2) idle stare timeout (%lldms) -> GROUND (45s passive face cooldown)",
                       static_cast<long long>(now_ms - state1_enter_ms_));
            mode_timeout_fired_ = true;
            face_reentry_cooldown_until_ms_ = now_ms + 45000LL;
            switch_mode(ModeId::GROUND, {}, now_ms);
            return;
        }
        // Dance / Talent Show (Mode 6): state 611 (Da_waiting_1) loops infinitely waiting for app beat events
        if (cur_mode_ == 6 && cur_state_ == 611 && state_enter_ms_ != INT64_MIN &&
            (now_ms - state_enter_ms_) >= 20000LL) {
            LOONA_LOGI("hald.beh", "Dance mode (6) waiting state 611 idle timeout (20s) -> GROUND");
            mode_timeout_fired_ = true;
            switch_mode(ModeId::GROUND, {}, now_ms);
            return;
        }
        if (cur_mode_ == 20 && sticky_last_reset_ms_ != INT64_MIN &&
            (now_ms - sticky_last_reset_ms_) >= 120000LL) {
            mode_timeout_fired_ = true;
            if (!handle_response_event(99992, {}, now_ms)) {
                switch_mode(ModeId::GROUND, {}, now_ms);
            }
            return;
        }
        if (cur_mode_ == 90 && guard_last_reset_ms_ != INT64_MIN &&
            (now_ms - guard_last_reset_ms_) >= 120000LL) {
            mode_timeout_fired_ = true;
            if (!handle_response_event(99996, {}, now_ms)) {
                switch_mode(ModeId::GROUND, {}, now_ms);
            }
            return;
        }
        // Comprehensive Mode 4 (VOICE) dead-end standby watchdog:
        // Covers 4113 (411), 4123 (412, type=12), 4213/4223/4233 (re-wake 421..423, type=0),
        // 4131 (413, type=0), 410002* & 49002..49004 (infinite reply loops).
        // Timed from rsp_play_start_ms_ so active 4114 (L_think_1) is NEVER prematurely killed!
        if (cur_mode_ == ModeId::VOICE && has_rsp_) {
            const uint64_t rid = cur_rsp_.info.rsp_id;
            const bool is_voice_wait_deadend =
                (rid == 4113 || rid == 4123 || rid == 4213 || rid == 4223 || rid == 4233 ||
                 rid == 4131 || cur_state_ == 410002 ||
                 (cur_state_ >= 49002 && cur_state_ <= 49004));
            if (is_voice_wait_deadend && rsp_play_start_ms_ > 0 &&
                (now_ms - rsp_play_start_ms_) >= 15000LL) {
                LOONA_LOGW("hald.beh", "VOICE dead-end watchdog fired (state=%u rsp=%llu elapsed=%lldms)",
                           cur_state_, static_cast<unsigned long long>(rid),
                           static_cast<long long>(now_ms - rsp_play_start_ms_));
                mode_timeout_fired_ = true;
                if (!handle_response_event(40100, {}, now_ms)) {
                    switch_mode(ModeId::GROUND, {}, now_ms);
                }
                return;
            }
        }
        // Comprehensive Mode 200 (GPT) failsafe watchdog:
        // 20041 (GPT_listen, 25s), 200301 (GPT_check_around infinite loop, 30s), 20061 (GPT_reply infinite loop, 75s)
        if (cur_mode_ == 200U && state_enter_ms_ != INT64_MIN) {
            const int64_t elapsed = now_ms - state_enter_ms_;
            const bool due =
                (cur_state_ == 20041 && elapsed >= 25000LL) ||
                (cur_state_ == 200301 && elapsed >= 30000LL) ||
                (cur_state_ == 20061 && elapsed >= 75000LL);
            if (due) {
                LOONA_LOGW("hald.beh", "GPT failsafe watchdog fired (state=%u elapsed=%lldms)",
                           cur_state_, static_cast<long long>(elapsed));
                mode_timeout_fired_ = true;
                if (!handle_response_event(49002, {}, now_ms)) {
                    switch_mode(ModeId::GROUND, {}, now_ms);
                }
                return;
            }
        }
    }
}

bool BehaviorEngine::handle_response_event(int32_t event_code,
                                           const std::vector<uint8_t>& param,
                                           int64_t now_ms,
                                           bool is_old_mode) {
    bool handled = handle_response_event_once(event_code, param, now_ms, is_old_mode);
    // Iteratively drain synthetic events (39950 dock retry cap, 39951 low-batt touch) without recursion!
    int guard = 0;
    while (!pending_synthetic_.empty() && guard < 8) {
        auto next = std::move(pending_synthetic_.front());
        pending_synthetic_.pop_front();
        if (handle_response_event_once(next.first, next.second, now_ms, false)) {
            handled = true;
        }
        ++guard;
    }
    return handled;
}

bool BehaviorEngine::handle_response_event_once(int32_t event_code,
                                                const std::vector<uint8_t>& param,
                                                int64_t now_ms,
                                                bool is_old_mode) {
    // Always keep charge_type_ synchronized regardless of current mode or exemptions!
    if (event_code == EventCode::LINE_CHARGE) {
        charge_type_ = 1;
    } else if (event_code == EventCode::BASE_CHARGE) {
        charge_type_ = 2;
    } else if (event_code == EventCode::END_LINE) {
        charge_type_ = 0;
    }

    // Track live multi-turn ear cycles for ControllerEarAbnormal (700) auto-exit (0xd63850)
    switch (event_code) {
        case EventCode::L_EAR_CCW_2:  ear_l_cycles_ = -2; break;
        case EventCode::L_EAR_CCW_1:  ear_l_cycles_ = -1; break;
        case EventCode::L_EAR_NORMAL: ear_l_cycles_ =  0; break;
        case EventCode::L_EAR_CW_1:   ear_l_cycles_ =  1; break;
        case EventCode::L_EAR_CW_2:   ear_l_cycles_ =  2; break;
        case EventCode::R_EAR_CCW_2:  ear_r_cycles_ = -2; break;
        case EventCode::R_EAR_CCW_1:  ear_r_cycles_ = -1; break;
        case EventCode::R_EAR_NORMAL: ear_r_cycles_ =  0; break;
        case EventCode::R_EAR_CW_1:   ear_r_cycles_ =  1; break;
        case EventCode::R_EAR_CW_2:   ear_r_cycles_ =  2; break;
        default: break;
    }

    // Track ControllerBase::m_abnormal_state (1=RIGHT_POSE, 3=PICK_UP, 4=FALL, 5=OBSTACLE)
    if (event_code == EventCode::PICK_UP) abnormal_state_ = 3;
    else if (event_code == EventCode::FALL) abnormal_state_ = 4;
    else if (event_code == EventCode::RIGHT_POSE) abnormal_state_ = 1;
    else if (event_code == 20007) abnormal_state_ = 5;

    // 1. Powerkey hold guard (special_pre_process_powerkey)
    if (event_code == EventCode::KEY_POWER_TRIGGER) {
        powerkey_held_ = false;
    } else if (powerkey_held_) {
        ++events_dropped_;
        return false;
    }

    // ControllerDirection (5000) exact pre_process_response_event (0xd35970): suppress 10000 & 40000
    if (cur_mode_ == ModeId::DIR_CALIB &&
        (event_code == EventCode::KEY_POWER_TRIGGER || event_code == EventCode::VC_AROUSAL)) {
        ++events_dropped_;
        return false;
    }

    // controller_imu_calibration (4000): suppress powerkey & charger events so calibration isn't hijacked
    if (cur_mode_ == ModeId::IMU_CALIB &&
        (event_code == EventCode::KEY_POWER_TRIGGER ||
         event_code == EventCode::LINE_CHARGE ||
         event_code == EventCode::BASE_CHARGE)) {
        ++events_dropped_;
        return false;
    }

    // ControllerError (93000) exact pre_process_response_event @ 0xd1c650: short powerkey -> POWEROFF(1)
    if (cur_mode_ == ModeId::ERROR_MODE) {
        if (event_code == EventCode::KEY_POWER_TRIGGER &&
            !(param.size() >= 4 && read_u32_le(param) >= 3U)) {
            ++events_handled_;
            return switch_mode(ModeId::POWEROFF, {1}, now_ms);
        }
        ++events_dropped_;
        return false;
    }

    // ControllerFishing (923) exact pre_process_response_event @ 0xd221a0:
    // Convert BREAK_LEFT_EAR (11005) -> BREAK_LEFT_EAR_FISH (11006) whenever rhythm timing gate is open!
    if (cur_mode_ == 923 && event_code == 11005 && is_fishing_timing_open(now_ms)) {
        event_code = 11006;
    }

    // ControllerSticky (20): reset 120s inactivity timer on PUSH_LEAVE (10031)
    if (cur_mode_ == 20 && event_code == 10031) {
        sticky_last_reset_ms_ = now_ms;
        mode_timeout_fired_ = false;
    }

    // ControllerFace / Voice / Accompany / APPOrder local brightness & volume voice commands
    // (exact match to 0xc86a60: 40006/40007/40009/40010 +/-5 step, 400051..4000510 & 400081..4000810 abs 10..100)
    if (cur_mode_ == ModeId::FACE || cur_mode_ == ModeId::VOICE ||
        cur_mode_ == ModeId::ACCOMPANY || cur_mode_ == 22000) {
        if (event_code == 40006) {
            if (cb_.on_voice_brightness) cb_.on_voice_brightness(+5, false);
        } else if (event_code == 40007) {
            if (cb_.on_voice_brightness) cb_.on_voice_brightness(-5, false);
        } else if (event_code == 40009) {
            if (cb_.on_voice_volume) cb_.on_voice_volume(+5, false);
        } else if (event_code == 40010) {
            if (cb_.on_voice_volume) cb_.on_voice_volume(-5, false);
        } else if ((event_code >= 400051 && event_code <= 400059) || event_code == 4000510) {
            const int pct = (event_code == 4000510) ? 100 : (event_code - 400050) * 10;
            if (cb_.on_voice_brightness) cb_.on_voice_brightness(pct, true);
            pending_synthetic_.push_back({40005, {}});
            ++events_handled_;
            return true;
        } else if ((event_code >= 400081 && event_code <= 400089) || event_code == 4000810) {
            const int pct = (event_code == 4000810) ? 100 : (event_code - 400080) * 10;
            if (cb_.on_voice_volume) cb_.on_voice_volume(pct, true);
            pending_synthetic_.push_back({40008, {}});
            ++events_handled_;
            return true;
        }
    }

    // ControllerLanConfig (1000) exact C++ exit on APP_BREAK_LINK (10001 -> GROUND) (0xcf90c0)
    if (cur_mode_ == ModeId::LAN_CONTROL && event_code == EventCode::APP_BREAK_LINK) {
        ++events_handled_;
        return switch_mode(ModeId::GROUND, {}, now_ms);
    }

    // Special system modes (Poweroff awaiting release / Sleep / ChargeFg)
    if (cur_mode_ == ModeId::POWEROFF) {
        if (event_code == EventCode::KEY_POWER_TRIGGER && poweroff_awaiting_release_) {
            poweroff_awaiting_release_ = false;
            ++events_handled_;
            if (cb_.on_poweroff_ui) cb_.on_poweroff_ui(false);
            if (cb_.on_poweroff) cb_.on_poweroff(0);
            return true;
        }
        ++events_dropped_;
        return false;
    }
    if (cur_mode_ == ModeId::SLEEP) {
        if (event_code == EventCode::KEY_POWER_TRIGGER) {
            ++events_handled_;
            return switch_mode(ModeId::WAKEUP, {1}, now_ms);
        }
        if (event_code == EventCode::LINE_CHARGE) {
            ++events_handled_;
            return switch_mode(ModeId::WAKEUP, {2}, now_ms);
        }
        if (event_code == EventCode::BASE_CHARGE) {
            ++events_handled_;
            return switch_mode(ModeId::WAKEUP, {3}, now_ms);
        }
        if (event_code == EventCode::VC_AROUSAL) {
            ++events_handled_;
            return switch_mode(ModeId::WAKEUP, {4}, now_ms);
        }
        if (event_code == EventCode::TOUCH || event_code == EventCode::PAT_HEAD) {
            ++events_handled_;
            return switch_mode(ModeId::WAKEUP, {6}, now_ms);
        }
        ++events_dropped_;
        return false;
    }
    if (cur_mode_ == ModeId::CHARGE_FG) {
        if (event_code == EventCode::END_LINE) {
            ++events_handled_;
            return switch_mode(ModeId::SLEEP, {}, now_ms);
        }
        if (event_code == EventCode::LINE_CHARGE || event_code == EventCode::BASE_CHARGE) {
            ++events_handled_;
            charge_fg_is_base_ = (event_code == EventCode::BASE_CHARGE);
            if (try_charge_fg_auto_drive_out(now_ms)) {
                return true;
            }
            if (cb_.on_charge_ui) cb_.on_charge_ui(battery_pct_, charge_fg_is_base_, charge_screen_awake_);
            return true;
        }
        if (event_code == EventCode::KEY_POWER_TRIGGER) {
            ++events_handled_;
            if (charge_type_ == 0) {
                return switch_mode(ModeId::WAKEUP, {1}, now_ms);
            }
            // Exact match to controller_charge_fg::process_response_event @ 0xcd6db0:
            // If display is blank -> wake display & restart 3000 ms timer; if awake -> blank immediately!
            if (!charge_screen_awake_) {
                charge_screen_awake_ = true;
                charge_screen_blank_due_ms_ = now_ms + 3000;
                if (cb_.on_charge_ui) cb_.on_charge_ui(battery_pct_, charge_fg_is_base_, true);
                if (cb_.on_display_power) cb_.on_display_power(true);
            } else {
                charge_screen_awake_ = false;
                charge_screen_blank_due_ms_ = INT64_MAX;
                if (cb_.on_display_power) cb_.on_display_power(false);
                if (cb_.on_charge_ui) cb_.on_charge_ui(battery_pct_, charge_fg_is_base_, false);
            }
            return true;
        }
        if (event_code == EventCode::VC_AROUSAL &&
            charge_fg_is_base_ &&
            charge_type_ == 2 &&
            low_batt_cfg_.is_hello_auto_drive_out &&
            battery_pct_ >= low_batt_cfg_.hello_exit_charge_max_battery &&
            !in_not_disturb_time()) {
            ++events_handled_;
            auto s6 = db_.get_states_by_type(ModeId::GROUND, 6);
            return switch_mode(ModeId::GROUND, s6.empty() ? std::vector<uint8_t>{} : make_u32_le(s6[0]), now_ms);
        }
        ++events_dropped_;
        return false;
    }

    // 2. Stale mode-crossing 99999 drop & stale rsp_id EOF drop BEFORE snapshotting snap_comms!
    //    (Prevents a late in-flight TxtEof(old_rsp) from running current rsp's comm_id 99999/0x191/700001!)
    if (event_code == EventCode::TXT_FINISHED && is_old_mode) {
        ++events_dropped_;
        return false;
    }
    if ((event_code == EventCode::TXT_FINISHED || event_code == EventCode::MP4_FINISHED) &&
        param.size() >= 8) {
        const uint64_t fin_id = read_u64_le(param);
        if (fin_id != 0 && (!has_rsp_ || fin_id != cur_rsp_.info.rsp_id)) {
            ++events_dropped_;
            return false;
        }
    }

    // ControllerAutomaticRecharge pre-process (BOTH LOW_BATTERY=40 and QUIET=60!):
    // touch/pat during low-batt enqueues synthetic 39951; spotting/approaching dock resets 5-min no-dock timer
    if (cur_mode_ == ModeId::LOW_BATTERY &&
        (event_code == 30050 || event_code == 20014 ||
         cur_state_ == 4041 || cur_state_ == 40501 || cur_state_ == 40502 || cur_state_ == 40503)) {
        low_batt_search_start_ms_ = now_ms;
    }
    if ((cur_mode_ == ModeId::LOW_BATTERY || cur_mode_ == ModeId::QUIET) &&
        (event_code == EventCode::TOUCH || event_code == EventCode::PAT_HEAD) &&
        battery_pct_ <= low_batt_cfg_.recharge_battery) {
        pending_synthetic_.push_back({39951, {}});
    }

    const uint32_t orig_mode = cur_mode_;
    const uint32_t orig_state = cur_state_;
    const StateNode* cur_st = db_.get_state(orig_state);
    const uint64_t cur_rid = has_rsp_ ? cur_rsp_.info.rsp_id : 0;

    // 3. Snapshot rsp_communication BEFORE ignore (always dispatched in post_process!)
    std::vector<uint64_t> snap_comms;
    if (cur_st) {
        auto cit = cur_st->communications.find(event_code);
        if (cit != cur_st->communications.end()) {
            for (const auto& ce : cit->second) {
                if (ce.srt_rsp_id == 0 || ce.srt_rsp_id == cur_rid) {
                    snap_comms.push_back(ce.end_communication_id);
                }
            }
        }
    }

    auto run_post_process = [&](bool handled) {
        bool want_comm_99999 = false;
        bool want_ear_exit_face = false;
        for (uint64_t cid : snap_comms) {
            if (cb_.on_comm) cb_.on_comm(cid, event_code);
            // ControllerAutomaticRecharge dock retry cap (BOTH LOW_BATTERY & QUIET: 6x 0x191 -> 39950)
            if ((orig_mode == ModeId::LOW_BATTERY || orig_mode == ModeId::QUIET) && cid == 0x191) {
                if (++low_batt_dock_retries_ >= 6) {
                    low_batt_dock_retries_ = 0;
                    pending_synthetic_.push_back({39950, {}});
                }
            }
            // Exact match to ControllerEarAbnormal::controller_to_app @ 0xd63850:
            // On comm_id 700001 (entering wait state 700112/700612/7002012), re-inject current nonzero
            // left/right ear rotation event so state machine never stalls; exit to FACE (2) when both are 0!
            if (orig_mode == ModeId::EAR_ABNORMAL && cid == 700001ULL) {
                if (ear_l_cycles_ != 0) {
                    const int32_t ev_l = (ear_l_cycles_ <= -2) ? EventCode::L_EAR_CCW_2 :
                                         (ear_l_cycles_ == -1) ? EventCode::L_EAR_CCW_1 :
                                         (ear_l_cycles_ ==  1) ? EventCode::L_EAR_CW_1  :
                                                                 EventCode::L_EAR_CW_2;
                    pending_synthetic_.push_back({ev_l, {}});
                } else if (ear_r_cycles_ != 0) {
                    const int32_t ev_r = (ear_r_cycles_ <= -2) ? EventCode::R_EAR_CCW_2 :
                                         (ear_r_cycles_ == -1) ? EventCode::R_EAR_CCW_1 :
                                         (ear_r_cycles_ ==  1) ? EventCode::R_EAR_CW_1  :
                                                                 EventCode::R_EAR_CW_2;
                    pending_synthetic_.push_back({ev_r, {}});
                } else {
                    want_ear_exit_face = true;
                }
            }
            // Exact match to ControllerMole::controller_to_app @ 0xd20650 (mode 922 Whack-a-Mole):
            // 801 increments score; 802 increments rounds -> at 10 rounds emit 80010 + min(score, 10)
            if (orig_mode == 922) {
                if (cid == 801ULL) {
                    ++mole_score_;
                } else if (cid == 802ULL) {
                    if (++mole_rounds_ >= 10) {
                        const int32_t score_ev = 80010 + std::min(mole_score_, 10);
                        mole_score_ = 0;
                        mole_rounds_ = 0;
                        pending_synthetic_.push_back({score_ev, {}});
                    }
                }
            }
            // Exact match to ControllerShellGame::controller_to_app @ 0xd1ed50 (mode 911 Shell Game):
            // 911 resets misses (+right); 912 increments misses; 913 emits 72003 if misses >= 3
            if (orig_mode == 911) {
                if (cid == 911ULL) {
                    shell_misses_ = 0;
                    ++shell_rights_;
                } else if (cid == 912ULL) {
                    ++shell_misses_;
                } else if (cid == 913ULL) {
                    if (shell_misses_ >= 3) {
                        shell_misses_ = 0;
                        pending_synthetic_.push_back({72003, {}});
                    }
                }
            }
            // Exact match to ControllerSticky (mode 20): comm_id 2081 resets 120s timer
            if (orig_mode == 20 && cid == 2081ULL) {
                sticky_last_reset_ms_ = now_ms;
                mode_timeout_fired_ = false;
            }
            // Exact match to ControllerFaceToFace::controller_to_app @ 0xd67e60 (mode 30):
            // comm_id 30008 emits 22016 (from VOICE) or 22017 (other modes) so entry never stalls
            if (orig_mode == 30 && cid == 30008ULL) {
                const int32_t f2f_ev = (last_mode_ == ModeId::VOICE) ? 22016 : 22017;
                pending_synthetic_.push_back({f2f_ev, {}});
            }
            // Exact match to ControllerNoviceListenName::controller_to_app @ 0xcc8bf0 (mode 52):
            // comm_id 550/560 emits 41000..46000 by voice trigger count
            if (orig_mode == 52 && (cid == 550ULL || cid == 560ULL)) {
                ++novice_voice_cnt_;
                const int32_t n_ev = 41000 + 1000 * std::min(novice_voice_cnt_ - 1, 5);
                pending_synthetic_.push_back({n_ev, {}});
            }
            if (cid == 99999ULL) {
                want_comm_99999 = true;
            }
        }
        if (handled && cb_.on_taskline) {
            cb_.on_taskline(event_code, orig_state, orig_mode, db_.get_taskline_egroups(event_code));
        }
        if (want_ear_exit_face && cur_mode_ == ModeId::EAR_ABNORMAL) {
            switch_mode(ModeId::FACE, {}, now_ms);
            return;
        }
        // Exact POWEROFF_SRC mapping for comm_id == 99999:
        // LOW_BATTERY (40) -> POWEROFF(2); QUIET (60) -> POWEROFF(4); Voice/Face/Ground -> InnerEvent(75)
        if (want_comm_99999 && cur_mode_ != ModeId::POWEROFF) {
            if (orig_mode == ModeId::LOW_BATTERY) {
                switch_mode(ModeId::POWEROFF, {2}, now_ms);
            } else if (orig_mode == ModeId::QUIET) {
                switch_mode(ModeId::POWEROFF, {4}, now_ms);
            } else if (orig_mode == ModeId::FACE || orig_mode == ModeId::VOICE || orig_mode == ModeId::GROUND) {
                handle_inner_event(EventCode::INNER_COMM_POWEROFF, {}, now_ms);
            }
        }
    };

    // 4. ignore table
    if (cur_st && cur_st->ignored_events.count(event_code) != 0) {
        ++events_dropped_;
        run_post_process(false);
        return false;
    }

    // 5. block table: time-window intervals ONLY (exact match to DBRsp::is_block @ 31258)
    if (is_event_blocked_by_time(event_code, now_ms)) {
        ++events_dropped_;
        run_post_process(false);
        return false;
    }

    // 6. accumulate table (per mode_id, cooldown checked before increment)
    const int accu_rc = handle_accumulate(event_code, now_ms);
    if (accu_rc == 2 || accu_rc == 1) {
        // Exact match to ControllerRoleBase::process_response_event @ 21235:
        // both triggered (2) AND cooldown-suppressed (1) are treated as handled=true
        ++events_handled_;
        run_post_process(true);
        return true;
    }

    // 7. Global ControllerBase overrides (exact mode exemptions from 0xc68b90)
    if (event_code == EventCode::KEY_POWER_TRIGGER) {
        // Long-press (>=3s) release outside POWEROFF (e.g. releasing after 7s RESET_WIFI) never triggers SLEEP!
        if (param.size() >= 4 && read_u32_le(param) >= 3U) {
            ++events_dropped_;
            run_post_process(false);
            return false;
        }
        if (cur_mode_ == 3000) { // game mode ignores powerkey
            ++events_handled_;
            run_post_process(true);
            return true;
        }
        const bool pwr_exempt = (cur_mode_ == 14000 || cur_mode_ == ModeId::RESET_WIFI ||
                                 cur_mode_ == ModeId::UPGRADE || cur_mode_ == ModeId::RESTORE ||
                                 cur_mode_ == ModeId::FACTORY_TEST || cur_mode_ == ModeId::ERROR_MODE);
        if (!pwr_exempt) {
            const bool ok = switch_mode(ModeId::SLEEP, {}, now_ms);
            ++events_handled_;
            run_post_process(true);
            return ok;
        }
    }
    if (event_code == EventCode::LINE_CHARGE || event_code == EventCode::BASE_CHARGE) {
        const bool charge_exempt = (cur_mode_ == 14000 || cur_mode_ == ModeId::RESET_WIFI ||
                                    cur_mode_ == ModeId::SLEEP || cur_mode_ == ModeId::CHARGE_FG ||
                                    cur_mode_ == ModeId::UPGRADE || cur_mode_ == ModeId::RESTORE ||
                                    cur_mode_ == ModeId::ERROR_MODE || cur_mode_ == ModeId::FACTORY_TEST);
        if (!charge_exempt) {
            // Exact param from 0xc68b90 L3170: uStack_51 = (ev != 0x271b) -> {1} USB, {0} Dock!
            const uint8_t is_usb_line = (event_code == EventCode::LINE_CHARGE) ? 1 : 0;
            const bool ok = switch_mode(ModeId::CHARGE_FG, {is_usb_line}, now_ms);
            ++events_handled_;
            run_post_process(true);
            return ok;
        }
    }
    const bool sys_locked_mode = (cur_mode_ == ModeId::UPGRADE || cur_mode_ == ModeId::RESTORE ||
                                  cur_mode_ == ModeId::ERROR_MODE || cur_mode_ == ModeId::FACTORY_TEST);
    if (event_code == EventCode::RESTORE_FACTORY && !sys_locked_mode) {
        const bool ok = switch_mode(ModeId::RESTORE, {}, now_ms);
        ++events_handled_;
        run_post_process(true);
        return ok;
    }
    if (event_code == 91007) { // IMU calibration global override (exact guards @ behavior_engine.clean.c:3375)
        if (sys_locked_mode || charge_type_ == 1 || battery_pct_ < 30) {
            ++events_dropped_;
            run_post_process(false);
            return false;
        }
        const bool ok = switch_mode(ModeId::IMU_CALIB, {}, now_ms);
        ++events_handled_;
        run_post_process(true);
        return ok;
    }
    if (event_code == 91012) { // Direction calibration global override (exact guards @ behavior_engine.clean.c:3420)
        if (sys_locked_mode || cur_mode_ == ModeId::CHARGE_FG || charge_type_ != 0 || battery_pct_ < 30) {
            ++events_dropped_;
            run_post_process(false);
            return false;
        }
        const bool ok = switch_mode(ModeId::DIR_CALIB, {}, now_ms);
        ++events_handled_;
        run_post_process(true);
        return ok;
    }
    if (event_code == EventCode::VC_AROUSAL && !is_vc_arousal_global_excluded(cur_mode_)) {
        const bool ok = switch_mode(ModeId::VOICE, {}, now_ms);
        ++events_handled_;
        run_post_process(true);
        return ok;
    }

    // Anti-ping-pong guard: after exiting Mode 2 (FACE) due to idle stare boredom, suppress
    // passive face-recognition auto-entry (31005 stranger, 32005..36005 known face) in GROUND
    // during the cooldown window so Loona genuinely explores instead of immediately re-locking
    // onto F_stare_at_1. Explicit touch/pat/voice/gestures/games are never suppressed.
    if (cur_mode_ == ModeId::GROUND && now_ms < face_reentry_cooldown_until_ms_ &&
        (event_code == 31005 || event_code == 32005 || event_code == 33005 ||
         event_code == 34005 || event_code == 35005 || event_code == 36005)) {
        ++events_dropped_;
        run_post_process(false);
        return false;
    }

    // 9. DBState::get_response + STRICT priority: rsp_mode (3) -> rsp_state (2) -> rsp_rsp (1)
    if (!cur_st) {
        ++events_dropped_;
        run_post_process(false);
        return false;
    }
    auto tit = cur_st->transitions.find(event_code);
    if (tit == cur_st->transitions.end()) {
        ++events_dropped_;
        run_post_process(false);
        return false;
    }

    std::vector<TransitionEdge> candidates;
    for (const auto& e : tit->second) {
        if (e.srt_rsp_id == 0 || e.srt_rsp_id == cur_rid) {
            candidates.push_back(e);
        }
    }
    if (candidates.empty()) {
        ++events_dropped_;
        run_post_process(false);
        return false;
    }

    std::shuffle(candidates.begin(), candidates.end(), rng_);
    apply_rsp_state_probability(candidates);

    // Priority 1: rsp_mode (type == 3)
    for (const auto& e : candidates) {
        if (e.type == 3) {
            const uint32_t target_mode = static_cast<uint32_t>(e.target_id);
            if (target_mode == ModeId::LOW_BATTERY && now_ms < low_batt_cooldown_until_ms_) {
                continue; // 30s re-entry cooldown after exiting LOW_BATTERY (0xc98240)
            }
            std::vector<uint8_t> mparam;
            if (target_mode == ModeId::QUIET) {
                uint8_t reason = (event_code == EventCode::NO_INTERACTION_IDLE) ? 4
                                 : (cur_state_type_ == 11 ? 6 : 5);
                mparam.push_back(reason);
            } else if (target_mode == ModeId::LOW_BATTERY) {
                uint8_t reason = (event_code == EventCode::LOW_BATTERY_20) ? 2 : 3;
                mparam.push_back(reason);
            } else if (target_mode == ModeId::EAR_ABNORMAL) {
                // Exact match to ControllerRoleBase @ 20246-20310: {"mode_id":cur_mode,"state_id":cur_state}
                const std::string j = "{\"mode_id\":" + std::to_string(orig_mode) +
                                      ",\"state_id\":" + std::to_string(orig_state) + "}";
                mparam.assign(j.begin(), j.end());
            }
            const bool ok = switch_mode(target_mode, mparam, now_ms);
            ++events_handled_;
            run_post_process(true);
            return ok;
        }
    }

    // Priority 2: rsp_state (type == 2) — try ALL candidates until switch_state_plus succeeds (20475)
    for (const auto& e : candidates) {
        if (e.type == 2) {
            const uint32_t target_state = static_cast<uint32_t>(e.target_id);
            const bool ok = (target_state == 0) ? switch_state(0, now_ms)
                                                : switch_state_plus(target_state, now_ms);
            if (ok) {
                ++events_handled_;
                run_post_process(true);
                return true;
            }
        }
    }

    // Priority 3: rsp_rsp (type == 1) — already shuffled uniformly above
    for (const auto& e : candidates) {
        if (e.type == 1) {
            if (play_rsp_id(e.target_id, now_ms)) {
                ++events_handled_;
                run_post_process(true);
                return true;
            }
        }
    }

    ++events_dropped_;
    run_post_process(false);
    return false;
}

BehaviorSnapshot BehaviorEngine::snapshot() const {
    BehaviorSnapshot s;
    s.mode_id = cur_mode_;
    s.last_mode_id = last_mode_;
    s.state_id = cur_state_;
    s.state_type = cur_state_type_;
    s.target_behavior = target_behavior();
    s.powerkey_held = powerkey_held_;
    s.battery_pct = battery_pct_;
    s.charge_type = charge_type_;
    s.active_algs = active_algs_;
    s.events_handled = events_handled_;
    s.events_dropped = events_dropped_;
    s.transitions = transitions_;
    if (has_rsp_) {
        s.rsp_id = cur_rsp_.info.rsp_id;
        s.rsp_name = cur_rsp_.info.rsp_name;
        s.wake_up_threshold = cur_rsp_.info.wake_up_threshold;
        s.is_mp4 = cur_rsp_.info.is_mp4;
        s.is_txt = cur_rsp_.info.is_txt;
        s.is_adjust_waist = cur_rsp_.info.is_adjust_waist;
    }
    return s;
}

} // namespace loona_hal
