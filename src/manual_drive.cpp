#include "loona_hal/manual_drive.hpp"
#include "loona_hal/rotating_logger.hpp"

#include <algorithm>
#include <chrono>
#include <cmath>

namespace loona_hal {

namespace {

constexpr double kRadToDeg = 57.29577951308232;
constexpr double kTrackM = 0.16; // as in the map's controller
constexpr double kMaxV = 0.60;
constexpr double kMaxW = 3.0;
constexpr double kMaxWheelMps = 0.85;
// Gentle when speeding up, quicker when slowing down
constexpr double kAccV = 0.7, kBrakeV = 1.8;
constexpr double kAccW = 6.0, kBrakeW = 14.0;
constexpr double kHeadingP = 0.07;     // rad/s per degree
constexpr double kHeadingI = 0.22;     // rad/s per degree and second
constexpr double kMaxErrDeg = 20.0;
constexpr double kMaxTrimW = 2.0;
constexpr double kMaxSlip = 7.0;        // the least grip measured: 1/8
constexpr double kSlipKept = 0.6;
constexpr double kYawGlitchDeg = 45.0; // in one step: a bad reading, not a turn
constexpr int kMinDev = 14;            // less does not turn the wheels

int64_t now_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now().time_since_epoch()).count();
}

double limit(double v, double m) { return std::isfinite(v) ? std::max(-m, std::min(m, v)) : 0.0; }

double towards(double cur, double want, double acc, double brake, double dt) {
    const bool slower = std::fabs(want) < std::fabs(cur) || want * cur < 0.0;
    const double step = (slower ? brake : acc) * dt;
    return cur + std::max(-step, std::min(step, want - cur));
}

} // namespace

ManualDrive::ManualDrive(IHardwareBackend& hw) : hw_(hw), thr_(&ManualDrive::loop, this) {}

ManualDrive::~ManualDrive() {
    stop();
    {
        std::lock_guard<std::mutex> lk(mtx_);
        quit_ = true;
    }
    cv_.notify_all();
    if (thr_.joinable()) thr_.join();
}

void ManualDrive::drive(double v_mps, double w_radps, int ttl_ms) {
    const double v = limit(v_mps, kMaxV), w = limit(w_radps, kMaxW);
    if (std::fabs(v) < 0.01 && std::fabs(w) < 0.05) {
        stop();
        return;
    }
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!moving_.load(std::memory_order_relaxed)) {
            v_ = w_ = err_deg_ = trim_w_ = floor_dev_ = 0.0;
            slip_ *= kSlipKept;
            stuck_since_ms_ = 0;
            have_yaw_ = false;
            moving_.store(true, std::memory_order_release);
        }
        cmd_v_ = v;
        cmd_w_ = w;
        deadline_ms_ = now_ms() + std::max(100, std::min(1500, ttl_ms));
    }
    cv_.notify_all();
}

void ManualDrive::stop() {
    std::lock_guard<std::mutex> wl(wheel_mtx_);
    {
        std::lock_guard<std::mutex> lk(mtx_);
        ++gen_;
        moving_.store(false, std::memory_order_release);
    }
    hw_.stop_wheels();
}

void ManualDrive::loop() {
    int64_t prev = 0;
    while (true) {
        {
            std::unique_lock<std::mutex> lk(mtx_);
            if (!moving_.load(std::memory_order_relaxed)) prev = 0;
            cv_.wait(lk, [this]() { return quit_ || moving_.load(std::memory_order_relaxed); });
            if (quit_) return;
        }
        const int64_t t = now_ms();
        tick(prev ? std::max(0.005, std::min(0.1, static_cast<double>(t - prev) * 0.001)) : 0.02);
        prev = t;
        const int64_t used = now_ms() - t;
        std::this_thread::sleep_for(std::chrono::milliseconds(std::max<int64_t>(5, 20 - used)));
    }
}

