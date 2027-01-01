// Closed-loop tests of SpatialMotionController against a scripted robot: SPI faults, IMU glitches, deadman, preemption.
#include "loona_hal/manual_drive.hpp"
#include "loona_hal/spatial_motion.hpp"

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <functional>
#include <string>
#include <thread>

using namespace loona_hal;

namespace {

int g_failed = 0;

void check(bool ok, const std::string& what) {
    std::printf("[%s] %s\n", ok ? "PASS" : "FAIL", what.c_str());
    if (!ok) ++g_failed;
}

void sleep_ms(int ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); }

bool wait_for(const std::function<bool()>& cond, int timeout_ms) {
    for (int t = 0; t < timeout_ms; t += 5) {
        if (cond()) return true;
        sleep_ms(5);
    }
    return cond();
}

// The mock integrates yaw from its wheel speeds; this one can also lose SPI replies and lie about the yaw.
class FaultyRobot : public MockHardwareBackend {
public:
    FaultyRobot() : MockHardwareBackend(0.0) { start([](const HaldEvent&) {}); }
    ~FaultyRobot() override { stop(); }

    bool query_motors(MotorTelemetry& out, int t) override {
        if (motors_down.load()) return false;
        return MockHardwareBackend::query_motors(out, t);
    }
    bool query_imu_yaw(int16_t& out, int t) override {
        if (imu_down.load()) return false;
        if (!MockHardwareBackend::query_imu_yaw(out, t)) return false;
        int y = out + yaw_offset.load();
        const int g = glitches.load();
        if (g > 0) {
            glitches.store(g - 1);
            y += 120;
        }
        while (y > 180) y -= 360;
        while (y <= -180) y += 360;
        out = static_cast<int16_t>(y);
        return true;
    }

    bool set_wheel_speeds_full(int16_t left, int16_t right) override {
        const int16_t thr = carpet_stiction_dev.load();
        if (thr > 0 && std::abs(left) < thr && std::abs(right) < thr) {
            return MockHardwareBackend::set_wheel_speeds_full(0, 0);
        }
        return MockHardwareBackend::set_wheel_speeds_full(left, right);
    }
    bool stop_wheels() override {
        if (coasts.load()) sleep_ms(150); // the wheels run on, as measured on the robot
        return MockHardwareBackend::stop_wheels();
    }
    bool set_waist_angles(int16_t left, int16_t right) override {
        const int d = drop_waist_cmds.load();
        if (d > 0) {
            drop_waist_cmds.store(d - 1);
            return true;
        }
        return MockHardwareBackend::set_waist_angles(left, right);
    }

    std::atomic<bool> motors_down{false}, coasts{false};
    std::atomic<bool> imu_down{false};
    std::atomic<int> yaw_offset{0};
    std::atomic<int> glitches{0};
    std::atomic<int16_t> carpet_stiction_dev{0};
    std::atomic<int> drop_waist_cmds{0};
};

double deg(double rad) { return rad * 180.0 / 3.14159265358979323846; }

