#include "loona_hal/spatial_motion.hpp"
#include "loona_hal/ipc_server.hpp"
#include "loona_hal/rotating_logger.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <sstream>

namespace loona_hal {

namespace {

constexpr double kPi = 3.14159265358979323846;
constexpr double kDeg2Rad = kPi / 180.0;

// Physical wheel separation (~0.135 m) and effective drive track width (0.16 m) for crisp arc steering
constexpr double kWheelBaseM = 0.135;
constexpr double kDriveTrackM = 0.16;

// Safe indoor limits (well below hardware ±1023 max; gentle on floors & furniture)
constexpr double kMaxLinearMps = 0.50;
constexpr double kMaxAngularRadps = 3.20;
constexpr int16_t kSpatialWheelDevMax = 360;

// Closed-loop hardware-IMU turn controller tuning (50 Hz)
constexpr double kTurnKpRadPerDeg = 0.068;
constexpr double kTurnMaxW = 3.00;
constexpr double kTurnMinW = 1.15;
constexpr double kTurnCreepW = 0.85;
constexpr double kTurnStopTolDeg = 2.0;
constexpr int64_t kTurnSettleMs = 300;
// Measured on the robot: after the stop command it still turns 9-25 deg, about 0.15 s of its current rate
constexpr double kTurnCoastS = 0.15;
constexpr double kTurnCorrectDeg = 6.0;
constexpr int64_t kTurnMaxDurationMs = 3500;
constexpr int64_t kTurnStallWindowMs = 1100;
constexpr int16_t kTurnMaxBoostDev = 220;

// IMU yaw plausibility: faster than this the robot cannot turn, not even when somebody spins it by hand
constexpr double kMaxYawRateDegPerMs = 0.9;
constexpr double kYawStepAlwaysOkDeg = 45.0;
constexpr int kYawConfirmSamples = 5;
constexpr int64_t kImuLostMs = 250;
// Heading change between two sessions that means "somebody turned the robot" rather than slow gyro drift
constexpr double kMovedWhileIdleDeg = 25.0;
// Longest gap in the encoder samples that is still bridged by integrating across it
constexpr double kMaxEncoderGapS = 0.5;

double clamp_d(double v, double lo, double hi) {
    if (!std::isfinite(v)) return 0.0;
    return std::max(lo, std::min(hi, v));
}

int16_t clamp_wheel_dev(int16_t v, int16_t lim = kSpatialWheelDevMax) {
    return static_cast<int16_t>(std::max<int>(-lim, std::min<int>(lim, v)));
}

double wrap_deg_180(double d) {
    while (d > 180.0) d -= 360.0;
    while (d <= -180.0) d += 360.0;
    return d;
}

} // namespace

SpatialMotionController::SpatialMotionController(IHardwareBackend& hw, PreemptCallback on_preempt)
    : hw_(hw),
      on_preempt_(std::move(on_preempt)),
      thr_(&SpatialMotionController::worker_loop, this) {}

SpatialMotionController::~SpatialMotionController() {
    stop();
}

int64_t SpatialMotionController::now_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

void SpatialMotionController::integrate_yaw(int16_t raw_yaw, int64_t t_now) {
    if (last_yaw_ms_ == 0) { // very first sample
        last_raw_yaw_deg_ = raw_yaw;
        unwrapped_yaw_deg_ = static_cast<double>(raw_yaw) * kImuYawDegPerCount;
        last_yaw_ms_ = t_now;
        yaw_rebase_ = false;
        imu_valid_ = true;
        return;
    }
    const double diff = wrap_deg_180(static_cast<double>(raw_yaw - last_raw_yaw_deg_)) * kImuYawDegPerCount;
    if (yaw_rebase_) {
        // First sample of a session. While idle the gyro drifts and the MCU may have slept, so the difference is
        // not a measured rotation; a large one only tells that the robot no longer stands where it was left.
        yaw_rebase_ = false;
        if (std::fabs(diff) >= kMovedWhileIdleDeg) ++foreign_moves_;
        odd_yaw_count_ = 0;
        last_raw_yaw_deg_ = raw_yaw;
        last_yaw_ms_ = t_now;
        imu_valid_ = true;
        return;
    }
    const double limit = std::max(kYawStepAlwaysOkDeg, kMaxYawRateDegPerMs * static_cast<double>(t_now - last_yaw_ms_));
    if (std::fabs(diff) > limit) {
        // One bad SPI frame is dropped. If the new value stays, the IMU itself was re-zeroed: continue from there
        // without counting a rotation that never happened (dropping it for good would freeze the heading forever).
        if (odd_yaw_count_ > 0 &&
            std::fabs(wrap_deg_180(static_cast<double>(raw_yaw - odd_yaw_deg_))) * kImuYawDegPerCount <= kYawStepAlwaysOkDeg) {
            ++odd_yaw_count_;
        } else {
            odd_yaw_count_ = 1;
        }
        odd_yaw_deg_ = raw_yaw;
        if (odd_yaw_count_ < kYawConfirmSamples) {
            // Keep the elapsed time out of the limit, or the wrong value would soon look plausible
            last_yaw_ms_ = t_now;
            return;
        }
        LOONA_LOGW("hald.spatial", "IMU yaw jumped from %d to %d and stayed there: re-based",
                   static_cast<int>(last_raw_yaw_deg_), static_cast<int>(raw_yaw));
    } else {
        unwrapped_yaw_deg_ += diff;
        imu_dtheta_accum_rad_ += diff * kDeg2Rad;
    }
    odd_yaw_count_ = 0;
    last_raw_yaw_deg_ = raw_yaw;
    last_yaw_ms_ = t_now;
    imu_valid_ = true;
}

void SpatialMotionController::note_foreign_motion() {
    const uint32_t seen = hw_.motion_commands();
    if (seen != motion_seen_) {
        motion_seen_ = seen;
        ++foreign_moves_;
    }
}

void SpatialMotionController::stop_wheels_serialized() {
    std::lock_guard<std::mutex> clk(cmd_mtx_);
    hw_.stop_wheels();
    last_cmd_dev_l_ = 0;
    last_cmd_dev_r_ = 0;
    wheels_commanded_ = false;
}

void SpatialMotionController::write_wheels_serialized(int16_t dev_l, int16_t dev_r, uint64_t expected_gen) {
    std::lock_guard<std::mutex> clk(cmd_mtx_);
    if (!active_.load(std::memory_order_acquire) ||
        session_gen_.load(std::memory_order_acquire) != expected_gen) {
        return;
    }
    if (dev_l == 0 && dev_r == 0) {
        if (wheels_commanded_ || last_cmd_dev_l_ != 0 || last_cmd_dev_r_ != 0) {
            hw_.stop_wheels();
            last_cmd_dev_l_ = 0;
            last_cmd_dev_r_ = 0;
            wheels_commanded_ = false;
        }
        return;
    }
    hw_.set_wheel_speeds_full(dev_l, dev_r);
    last_cmd_dev_l_ = dev_l;
    last_cmd_dev_r_ = dev_r;
    wheels_commanded_ = true;
}

bool SpatialMotionController::acquire(int waist_deg) {
    // Hardware safety interlock BEFORE touching wheels or waist servo:
    // never acquire motion control while docked/charging or picked-up/fallen!
    const HardwareSensorState hs_pre = hw_.sensor_state();
    if (hs_pre.charge_type != 0) {
        LOONA_LOGW("hald.spatial", "Refusing spatial_acquire while charging (charge_type=%d)", hs_pre.charge_type);
        return false;
    }
    if (hs_pre.posture_raw != 0) {
        LOONA_LOGW("hald.spatial", "Refusing spatial_acquire while non-upright (posture=%d)", hs_pre.posture_raw);
        return false;
    }

    const int clamped_deg = std::max(10, std::min(90, waist_deg));
    const int16_t waist_dev = static_cast<int16_t>(clamped_deg * 10);

    // Prepare actuators & take initial synchronous IMU/motor sample before waking 50 Hz loop
    hw_.lock_wheels(false, false);
    stop_wheels_serialized();
    hw_.set_waist_angles(waist_dev, waist_dev);

    MotorTelemetry m{};
    const bool m_ok = hw_.query_motors(m, 40);
    int16_t raw_yaw = 0;
    const bool yaw_ok = hw_.query_imu_yaw(raw_yaw, 40);
    const HardwareSensorState hs = hw_.sensor_state();
    const int64_t t_now = now_ms();

    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (shutdown_) return false;
        session_gen_.fetch_add(1, std::memory_order_acq_rel);
        if (!active_.load(std::memory_order_acquire)) note_foreign_motion();
        last_motor_ms_ = t_now;
        have_prev_vel_ = false;
        prev_vl_mps_ = 0.0;
        prev_vr_mps_ = 0.0;
        cur_vl_mps_ = m_ok ? wheel_dev_to_mps(m.wheel_left_speed) : 0.0;
        cur_vr_mps_ = m_ok ? wheel_dev_to_mps(m.wheel_right_speed) : 0.0;
        cur_wl_dev_ = m_ok ? m.wheel_left_speed : 0;
        cur_wr_dev_ = m_ok ? m.wheel_right_speed : 0;
        waist_deg_ = m_ok
            ? (0.05 * (static_cast<double>(m.waist_left_angle) + static_cast<double>(m.waist_right_angle)))
            : static_cast<double>(clamped_deg);
        target_waist_dev_ = waist_dev;
        last_waist_cmd_ms_ = t_now;
        waist_retries_ = 0;

        // The yaw stays continuous across sessions, and what was measured but not fetched yet is not thrown away
        imu_valid_ = yaw_ok;
        yaw_rebase_ = true;
        if (yaw_ok) integrate_yaw(raw_yaw, t_now);

        cmd_v_mps_ = 0.0;
        cmd_w_radps_ = 0.0;
        drive_deadline_ms_ = 0;
        hold_heading_active_ = false;
        drive_stall_start_ms_ = 0;
        drive_breakaway_dev_ = 0.0;

        turn_active_ = false;
        turn_settling_ = false;
        turn_done_ = false;
        turn_stalled_ = false;
        turn_target_deg_ = 0.0;
        turn_actual_deg_ = 0.0;
        turn_enc_arc_m_ = 0.0;
        turn_ds_m_ = 0.0;
        turn_breakaway_dev_ = 0.0;
        session_breakaway_dev_ = 0.0;

        battery_pct_ = hs.battery_calibrated_pct;
        charge_type_ = hs.charge_type;
        posture_ = hs.posture_raw;
        cliff_active_ = false;
        preempt_reason_.clear();

        active_.store(true, std::memory_order_release);
    }
    cv_.notify_one();
    LOONA_LOGI("hald.spatial", "Acquired 50Hz spatial motion (waist=%d deg, imu_valid=%d yaw=%d)",
               clamped_deg, yaw_ok ? 1 : 0, static_cast<int>(raw_yaw));
    return true;
}

