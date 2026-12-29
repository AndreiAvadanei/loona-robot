#pragma once

#include "loona_hal/hw_backend.hpp"

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <mutex>
#include <thread>

namespace loona_hal {

// Driving by hand. The wheels slip: the same wheel speed turned the robot 20 deg once and 57 deg the next time, so
// raw wheel speeds cannot follow a joystick. This 50 Hz loop takes a speed and a turn rate, starts gently and
// corrects with the gyroscope: straight stays straight and a turn has the asked rate on carpet too.
class ManualDrive {
public:
    explicit ManualDrive(IHardwareBackend& hw);
    ~ManualDrive();
    ManualDrive(const ManualDrive&) = delete;
    ManualDrive& operator=(const ManualDrive&) = delete;

    // +v forward, +w to the left. The wheels stop by themselves when nothing new comes for ttl_ms.
    void drive(double v_mps, double w_radps, int ttl_ms);
    // Stops the wheels now; after it returns nothing of an earlier drive() reaches them any more.
    void stop();
    bool moving() const { return moving_.load(std::memory_order_acquire); }

private:
    void loop();
    void tick(double dt_s);

    IHardwareBackend& hw_;
    std::mutex wheel_mtx_; // taken before mtx_: the order of wheel commands is the order of decisions
    std::mutex mtx_;
    std::condition_variable cv_;
    std::atomic<bool> moving_{false};
    bool quit_ = false;
    uint64_t gen_ = 0; // grows with every stop

    double cmd_v_ = 0.0, cmd_w_ = 0.0;
    int64_t deadline_ms_ = 0;
    // Of the loop, restarted with every new drive
    double v_ = 0.0, w_ = 0.0;     // what is asked from the wheels now, on its way to the command
    double err_deg_ = 0.0;         // how far the heading is behind
    double trim_w_ = 0.0;          // what keeps a straight line straight
    double floor_dev_ = 0.0;       // extra push while the wheels do not start
    double slip_ = 0.0;            // how much more the wheels must turn on this floor; partly kept for the next turn
    int64_t stuck_since_ms_ = 0;
    bool have_yaw_ = false;
    int16_t yaw_ = 0;
    std::thread thr_;
};

} // namespace loona_hal