void ManualDrive::tick(double dt) {
    uint64_t gen = 0;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!moving_.load(std::memory_order_relaxed)) return; // stopped since the loop looked
        gen = gen_;
    }
    int16_t yaw = 0;
    const bool yaw_ok = hw_.query_imu_yaw(yaw, 30);
    MotorTelemetry m{};
    const bool m_ok = hw_.query_motors(m, 30);
    const int64_t t = now_ms();

    int dl = 0, dr = 0;
    bool halt = false;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (gen != gen_) return;
        halt = t > deadline_ms_ || hw_.sensor_state().posture_raw != 0;
        if (!halt) {
            v_ = towards(v_, cmd_v_, kAccV, kBrakeV, dt);
            w_ = towards(w_, cmd_w_, kAccW, kBrakeW, dt);

            double turned = 0.0;
            bool measured = false;
            if (yaw_ok) {
                if (have_yaw_) {
                    int d = yaw - yaw_;
                    if (d > 180) d -= 360;
                    if (d <= -180) d += 360;
                    turned = d * kImuYawDegPerCount;
                    measured = std::fabs(turned) <= kYawGlitchDeg;
                }
                yaw_ = yaw;
                have_yaw_ = true;
            }
            const bool ending_turn = std::fabs(cmd_w_) < 0.05 && std::fabs(w_) > 1e-6;
            // On a slippery floor the same correction moves her less, so it grows by as much
            const double push = 1.0 + std::max(0.0, slip_);
            if (ending_turn || w_ * cmd_w_ < 0.0) { // what was missing from the last turn is not made up for later
                err_deg_ = trim_w_ = 0.0;
            } else if (measured) {
                err_deg_ = limit(err_deg_ + w_ * dt * kRadToDeg - turned, kMaxErrDeg);
                if (std::fabs(w_) < 1e-6) {
                    trim_w_ = limit(trim_w_ + kHeadingI * push * err_deg_ * dt, kMaxTrimW);
                } else {
                    const double more = kHeadingI * push * err_deg_ * dt / (w_ > 0 ? std::max(w_, 0.5) : std::min(w_, -0.5));
                    slip_ = std::max(-0.5, std::min(kMaxSlip, slip_ + more));
                }
            }
            const double w = w_ * (1.0 + slip_) + kHeadingP * push * err_deg_ + trim_w_;
            double l = v_ - 0.5 * w * kTrackM, r = v_ + 0.5 * w * kTrackM;
            const double top = std::max(std::fabs(l), std::fabs(r));
            if (top > kMaxWheelMps) { // both together, or the direction would change
                l *= kMaxWheelMps / top;
                r *= kMaxWheelMps / top;
            }
            dl = wheel_mps_to_dev(l);
            dr = wheel_mps_to_dev(r);

            const bool rolls = !m_ok || std::abs(m.wheel_left_speed) >= 8 || std::abs(m.wheel_right_speed) >= 8;
            if (rolls) {
                stuck_since_ms_ = 0;
                floor_dev_ = std::max(0.0, floor_dev_ - 4.0);
            } else {
                if (stuck_since_ms_ == 0) stuck_since_ms_ = t;
                if (t - stuck_since_ms_ >= 140) floor_dev_ = std::min(180.0, floor_dev_ + 7.0);
            }
            // Only the wheel that carries the move is pushed: raising both would bend a straight line
            const int big = std::max(std::abs(dl), std::abs(dr)), need = std::max(kMinDev, static_cast<int>(floor_dev_));
            if (big > 0 && big < need) {
                dl = dl * need / big;
                dr = dr * need / big;
            }
        }
    }
    if (halt) {
        std::lock_guard<std::mutex> wl(wheel_mtx_);
        {
            std::lock_guard<std::mutex> lk(mtx_);
            if (gen != gen_ || (now_ms() <= deadline_ms_ && hw_.sensor_state().posture_raw == 0)) return;
            ++gen_;
            moving_.store(false, std::memory_order_release);
        }
        hw_.stop_wheels();
        return;
    }
    std::lock_guard<std::mutex> wl(wheel_mtx_);
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (gen != gen_) return;
    }
    hw_.set_wheel_speeds_full(static_cast<int16_t>(dl), static_cast<int16_t>(dr));
}

} // namespace loona_hal