void SpatialMotionController::release() {
    bool was_active = false;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        was_active = active_.exchange(false, std::memory_order_acq_rel);
        session_gen_.fetch_add(1, std::memory_order_acq_rel);
        cmd_v_mps_ = 0.0;
        cmd_w_radps_ = 0.0;
        drive_deadline_ms_ = 0;
        hold_heading_active_ = false;
        turn_active_ = false;
        turn_settling_ = false;
    }
    cv_.notify_one();
    stop_wheels_serialized();
    if (was_active) {
        std::lock_guard<std::mutex> lk(mtx_);
        motion_seen_ = hw_.motion_commands();
        LOONA_LOGI("hald.spatial", "Released 50Hz spatial motion");
    }
}

void SpatialMotionController::preempt(const std::string& reason, bool mark_cliff) {
    bool fire_cb = false;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        const bool was = active_.exchange(false, std::memory_order_acq_rel);
        session_gen_.fetch_add(1, std::memory_order_acq_rel);
        cmd_v_mps_ = 0.0;
        cmd_w_radps_ = 0.0;
        drive_deadline_ms_ = 0;
        hold_heading_active_ = false;
        if (turn_active_) {
            turn_active_ = false;
            turn_settling_ = false;
            turn_actual_deg_ = unwrapped_yaw_deg_ - turn_start_yaw_deg_;
            turn_stalled_ = true;
            turn_done_ = true;
            turn_end_ms_ = now_ms();
        }
        if (mark_cliff) {
            cliff_active_ = true;
            if (was) last_cliff_preempt_ms_ = now_ms();
        }
        if (was) {
            preempt_reason_ = reason;
            fire_cb = true;
        }
    }
    cv_.notify_one();
    stop_wheels_serialized();
    if (fire_cb) {
        {
            std::lock_guard<std::mutex> lk(mtx_);
            motion_seen_ = hw_.motion_commands();
        }
        LOONA_LOGW("hald.spatial", "Safety/event preemption: reason=%s", reason.c_str());
        if (on_preempt_) on_preempt_(reason);
    }
}