void test_turn_and_yaw_faults() {
    FaultyRobot hw;
    SpatialMotionController c(hw);
    check(c.acquire(30), "acquire");
    c.take_odom();

    const uint64_t seq = c.start_turn(90.0);
    check(seq > 0, "turn accepted");
    double total = 0.0;
    SpatialOdomSnapshot s;
    wait_for([&]() { s = c.take_odom(); total += deg(s.imu_dtheta_rad); return s.turn_done; }, 4000);
    check(s.turn_done && !s.turn_stalled, "90 deg turn finishes");
    check(std::fabs(s.turn_actual_deg - 90.0) < 8.0, "turn angle " + std::to_string(s.turn_actual_deg));
    check(std::fabs(total - s.turn_actual_deg) < 1.5, "odometry adds up to the turn: " + std::to_string(total));

    // One wrong sample must leave no trace
    sleep_ms(60);
    c.take_odom();
    const double yaw0 = c.take_odom().imu_yaw_deg;
    hw.glitches.store(1);
    sleep_ms(120);
    s = c.take_odom();
    check(std::fabs(s.imu_yaw_deg - yaw0) < 0.5 && std::fabs(s.imu_dtheta_rad) < 0.01, "single yaw glitch is ignored");

    // The IMU is re-zeroed: no phantom turn, and later turns are measured again
    hw.yaw_offset.store(130);
    sleep_ms(250);
    s = c.take_odom();
    check(std::fabs(s.imu_yaw_deg - yaw0) < 0.5 && std::fabs(s.imu_dtheta_rad) < 0.01, "re-zeroed IMU is not a rotation");
    c.start_turn(-60.0);
    wait_for([&]() { s = c.take_odom(); return s.turn_done; }, 4000);
    check(!s.turn_stalled && std::fabs(s.turn_actual_deg + 60.0) < 8.0,
          "heading still works after the IMU was re-zeroed: " + std::to_string(s.turn_actual_deg));

    // The IMU goes silent while the robot is being turned by 80 deg, then answers again
    c.take_odom();
    hw.imu_down.store(true);
    sleep_ms(330);
    check(!c.take_odom().imu_valid, "silent IMU is reported as invalid");
    hw.yaw_offset.store(130 + 80);
    hw.imu_down.store(false);
    sleep_ms(120);
    s = c.take_odom();
    check(s.imu_valid && std::fabs(deg(s.imu_dtheta_rad) - 80.0 * kImuYawDegPerCount) < 2.0,
          "rotation during an IMU gap is recovered: " + std::to_string(deg(s.imu_dtheta_rad)));
    c.release();
}

void test_distance_survives_lost_replies() {
    FaultyRobot hw;
    SpatialMotionController c(hw);
    c.acquire(30);
    c.drive(0.30, 0.0, 1500);
    sleep_ms(150);
    c.take_odom();
    const auto t0 = std::chrono::steady_clock::now();
    double ds = 0.0;
    for (int i = 0; i < 3; ++i) {
        hw.motors_down.store(true);
        sleep_ms(180);
        hw.motors_down.store(false);
        sleep_ms(70);
        ds += c.take_odom().ds_m;
    }
    const double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    const double want = c.take_odom().wheel_l_mps * secs;
    check(std::fabs(ds - want) < 0.10 * want, "distance " + std::to_string(ds) + " m of " + std::to_string(want) + " m with 70% lost replies");
    c.release();
}

void test_deadman_and_preempt() {
    FaultyRobot hw;
    std::atomic<int> calls{0};
    std::string why;
    SpatialMotionController c(hw, [&](const std::string& r) { why = r; ++calls; });
    c.acquire(30);
    c.drive(0.2, 0.0, 200);
    check(wait_for([&]() { return hw.sensor_state().motors.wheel_left_speed != 0; }, 200), "wheels turn");
    check(wait_for([&]() { return hw.sensor_state().motors.wheel_left_speed == 0; }, 500), "deadman stops the wheels");
    c.drive(0.2, 0.0, 1500);
    sleep_ms(60);
    c.preempt("touch");
    c.preempt("touch");
    check(hw.sensor_state().motors.wheel_left_speed == 0 && calls.load() == 1 && why == "touch", "preempt stops at once and is reported once");
    check(!c.drive(0.2, 0.0) && c.start_turn(30.0) == 0, "no motion without control");
    const auto s = c.take_odom();
    check(!s.active && !s.moving && s.wheel_l_mps == 0.0, "idle snapshot does not repeat the last wheel speeds");
    const double yaw0 = s.imu_yaw_deg;
    hw.yaw_offset.store(20);
    check(c.take_odom().imu_valid && std::fabs(c.take_odom().imu_yaw_deg - yaw0 - 20.0 * kImuYawDegPerCount) < 0.5, "idle snapshot asks the IMU");
    hw.imu_down.store(true);
    check(!c.take_odom().imu_valid, "idle snapshot says when the IMU is silent");
    hw.imu_down.store(false);
    check(std::isfinite(s.ds_m) && !c.drive(std::nan(""), 0.0), "NaN is harmless");
}

