#pragma once

#include "loona_hal/spi_protocol.hpp"

#include <atomic>
#include <cstdint>
#include <functional>
#include <string>
#include <thread>
#include <vector>

namespace loona_hal {

// Unified event emitted by hardware sensor filters -> BehaviorEngine
struct SensorEvent {
    bool is_inner = false; // false = ResponseEvent, true = InnerEvent
    int32_t code  = 0;
    std::vector<uint8_t> param;
};

// Exact canonical Loona event codes (verified against 1.2.82.MII_app + material.db)
namespace EventCode {
// ResponseEvents
constexpr int32_t KEY_POWER_TRIGGER     = 10000; // 0x2710 (param: uint32_le hold_secs)
constexpr int32_t PICK_UP               = 10002; // 0x2712
constexpr int32_t FALL                  = 10003; // 0x2713
constexpr int32_t TOUCH                 = 10004; // 0x2714 (500 ms hold)
constexpr int32_t BREAK_RIGHT_EAR       = 10005; // 0x2715
constexpr int32_t LINE_CHARGE           = 10010; // 0x271a
constexpr int32_t BASE_CHARGE           = 10011; // 0x271b
constexpr int32_t HIGH_BATTERY_50       = 10013; // 0x271d
constexpr int32_t LOW_BATTERY_20        = 10014; // 0x271e
constexpr int32_t PUSH_BODY             = 10017; // 0x2721
constexpr int32_t LITTLE_LEFT_EAR_TWO   = 10018; // 0x2722
constexpr int32_t LITTLE_RIGHT_EAR_TWO  = 10019; // 0x2723
constexpr int32_t LARGE_LEFT_EAR        = 10022; // 0x2726
constexpr int32_t LARGE_RIGHT_EAR       = 10023; // 0x2727
constexpr int32_t STOP_LITTLE_LEFT_EAR  = 10024; // 0x2728
constexpr int32_t STOP_LITTLE_RIGHT_EAR = 10025; // 0x2729
constexpr int32_t STOP_LARGE_LEFT_EAR   = 10026; // 0x272a
constexpr int32_t STOP_LARGE_RIGHT_EAR  = 10027; // 0x272b
constexpr int32_t SUCCESS_ROTATE        = 10028; // 0x272c
constexpr int32_t SMALL_ANGLE_10        = 10029; // 0x272d
constexpr int32_t LARGER_ANGLE_10       = 10030; // 0x272e
constexpr int32_t PUSH_LEAVE            = 10031; // 0x272f
constexpr int32_t L_EAR_CCW_2           = 10050;
constexpr int32_t L_EAR_CCW_1           = 10051;
constexpr int32_t L_EAR_NORMAL          = 10052;
constexpr int32_t L_EAR_CW_1            = 10053;
constexpr int32_t L_EAR_CW_2            = 10054;
constexpr int32_t R_EAR_CCW_2           = 10055;
constexpr int32_t R_EAR_CCW_1           = 10056;
constexpr int32_t R_EAR_NORMAL          = 10057;
constexpr int32_t R_EAR_CW_1            = 10058;
constexpr int32_t R_EAR_CW_2            = 10059;
constexpr int32_t EAR_ABNORMAL          = 10060; // 0x274c
constexpr int32_t RESTORE_FACTORY       = 10061; // 0x274d
constexpr int32_t RIGHT_POSE            = 11002; // 0x2afa
constexpr int32_t STOP_TOUCH            = 11004; // 0x2afc (1000 ms release after TOUCH)
constexpr int32_t BREAK_LEFT_EAR        = 11005; // 0x2afd
constexpr int32_t END_LINE              = 11010; // 0x2b02 (both USB & Dock unplug!)
constexpr int32_t PAT_HEAD              = 12004; // 0x2ee4 (double-tap)
constexpr int32_t STOP_PAT_HEAD         = 13004; // 0x32cc (1000 ms release after PAT_HEAD)
constexpr int32_t MINI_OBSTACLE         = 20000;
constexpr int32_t SUDDEN_OBSTACLE       = 20001;
constexpr int32_t EDGE_CLIFF            = 20008;
constexpr int32_t STUCK                 = 20012;
constexpr int32_t APP_BREAK_LINK        = 10001; // ControllerLanConfig / Calib exit -> Ground
constexpr int32_t VISUAL_CALIB_OK       = 10028; // 0x272c (libIMUCorrection.so write 0x37 (1,1))
constexpr int32_t SUCCESSFUL_GIVE_FIVE  = 31010; // 0x7922
constexpr int32_t VC_AROUSAL            = 40000; // 0x9c40 (KWS stage-2 pass)
constexpr int32_t DIRECTION_WRONG       = 91011; // 0x16383
constexpr int32_t NO_INTERACTION_IDLE   = 99995; // 0x1869b (35 min default)
constexpr int32_t MP4_FINISHED          = 99998; // 0x1869e
constexpr int32_t TXT_FINISHED          = 99999; // 0x1869f (param: uint64_le rsp_id)

// InnerEvents
constexpr int32_t INNER_COMM_POWEROFF    = 75;     // 0x4b (comm_id 99999 in Voice/Face/Ground)
constexpr int32_t INNER_POWERKEY_DOWN    = 76;     // 0x4c
constexpr int32_t INNER_POWERKEY_3S      = 77;     // 0x4d
constexpr int32_t INNER_POWERKEY_7S      = 78;     // 0x4e
constexpr int32_t INNER_LOW_BATT_OFF     = 80;     // 0x50 (<2% when NOT charging -> POWEROFF reason=2)
constexpr int32_t INNER_REBOOT_CHARGE    = 81;     // internal signal for <2% while charging -> "reboot charge"
constexpr int32_t INNER_LAN_EXIT_1       = 89;     // 0x59 (ControllerLanConfig -> Ground)
constexpr int32_t INNER_BATTERY_CHANGED  = 111;    // 0x6f
constexpr int32_t INNER_LAN_EXIT_2       = 113;    // 0x71 (ControllerLanConfig -> Ground)
constexpr int32_t INNER_LAN_TO_CHARGE    = 114;    // 0x72 (ControllerLanConfig -> ChargeFg)
constexpr int32_t INNER_LAN_TO_SLEEP     = 115;    // 0x73 (ControllerLanConfig -> Sleep)
constexpr int32_t INNER_TELEOP_OK        = 120;    // WRITE_CMD 84 param == 1
constexpr int32_t INNER_TELEOP_DIST      = 121;    // WRITE_CMD 85 param > 0 (2B LE int16)
constexpr int32_t INNER_TELEOP_FAIL      = 124;    // WRITE_CMD 84 param == 0
constexpr int32_t INNER_TEST_MODE        = 32000;  // switches to ModeId::TEST (100) with {1}
constexpr int32_t INNER_IMU_HW_ERROR     = 400033; // MCU 0x0033 -> ModeId::ERROR_MODE (93000) {7, 0}
constexpr int32_t INNER_WAKEUP_START     = 400108; // 0x61aec (TH1520 0x0220 -> immediate PlayTool preemption)
constexpr int32_t INNER_WAKEUP_CON       = 400110; // 0x61aee (4B float LE KWS score)
constexpr int32_t INNER_DELAYED_DOA      = 400111; // late 0x0221 DOA arriving <=150ms after 0x0222
constexpr int32_t INNER_FOLLOW_TIMER     = 400130; // 0x61b02 (alg 315, 1000ms repeating)
constexpr int32_t INNER_LASER_DETECT     = 400131; // 0x61b03 (LaserTrack state 1)
constexpr int32_t INNER_BULLFIGHT_DETECT = 400132; // 0x61b04 (FightMer state 1)
constexpr int32_t INNER_LASER_TIMER      = 400136; // 0x61b08 (LaserTrack 5s periodic)
constexpr int32_t INNER_TOUCH_TIMER      = 400137; // 0x61b09 (alg 317, 1000ms repeating)
constexpr int32_t INNER_WATCH_BALL_TIMER = 400139; // 0x61b0b (alg 318, 1000ms repeating)
constexpr int32_t INNER_IMU_CORR_540     = 400314; // 0x61bba (libIMUCorrection.so write 0x40 first==540)
constexpr int32_t INNER_IMU_CORR_180     = 400315; // 0x61bbb (libIMUCorrection.so write 0x40 first==180)
constexpr int32_t INNER_IMU_CORR_NO_DATA = 400316; // 0x61bbc (libIMUCorrection.so write 0x44 first==1.0)
constexpr int32_t INNER_EAR_HINT_TTS     = 411004; // 0x6457c (AlgRotateEar 320..327 TTS JSON)
constexpr int32_t INNER_EAR_HINT_PLAY    = 411005; // 0x6457d (AlgRotateEar 320..327 cached audio path)
constexpr int32_t INNER_EAR_HINT_STOP    = 411006; // 0x6457e (AlgRotateEar::stop)
constexpr int32_t INNER_HEAD_LOWEST_ON   = 411013; // 0x64585
constexpr int32_t INNER_HEAD_LOWEST_OFF  = 411014; // 0x64586
} // namespace EventCode

// 1. Exact match to TouchFlagFilter @ 0xeba160..0xeba970 (GPIO27 Active-LOW, 10 ms poll)
//    - 10004 (TOUCH): GPIO==0 continuously for >= 500 ms
//    - 11004 (STOP_TOUCH): after 10004, GPIO==1 continuously for >= 1000 ms
//    - 12004 (PAT_HEAD): 2 taps each lasting 1..299 ms, 2nd release 1..999 ms after 1st release
//    - 13004 (STOP_PAT_HEAD): after 12004, GPIO==1 for >= 1000 ms (each new tap resets timer)
class TouchFlagFilter {
public:
    void reset();
    // Feed raw GPIO27 (0=touched, 1=released) at monotonic timestamp now_ms; appends emitted events.
    void update(int gpio_val, int64_t now_ms, std::vector<SensorEvent>& out);
    // Advance timers without a new GPIO edge (call periodically e.g. every 10 ms).
    void tick(int64_t now_ms, std::vector<SensorEvent>& out);