bool SpatialMotionController::should_preempt_on_cliff() const {
    if (!active_.load(std::memory_order_acquire)) return false;
    const int64_t t_now = now_ms();
    std::lock_guard<std::mutex> lk(mtx_);
    if (!active_.load(std::memory_order_acquire)) return false;
    const bool in_cliff_escape_window =
        (last_cliff_preempt_ms_ > 0 && (t_now - last_cliff_preempt_ms_) <= 4500);
    // An in-place turn right after backing away from a cliff has zero forward translation and rotates heading
    // away from the edge; do not cut that escape turn short while the edge is still leaving the 45-deg ToF cone.
    if (turn_active_) {
        return !in_cliff_escape_window;
    }
    // Backing away (v < 0, no forward velocity) from a front-facing ToF cliff is the escape maneuver itself.
    if (t_now <= drive_deadline_ms_ && cmd_v_mps_ < -0.01) {
        return false;
    }
    // Right after re-acquiring from a cliff pause, alg 101 still sees the same edge while v == 0 before the
    // reverse drive packet arrives; do not re-preempt stationary hold, only forward commands.
    if (cmd_v_mps_ <= 0.0 && last_cliff_preempt_ms_ > 0 && (t_now - last_cliff_preempt_ms_) <= 2500) {
        return false;
    }
    return true;
}

void SpatialMotionController::stop() {
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (shutdown_) return;
        shutdown_ = true;
        active_.store(false, std::memory_order_release);
        session_gen_.fetch_add(1, std::memory_order_acq_rel);
    }
    cv_.notify_all();
    if (thr_.joinable()) thr_.join();
    stop_wheels_serialized();
}

