#include "loona_hal/th1520_client.hpp"
#include "loona_hal/rotating_logger.hpp"

#include <array>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <termios.h>
#include <unistd.h>

namespace loona_hal {

namespace {

constexpr std::array<uint32_t, 256> make_ieee_crc32_table() {
    std::array<uint32_t, 256> t{};
    for (uint32_t i = 0; i < 256; ++i) {
        uint32_t c = i;
        for (int b = 0; b < 8; ++b) {
            c = (c & 1U) ? ((c >> 1) ^ 0xEDB88320U) : (c >> 1);
        }
        t[i] = c;
    }
    return t;
}

constexpr std::array<uint32_t, 256> kIeeeCrc32Table = make_ieee_crc32_table();

bool baud_to_speed_t(int baud, speed_t& out) {
    switch (baud) {
        case 9600:   out = B9600;   return true;
        case 19200:  out = B19200;  return true;
        case 38400:  out = B38400;  return true;
        case 57600:  out = B57600;  return true;
        case 115200: out = B115200; return true;
        case 230400: out = B230400; return true;
#ifdef B460800
        case 460800: out = B460800; return true;
#endif
#ifdef B921600
        case 921600: out = B921600; return true;
#endif
        default:     return false;
    }
}

} // namespace

// Exact match to th1520::crc32 @ 0x1092360
uint32_t th1520_crc32(const uint8_t* data, size_t len) {
    if (!data || len == 0) {
        return 0;
    }
    uint32_t acc = 0xFFFFFFFFU;
    for (size_t i = 0; i < len; ++i) {
        acc = kIeeeCrc32Table[static_cast<uint8_t>(data[i] ^ static_cast<uint8_t>(acc))] ^ (acc >> 8);
    }
    // Verified custom finalizer: abs((int32_t)(~acc)) == ((int32_t)acc < 0) ? ~acc : (acc + 1)
    if (static_cast<int32_t>(acc) < 0) {
        return ~acc;
    }
    return acc + 1U;
}

std::vector<uint8_t> th1520_build_frame(uint16_t cmd,
                                        uint16_t flags,
                                        const std::vector<uint8_t>& payload,
                                        bool include_crc) {
    if (payload.size() > 65535U) {
        return {};
    }
    std::vector<uint8_t> out;
    out.reserve(14 + payload.size());
    // Live TH1520 silicon (1.1.26.MII.th1520): TX uses "IMIZ" (crc=0), RX uses "ZIMI" (crc32).
    if (include_crc) {
        out.push_back('Z');
        out.push_back('I');
        out.push_back('M');
        out.push_back('I');
    } else {
        out.push_back('I');
        out.push_back('M');
        out.push_back('I');
        out.push_back('Z');
    }
    out.push_back(static_cast<uint8_t>(cmd & 0xFF));
    out.push_back(static_cast<uint8_t>((cmd >> 8) & 0xFF));
    out.push_back(static_cast<uint8_t>(flags & 0xFF));
    out.push_back(static_cast<uint8_t>((flags >> 8) & 0xFF));
    const uint16_t plen = static_cast<uint16_t>(payload.size());
    out.push_back(static_cast<uint8_t>(plen & 0xFF));
    out.push_back(static_cast<uint8_t>((plen >> 8) & 0xFF));
    const uint32_t crc = include_crc ? th1520_crc32(out.data(), 10) : 0U;
    out.push_back(static_cast<uint8_t>(crc & 0xFF));
    out.push_back(static_cast<uint8_t>((crc >> 8) & 0xFF));
    out.push_back(static_cast<uint8_t>((crc >> 16) & 0xFF));
    out.push_back(static_cast<uint8_t>((crc >> 24) & 0xFF));
    out.insert(out.end(), payload.begin(), payload.end());
    return out;
}

bool th1520_try_parse_frame(std::vector<uint8_t>& rx_buf, Th1520Frame& out) {
    size_t pos = 0;
    const size_t n = rx_buf.size();
    while (pos + 14 <= n) {
        if (rx_buf[pos] != 'Z') {
            const void* found = std::memchr(rx_buf.data() + pos, 'Z', n - pos);
            if (!found) {
                rx_buf.clear();
                return false;
            }
            pos = static_cast<size_t>(static_cast<const uint8_t*>(found) - rx_buf.data());
            if (pos + 14 > n) break;
        }

        const uint8_t* hdr = rx_buf.data() + pos;
        if (hdr[1] != 'I' || hdr[2] != 'M' || hdr[3] != 'I') {
            ++pos;
            continue;
        }
        const uint32_t expect_crc = th1520_crc32(hdr, 10);
        const uint32_t wire_crc = static_cast<uint32_t>(hdr[10]) |
                                  (static_cast<uint32_t>(hdr[11]) << 8) |
                                  (static_cast<uint32_t>(hdr[12]) << 16) |
                                  (static_cast<uint32_t>(hdr[13]) << 24);
        if (wire_crc != expect_crc) {
            ++pos;
            continue;
        }

        const uint16_t cmd = static_cast<uint16_t>(
            static_cast<uint32_t>(hdr[4]) | (static_cast<uint32_t>(hdr[5]) << 8));
        const uint16_t flags = static_cast<uint16_t>(
            static_cast<uint32_t>(hdr[6]) | (static_cast<uint32_t>(hdr[7]) << 8));
        const uint16_t plen = static_cast<uint16_t>(
            static_cast<uint32_t>(hdr[8]) | (static_cast<uint32_t>(hdr[9]) << 8));
        if (plen > 2048U) {
            ++pos;
            continue;
        }
        if (pos + 14U + plen > n) {
            if (pos > 0) {
                rx_buf.erase(rx_buf.begin(), rx_buf.begin() + static_cast<ptrdiff_t>(pos));
            }
            return false;
        }

        out.cmd = cmd;
        out.flags = flags;
        out.payload.assign(hdr + 14, hdr + 14 + plen);
        rx_buf.erase(rx_buf.begin(), rx_buf.begin() + static_cast<ptrdiff_t>(pos + 14U + plen));
        return true;
    }

    if (pos > 0) {
        rx_buf.erase(rx_buf.begin(), rx_buf.begin() + static_cast<ptrdiff_t>(pos));
    }
    return false;
}

// Exact match to DOA orient helper @ 0xf27b44..0xf27b64:
// raw 0..359 -> subtract 45 deg offset, wrap >180 via raw - 405 into (-180, +180]
int16_t th1520_doa_raw_to_body_deg(uint16_t raw_angle_0_359) {
    const int raw = static_cast<int>(raw_angle_0_359 % 360U);
    int angle = raw - 45;
    if (angle > 180) {
        angle = raw - 405;
    }
    return static_cast<int16_t>(angle);
}

// Exact match to ControllerRoleBase::process_INNER_WAKEUP_CON @ 0xc79810
bool th1520_kws_passes_threshold(float score, double rsp_wake_up_threshold) {
    if (!std::isfinite(score) || score < 0.0f) return false;
    if (!std::isfinite(rsp_wake_up_threshold)) return false;
    if (rsp_wake_up_threshold <= 0.0) return true;
    const double s_scaled = (static_cast<double>(score) + 5e-5) * 10000.0;
    const double t_scaled = (rsp_wake_up_threshold + 5e-5) * 10000.0;
    if (s_scaled >= 4294967295.0) return t_scaled <= 4294967295.0;
    if (t_scaled >= 4294967295.0) return false;
    const uint32_t s_i = static_cast<uint32_t>(s_scaled);
    const uint32_t t_i = static_cast<uint32_t>(t_scaled);
    return s_i >= t_i;
}

std::vector<Th1520WakePhrase> th1520_ro4_wake_phrases() {
    return {
        {"hh ah l ow l uw n ah",  0.00f, 1}, // "Hello Loona" (EN schwa)
        {"hh eh l ow l uw n ah",  0.00f, 1}, // "Hello Loona" (RO/EU clear 'e')
        {"hh ey l uw n ah",      -0.05f, 1}, // "Hey Loona" / "Hei Loona"
        {"b uw n ah l uw n ah",  -0.05f, 1}, // "Bună Loona" (RO)
    };
}

std::vector<Th1520WakePhrase> th1520_default_wake_phrases() {
    return {
        {"hh ah l ow l uw n ah",   0.00f, 1}, // "Hello Loona" (EN schwa)
        {"hh eh l ow l uw n ah",   0.00f, 1}, // "Hello Loona" (RO/EU clear 'e')
        {"hh ey l uw n ah",       -0.05f, 1}, // "Hey Loona" / "Hei Loona"
        {"b uw n ah l uw n ah",   -0.05f, 1}, // "Bună Loona" (RO schwa final)
        {"b uw n ah l uw n aa",   -0.05f, 1}, // "Bună Luna" (RO crisp open final 'a')
        {"b uw n aa l uw n aa",   -0.05f, 1}, // "Buna Luna" (RO open 'a' casual)
        {"b uh n ah l uw n aa",   -0.05f, 1}, // "Bună Luna" (RO short 'u' + open 'a')
        {"s aa l uw t l uw n ah", -0.05f, 1}, // "Salut Loona" (RO)
        {"s aa l uw t l uw n aa", -0.05f, 1}, // "Salut Luna" (RO crisp open final 'a')
    };
}

std::vector<uint8_t> th1520_build_work_param_payload(float thresh,
                                                     const std::string& words,
                                                     int major) {
    char buf[256];
    int n = std::snprintf(buf, sizeof(buf), "words=%s;thresh=%f;major=%d;\n",
                          words.c_str(), static_cast<double>(thresh), major);
    if (n <= 0) return {};
    const size_t len = static_cast<size_t>(std::min<int>(n, static_cast<int>(sizeof(buf) - 1)));
    return std::vector<uint8_t>(reinterpret_cast<const uint8_t*>(buf),
                                reinterpret_cast<const uint8_t*>(buf) + len);
}

std::vector<uint8_t> th1520_build_multi_work_param_payload(
    float base_thresh,
    const std::vector<Th1520WakePhrase>& phrases) {
    std::string words_s;
    std::string thresh_s;
    std::string major_s;
    size_t count = 0;
    for (const auto& p : phrases) {
        if (p.phonemes.empty()) continue;
        if (count > 0) {
            words_s.push_back(',');
            thresh_s.push_back(',');
            major_s.push_back(',');
        }
        words_s += p.phonemes;
        float t = base_thresh + p.thresh_offset;
        if (!std::isfinite(t)) t = kTh1520ThreshFullspeed;
        t = std::max(0.35f, std::min(0.98f, t));
        char tbuf[32];
        std::snprintf(tbuf, sizeof(tbuf), "%.3f", static_cast<double>(t));
        thresh_s += tbuf;
        major_s += std::to_string(p.major);
        ++count;
    }
    if (count == 0) {
        return th1520_build_work_param_payload(base_thresh);
    }
    std::string full = "words=" + words_s + ";thresh=" + thresh_s + ";major=" + major_s + ";\n";
    // Guard against TH1520's 512-byte g_scMajorWkpEnv slot in .data
    if (full.size() > 480U) {
        return th1520_build_work_param_payload(base_thresh);
    }
    return std::vector<uint8_t>(reinterpret_cast<const uint8_t*>(full.data()),
                                reinterpret_cast<const uint8_t*>(full.data()) + full.size());
}

Th1520Client::~Th1520Client() {
    close();
}

bool Th1520Client::open(const std::string& uart_dev, int baud) {
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    close_locked();
    std::lock_guard<std::mutex> clk(cmd_mtx_);
    std::lock_guard<std::mutex> tlk(tx_mtx_);
    int new_fd = ::open(uart_dev.c_str(), O_RDWR | O_NOCTTY | O_NONBLOCK | O_CLOEXEC);
    if (new_fd < 0) {
        return false;
    }

    struct termios tio {};
    if (tcgetattr(new_fd, &tio) != 0) {
        ::close(new_fd);
        return false;
    }
    cfmakeraw(&tio);
    tio.c_iflag &= ~static_cast<tcflag_t>(IXOFF | IXANY);
    speed_t spd = B115200;
    if (!baud_to_speed_t(baud, spd)) {
        ::close(new_fd);
        return false;
    }
    cfsetispeed(&tio, spd);
    cfsetospeed(&tio, spd);
    tio.c_cflag |= (CLOCAL | CREAD);
    tio.c_cflag &= ~static_cast<tcflag_t>(PARENB | CSTOPB | CRTSCTS);
    tio.c_cflag = (tio.c_cflag & ~static_cast<tcflag_t>(CSIZE)) | CS8;
    tio.c_cc[VMIN] = 0;
    tio.c_cc[VTIME] = 0;

    if (tcsetattr(new_fd, TCSANOW, &tio) != 0) {
        ::close(new_fd);
        return false;
    }
    struct termios verify {};
    if (tcgetattr(new_fd, &verify) != 0 || cfgetispeed(&verify) != spd || cfgetospeed(&verify) != spd) {
        ::close(new_fd);
        return false;
    }
    tcflush(new_fd, TCIOFLUSH);
    rx_buf_.clear();
    rx_buf_.reserve(512);
    fd_.store(new_fd, std::memory_order_release);
    return true;
}

void Th1520Client::close() {
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    close_locked();
}

void Th1520Client::close_locked() {
    stop_async_rx_locked();
    std::lock_guard<std::mutex> clk(cmd_mtx_);
    std::lock_guard<std::mutex> tlk(tx_mtx_);
    int old_fd = fd_.exchange(-1, std::memory_order_acq_rel);
    if (old_fd >= 0) {
        ::close(old_fd);
    }
    rx_buf_.clear();
    {
        std::lock_guard<std::mutex> vlk(voa_mtx_);
        voa_ready_ = false;
        voa_raw_deg_ = 0;
    }
}

bool Th1520Client::start_async_rx(KwsCallback on_kws,
                                  DoaCallback on_doa,
                                  SoundEventCallback on_sound,
                                  WakeStartCallback on_wake_start) {
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    stop_async_rx_locked();
    std::lock_guard<std::mutex> clk(cmd_mtx_);
    std::lock_guard<std::mutex> tlk(tx_mtx_);
    if (fd_.load(std::memory_order_acquire) < 0) return false;
    {
        std::lock_guard<std::mutex> lk(cb_mtx_);
        on_kws_ = std::move(on_kws);
        on_doa_ = std::move(on_doa);
        on_sound_ = std::move(on_sound);
        on_wake_start_ = std::move(on_wake_start);
    }
    rx_running_.store(true, std::memory_order_release);
    rx_thread_alive_.store(true, std::memory_order_release);
    try {
        rx_thread_ = std::thread(&Th1520Client::rx_loop, this);
    } catch (...) {
        rx_thread_alive_.store(false, std::memory_order_release);
        rx_running_.store(false, std::memory_order_release);
        return false;
    }
    return true;
}

void Th1520Client::stop_async_rx() {
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    stop_async_rx_locked();
}

void Th1520Client::stop_async_rx_locked() {
    rx_running_.exchange(false, std::memory_order_acq_rel);
    // Always wake waiters BEFORE joining rx_thread_ (prevents 50 ms shutdown stall + lost voa wakeup)
    {
        std::lock_guard<std::mutex> vlk(voa_mtx_);
    }
    voa_cv_.notify_all();
    {
        std::lock_guard<std::mutex> lk(wait_mtx_);
        for (auto& kv : waiting_) {
            std::lock_guard<std::mutex> rlk(kv.second->mtx);
            kv.second->cv.notify_all();
        }
        waiting_.clear();
    }
    if (rx_thread_.joinable() && rx_thread_.get_id() != std::this_thread::get_id()) {
        rx_thread_.join();
        rx_thread_alive_.store(false, std::memory_order_release);
    }
}

bool Th1520Client::wait_voa(uint16_t& out_raw_deg, int timeout_ms) {
    std::unique_lock<std::mutex> lk(voa_mtx_);
    if (!voa_cv_.wait_for(lk, std::chrono::milliseconds(timeout_ms),
                          [this]() { return voa_ready_ || !rx_running_.load(std::memory_order_acquire); })) {
        return false;
    }
    if (!voa_ready_) return false;
    out_raw_deg = voa_raw_deg_;
    voa_ready_ = false;
    return true;
}

void Th1520Client::process_unsolicited_frame(const Th1520Frame& f) {
    dispatch_rx_frame(f);
}

void Th1520Client::dispatch_rx_frame(const Th1520Frame& f) {
    // Unsolicited DSP events (exact match to th1520::process_rsp @ 0x1097440)
    if (f.cmd == static_cast<uint16_t>(Th1520Cmd::UnsolWakeup)) {
        // 0x0220: clear VOA so the imminent 0x0221 DOA is fresh, and notify INNER_WAKEUP_START (400108)
        {
            std::lock_guard<std::mutex> lk(voa_mtx_);
            voa_ready_ = false;
        }
        WakeStartCallback cb;
        {
            std::lock_guard<std::mutex> lk(cb_mtx_);
            cb = on_wake_start_;
        }
        if (cb) {
            try { cb(); } catch (...) {}
        }
        return;
    }
    if (f.cmd == static_cast<uint16_t>(Th1520Cmd::UnsolDoa)) {
        if (f.payload.size() >= 2) {
            const uint16_t raw = static_cast<uint16_t>(
                static_cast<uint32_t>(f.payload[0]) | (static_cast<uint32_t>(f.payload[1]) << 8));
            {
                std::lock_guard<std::mutex> lk(voa_mtx_);
                voa_raw_deg_ = raw;
                voa_ready_ = true;
            }
            voa_cv_.notify_all();
            DoaCallback cb;
            {
                std::lock_guard<std::mutex> lk(cb_mtx_);
                cb = on_doa_;
            }
            if (cb) {
                try { cb(raw, th1520_doa_raw_to_body_deg(raw)); } catch (...) {}
            }
        }
        return;
    }
    if (f.cmd == static_cast<uint16_t>(Th1520Cmd::UnsolKwsScore)) {
        if (f.payload.size() >= 4) {
            float score = 0.0f;
            std::memcpy(&score, f.payload.data(), sizeof(score));
            Th1520KwsEvent ev;
            ev.confidence = score;
            {
                std::lock_guard<std::mutex> lk(voa_mtx_);
                if (voa_ready_) {
                    ev.has_doa = true;
                    ev.doa_raw_deg = voa_raw_deg_;
                    ev.doa_body_deg = th1520_doa_raw_to_body_deg(voa_raw_deg_);
                    voa_ready_ = false;
                }
            }
            KwsCallback cb;
            {
                std::lock_guard<std::mutex> lk(cb_mtx_);
                cb = on_kws_;
            }
            if (cb) {
                try { cb(ev); } catch (...) {}
            }
        }
        return;
    }

    // Unsolicited 6-mic factory-test PCM buffer completion events (th1520::process_rsp @ 0x1097440):
    // 0x0393 -> 310043, 0x0394 -> 310044, 0x0395 -> 310045, 0x0396 -> 310042 (ControllerFactoryTest)
    if (f.cmd >= static_cast<uint16_t>(Th1520Cmd::UnsolFactoryStep1) &&
        f.cmd <= static_cast<uint16_t>(Th1520Cmd::UnsolFactoryStep4)) {
        int32_t ev_code = 0;
        if (f.cmd == 0x0393) ev_code = 310043;
        else if (f.cmd == 0x0394) ev_code = 310044;
        else if (f.cmd == 0x0395) ev_code = 310045;
        else if (f.cmd == 0x0396) ev_code = 310042;
        SoundEventCallback cb;
        {
            std::lock_guard<std::mutex> lk(cb_mtx_);
            cb = on_sound_;
        }
        if (cb && ev_code != 0) {
            try { cb(ev_code); } catch (...) {}
        }
        return;
    }

    // Synchronous command response wakeup
    std::shared_ptr<PendingRsp> pending;
    {
        std::lock_guard<std::mutex> lk(wait_mtx_);
        auto it = waiting_.find(f.cmd);
        if (it != waiting_.end()) {
            pending = it->second;
            waiting_.erase(it);
        }
    }
    if (pending) {
        {
            std::lock_guard<std::mutex> rlk(pending->mtx);
            pending->frame = f;
            pending->ready = true;
        }
        pending->cv.notify_one();
    }
}

void Th1520Client::rx_loop() {
    uint8_t tmp[256];
    Th1520Frame f;
    const int local_fd = fd_.load(std::memory_order_acquire);
    while (local_fd >= 0 && rx_running_.load(std::memory_order_acquire)) {
        struct pollfd pfd { local_fd, POLLIN, 0 };
        int pr = ::poll(&pfd, 1, 50);
        if (pr < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (pr == 0) continue;
        if (pfd.revents & POLLIN) {
            ssize_t n = ::read(local_fd, tmp, sizeof(tmp));
            if (n > 0) {
                if (rx_buf_.size() + static_cast<size_t>(n) > 4096) {
                    rx_buf_.clear();
                }
                rx_buf_.insert(rx_buf_.end(), tmp, tmp + n);
                while (th1520_try_parse_frame(rx_buf_, f)) {
                    dispatch_rx_frame(f);
                }
            } else if (n == 0) {
                LOONA_LOGW("hald.th1520", "UART rx_loop encountered EOF; exiting async RX");
                break;
            } else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
                LOONA_LOGE("hald.th1520", "UART rx_loop read error errno=%d (%s)", errno, std::strerror(errno));
                break;
            }
        } else if (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) {
            LOONA_LOGW("hald.th1520", "UART rx_loop poll revents=0x%x; exiting async RX", pfd.revents);
            break;
        }
    }
    // Always clear rx_running_ and wake blocked RPC/VOA callers if rx_loop exits on error/EOF
    rx_running_.store(false, std::memory_order_release);
    {
        std::lock_guard<std::mutex> vlk(voa_mtx_);
    }
    voa_cv_.notify_all();
    {
        std::lock_guard<std::mutex> lk(wait_mtx_);
        for (auto& kv : waiting_) {
            std::lock_guard<std::mutex> rlk(kv.second->mtx);
            kv.second->cv.notify_all();
        }
        waiting_.clear();
    }
    // Clear rx_thread_alive_ LAST after all rx_buf_/local_fd accesses have permanently ceased
    rx_thread_alive_.store(false, std::memory_order_release);
}

bool Th1520Client::write_all(const uint8_t* data, size_t len, int timeout_ms) {
    const int local_fd = fd_.load(std::memory_order_acquire);
    if (local_fd < 0) return false;
    if (timeout_ms < 1) timeout_ms = 1;
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    size_t sent = 0;
    while (sent < len) {
        ssize_t n = ::write(local_fd, data + sent, len - sent);
        if (n > 0) {
            sent += static_cast<size_t>(n);
            continue;
        }
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
            auto rem = std::chrono::duration_cast<std::chrono::milliseconds>(
                           deadline - std::chrono::steady_clock::now())
                           .count();
            if (rem <= 0) return false;
            struct pollfd pfd { local_fd, POLLOUT, 0 };
            int pr = ::poll(&pfd, 1, static_cast<int>(rem));
            if (pr < 0 && errno == EINTR) continue;
            if (pr <= 0 || (pfd.revents & (POLLERR | POLLHUP | POLLNVAL))) return false;
            continue;
        }
        return false;
    }
    return true;
}

