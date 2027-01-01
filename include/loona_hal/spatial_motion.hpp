#pragma once

#include "loona_hal/hw_backend.hpp"

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>

namespace loona_hal {

struct SpatialOdomSnapshot {
    bool active = false;
    int64_t ts_ms = 0;

    // Atomically drained odometry deltas since previous take_odom() call:
    double ds_m = 0.0;
    double arc_m = 0.0;
    double abs_arc_m = 0.0;
    double imu_dtheta_rad = 0.0;

    // Instantaneous hardware telemetry:
    double imu_yaw_deg = 0.0;
    int16_t imu_yaw_raw = 0;
    bool imu_valid = false;
    double wheel_l_mps = 0.0;
    double wheel_r_mps = 0.0;
    int16_t wheel_l_dev = 0;
    int16_t wheel_r_dev = 0;
    double waist_deg = 30.0;
    bool moving = false;

    // Closed-loop hardware-IMU discrete turn state:
    uint64_t turn_seq = 0;
    bool is_turning = false;
    bool turn_done = false;
    double turn_target_deg = 0.0;
    double turn_actual_deg = 0.0;
    double turn_enc_arc_m = 0.0;
    double turn_ds_m = 0.0;
    bool turn_stalled = false;
    int64_t turn_end_ms = 0;

    // Safety & power status:
    int battery_pct = 84;
    int charge_type = 0;
    int posture = 0;
    bool cliff_active = false;
    std::string preempt_reason;

    // Grows each time something else (a behavior, an animation, a dance) drove the wheels while spatial motion
    // was not in charge: the pose kept by SLAM is no longer true when it changes.
    uint32_t foreign_moves = 0;
};

// Native 50 Hz closed-loop motion, hardware-IMU heading hold, hardware-IMU discrete turns,
// encoder+IMU odometry integration, and sub-millisecond hardware safety interlock for Spatial SLAM.
class SpatialMotionController {
public:
    using PreemptCallback = std::function<void(const std::string& reason)>;

    SpatialMotionController(IHardwareBackend& hw, PreemptCallback on_preempt = nullptr);
    ~SpatialMotionController();

    SpatialMotionController(const SpatialMotionController&) = delete;
    SpatialMotionController& operator=(const SpatialMotionController&) = delete;

    // Activate 50 Hz closed-loop spatial motion control & position waist for VL53L5CX ToF (default 30 deg).
    bool acquire(int waist_deg = 30);

    // Deactivate 50 Hz spatial motion control and stop wheels immediately.
    void release();

    // Immediate hardware safety preemption (stops wheels synchronously, aborts drive/turn, fires callback).
    void preempt(const std::string& reason, bool mark_cliff = false);

    // True when an EDGE_CLIFF event must stop motion: always true for forward drive or turns, false when actively
    // reversing away from the front cliff or still stationary right after a cliff preempt waiting for reverse drive.
    bool should_preempt_on_cliff() const;

    // Shutdown worker thread cleanly (called during hald shutdown before hw->stop()).
    void stop();

    bool is_active() const { return active_.load(std::memory_order_acquire); }

    // Command differential velocity with deadman watchdog TTL (default 650 ms, clamped 100..1500 ms).
    // Straight driving (|w| < 0.04, |v| >= 0.04) automatically engages hardware-IMU heading hold.
    // Optional waist_deg >= 0 adjusts waist pitch (clamped 10..90 deg -> 100..900 dev units).
    bool drive(double v_mps, double w_radps, int ttl_ms = 650, int waist_deg = -1);

    // Start closed-loop hardware-IMU discrete turn (+angle = CCW left, -angle = CW right).
    // Returns monotonic turn_seq (>0 on success, 0 if not active).
    uint64_t start_turn(double angle_deg_ccw);

    // Atomically drain accumulated odometry deltas and return current telemetry/turn/safety snapshot.
    SpatialOdomSnapshot take_odom();