bool SpatialMotionController::drive(double v_mps, double w_radps, int ttl_ms, int waist_deg) {
    if (!active_.load(std::memory_order_acquire)) return false;

    const double v_clamped = clamp_d(v_mps, -kMaxLinearMps, kMaxLinearMps);
    const double w_clamped = clamp_d(w_radps, -kMaxAngularRadps, kMaxAngularRadps);
    const int ttl_clamped = std::max(100, std::min(1500, ttl_ms));
    const int64_t t_now = now_ms();
    const bool is_stop = (std::fabs(v_clamped) < 1e-4 && std::fabs(w_clamped) < 1e-4);

    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!active_.load(std::memory_order_acquire)) return false;
        // Explicit drive (or explicit zero stop) supersedes any in-progress turn immediately
        if (turn_active_) {
            turn_active_ = false;
            turn_settling_ = false;
            turn_actual_deg_ = unwrapped_yaw_deg_ - turn_start_yaw_deg_;
            turn_done_ = true;
            turn_end_ms_ = t_now;
        }
        cmd_v_mps_ = v_clamped;
        cmd_w_radps_ = w_clamped;
        drive_deadline_ms_ = is_stop ? 0 : (t_now + ttl_clamped);
        if (is_stop || std::fabs(w_clamped) >= 0.04 || std::fabs(v_clamped) < 0.04) {
            hold_heading_active_ = false;
        }
    }

    if (waist_deg >= 0) {
        const int16_t wd = static_cast<int16_t>(std::max(10, std::min(90, waist_deg)) * 10);
        {
            std::lock_guard<std::mutex> lk(mtx_);
            target_waist_dev_ = wd;
            last_waist_cmd_ms_ = t_now;
            waist_retries_ = 0;
        }
        hw_.set_waist_angles(wd, wd);
    }
    if (is_stop) {
        stop_wheels_serialized();
    }
    return true;
}

uint64_t SpatialMotionController::start_turn(double angle_deg_ccw) {
    if (!active_.load(std::memory_order_acquire)) return 0;
    const double angle = clamp_d(angle_deg_ccw, -180.0, 180.0);
    const int64_t t_now = now_ms();

    uint64_t seq = 0;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!active_.load(std::memory_order_acquire)) return 0;
        cmd_v_mps_ = 0.0;
        cmd_w_radps_ = 0.0;
        drive_deadline_ms_ = 0;
        hold_heading_active_ = false;

        seq = ++turn_seq_;
        turn_target_deg_ = angle;
        turn_start_yaw_deg_ = unwrapped_yaw_deg_;
        turn_target_yaw_deg_ = unwrapped_yaw_deg_ + angle;
        turn_actual_deg_ = 0.0;
        turn_enc_arc_m_ = 0.0;
        turn_ds_m_ = 0.0;
        turn_start_ms_ = t_now;
        turn_progress_yaw_deg_ = unwrapped_yaw_deg_;
        turn_progress_ms_ = t_now;
        turn_breakaway_dev_ = session_breakaway_dev_;
        turn_rate_dps_ = 0.0;
        turn_rate_yaw_deg_ = unwrapped_yaw_deg_;
        turn_rate_ms_ = now_ms();
        turn_corrections_ = 0;

        if (std::fabs(angle) < kTurnStopTolDeg) {
            turn_active_ = false;
            turn_settling_ = false;
            turn_stalled_ = false;
            turn_done_ = true;
            turn_end_ms_ = t_now;
        } else {
            turn_active_ = true;
            turn_settling_ = false;
            turn_stalled_ = false;
            turn_done_ = false;
            turn_end_ms_ = 0;
        }
    }
    if (std::fabs(angle) < kTurnStopTolDeg) {
        stop_wheels_serialized();
    }
    return seq;
}