void test_cliff_escape_not_repreempted() {
    FaultyRobot hw;
    std::atomic<int> calls{0};
    SpatialMotionController c(hw, [&](const std::string&) { ++calls; });
    check(c.acquire(30), "cliff escape acquire");
    c.drive(0.22, 0.0, 1000);
    check(c.should_preempt_on_cliff(), "forward drive preempts on cliff");
    c.preempt("edge_cliff", true);
    check(calls.load() == 1 && !c.is_active(), "cliff preempted forward motion");

    // Re-acquire right after cliff pause: stationary hold (v == 0) must not immediately re-preempt
    check(c.acquire(30), "re-acquire after cliff");
    check(!c.should_preempt_on_cliff(), "stationary post-cliff grace does not re-preempt before reverse command");

    // Active reverse escape (v < 0) away from front cliff must never be preempted by front cliff
    check(c.drive(-0.16, 0.0, 1000), "reverse escape drive");
    check(!c.should_preempt_on_cliff(), "reverse escape is not preempted by front cliff");

    // Any renewed forward drive (v > 0) must immediately preempt on cliff again!
    check(c.drive(0.15, 0.0, 1000), "forward drive after reverse");
    check(c.should_preempt_on_cliff(), "forward drive immediately re-arms cliff preemption");
    c.release();
}

void test_foreign_motion() {
    FaultyRobot hw;
    SpatialMotionController c(hw);
    c.acquire(30);
    c.drive(0.2, 0.0, 300);
    sleep_ms(100);
    c.release();
    const uint32_t n0 = c.take_odom().foreign_moves;
    check(c.take_odom().foreign_moves == n0, "own motion is not foreign");
    hw.set_wheel_speeds_full(0, 0);
    check(c.take_odom().foreign_moves == n0, "a stop command is not motion");
    hw.set_wheel_speeds_full(80, 80);
    hw.set_wheel_speeds_full(0, 0);
    const uint32_t n1 = c.take_odom().foreign_moves;
    check(n1 == n0 + 1, "a behavior that drove the wheels is noticed");
    hw.turn_to_angle(10);
    c.acquire(30);
    const uint32_t n2 = c.take_odom().foreign_moves;
    check(n2 == n1 + 1, "also when control is taken before anybody asked");
    c.release();
    c.take_odom();
    hw.yaw_offset.store(70);
    c.acquire(30);
    sleep_ms(60);
    const auto s = c.take_odom();
    check(s.foreign_moves == n2 + 1 && std::fabs(s.imu_dtheta_rad) < 0.02, "a robot turned by hand while idle is noticed");
    c.release();
    check(SpatialMotionController::snapshot_to_json(s, 7).find("\"foreign_moves\":") != std::string::npos, "JSON carries foreign_moves");
}

void test_interlocks() {
    FaultyRobot hw;
    SpatialMotionController c(hw);
    hw.mock_set_battery(85, 2);
    check(wait_for([&]() { return hw.sensor_state().charge_type == 2; }, 300) && !c.acquire(30), "no motion on the charger");
    hw.mock_set_battery(85, 0);
    wait_for([&]() { return hw.sensor_state().charge_type == 0; }, 300);
    check(c.acquire(30), "acquire after leaving the charger");
    c.release();
}