    bool is_touch_confirmed() const { return confirmed_state_ == 0; }
    bool is_patting() const { return is_patting_; }

private:
    bool initialized_        = false;
    int confirmed_state_     = 1; // 1 = released, 0 = touched (confirmed)
    int raw_state_           = 1;
    bool state_timer_armed_  = false;
    int64_t state_change_ms_ = 0;

    bool has_press_          = false;
    int64_t press_start_ms_  = 0;
    int64_t first_tap_ms_    = 0;
    int tap_count_           = 0;
    bool is_patting_         = false;
    bool pat_timer_armed_    = false;
    int64_t pat_timer_due_ms_= 0;
};

// 2. Exact match to LightShakeEarFilter @ 0xebb810..0xebbd00
//    - 2 shakes (val == 1) within 1000 ms -> start_event_code (10018 / 10019)
//    - 2000 ms quiet while active -> stop_event_code (10024 / 10025)
class LightShakeEarFilter {
public:
    LightShakeEarFilter(int32_t start_code, int32_t stop_code)
        : start_code_(start_code), stop_code_(stop_code) {}

    void reset();
    void on_sample(int val, int64_t now_ms, std::vector<SensorEvent>& out);
    void tick(int64_t now_ms, std::vector<SensorEvent>& out);
    bool is_active() const { return state_ == State::Active; }

private:
    enum class State { Idle, WaitSecond, Active };
    int32_t start_code_;
    int32_t stop_code_;
    State state_       = State::Idle;
    int64_t deadline_  = 0;
};

// 3. Exact match to InputPowerKeyEvent @ 0xeb6270..0xeb6640
//    - Press (val != 0): Inner(76), arms 3000 ms -> Inner(77) & 7000 ms -> Inner(78)
//    - Release (val == 0): cancels timers, emits Response(10000, uint32_le(hold_secs))
class PowerKeyFilter {
public:
    void reset();
    void on_key_event(bool pressed, int64_t now_ms, std::vector<SensorEvent>& out);
    void tick(int64_t now_ms, std::vector<SensorEvent>& out);
    bool is_pressed() const { return pressed_; }

private:
    bool pressed_          = false;
    int64_t press_ms_      = 0;
    bool fired_3s_         = false;
    bool fired_7s_         = false;
};

// Linux /dev/input/event0 reader thread feeding PowerKeyFilter
class PowerKeyMonitor {
public:
    using EventCallback = std::function<void(const SensorEvent&)>;