bool Th1520Client::send_and_wait(uint16_t cmd,
                                 uint16_t flags,
                                 const std::vector<uint8_t>& payload,
                                 Th1520Frame& rsp,
                                 int timeout_ms) {
    if (timeout_ms < 1) timeout_ms = 1;
    auto frame = th1520_build_frame(cmd, flags, payload, /*include_crc=*/false);
    if (frame.empty()) return false;

    const uint16_t expected_rsp = static_cast<uint16_t>(cmd + 0x0100);

    // Serialize all RPCs & lifecycle transitions under cmd_mtx_ (eliminates rx_buf_/fd_ races!)
    std::lock_guard<std::mutex> clk(cmd_mtx_);
    if (fd_.load(std::memory_order_acquire) < 0) return false;

    // Async-RX mode: register waiter BEFORE writing
    if (rx_running_.load(std::memory_order_acquire)) {
        auto pending = std::make_shared<PendingRsp>();
        {
            std::lock_guard<std::mutex> lk(wait_mtx_);
            if (!rx_running_.load(std::memory_order_acquire) ||
                fd_.load(std::memory_order_acquire) < 0) {
                return false;
            }
            waiting_[expected_rsp] = pending;
        }
        bool wrote = false;
        {
            std::lock_guard<std::mutex> tlk(tx_mtx_);
            if (fd_.load(std::memory_order_acquire) >= 0) {
                wrote = write_all(frame.data(), frame.size(), timeout_ms);
            }
        }
        if (!wrote) {
            std::lock_guard<std::mutex> lk(wait_mtx_);
            waiting_.erase(expected_rsp);
            return false;
        }
        bool got_rsp = false;
        {
            // Scope pending->mtx so it is ALWAYS released before acquiring wait_mtx_ (no AB-BA deadlock!)
            std::unique_lock<std::mutex> rlk(pending->mtx);
            const bool ok = pending->cv.wait_for(rlk, std::chrono::milliseconds(timeout_ms),
                                                 [&]() {
                                                     return pending->ready ||
                                                            !rx_running_.load(std::memory_order_acquire);
                                                 });
            if (ok && pending->ready) {
                rsp = std::move(pending->frame);
                got_rsp = true;
            }
        }
        if (got_rsp) return true;
        std::lock_guard<std::mutex> lk(wait_mtx_);
        waiting_.erase(expected_rsp);
        return false;
    }

    // Synchronous polling mode (used by CLI probe when async RX isn't started)
    std::lock_guard<std::mutex> tlk(tx_mtx_);
    const int local_fd = fd_.load(std::memory_order_acquire);
    if (local_fd < 0 || rx_running_.load(std::memory_order_acquire) ||
        rx_thread_alive_.load(std::memory_order_acquire)) {
        return false;
    }
    tcflush(local_fd, TCIFLUSH);
    rx_buf_.clear();
    if (!write_all(frame.data(), frame.size(), timeout_ms)) {
        return false;
    }
    const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    uint8_t tmp[256];
    while (true) {
        while (th1520_try_parse_frame(rx_buf_, rsp)) {
            if (rsp.cmd == expected_rsp) {
                return true;
            }
        }
        auto rem = std::chrono::duration_cast<std::chrono::milliseconds>(
                       deadline - std::chrono::steady_clock::now())
                       .count();
        if (rem <= 0) break;
        struct pollfd pfd { local_fd, POLLIN, 0 };
        int pr = ::poll(&pfd, 1, static_cast<int>(rem));
        if (pr < 0) {
            if (errno == EINTR) continue;
            return false;
        }
        if (pr == 0) continue;
        if (pfd.revents & POLLIN) {
            ssize_t n = ::read(local_fd, tmp, sizeof(tmp));
            if (n > 0) {
                if (rx_buf_.size() + static_cast<size_t>(n) > 4096) {
                    rx_buf_.clear();
                }
                rx_buf_.insert(rx_buf_.end(), tmp, tmp + n);
            } else if (n == 0) {
                return false;
            } else if (errno != EAGAIN && errno != EWOULDBLOCK && errno != EINTR) {
                return false;
            }
        } else if (pfd.revents & (POLLERR | POLLHUP | POLLNVAL)) {
            return false;
        }
    }
    return false;
}

