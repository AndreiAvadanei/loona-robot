#include "loona_hal/sysfs_hw.hpp"

#include <cerrno>
#include <climits>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <unistd.h>

namespace loona_hal {

namespace {

constexpr const char* kPathBatteryRaw    = "/sys/class/i2c-dev/i2c-0/device/0-0062/cw2015_cur_percent";
constexpr const char* kPathBatteryRawAlt = "/sys/bus/i2c/devices/i2c-0/0-0062/cw2015_cur_percent";
constexpr const char* kPathChargeStatus  = "/sys/devices/platform/soc/a5009000.i2c/i2c-0/0-0032/charge_status";
constexpr const char* kPathChargeType    = "/sys/devices/platform/soc/a5009000.i2c/i2c-0/0-0032/charge_type";
constexpr const char* kPathTouchGpio     = "/sys/class/gpio/gpio27/value";
constexpr const char* kPathLeftLed       = "/sys/devices/platform/ear_led_pwm/left_led_pwm_attr";
constexpr const char* kPathRightLed      = "/sys/devices/platform/ear_led_pwm/right_led_pwm_attr";
constexpr const char* kPathBacklight     = "/sys/devices/virtual/graphics/iar_cdev/iar_backlight";
constexpr const char* kPathPanelStandby  = "/sys/devices/virtual/graphics/iar_cdev/iar_panel_standby";
constexpr const char* kPathCamGpioVal    = "/sys/class/gpio/gpio51/value";
constexpr const char* kPathCamGpioDir    = "/sys/class/gpio/gpio51/direction";
constexpr const char* kPathCpuTemp       = "/sys/class/thermal/thermal_zone0/temp";
constexpr const char* kPathCpuTempAlt    = "/sys/class/hwmon/hwmon0/temp1_input";

bool read_sysfs_int(const char* path, int& out) {
    int fd = ::open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return false;
    char buf[32];
    ssize_t n = -1;
    do {
        n = ::read(fd, buf, sizeof(buf) - 1);
    } while (n < 0 && errno == EINTR);
    ::close(fd);
    if (n <= 0) return false;
    buf[n] = '\0';
    errno = 0;
    char* end = nullptr;
    long v = std::strtol(buf, &end, 10);
    if (end == buf || errno == ERANGE || v < INT_MIN || v > INT_MAX) return false;
    out = static_cast<int>(v);
    return true;
}

bool write_sysfs_cstr(const char* path, const char* data, size_t len) {
    int fd = ::open(path, O_WRONLY | O_CLOEXEC);
    if (fd < 0) return false;
    ssize_t n = -1;
    do {
        n = ::write(fd, data, len);
    } while (n < 0 && errno == EINTR);
    ::close(fd);
    return n == static_cast<ssize_t>(len);
}

inline size_t format_u8_0_100(uint8_t v, char out[4]) {
    if (v >= 100) {
        out[0] = '1';
        out[1] = '0';
        out[2] = '0';
        return 3;
    }
    if (v >= 10) {
        out[0] = static_cast<char>('0' + (v / 10));
        out[1] = static_cast<char>('0' + (v % 10));
        return 2;
    }
    out[0] = static_cast<char>('0' + v);
    return 1;
}

bool pwrite_u8_fd(int fd, uint8_t v) {
    if (fd < 0) return false;
    char buf[4];
    const size_t len = format_u8_0_100(v, buf);
    ssize_t n = -1;
    do {
        n = ::pwrite(fd, buf, len, 0);
    } while (n < 0 && errno == EINTR);
    return n == static_cast<ssize_t>(len);
}

} // namespace

// Exact match to InputBatteryPowerEvent::converter @ 0xeb0360
uint8_t calibrate_battery_percent(uint16_t raw_pct) {
    if (raw_pct > 100) {
        return 100;
    }
    int v = static_cast<int>(static_cast<double>(raw_pct) * 1.11 - 10.12 + 0.5);
    if (v < 1) v = 1;
    if (v > 100) v = 100;
    return static_cast<uint8_t>(v);
}

bool ensure_touch_gpio_exported() {
    if (::access(kPathTouchGpio, R_OK) == 0) {
        return true;
    }
    write_sysfs_cstr("/sys/class/gpio/export", "27", 2);
    write_sysfs_cstr("/sys/class/gpio/gpio27/direction", "in", 2);
    return ::access(kPathTouchGpio, R_OK) == 0;
}

int read_touch_gpio() {
    int v = -1;
    if (!read_sysfs_int(kPathTouchGpio, v)) return -1;
    return v;
}

bool set_ear_led_pwm(bool left, uint8_t brightness_0_to_100) {
    if (brightness_0_to_100 > 100) brightness_0_to_100 = 100;
    char buf[4];
    const size_t len = format_u8_0_100(brightness_0_to_100, buf);
    return write_sysfs_cstr(left ? kPathLeftLed : kPathRightLed, buf, len);
}

bool set_both_ear_leds(uint8_t left_0_to_100, uint8_t right_0_to_100) {
    bool a = set_ear_led_pwm(true, left_0_to_100);
    bool b = set_ear_led_pwm(false, right_0_to_100);
    return a && b;
}

int read_ear_led_pwm(bool left) {
    int v = -1;
    if (!read_sysfs_int(left ? kPathLeftLed : kPathRightLed, v)) return -1;
    return v;
}

bool set_lcd_backlight(uint8_t brightness_0_to_100) {
    if (brightness_0_to_100 > 100) brightness_0_to_100 = 100;
    char buf[4];
    const size_t len = format_u8_0_100(brightness_0_to_100, buf);
    return write_sysfs_cstr(kPathBacklight, buf, len);
}

bool set_panel_standby(bool standby) {
    return write_sysfs_cstr(kPathPanelStandby, standby ? "1" : "0", 1);
}

bool poweron_camera_sysfs() {
    // Exact match to settings::poweron_camera @ 0xfd7f30:
    // gpio51=out, gpio51=0 (camera rail ON), mipi_host0..3/param/stop_check_instart=1
    if (::access(kPathCamGpioVal, W_OK) != 0) {
        write_sysfs_cstr("/sys/class/gpio/export", "51", 2);
    }
    write_sysfs_cstr(kPathCamGpioDir, "out", 3);
    const bool gpio_ok = write_sysfs_cstr(kPathCamGpioVal, "0", 1);
    write_sysfs_cstr("/sys/class/vps/mipi_host0/param/stop_check_instart", "1", 1);
    write_sysfs_cstr("/sys/class/vps/mipi_host1/param/stop_check_instart", "1", 1);
    write_sysfs_cstr("/sys/class/vps/mipi_host2/param/stop_check_instart", "1", 1);
    write_sysfs_cstr("/sys/class/vps/mipi_host3/param/stop_check_instart", "1", 1);
    return gpio_ok;
}

bool poweroff_camera_sysfs() {
    if (::access(kPathCamGpioVal, W_OK) != 0) {
        write_sysfs_cstr("/sys/class/gpio/export", "51", 2);
    }
    write_sysfs_cstr(kPathCamGpioDir, "out", 3);
    return write_sysfs_cstr(kPathCamGpioVal, "1", 1);
}

bool set_cpu_governor(const char* governor) {
    if (!governor || governor[0] == '\0') return false;
    const size_t len = std::strlen(governor);
    static constexpr const char* kCpuGovPaths[4] = {
        "/sys/devices/system/cpu/cpu0/cpufreq/scaling_governor",
        "/sys/devices/system/cpu/cpu1/cpufreq/scaling_governor",
        "/sys/devices/system/cpu/cpu2/cpufreq/scaling_governor",
        "/sys/devices/system/cpu/cpu3/cpufreq/scaling_governor",
    };
    bool any_ok = false;
    for (const char* p : kCpuGovPaths) {
        if (write_sysfs_cstr(p, governor, len)) any_ok = true;
    }
    return any_ok;
}

bool set_bpu_power(bool enable) {
    const char* val = enable ? "1" : "0";
    bool a = write_sysfs_cstr("/sys/devices/system/bpu/bpu0/power_enable", val, 1);
    bool b = write_sysfs_cstr("/sys/devices/system/bpu/bpu1/power_enable", val, 1);
    return a || b;
}

namespace {

bool is_loopback_proc_hex_ip(const char* ip_beg, size_t ip_len) {
    if (ip_len == 8) {
        // Linux /proc/net/tcp prints IPv4 in host byte order (little-endian on ARM64/x86_64):
        // 127.0.0.1 -> "0100007F", so 127.0.0.0/8 has its lowest byte (last two hex chars) == 0x7F.
        char tmp[9];
        std::memcpy(tmp, ip_beg, 8);
        tmp[8] = '\0';
        char* end = nullptr;
        unsigned long v = std::strtoul(tmp, &end, 16);
        if (end != tmp + 8) return false;
        return (v & 0xFFUL) == 0x7FUL;
    }
    if (ip_len == 32) {
        // IPv6 ::1 in little-endian 32-bit words -> 00000000000000000000000001000000
        // IPv4-mapped ::ffff:127.x.x.x -> 0000000000000000FFFF0000xxxxxx7F
        if (std::strncmp(ip_beg, "00000000000000000000000001000000", 32) == 0) return true;
        if (std::strncmp(ip_beg, "0000000000000000FFFF0000", 24) == 0 ||
            std::strncmp(ip_beg, "0000000000000000ffff0000", 24) == 0) {
            return is_loopback_proc_hex_ip(ip_beg + 24, 8);
        }
    }
    return false;
}

#ifdef __linux__
bool read_proc_file_small(const char* path, char* buf, size_t cap, size_t& out_len) {
    out_len = 0;
    int fd = ::open(path, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return false;
    while (out_len + 1 < cap) {
        ssize_t n = ::read(fd, buf + out_len, cap - 1 - out_len);
        if (n < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (n == 0) break;
        out_len += static_cast<size_t>(n);
    }
    ::close(fd);
    buf[out_len] = '\0';
    return out_len > 0;
}
#endif

} // namespace

bool parse_proc_net_tcp_active(const char* content, const uint16_t* ports, size_t port_count) {
    if (!content || !ports || port_count == 0) return false;
    const char* p = content;
    // Skip header line
    while (*p && *p != '\n') ++p;
    if (*p == '\n') ++p;

    while (*p) {
        const char* line_end = p;
        while (*line_end && *line_end != '\n') ++line_end;

        // Parse: "<sl>: <local_ip>:<local_port> <rem_ip>:<rem_port> <st> ..."
        const char* s = p;
        while (s < line_end && (*s == ' ' || *s == '\t')) ++s;
        while (s < line_end && *s != ' ' && *s != '\t') ++s; // skip sl:
        while (s < line_end && (*s == ' ' || *s == '\t')) ++s;
        const char* loc_beg = s;
        while (s < line_end && *s != ' ' && *s != '\t') ++s;
        const char* loc_end = s;
        while (s < line_end && (*s == ' ' || *s == '\t')) ++s;
        const char* rem_beg = s;
        while (s < line_end && *s != ' ' && *s != '\t') ++s;
        const char* rem_end = s;
        while (s < line_end && (*s == ' ' || *s == '\t')) ++s;
        const char* st_beg = s;
        while (s < line_end && *s != ' ' && *s != '\t') ++s;
        const char* st_end = s;

        if (st_end - st_beg == 2) {
            const bool is_estab = (st_beg[0] == '0' && (st_beg[1] == '1' || st_beg[1] == '3'));
            if (is_estab) {
                const char* loc_colon = static_cast<const char*>(
                    std::memchr(loc_beg, ':', static_cast<size_t>(loc_end - loc_beg)));
                const char* rem_colon = static_cast<const char*>(
                    std::memchr(rem_beg, ':', static_cast<size_t>(rem_end - rem_beg)));
                if (loc_colon && rem_colon && loc_end - (loc_colon + 1) <= 4) {
                    char pbuf[8];
                    const size_t plen = static_cast<size_t>(loc_end - (loc_colon + 1));
                    std::memcpy(pbuf, loc_colon + 1, plen);
                    pbuf[plen] = '\0';
                    char* pend = nullptr;
                    unsigned long lport = std::strtoul(pbuf, &pend, 16);
                    if (pend == pbuf + plen && lport <= 65535UL) {
                        bool port_match = false;
                        for (size_t i = 0; i < port_count; ++i) {
                            if (ports[i] == static_cast<uint16_t>(lport)) {
                                port_match = true;
                                break;
                            }
                        }
                        if (port_match) {
                            const size_t rem_ip_len = static_cast<size_t>(rem_colon - rem_beg);
                            if (!is_loopback_proc_hex_ip(rem_beg, rem_ip_len)) {
                                return true;
                            }
                        }
                    }
                }
            }
        }

        p = (*line_end == '\n') ? (line_end + 1) : line_end;
    }
    return false;
}

bool has_active_remote_tcp_session(const uint16_t* ports, size_t port_count) {
    if (!ports || port_count == 0) return false;
#ifdef __linux__
    char buf[32768];
    size_t len = 0;
    if (read_proc_file_small("/proc/net/tcp", buf, sizeof(buf), len) &&
        parse_proc_net_tcp_active(buf, ports, port_count)) {
        return true;
    }
    if (read_proc_file_small("/proc/net/tcp6", buf, sizeof(buf), len) &&
        parse_proc_net_tcp_active(buf, ports, port_count)) {
        return true;
    }
#endif
    return false;
}

uint8_t read_calibrated_battery_percent() {
    int raw = -1;
    if ((!read_sysfs_int(kPathBatteryRaw, raw) && !read_sysfs_int(kPathBatteryRawAlt, raw)) || raw < 0) {
        return 50;
    }
    if (raw > 100) return 100;
    return calibrate_battery_percent(static_cast<uint16_t>(raw));
}

SysfsSnapshot read_sysfs_snapshot() {
    SysfsSnapshot snap;
    if ((read_sysfs_int(kPathBatteryRaw, snap.battery_raw_pct) ||
         read_sysfs_int(kPathBatteryRawAlt, snap.battery_raw_pct)) &&
        snap.battery_raw_pct >= 0) {
        uint16_t clamped = snap.battery_raw_pct > 65535 ? 65535U
                                                        : static_cast<uint16_t>(snap.battery_raw_pct);
        snap.battery_calibrated_pct = static_cast<int>(calibrate_battery_percent(clamped));
    }
    read_sysfs_int(kPathChargeStatus, snap.charge_status);
    read_sysfs_int(kPathChargeType, snap.charge_type);
    snap.touch_gpio = read_touch_gpio();
    snap.left_led_pwm = read_ear_led_pwm(true);
    snap.right_led_pwm = read_ear_led_pwm(false);
    int temp_milli = -1;
    if (read_sysfs_int(kPathCpuTemp, temp_milli) || read_sysfs_int(kPathCpuTempAlt, temp_milli)) {
        snap.cpu_temp_c = static_cast<double>(temp_milli) / 1000.0;
    }
    return snap;
}

SysfsLedController::~SysfsLedController() {
    close();
}

bool SysfsLedController::open() {
    std::lock_guard<std::mutex> lk(mtx_);
    if (left_fd_ >= 0) { ::close(left_fd_); left_fd_ = -1; }
    if (right_fd_ >= 0) { ::close(right_fd_); right_fd_ = -1; }
    left_fd_ = ::open(kPathLeftLed, O_WRONLY | O_CLOEXEC);
    right_fd_ = ::open(kPathRightLed, O_WRONLY | O_CLOEXEC);
    last_l_ = -1;
    last_r_ = -1;
    return left_fd_ >= 0 || right_fd_ >= 0;
}

void SysfsLedController::close() {
    std::lock_guard<std::mutex> lk(mtx_);
    if (left_fd_ >= 0) {
        ::close(left_fd_);
        left_fd_ = -1;
    }
    if (right_fd_ >= 0) {
        ::close(right_fd_);
        right_fd_ = -1;
    }
    last_l_ = -1;
    last_r_ = -1;
}

bool SysfsLedController::is_open() const {
    std::lock_guard<std::mutex> lk(mtx_);
    return left_fd_ >= 0 || right_fd_ >= 0;
}

bool SysfsLedController::set_left(uint8_t brightness_0_to_100, bool force) {
    if (brightness_0_to_100 > 100) brightness_0_to_100 = 100;
    std::lock_guard<std::mutex> lk(mtx_);
    if (!force && static_cast<int>(brightness_0_to_100) == last_l_) return true;
    if (pwrite_u8_fd(left_fd_, brightness_0_to_100)) {
        last_l_ = brightness_0_to_100;
        return true;
    }
    return false;
}

bool SysfsLedController::set_right(uint8_t brightness_0_to_100, bool force) {
    if (brightness_0_to_100 > 100) brightness_0_to_100 = 100;
    std::lock_guard<std::mutex> lk(mtx_);
    if (!force && static_cast<int>(brightness_0_to_100) == last_r_) return true;
    if (pwrite_u8_fd(right_fd_, brightness_0_to_100)) {
        last_r_ = brightness_0_to_100;
        return true;
    }
    return false;
}

bool SysfsLedController::set_both(uint8_t left_0_to_100, uint8_t right_0_to_100, bool force) {
    bool a = set_left(left_0_to_100, force);
    bool b = set_right(right_0_to_100, force);
    return a && b;
}

SysfsIntReader::~SysfsIntReader() {
    close();
}

bool SysfsIntReader::open(const char* path) {
    close();
    if (!path) return false;
    fd_ = ::open(path, O_RDONLY | O_CLOEXEC);
    return fd_ >= 0;
}

void SysfsIntReader::close() {
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

bool SysfsIntReader::read(int& out) {
    if (fd_ < 0) return false;
    char buf[32];
    ssize_t n = -1;
    do {
        n = ::pread(fd_, buf, sizeof(buf) - 1, 0);
    } while (n < 0 && errno == EINTR);
    if (n <= 0) return false;
    buf[n] = '\0';
    errno = 0;
    char* end = nullptr;
    long v = std::strtol(buf, &end, 10);
    if (end == buf || errno == ERANGE || v < INT_MIN || v > INT_MAX) return false;
    out = static_cast<int>(v);
    return true;
}

SysfsGpioReader::~SysfsGpioReader() {
    close();
}

bool SysfsGpioReader::open() {
    close();
    ensure_touch_gpio_exported();
    fd_ = ::open(kPathTouchGpio, O_RDONLY | O_CLOEXEC);
    return fd_ >= 0;
}

void SysfsGpioReader::close() {
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

int SysfsGpioReader::read() {
    if (fd_ < 0) return -1;
    char ch = 0;
    ssize_t n = -1;
    do {
        n = ::pread(fd_, &ch, 1, 0);
    } while (n < 0 && errno == EINTR);
    if (n != 1) return -1;
    if (ch == '0') return 0;
    if (ch == '1') return 1;
    return -1;
}

// Verified from TouchFlagFilter::callback_filter (0xeba3d0) + TouchFlagFilter::filte (0xeba970)
// + InputFileListern::thread_entry (0xeb5030): gpio27 is ACTIVE-LOW (0 = touched, 1 = idle).
//   - Held 0 continuously >= 500 ms -> Petting (ResponseEvent 0x2714)
//   - While petting is active, brief lift-offs (<1000 ms between strokes) keep petting active;
//     sustained 1 for >= 1000 ms emits TouchEnd (ResponseEvent 0x2afc)
//   - Released 0->1 within < 300 ms -> Tap (2nd tap within 1000 ms -> DoubleTap, 0x2ee4)
TouchGesture TouchDetector::update(int gpio_val, int64_t now_ms) {
    if (gpio_val != 0 && gpio_val != 1) return TouchGesture::None;
    const bool touched = (gpio_val == 0);
    if (last_val_ < 0) {
        last_val_ = gpio_val;
        active_ = touched;
        if (active_) press_ms_ = now_ms;
        return TouchGesture::None;
    }

    const bool was_touched = (last_val_ == 0);
    TouchGesture g = TouchGesture::None;

    if (petting_active_) {
        if (touched) {
            // Hand returned within < 1000 ms debounce window: continuous petting
            active_ = true;
            release_pending_ = false;
        } else {
            active_ = false;
            if (!release_pending_) {
                release_pending_ = true;
                release_ms_ = now_ms;
            } else if ((now_ms - release_ms_) >= 1000) {
                petting_active_ = false;
                release_pending_ = false;
                has_last_tap_ = false;
                g = TouchGesture::TouchEnd;
            }
        }
    } else if (touched && !was_touched) {
        active_ = true;
        press_ms_ = now_ms;
        g = TouchGesture::TouchStart;
    } else if (touched && active_) {
        const int64_t held_ms = now_ms - press_ms_;
        if (held_ms >= 500) {
            petting_active_ = true;
            release_pending_ = false;
            g = TouchGesture::Petting;
        }
    } else if (!touched && was_touched) {
        active_ = false;
        const int64_t held_ms = now_ms - press_ms_;
        if (held_ms >= 500) {
            // Edge case: polling interval jumped past 500 ms before release
            has_last_tap_ = false;
            g = TouchGesture::TouchEnd;
        } else if (held_ms >= 1 && held_ms < 300) {
            const int64_t since_tap = now_ms - last_tap_ms_;
            if (has_last_tap_ && since_tap >= 1 && since_tap < 1000) {
                has_last_tap_ = false;
                g = TouchGesture::DoubleTap;
            } else {
                has_last_tap_ = true;
                last_tap_ms_ = now_ms;
                g = TouchGesture::Tap;
            }
        } else {
            // 300..499 ms release: neither light tap (<300ms) nor sustained petting (>=500ms)
            has_last_tap_ = false;
            g = TouchGesture::TouchEnd;
        }
    }

    last_val_ = gpio_val;
    return g;
}

} // namespace loona_hal