SpatialOdomSnapshot SpatialMotionController::take_odom() {
    SpatialOdomSnapshot out;
    // The 50 Hz loop samples the IMU only while active; when idle ask it here (outside mtx_), or the answer is stale
    int16_t idle_yaw = 0;
    const bool idle_yaw_ok = !active_.load(std::memory_order_acquire) && hw_.query_imu_yaw(idle_yaw, 30);
    const HardwareSensorState hs = hw_.sensor_state();
    std::lock_guard<std::mutex> lk(mtx_);
    out.active = active_.load(std::memory_order_acquire);
    out.ts_ms = now_ms();
    if (!out.active) note_foreign_motion();
    out.foreign_moves = foreign_moves_;

    out.ds_m = ds_accum_m_;
    out.arc_m = arc_accum_m_;
    out.abs_arc_m = abs_arc_accum_m_;
    out.imu_dtheta_rad = imu_dtheta_accum_rad_;
    ds_accum_m_ = 0.0;
    arc_accum_m_ = 0.0;
    abs_arc_accum_m_ = 0.0;
    imu_dtheta_accum_rad_ = 0.0;

    if (out.active) {
        out.imu_yaw_deg = unwrapped_yaw_deg_;
        out.imu_yaw_raw = last_raw_yaw_deg_;
        out.imu_valid = imu_valid_;
        out.waist_deg = waist_deg_;
    } else {
        out.imu_yaw_raw = idle_yaw_ok ? idle_yaw : last_raw_yaw_deg_;
        out.imu_yaw_deg = unwrapped_yaw_deg_;
        if (idle_yaw_ok && last_yaw_ms_ != 0) {
            out.imu_yaw_deg += wrap_deg_180(static_cast<double>(idle_yaw - last_raw_yaw_deg_)) * kImuYawDegPerCount;
        } else if (idle_yaw_ok) {
            out.imu_yaw_deg = static_cast<double>(idle_yaw) * kImuYawDegPerCount;
        }
        out.imu_valid = idle_yaw_ok;
        cur_vl_mps_ = 0.0;
        cur_vr_mps_ = 0.0;
        cur_wl_dev_ = 0;
        cur_wr_dev_ = 0;
        if (hs.motors.waist_left_angle != 0 || hs.motors.waist_right_angle != 0) {
            out.waist_deg = 0.05 * (static_cast<double>(hs.motors.waist_left_angle) +
                                    static_cast<double>(hs.motors.waist_right_angle));
        } else {
            out.waist_deg = waist_deg_;
        }
    }
    out.wheel_l_mps = cur_vl_mps_;
    out.wheel_r_mps = cur_vr_mps_;
    out.wheel_l_dev = cur_wl_dev_;
    out.wheel_r_dev = cur_wr_dev_;
    out.moving = (std::fabs(cur_vl_mps_) > 0.015 || std::fabs(cur_vr_mps_) > 0.015 ||
                  turn_active_ || (out.active && out.ts_ms <= drive_deadline_ms_ &&
                                   (std::fabs(cmd_v_mps_) > 1e-3 || std::fabs(cmd_w_radps_) > 1e-3)));

    out.turn_seq = turn_seq_;
    out.is_turning = turn_active_;
    out.turn_done = turn_done_;
    out.turn_target_deg = turn_target_deg_;
    out.turn_actual_deg = turn_active_ ? (unwrapped_yaw_deg_ - turn_start_yaw_deg_) : turn_actual_deg_;
    out.turn_enc_arc_m = turn_enc_arc_m_;
    out.turn_ds_m = turn_ds_m_;
    out.turn_stalled = turn_stalled_;
    out.turn_end_ms = turn_end_ms_;

    out.battery_pct = hs.battery_calibrated_pct;
    out.charge_type = hs.charge_type;
    out.posture = hs.posture_raw;
    out.cliff_active = cliff_active_;
    out.preempt_reason = preempt_reason_;
    return out;
}

std::string SpatialMotionController::snapshot_to_json(const SpatialOdomSnapshot& s, int64_t req_id) {
    char buf[1024];
    std::snprintf(
        buf, sizeof(buf),
        "{\"id\":%lld,\"ok\":true,\"active\":%s,\"ts_ms\":%lld,"
        "\"ds_m\":%.6f,\"arc_m\":%.6f,\"abs_arc_m\":%.6f,\"imu_dtheta_rad\":%.6f,"
        "\"imu_yaw_deg\":%.3f,\"imu_yaw_raw\":%d,\"imu_valid\":%s,"
        "\"wheel_l_mps\":%.4f,\"wheel_r_mps\":%.4f,\"wheel_l_dev\":%d,\"wheel_r_dev\":%d,"
        "\"waist_deg\":%.2f,\"moving\":%s,"
        "\"turn_seq\":%llu,\"is_turning\":%s,\"turn_done\":%s,"
        "\"turn_target_deg\":%.2f,\"turn_actual_deg\":%.2f,"
        "\"turn_enc_arc_m\":%.5f,\"turn_ds_m\":%.5f,\"turn_stalled\":%s,\"turn_end_ms\":%lld,"
        "\"battery_pct\":%d,\"charge_type\":%d,\"posture\":%d,\"cliff_active\":%s,"
        "\"foreign_moves\":%u,\"preempt_reason\":\"%s\"}",
        static_cast<long long>(req_id),
        s.active ? "true" : "false",
        static_cast<long long>(s.ts_ms),
        s.ds_m, s.arc_m, s.abs_arc_m, s.imu_dtheta_rad,
        s.imu_yaw_deg, static_cast<int>(s.imu_yaw_raw), s.imu_valid ? "true" : "false",
        s.wheel_l_mps, s.wheel_r_mps, static_cast<int>(s.wheel_l_dev), static_cast<int>(s.wheel_r_dev),
        s.waist_deg, s.moving ? "true" : "false",
        static_cast<unsigned long long>(s.turn_seq),
        s.is_turning ? "true" : "false",
        s.turn_done ? "true" : "false",
        s.turn_target_deg, s.turn_actual_deg,
        s.turn_enc_arc_m, s.turn_ds_m,
        s.turn_stalled ? "true" : "false",
        static_cast<long long>(s.turn_end_ms),
        s.battery_pct, s.charge_type, s.posture,
        s.cliff_active ? "true" : "false",
        static_cast<unsigned>(s.foreign_moves),
        json_mini::escape(s.preempt_reason).c_str());
    return std::string(buf);
}