    PowerKeyMonitor() = default;
    ~PowerKeyMonitor();

    bool start(EventCallback cb, const std::string& evdev_path = "/dev/input/event0");
    void stop();
    bool is_running() const { return running_.load(std::memory_order_acquire); }

private:
    void loop();

    std::string path_;
    EventCallback cb_;
    int fd_ = -1;
    std::atomic<bool> running_{false};
    std::thread thr_;
    PowerKeyFilter filter_;
};

// 4. Exact match to InputBatteryPowerEvent + InputBatteryChargingEvent + LowBatteryCfg
class BatteryChargerFilter {
public:
    struct Config {
        bool auto_recharge_enable = true;
        int recharge_priority     = 1;  // 1 = only when in mode 1 (Ground) or no_inter
        int recharge_battery      = 20; // default 20%
    };

    void reset() {
        current_mode_ = 1;
        cached_pct_ = -1;
        charge_type_ = -1;
    }
    void set_config(const Config& cfg) { cfg_ = cfg; }
    const Config& config() const { return cfg_; }
    void set_current_mode(int mode_id) { current_mode_ = mode_id; }

    void update_battery_raw(uint16_t raw_pct, std::vector<SensorEvent>& out);
    void update_charge_type(int charge_type, std::vector<SensorEvent>& out);