void test_carpet_breakaway_and_waist_retry() {
    FaultyRobot hw;
    // Start with waist tilted up at 90 deg (FACE mode), drop the first set_waist_angles command,
    // and require >=120 wheel dev units to overcome carpet static friction!
    hw.set_waist_angles(900, 900);
    hw.drop_waist_cmds.store(1);
    hw.carpet_stiction_dev.store(120);

    SpatialMotionController c(hw);
    check(c.acquire(30), "carpet/waist acquire");
    // Waist retry inside 50 Hz loop should automatically lower waist from 90 -> 30 deg
    check(wait_for([&]() { return std::fabs(c.take_odom().waist_deg - 30.0) < 3.0; }, 1200),
          "waist automatically retries and lowers to 30 deg after dropped Mode-1000 transition command");

    // 45 deg turn must ramp past 120 dev stiction and finish without stalling
    const uint64_t seq = c.start_turn(45.0);
    check(seq > 0, "carpet turn accepted");
    SpatialOdomSnapshot s;
    wait_for([&]() { s = c.take_odom(); return s.turn_done; }, 3500);
    check(s.turn_done && !s.turn_stalled && std::fabs(s.turn_actual_deg - 45.0) < 10.0,
          "carpet 45 deg turn breaks stiction and completes: " + std::to_string(s.turn_actual_deg));
    c.release();
}

void test_coasting_robot() {
    FaultyRobot hw;
    hw.coasts.store(true);
    SpatialMotionController c(hw);
    check(c.acquire(30), "coasting acquire");
    for (double want : {90.0, -45.0, 20.0}) {
        c.start_turn(want);
        SpatialOdomSnapshot s;
        wait_for([&]() { s = c.take_odom(); return s.turn_done; }, 4500);
        check(s.turn_done && !s.turn_stalled && std::fabs(s.turn_actual_deg - want) < 9.0,
              "coasting turn " + std::to_string(want) + " -> " + std::to_string(s.turn_actual_deg));
    }
    c.release();
}

} // namespace