void SpatialMotionController::worker_loop() {
    try {
        while (true) {
            {
                std::unique_lock<std::mutex> lk(mtx_);
                cv_.wait(lk, [this]() { return shutdown_ || active_.load(std::memory_order_acquire); });
                if (shutdown_) break;
            }

            auto next_tick = std::chrono::steady_clock::now();
            while (active_.load(std::memory_order_acquire)) {
                const uint64_t tick_gen = session_gen_.load(std::memory_order_acquire);

                // 1. Hardware SPI telemetry & sensor state (executed strictly outside mtx_)
                MotorTelemetry m{};
                const bool m_ok = hw_.query_motors(m, 30);
                int16_t raw_yaw = 0;
                const bool yaw_ok = hw_.query_imu_yaw(raw_yaw, 30);
                const HardwareSensorState hs = hw_.sensor_state();
                const int64_t t_now = now_ms();

                // 2. Immediate hardware safety interlock (posture / charger)
                if (hs.posture_raw != 0) {
                    preempt("posture_" + std::to_string(hs.posture_raw));
                    break;
                }
                if (hs.charge_type != 0) {
                    preempt(hs.charge_type == 2 ? "base_charge" : "line_charge");
                    break;
                }

                // 3. Integrate 50 Hz odometry & compute closed-loop motor commands under mtx_
                bool send_wheels = false;
                bool do_stop = false;
                bool resend_waist = false;
                int16_t resend_waist_dev = 300;
                int16_t out_dev_l = 0;
                int16_t out_dev_r = 0;

                {
                    std::lock_guard<std::mutex> lk(mtx_);
                    if (shutdown_ || !active_.load(std::memory_order_acquire) ||
                        session_gen_.load(std::memory_order_acquire) != tick_gen) {
                        break;
                    }

                    battery_pct_ = hs.battery_calibrated_pct;
                    charge_type_ = hs.charge_type;
                    posture_ = hs.posture_raw;

                    // Hardware IMU yaw unwrap (+CCW, whole counts of 1.5 deg from SPI 0x0016)
                    if (yaw_ok) {
                        integrate_yaw(raw_yaw, t_now);
                    } else if (t_now - last_yaw_ms_ > kImuLostMs) {
                        imu_valid_ = false; // the rotation is added when the IMU answers again
                    }

                    // Trapezoidal 50 Hz encoder speed integration
                    const bool commanding = turn_active_ ||
                        (t_now <= drive_deadline_ms_ &&
                         (std::fabs(cmd_v_mps_) > 1e-3 || std::fabs(cmd_w_radps_) > 1e-3));
                    if (m_ok) {
                        // Time since the last sample that was integrated, so that a failed query loses no distance
                        const double dt = clamp_d(static_cast<double>(t_now - last_motor_ms_) * 0.001, 0.001, kMaxEncoderGapS);
                        last_motor_ms_ = t_now;
                        int16_t wl_raw = m.wheel_left_speed;
                        int16_t wr_raw = m.wheel_right_speed;
                        if (!commanding && std::abs(wl_raw) <= 2 && std::abs(wr_raw) <= 2) {
                            wl_raw = 0;
                            wr_raw = 0;
                        }
                        const double vl = wheel_dev_to_mps(wl_raw);
                        const double vr = wheel_dev_to_mps(wr_raw);
                        if (have_prev_vel_) {
                            const double v_avg = 0.25 * (prev_vl_mps_ + prev_vr_mps_ + vl + vr);
                            const double dv_avg = 0.5 * ((prev_vr_mps_ - prev_vl_mps_) + (vr - vl));
                            const double step_ds = v_avg * dt;
                            const double step_arc = 0.5 * dv_avg * dt;
                            ds_accum_m_ += step_ds;
                            arc_accum_m_ += step_arc;
                            abs_arc_accum_m_ += std::fabs(step_arc);
                            if (turn_active_) {
                                turn_ds_m_ += step_ds;
                                turn_enc_arc_m_ += step_arc;
                            }
                        }
                        prev_vl_mps_ = vl;
                        prev_vr_mps_ = vr;
                        have_prev_vel_ = true;
                        cur_vl_mps_ = vl;
                        cur_vr_mps_ = vr;
                        cur_wl_dev_ = wl_raw;
                        cur_wr_dev_ = wr_raw;
                        waist_deg_ = 0.05 * (static_cast<double>(m.waist_left_angle) +
                                             static_cast<double>(m.waist_right_angle));
                        // If Mode 2 -> Mode 1000 MCU reset dropped the initial set_waist_angles(300),
                        // re-assert it until the waist actually lowers so VL53L5CX ToF doesn't stare at the ceiling!
                        const double target_deg = static_cast<double>(target_waist_dev_) * 0.1;
                        if (waist_retries_ < 8 && std::fabs(waist_deg_ - target_deg) > 6.0 &&
                            (t_now - last_waist_cmd_ms_) >= 350) {
                            resend_waist = true;
                            resend_waist_dev = target_waist_dev_;
                            last_waist_cmd_ms_ = t_now;
                            ++waist_retries_;
                        }
                    }

                    // 4. Closed-loop control: discrete hardware-IMU turn OR continuous drive + heading hold
                    if (turn_active_) {
                        if (!imu_valid_) {
                            turn_active_ = false;
                            turn_settling_ = false;
                            turn_stalled_ = true;
                            turn_done_ = true;
                            turn_end_ms_ = t_now;
                            do_stop = true;
                        } else if (turn_settling_) {
                            do_stop = true;
                            const double left_deg = (turn_target_yaw_deg_ - unwrapped_yaw_deg_) * (turn_target_deg_ >= 0.0 ? 1.0 : -1.0);
                            if ((t_now - turn_settle_start_ms_) >= kTurnSettleMs && left_deg > kTurnCorrectDeg &&
                                turn_corrections_ < 2 && (t_now - turn_start_ms_) < kTurnMaxDurationMs - 500) {
                                // Stopped short: go on slowly, twice at most
                                ++turn_corrections_;
                                turn_settling_ = false;
                                turn_rate_dps_ = 0.0;
                                turn_rate_yaw_deg_ = turn_progress_yaw_deg_ = unwrapped_yaw_deg_;
                                turn_rate_ms_ = turn_progress_ms_ = t_now;
                            } else if ((t_now - turn_settle_start_ms_) >= kTurnSettleMs) {
                                turn_actual_deg_ = unwrapped_yaw_deg_ - turn_start_yaw_deg_;
                                turn_active_ = false;
                                turn_settling_ = false;
                                turn_done_ = true;
                                turn_end_ms_ = t_now;
                            }
                        } else {
                            const double rem_deg = turn_target_yaw_deg_ - unwrapped_yaw_deg_;
                            const double sign = (turn_target_deg_ >= 0.0) ? 1.0 : -1.0;
                            const int64_t elapsed = t_now - turn_start_ms_;

                            if (std::fabs(unwrapped_yaw_deg_ - turn_progress_yaw_deg_) >= 2.0) {
                                turn_progress_yaw_deg_ = unwrapped_yaw_deg_;
                                turn_progress_ms_ = t_now;
                                // Track surface static-friction floor across turns (0 on smooth parquet, ~120-180 on rugs)
                                session_breakaway_dev_ = clamp_d(
                                    0.70 * session_breakaway_dev_ + 0.30 * turn_breakaway_dev_, 0.0, 175.0);
                                // Gently trim excess once turning cleanly without dropping below carpet friction floor
                                turn_breakaway_dev_ = std::max(0.85 * session_breakaway_dev_, turn_breakaway_dev_ - 2.0);
                            }

                            if (t_now - turn_rate_ms_ >= 80) {
                                turn_rate_dps_ = (unwrapped_yaw_deg_ - turn_rate_yaw_deg_) * 1000.0 / static_cast<double>(t_now - turn_rate_ms_);
                                turn_rate_yaw_deg_ = unwrapped_yaw_deg_;
                                turn_rate_ms_ = t_now;
                            }
                            const double coast_deg = clamp_d(turn_rate_dps_ * sign * kTurnCoastS, 0.0, 30.0);
                            const bool reached = (std::fabs(rem_deg) <= kTurnStopTolDeg) ||
                                                 (elapsed >= 60 && (rem_deg * sign) <= std::max(1.0, coast_deg));
                            const bool timed_out = (elapsed >= kTurnMaxDurationMs);
                            const bool stalled = (elapsed >= kTurnStallWindowMs) &&
                                                 ((t_now - turn_progress_ms_) >= kTurnStallWindowMs);

                            if (reached) {
                                turn_settling_ = true;
                                turn_settle_start_ms_ = t_now;
                                do_stop = true;
                            } else if (timed_out || stalled) {
                                turn_actual_deg_ = unwrapped_yaw_deg_ - turn_start_yaw_deg_;
                                turn_stalled_ = stalled || (std::fabs(turn_actual_deg_) < std::fabs(turn_target_deg_) * 0.5);
                                turn_active_ = false;
                                turn_settling_ = false;
                                turn_done_ = true;
                                turn_end_ms_ = t_now;
                                do_stop = true;
                            } else {
                                // Additive Coulomb static-friction compensation: SPI 0x0016 has 1 deg/LSB resolution,
                                // so only ramp when <2 deg of true progress occurred over >=100 ms.
                                // Additive floor (instead of scaling tiny proportional w_mag) guarantees breakaway
                                // even as rem_deg shrinks toward 5-15 deg on carpet/rugs!
                                if (elapsed >= 100 && (t_now - turn_progress_ms_) >= 100 && std::fabs(rem_deg) > kTurnStopTolDeg) {
                                    turn_breakaway_dev_ = std::min(static_cast<double>(kTurnMaxBoostDev),
                                                                   turn_breakaway_dev_ + 7.0);
                                }
                                const double rem_abs = std::fabs(rem_deg);
                                double w_mag = rem_abs * kTurnKpRadPerDeg;
                                const double w_floor = (rem_abs <= 8.0) ? kTurnCreepW : kTurnMinW;
                                w_mag = clamp_d(w_mag, w_floor, kTurnMaxW);
                                const double dv_mps = 0.5 * w_mag * kWheelBaseM;
                                int mag_dev = std::abs(static_cast<int>(wheel_mps_to_dev(dv_mps)));
                                mag_dev = std::max(mag_dev, static_cast<int>(std::lround(turn_breakaway_dev_)));
                                if (mag_dev < 14) mag_dev = 14;
                                const int16_t signed_r = (rem_deg >= 0.0)
                                    ? static_cast<int16_t>(mag_dev)
                                    : static_cast<int16_t>(-mag_dev);
                                out_dev_r = clamp_wheel_dev(signed_r, kTurnMaxBoostDev);
                                out_dev_l = static_cast<int16_t>(-out_dev_r);
                                send_wheels = true;
                            }
                        }
                    } else {
                        // Continuous velocity drive + deadman watchdog + straight-line IMU heading hold
                        if (t_now > drive_deadline_ms_ ||
                            (std::fabs(cmd_v_mps_) < 1e-4 && std::fabs(cmd_w_radps_) < 1e-4)) {
                            cmd_v_mps_ = 0.0;
                            cmd_w_radps_ = 0.0;
                            hold_heading_active_ = false;
                            drive_stall_start_ms_ = 0;
                            drive_breakaway_dev_ = 0.0;
                            do_stop = true;
                        } else {
                            const bool wheels_moving = (std::fabs(cur_vl_mps_) >= 0.025 || std::fabs(cur_vr_mps_) >= 0.025);
                            if (wheels_moving) {
                                drive_stall_start_ms_ = 0;
                                drive_breakaway_dev_ = std::max(0.0, drive_breakaway_dev_ - 4.0);
                            } else {
                                if (drive_stall_start_ms_ == 0) drive_stall_start_ms_ = t_now;
                                if ((t_now - drive_stall_start_ms_) >= 140) {
                                    drive_breakaway_dev_ = std::min(180.0, drive_breakaway_dev_ + 7.0);
                                }
                            }
                            double w_eff = cmd_w_radps_;
                            if (std::fabs(cmd_w_radps_) < 0.04 && std::fabs(cmd_v_mps_) >= 0.04 && imu_valid_) {
                                if (!hold_heading_active_) {
                                    hold_heading_active_ = true;
                                    hold_yaw_deg_ = unwrapped_yaw_deg_;
                                }
                                const double err_deg = hold_yaw_deg_ - unwrapped_yaw_deg_;
                                const double w_trim = clamp_d(err_deg * 0.045, -0.80, 0.80);
                                w_eff += w_trim;
                            } else {
                                hold_heading_active_ = false;
                            }
                            const double vl_cmd = cmd_v_mps_ - 0.5 * w_eff * kDriveTrackM;
                            const double vr_cmd = cmd_v_mps_ + 0.5 * w_eff * kDriveTrackM;
                            int dl = static_cast<int>(wheel_mps_to_dev(vl_cmd));
                            int dr = static_cast<int>(wheel_mps_to_dev(vr_cmd));
                            const int bfloor = static_cast<int>(std::lround(drive_breakaway_dev_));
                            if (bfloor > 0) {
                                if (dl != 0 && std::abs(dl) < bfloor) dl = (dl > 0) ? bfloor : -bfloor;
                                if (dr != 0 && std::abs(dr) < bfloor) dr = (dr > 0) ? bfloor : -bfloor;
                            }
                            out_dev_l = clamp_wheel_dev(static_cast<int16_t>(dl));
                            out_dev_r = clamp_wheel_dev(static_cast<int16_t>(dr));
                            send_wheels = true;
                        }
                    }
                }

                // 5. Issue serialized SPI wheel/waist writes outside mtx_
                if (resend_waist) {
                    hw_.set_waist_angles(resend_waist_dev, resend_waist_dev);
                }
                if (do_stop) {
                    write_wheels_serialized(0, 0, tick_gen);
                } else if (send_wheels) {
                    write_wheels_serialized(out_dev_l, out_dev_r, tick_gen);
                }

                // 6. Sleep cleanly to next 20 ms (50 Hz) boundary
                next_tick += std::chrono::milliseconds(20);
                const auto now_tp = std::chrono::steady_clock::now();
                if (next_tick < now_tp) {
                    next_tick = now_tp + std::chrono::milliseconds(5);
                }
                std::unique_lock<std::mutex> wlk(mtx_);
                cv_.wait_until(wlk, next_tick, [this]() {
                    return shutdown_ || !active_.load(std::memory_order_acquire);
                });
                if (shutdown_) break;
            }
        }
    } catch (const std::exception& e) {
        LOONA_LOGE("hald.spatial", "SpatialMotionController loop exception: %s", e.what());
    } catch (...) {
        LOONA_LOGE("hald.spatial", "SpatialMotionController loop unknown exception");
    }
}

} // namespace loona_hal