    int battery_pct() const { return cached_pct_; }
    int charge_type() const { return charge_type_; }
    bool is_charging() const { return charge_type_ != 0 && charge_type_ != -1; }

private:
    void evaluate_power_thresholds(int pct, std::vector<SensorEvent>& out);

    Config cfg_;
    int current_mode_ = 1;
    int cached_pct_   = -1;
    int charge_type_  = -1; // -1 = uninitialized, 0 = none, 1 = USB, 2 = dock
};

// 5. Exact match to msg::msg_process @ 0xfb1b10 (MCU 0x0031, 0x0038, 0x0039)
class McuEventDecoder {
public:
    McuEventDecoder();
    void reset();
    void decode_frame(const SpiFrame& frame, int64_t now_ms, std::vector<SensorEvent>& out);
    void tick(int64_t now_ms, std::vector<SensorEvent>& out);

    int last_up_down() const { return prev_up_down_; }

private:
    void decode_0031(const std::vector<uint8_t>& pl, int64_t now_ms, std::vector<SensorEvent>& out);
    void decode_0038(const std::vector<uint8_t>& pl, std::vector<SensorEvent>& out);

    bool has_0031_      = false;
    uint8_t prev_b0_    = 0;
    int prev_up_down_   = 0;
    uint8_t prev_b2_    = 0;
    uint8_t prev_b3_    = 0;
    uint8_t prev_b4_    = 0;
    uint8_t prev_b5_    = 0;
    uint8_t prev_b6_    = 0;
    uint8_t prev_b7_    = 0;
    int prev_b8_        = 0;

    bool has_0038_      = false;
    int8_t prev_l_cyc_  = 0;
    int8_t prev_r_cyc_  = 0;

    LightShakeEarFilter left_ear_filter_;
    LightShakeEarFilter right_ear_filter_;
};

} // namespace loona_hal