bool Th1520Client::connect(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::Connect), 0, {}, rsp, timeout_ms);
}

bool Th1520Client::reboot(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::Reboot), 0, {}, rsp, timeout_ms);
}

bool Th1520Client::sleep(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::Sleep), 0, {}, rsp, timeout_ms);
}

bool Th1520Client::set_oneway(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::Oneway), 1, {}, rsp, timeout_ms);
}

bool Th1520Client::set_fullspeed(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::Fullspeed), 1, {}, rsp, timeout_ms);
}

bool Th1520Client::set_asr(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::SetAsr), 1, {}, rsp, timeout_ms);
}

bool Th1520Client::set_bf1(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::SetBf1), 1, {}, rsp, timeout_ms);
}

bool Th1520Client::set_work_param(float thresh, const std::string& words, int major, int timeout_ms) {
    Th1520Frame rsp;
    auto pl = th1520_build_work_param_payload(thresh, words, major);
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::SetWorkParam), 1, pl, rsp, timeout_ms);
}

bool Th1520Client::set_work_param_phrases(float base_thresh,
                                          const std::vector<Th1520WakePhrase>& phrases,
                                          size_t* out_applied_count,
                                          int timeout_ms) {
    if (out_applied_count) *out_applied_count = 0;
    if (!phrases.empty()) {
        Th1520Frame rsp;
        auto pl = th1520_build_multi_work_param_payload(base_thresh, phrases);
        if (!pl.empty() && send_and_wait(static_cast<uint16_t>(Th1520Cmd::SetWorkParam), 1, pl, rsp, timeout_ms)) {
            if (out_applied_count) *out_applied_count = phrases.size();
            return true;
        }
    }
    // Graceful fallback 1: cap to 6 highest-priority phrases if DSP rejects larger lists
    if (phrases.size() > 6U) {
        std::vector<Th1520WakePhrase> top6(phrases.begin(), phrases.begin() + 6);
        Th1520Frame rsp;
        auto pl = th1520_build_multi_work_param_payload(base_thresh, top6);
        if (!pl.empty() && send_and_wait(static_cast<uint16_t>(Th1520Cmd::SetWorkParam), 1, pl, rsp, timeout_ms)) {
            if (out_applied_count) *out_applied_count = top6.size();
            return true;
        }
    }
    // Graceful fallback 2: 4-phrase RO4 list (verified on 1.1.26.RO4.th1520)
    if (phrases.size() > 4U) {
        auto ro4 = th1520_ro4_wake_phrases();
        Th1520Frame rsp;
        auto pl = th1520_build_multi_work_param_payload(base_thresh, ro4);
        if (!pl.empty() && send_and_wait(static_cast<uint16_t>(Th1520Cmd::SetWorkParam), 1, pl, rsp, timeout_ms)) {
            if (out_applied_count) *out_applied_count = ro4.size();
            return true;
        }
    }
    // Graceful fallback 3: stock single-phrase "Hello Loona"
    if (set_work_param(base_thresh, kDefaultKwsPhonemes, 1, timeout_ms)) {
        if (out_applied_count) *out_applied_count = 1;
        return true;
    }
    return false;
}

