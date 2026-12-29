#pragma once

#include <cstdint>
#include <mutex>
#include <string>

namespace loona_hal {

struct SysfsSnapshot {
    int battery_raw_pct        = -1; // cw2015_cur_percent (0..100)
    int battery_calibrated_pct = -1; // InputBatteryPowerEvent::converter
    int charge_status          = -1; // 0-0032/charge_status
    int charge_type            = -1; // 0-0032/charge_type
    int touch_gpio             = -1; // /sys/class/gpio/gpio27/value (active-low: 0=touched, 1=idle)
    int left_led_pwm           = -1; // 0..100
    int right_led_pwm          = -1; // 0..100
    double cpu_temp_c          = -1.0;
};

// Exact calibration formula from InputBatteryPowerEvent::converter @ 0xeb0360
uint8_t calibrate_battery_percent(uint16_t raw_pct);

// One-shot read/write sysfs peripherals on Loona X3M (zero iostream/heap overhead)
bool ensure_touch_gpio_exported();
int  read_touch_gpio(); // returns 0, 1, or -1 on error

bool set_ear_led_pwm(bool left, uint8_t brightness_0_to_100);
bool set_both_ear_leds(uint8_t left_0_to_100, uint8_t right_0_to_100);
int  read_ear_led_pwm(bool left);

bool set_lcd_backlight(uint8_t brightness_0_to_100);
bool set_panel_standby(bool standby); // /sys/devices/virtual/graphics/iar_cdev/iar_panel_standby
bool poweron_camera_sysfs();          // gpio51=0 + mipi_host0..3/param/stop_check_instart=1
bool poweroff_camera_sysfs();         // gpio51=1
bool set_cpu_governor(const char* governor); // /sys/devices/system/cpu/cpu0..3/cpufreq/scaling_governor
bool set_bpu_power(bool enable);             // /sys/devices/system/bpu/bpu{0,1}/power_enable
// Parse /proc/net/tcp(6) contents: true if any non-loopback peer is ESTABLISHED (01) or SYN_RECV (03) on `ports`
bool parse_proc_net_tcp_active(const char* content, const uint16_t* ports, size_t port_count);
bool has_active_remote_tcp_session(const uint16_t* ports, size_t port_count);
uint8_t read_calibrated_battery_percent();
SysfsSnapshot read_sysfs_snapshot();

// Persistent-FD ear LED writer for 100 Hz animation playback (single pwrite, zero open/close/alloc)
class SysfsLedController {
public:
    SysfsLedController() = default;
    ~SysfsLedController();

    SysfsLedController(const SysfsLedController&) = delete;
    SysfsLedController& operator=(const SysfsLedController&) = delete;

    bool open();
    void close();
    bool is_open() const;

    bool set_left(uint8_t brightness_0_to_100, bool force = false);
    bool set_right(uint8_t brightness_0_to_100, bool force = false);
    bool set_both(uint8_t left_0_to_100, uint8_t right_0_to_100, bool force = false);

private:
    mutable std::mutex mtx_;
    int left_fd_  = -1;
    int right_fd_ = -1;
    int last_l_   = -1;
    int last_r_   = -1;
};

// Persistent-FD sysfs integer reader (single pread, zero popen/fork/alloc!).
// Replaces stock MII_app's 10 Hz popen("cat .../charge_type") shell fork storm.
class SysfsIntReader {
public:
    SysfsIntReader() = default;
    ~SysfsIntReader();

    SysfsIntReader(const SysfsIntReader&) = delete;
    SysfsIntReader& operator=(const SysfsIntReader&) = delete;

    bool open(const char* path);
    void close();
    bool is_open() const { return fd_ >= 0; }
    bool read(int& out);

private:
    int fd_ = -1;
};

// Persistent-FD GPIO27 reader for low-jitter 10 ms touch polling (single pread, zero alloc)
class SysfsGpioReader {
public:
    SysfsGpioReader() = default;
    ~SysfsGpioReader();

    SysfsGpioReader(const SysfsGpioReader&) = delete;
    SysfsGpioReader& operator=(const SysfsGpioReader&) = delete;

    bool open();
    void close();
    bool is_open() const { return fd_ >= 0; }
    int  read(); // returns 0, 1, or -1 on error

private:
    int fd_ = -1;
};

// Stateful touch/petting classifier matching InputTouchKeyEvent + TouchFlagFilter @ 0xeba3d0/0xeba970
// Note: Loona head touch GPIO27 is ACTIVE-LOW (0 = touched, 1 = idle/released).
enum class TouchGesture {
    None,
    TouchStart,
    Tap,
    DoubleTap,
    Petting,
    TouchEnd,
};

class TouchDetector {
public:
    // Feed raw GPIO27 value (active-low: 0=touched, 1=released) with monotonic timestamp in ms.
    // Mirrors TouchFlagFilter::callback_filter (500 ms press confirm, 1000 ms petting release
    // debounce) and TouchFlagFilter::filte (<300 ms tap, <1000 ms double-tap).
    TouchGesture update(int gpio_val, int64_t now_ms);
    bool is_touched() const { return active_; }
    bool is_petting() const { return petting_active_; }

private:
    int last_val_           = -1;
    bool active_            = false;
    bool petting_active_    = false;
    bool release_pending_   = false;
    int64_t press_ms_       = 0;
    int64_t release_ms_     = 0;
    bool has_last_tap_      = false;
    int64_t last_tap_ms_    = 0;
};

} // namespace loona_hal