    // Serialize snapshot to compact JSON response (with optional request id).
    static std::string snapshot_to_json(const SpatialOdomSnapshot& s, int64_t req_id = 0);

private:
    void worker_loop();
    void stop_wheels_serialized();
    void integrate_yaw(int16_t raw_yaw, int64_t t_now);   // requires mtx_
    void note_foreign_motion();                           // requires mtx_
    void write_wheels_serialized(int16_t dev_l, int16_t dev_r, uint64_t expected_gen);
    static int64_t now_ms();

    IHardwareBackend& hw_;
    PreemptCallback on_preempt_;

    std::atomic<bool> active_{false};
    std::atomic<uint64_t> session_gen_{0};

    std::mutex cmd_mtx_; // serializes set_wheel_speeds_full vs stop_wheels so preempt is strictly final

    mutable std::mutex mtx_;
    std::condition_variable cv_;
    bool shutdown_ = false;
    std::thread thr_;

    // Telemetry & unwrapped hardware IMU state
    int64_t last_motor_ms_ = 0;     // time of the last encoder sample that was integrated
    bool have_prev_vel_ = false;
    double prev_vl_mps_ = 0.0;
    double prev_vr_mps_ = 0.0;
    double cur_vl_mps_ = 0.0;
    double cur_vr_mps_ = 0.0;
    int16_t cur_wl_dev_ = 0;
    int16_t cur_wr_dev_ = 0;
    double waist_deg_ = 30.0;
    int16_t target_waist_dev_ = 300;
    int64_t last_waist_cmd_ms_ = 0;
    int waist_retries_ = 0;

    bool imu_valid_ = false;
    int16_t last_raw_yaw_deg_ = 0;
    int64_t last_yaw_ms_ = 0;       // time of the last accepted sample
    double unwrapped_yaw_deg_ = 0.0; // continuous for the whole life of the controller
    int16_t odd_yaw_deg_ = 0;       // implausible reading waiting for confirmation
    int odd_yaw_count_ = 0;
    bool yaw_rebase_ = false;       // the next sample starts a session: do not count its difference as a turn

    uint32_t motion_seen_ = 0;
    uint32_t foreign_moves_ = 0;

    // Atomically drained odometry accumulators
    double ds_accum_m_ = 0.0;
    double arc_accum_m_ = 0.0;
    double abs_arc_accum_m_ = 0.0;
    double imu_dtheta_accum_rad_ = 0.0;

    // Continuous drive + deadman watchdog + straight-line IMU heading hold
    double cmd_v_mps_ = 0.0;
    double cmd_w_radps_ = 0.0;
    int64_t drive_deadline_ms_ = 0;
    bool hold_heading_active_ = false;
    double hold_yaw_deg_ = 0.0;
    int16_t last_cmd_dev_l_ = 0;
    int16_t last_cmd_dev_r_ = 0;
    bool wheels_commanded_ = false;
    int64_t drive_stall_start_ms_ = 0;
    double drive_breakaway_dev_ = 0.0;

    // Closed-loop hardware-IMU discrete turn state
    uint64_t turn_seq_ = 0;
    bool turn_active_ = false;
    bool turn_settling_ = false;
    bool turn_done_ = false;
    bool turn_stalled_ = false;
    double turn_start_yaw_deg_ = 0.0;
    double turn_target_deg_ = 0.0;
    double turn_target_yaw_deg_ = 0.0;
    double turn_actual_deg_ = 0.0;
    double turn_enc_arc_m_ = 0.0;
    double turn_ds_m_ = 0.0;
    int64_t turn_start_ms_ = 0;
    int64_t turn_settle_start_ms_ = 0;
    int64_t turn_end_ms_ = 0;
    double turn_progress_yaw_deg_ = 0.0;
    int64_t turn_progress_ms_ = 0;
    double turn_rate_dps_ = 0.0;
    double turn_rate_yaw_deg_ = 0.0;
    int64_t turn_rate_ms_ = 0;
    int turn_corrections_ = 0;
    double turn_breakaway_dev_ = 0.0;
    double session_breakaway_dev_ = 0.0;

    // Safety / status latches
    int battery_pct_ = 84;
    int charge_type_ = 0;
    int posture_ = 0;
    bool cliff_active_ = false;
    int64_t last_cliff_preempt_ms_ = 0;
    std::string preempt_reason_;
};

} // namespace loona_hal