bool Th1520Client::get_work_param(float& out_thresh, int timeout_ms) {
    Th1520Frame rsp;
    if (!send_and_wait(static_cast<uint16_t>(Th1520Cmd::GetWorkParam), 1, {}, rsp, timeout_ms)) {
        return false;
    }
    if (rsp.payload.size() < 4) return false;
    std::memcpy(&out_thresh, rsp.payload.data(), sizeof(out_thresh));
    return true;
}

bool Th1520Client::get_version(std::string& out_ver, int timeout_ms) {
    Th1520Frame rsp;
    if (!send_and_wait(static_cast<uint16_t>(Th1520Cmd::GetVersion), 0, {}, rsp, timeout_ms)) {
        return false;
    }
    out_ver.assign(reinterpret_cast<const char*>(rsp.payload.data()), rsp.payload.size());
    return true;
}

bool Th1520Client::get_volume(uint8_t& out_vol, int timeout_ms) {
    Th1520Frame rsp;
    if (!send_and_wait(static_cast<uint16_t>(Th1520Cmd::GetVolume), 0, {}, rsp, timeout_ms)) {
        return false;
    }
    if (rsp.payload.size() >= 2 && rsp.payload[0] == 1) {
        out_vol = rsp.payload[1];
        return true;
    }
    return false;
}