namespace {

// Measured on the robot: it turns between a half and an eighth of what the wheels say, and not the same every time
class SlippingRobot : public MockHardwareBackend {
public:
    SlippingRobot(double grip, double pull_dps) : MockHardwareBackend(0.0), grip_(grip), pull_dps_(pull_dps) {
        start([](const HaldEvent&) {});
    }
    ~SlippingRobot() override { stop(); }
    bool set_wheel_speeds_full(int16_t l, int16_t r) override {
        std::lock_guard<std::mutex> lk(m_);
        roll();
        l_ = l;
        r_ = r;
        top_dev = std::max({top_dev, std::abs(static_cast<int>(l)), std::abs(static_cast<int>(r))});
        ++writes;
        return MockHardwareBackend::set_wheel_speeds_full(l, r);
    }
    bool stop_wheels() override { return set_wheel_speeds_full(0, 0); }
    bool query_imu_yaw(int16_t& out, int) override {
        std::lock_guard<std::mutex> lk(m_);
        roll();
        double c = std::fmod(deg_ / kImuYawDegPerCount, 360.0);
        if (c > 180.0) c -= 360.0;
        if (c <= -180.0) c += 360.0;
        out = static_cast<int16_t>(std::lround(c));
        return true;
    }
    double deg() { std::lock_guard<std::mutex> lk(m_); roll(); return deg_; }
    double metres() { std::lock_guard<std::mutex> lk(m_); roll(); return dist_; }
    int top_dev = 0;
    int writes = 0;

private:
    void roll() {
        const auto t = std::chrono::steady_clock::now();
        const double dt = std::chrono::duration<double>(t - at_).count();
        at_ = t;
        // The wheels follow a command after about a tenth of a second, as seen on the robot; a stop is quicker
        const double k = 1.0 - std::exp(-dt / ((l_ || r_) ? 0.09 : 0.02));
        vl_ += (wheel_dev_to_mps(l_) - vl_) * k;
        vr_ += (wheel_dev_to_mps(r_) - vr_) * k;
        const double vl = vl_, vr = vr_;
        deg_ += ((vr - vl) / 0.135 * 57.2958 * grip_ + ((l_ || r_) ? pull_dps_ : 0.0)) * dt;
        dist_ += 0.5 * (vl + vr) * dt;
    }
    std::mutex m_;
    std::chrono::steady_clock::time_point at_ = std::chrono::steady_clock::now();
    int16_t l_ = 0, r_ = 0;
    double vl_ = 0.0, vr_ = 0.0;
    double deg_ = 0.0, dist_ = 0.0, grip_, pull_dps_;
};

void test_manual_drive() {
    for (const double grip : {0.8, 0.4, 0.15}) {
        const std::string on = " (grip " + std::to_string(grip).substr(0, 4) + ")";
        SlippingRobot robot(grip, 12.0);
        ManualDrive d(robot);
        auto hold = [&](double v, double w, int ms) {
            for (int t = 0; t < ms; t += 100) { d.drive(v, w, 500); sleep_ms(100); }
        };
        hold(0.28, 0.0, 1500);
        const double bent = robot.deg(), gone = robot.metres();
        d.stop();
        std::printf("  straight: %.1f deg, %.2f m\n", bent, gone);
        check(std::fabs(bent) < 12.0 && gone > 0.22 && gone < 0.45, "straight ahead stays straight" + on);

        double a = robot.deg();
        hold(0.0, 1.5, 1500);
        d.stop();
        const double left = robot.deg() - a;
        a = robot.deg();
        hold(0.0, -1.5, 1500);
        d.stop();
        const double right = robot.deg() - a;
        double low = 1e9, high = -1e9; // a steady turn, not one that swings between too slow and too fast
        hold(0.0, 1.5, 600);
        for (int i = 0; i < 5; ++i) {
            a = robot.deg();
            hold(0.0, 1.5, 200);
            const double rate = (robot.deg() - a) / 0.2;
            low = std::min(low, rate);
            high = std::max(high, rate);
        }
        d.stop();
        std::printf("  rate %.0f..%.0f deg/s (asked 86)\n", low, high);
        check(low > 55 && high < 125, "the turn is steady" + on);
        std::printf("  left %.0f, right %.0f deg (asked 129)\n", left, right);
        check(left > 90 && left < 160 && right < -90 && right > -160, "left and right turn as asked" + on);
        sleep_ms(120);
        const double rest = robot.deg();
        sleep_ms(200);
        check(std::fabs(robot.deg() - rest) < 0.1 && !d.moving(), "letting go stops at once" + on);
    }
    SlippingRobot robot(0.8, 0.0);
    ManualDrive d(robot);
    d.drive(0.28, 0.0, 500);
    sleep_ms(100);
    check(robot.top_dev > 0 && robot.top_dev < 40, "she starts gently");
    d.drive(0.28, 0.0, 200);
    sleep_ms(400);
    int w = robot.writes;
    sleep_ms(100);
    check(!d.moving() && robot.writes == w, "she stops by herself when the page falls silent");
    d.drive(0.28, 0.0, 1000);
    sleep_ms(100);
    robot.mock_set_posture(1);
    sleep_ms(80);
    check(!d.moving(), "wheels stop when she is picked up");
    robot.mock_set_posture(0);
    std::atomic<bool> late{false};
    for (int i = 0; i < 40; ++i) {
        d.drive(0.28, 0.0, 1000);
        sleep_ms(i % 9);
        d.stop();
        w = robot.writes;
        sleep_ms(6);
        if (robot.writes != w) late = true;
    }
    check(!late, "no wheel command slips through after a stop");
}

} // namespace

int main() {
    test_turn_and_yaw_faults();
    test_distance_survives_lost_replies();
    test_deadman_and_preempt();
    test_cliff_escape_not_repreempted();
    test_foreign_motion();
    test_interlocks();
    test_carpet_breakaway_and_waist_retry();
    test_coasting_robot();
    test_manual_drive();
    std::printf("\n%s\n", g_failed == 0 ? "ALL SPATIAL MOTION TESTS PASSED." : "SPATIAL MOTION TESTS FAILED.");
    return g_failed == 0 ? 0 : 1;
}