bool Th1520Client::set_volume(uint8_t vol, int timeout_ms) {
    if (vol > 100) vol = 100;
    Th1520Frame rsp;
    if (!send_and_wait(static_cast<uint16_t>(Th1520Cmd::SetVolume), 0, {0x03, vol}, rsp, timeout_ms)) {
        return false;
    }
    // Exact match to th1520::set_volume @ 0x1095890: checks rsp.size() > 2 (>= 3)
    return rsp.payload.size() >= 3 && rsp.payload[0] == 1 && rsp.payload[1] == 0;
}

bool Th1520Client::switch_static_scene(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::SwitchStaticScene), 1, {}, rsp, timeout_ms);
}

bool Th1520Client::switch_dynamic_scene(int timeout_ms) {
    Th1520Frame rsp;
    return send_and_wait(static_cast<uint16_t>(Th1520Cmd::SwitchDynamicScene), 1, {}, rsp, timeout_ms);
}

bool Th1520Client::init_kws_fullspeed(float thresh, int timeout_ms, size_t* out_applied_phrases) {
    // Live robot logs + silicon probes show TH1520 Connect (0x0190) can drop early-boot
    // probes AND stays silent once the DSP is already booted; retry connect twice, then
    // always execute set_asr -> set_fullspeed -> set_work_param_phrases with retries so
    // EN + RO wake phrases are always configured cleanly.
    if (out_applied_phrases) *out_applied_phrases = 0;
    bool connected = false;
    for (int attempt = 0; attempt < 2; ++attempt) {
        if (!is_open()) return false;
        if (connect(timeout_ms)) {
            connected = true;
            break;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
    }
    (void)connected;

    bool asr_ok = false;
    for (int attempt = 0; attempt < 2 && is_open(); ++attempt) {
        if (set_asr(timeout_ms)) { asr_ok = true; break; }
    }
    bool fs_ok = false;
    for (int attempt = 0; attempt < 2 && is_open(); ++attempt) {
        if (set_fullspeed(timeout_ms)) { fs_ok = true; break; }
    }
    const auto phrases = th1520_default_wake_phrases();
    bool wp_ok = false;
    size_t applied = 0;
    for (int attempt = 0; attempt < 2 && is_open(); ++attempt) {
        if (set_work_param_phrases(thresh, phrases, &applied, timeout_ms)) {
            wp_ok = true;
            break;
        }
    }
    if (out_applied_phrases) *out_applied_phrases = applied;
    return asr_ok && fs_ok && wp_ok;
}

} // namespace loona_hal
