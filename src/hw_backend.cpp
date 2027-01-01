#include "loona_hal/hw_backend.hpp"
#include "loona_hal/rotating_logger.hpp"
#include "loona_hal/txt_script.hpp"

#include <algorithm>
#include <chrono>
#include <climits>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>

#ifdef LOONA_HAVE_ALSA
#include <alsa/asoundlib.h>
#endif

namespace loona_hal {

namespace {

int64_t now_steady_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

bool is_safe_audio_file_path(const std::string& p) {
    if (p.empty() || p.find("..") != std::string::npos) return false;
    if (p.compare(0, 5, "/tmp/") == 0 ||
        p.compare(0, 9, "/dev/shm/") == 0 ||
        p.compare(0, 10, "/userdata/") == 0) {
        return true;
    }
    static const std::string kCanonTmp = []() -> std::string {
        char buf[PATH_MAX];
        if (::realpath("/tmp", buf)) {
            std::string s(buf);
            if (!s.empty() && s.back() != '/') s.push_back('/');
            return s;
        }
        return {};
    }();
    return !kCanonTmp.empty() && p.compare(0, kCanonTmp.size(), kCanonTmp) == 0;
}

// Parse standard 16-bit PCM RIFF/WAVE (mono or stereo -> downmixed mono) OR raw 16 kHz S16_LE PCM
bool load_audio_file_to_s16_mono(const std::string& path,
                                 std::vector<int16_t>& out_pcm,
                                 int& out_sr) {
    out_pcm.clear();
    out_sr = 16000;
    if (!is_safe_audio_file_path(path)) return false;

    char resolved[PATH_MAX];
    if (!::realpath(path.c_str(), resolved)) return false;
    const std::string canon(resolved);
    if (!is_safe_audio_file_path(canon)) return false;

    int flags = O_RDONLY | O_CLOEXEC;
#ifdef O_NOFOLLOW
    flags |= O_NOFOLLOW;
#endif
    int fd = ::open(canon.c_str(), flags);
    if (fd < 0) return false;
    struct stat st {};
    constexpr size_t kMaxBytes = 16U * 1024U * 1024U; // 16 MB cap
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0 ||
        static_cast<size_t>(st.st_size) > kMaxBytes) {
        ::close(fd);
        return false;
    }
    std::vector<uint8_t> raw(static_cast<size_t>(st.st_size));
    size_t got = 0;
    while (got < raw.size()) {
        ssize_t n = ::read(fd, raw.data() + got, raw.size() - got);
        if (n <= 0) {
            if (n < 0 && errno == EINTR) continue;
            ::close(fd);
            return false;
        }
        got += static_cast<size_t>(n);
    }
    ::close(fd);

    auto rd16 = [](const uint8_t* p) -> uint16_t {
        return static_cast<uint16_t>(static_cast<uint32_t>(p[0]) | (static_cast<uint32_t>(p[1]) << 8));
    };
    auto rd32 = [](const uint8_t* p) -> uint32_t {
        return static_cast<uint32_t>(p[0]) |
               (static_cast<uint32_t>(p[1]) << 8) |
               (static_cast<uint32_t>(p[2]) << 16) |
               (static_cast<uint32_t>(p[3]) << 24);
    };

    // Detect RIFF/WAVE header (supports arbitrary chunk order including data-before-fmt)
    if (raw.size() >= 12 && std::memcmp(raw.data(), "RIFF", 4) == 0) {
        if (raw.size() < 44 || std::memcmp(raw.data() + 8, "WAVE", 4) != 0) {
            LOONA_LOGW("hald.audio", "Rejected malformed RIFF/WAVE file: %s (size=%zu)", canon.c_str(), raw.size());
            return false;
        }
        uint16_t audio_fmt = 0;
        uint16_t channels = 0;
        uint32_t sr = 16000;
        uint16_t bps = 0;
        size_t data_off = 0;
        size_t data_len = 0;
        bool has_fmt = false;
        bool has_data = false;
        size_t pos = 12;
        while (pos + 8 <= raw.size()) {
            const uint32_t csz = rd32(raw.data() + pos + 4);
            const size_t body = pos + 8;
            if (body > raw.size()) break;
            const size_t avail = raw.size() - body;
            const size_t clamped = std::min<size_t>(csz, avail);
            if (std::memcmp(raw.data() + pos, "fmt ", 4) == 0 && clamped >= 16) {
                audio_fmt = rd16(raw.data() + body + 0);
                channels  = rd16(raw.data() + body + 2);
                sr        = rd32(raw.data() + body + 4);
                bps       = rd16(raw.data() + body + 14);
                has_fmt   = true;
            } else if (std::memcmp(raw.data() + pos, "data", 4) == 0) {
                data_off = body;
                data_len = clamped;
                has_data = true;
            }
            if (has_fmt && has_data) break;
            const size_t step = 8U + static_cast<size_t>(csz) + (csz & 1U);
            if (step > raw.size() - pos) break;
            pos += step;
        }
        if (!has_fmt || !has_data || audio_fmt != 1 || bps != 16 || (channels != 1 && channels != 2) ||
            sr < 8000 || sr > 96000 || data_len < 2) {
            LOONA_LOGW("hald.audio", "Unsupported WAV %s (fmt=%u ch=%u sr=%u bps=%u data=%zu)",
                       canon.c_str(), audio_fmt, channels, sr, bps, data_len);
            return false;
        }
        out_sr = static_cast<int>(sr);
        const size_t frames = data_len / (2U * static_cast<size_t>(channels));
        out_pcm.resize(frames);
        const uint8_t* dp = raw.data() + data_off;
        if (channels == 1) {
            std::memcpy(out_pcm.data(), dp, frames * 2U);
        } else {
            for (size_t i = 0; i < frames; ++i) {
                const int16_t l = static_cast<int16_t>(rd16(dp + i * 4U));
                const int16_t r = static_cast<int16_t>(rd16(dp + i * 4U + 2U));
                out_pcm[i] = static_cast<int16_t>((static_cast<int32_t>(l) + static_cast<int32_t>(r)) / 2);
            }
        }
        return !out_pcm.empty();
    }

    // Only allow raw 16 kHz mono S16_LE fallback for explicit .pcm / .raw / .s16 files (never blast MP3/OGG as noise!)
    auto has_ext = [](const std::string& s, const char* ext) -> bool {
        const size_t elen = std::strlen(ext);
        if (s.size() < elen) return false;
        for (size_t i = 0; i < elen; ++i) {
            char a = s[s.size() - elen + i];
            if (a >= 'A' && a <= 'Z') a = static_cast<char>(a - 'A' + 'a');
            if (a != ext[i]) return false;
        }
        return true;
    };
    if ((has_ext(canon, ".pcm") || has_ext(canon, ".raw") || has_ext(canon, ".s16")) &&
        raw.size() >= 2 && (raw.size() & 1U) == 0) {
        out_sr = 16000;
        out_pcm.resize(raw.size() / 2U);
        std::memcpy(out_pcm.data(), raw.data(), raw.size());
        return true;
    }
    LOONA_LOGW("hald.audio", "Rejected non-WAV/non-PCM audio file: %s", canon.c_str());
    return false;
}

void resample_linear_s16(const int16_t* in,
                         size_t in_count,
                         int in_sr,
                         int out_sr,
                         std::vector<int16_t>& out) {
    out.clear();
    if (!in || in_count == 0 || in_sr <= 0 || out_sr <= 0) return;
    if (in_sr == out_sr) {
        out.assign(in, in + in_count);
        return;
    }
    // Lightweight 3-tap anti-aliasing prefilter when downsampling (prevents metallic aliasing)
    std::vector<int16_t> filtered;
    const int16_t* src = in;
    if (in_sr > out_sr && in_count >= 3) {
        filtered.resize(in_count);
        filtered[0] = in[0];
        for (size_t i = 1; i + 1 < in_count; ++i) {
            filtered[i] = static_cast<int16_t>(
                (static_cast<int32_t>(in[i - 1]) + 2 * static_cast<int32_t>(in[i]) + static_cast<int32_t>(in[i + 1])) >> 2);
        }
        filtered[in_count - 1] = in[in_count - 1];
        src = filtered.data();
    }
    const double ratio = static_cast<double>(in_sr) / static_cast<double>(out_sr);
    const size_t out_n = std::max<size_t>(1U, static_cast<size_t>(std::llround(static_cast<double>(in_count) / ratio)));
    out.resize(out_n);
    for (size_t i = 0; i < out_n; ++i) {
        const double src_pos = static_cast<double>(i) * ratio;
        const size_t idx = static_cast<size_t>(src_pos);
        const double frac = src_pos - static_cast<double>(idx);
        const int16_t s0 = src[std::min(idx, in_count - 1U)];
        const int16_t s1 = src[std::min(idx + 1U, in_count - 1U)];
        const double v = static_cast<double>(s0) * (1.0 - frac) + static_cast<double>(s1) * frac;
        const long iv = std::lround(v);
        out[i] = static_cast<int16_t>(std::max(-32768L, std::min(32767L, iv)));
    }
}

#ifdef LOONA_HAVE_ALSA
// Exact match to volume::_set @ 0xfe0440 & appinit.sh:120-122 / spk_vol.sh:
// Controls ALSA mixer element "Master Playback Volume" (numid=4, 0..255) in-process via libasound
// (zero popen/amixer fork; TH1520 0x0112 is DSP gain, NOT speaker playback volume!).
bool alsa_open_master_vol(snd_ctl_t** out_ctl, snd_ctl_elem_id_t* id, snd_ctl_elem_info_t* info) {
    if (snd_ctl_open(out_ctl, "default", 0) < 0) return false;
    snd_ctl_elem_id_clear(id);
    snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
    snd_ctl_elem_id_set_name(id, "Master Playback Volume");
    snd_ctl_elem_info_set_id(info, id);
    if (snd_ctl_elem_info(*out_ctl, info) == 0) return true;
    // Fallback to exact numid=4 verified in /etc/init.d/appinit.sh & /usr/sbin/spk_vol.sh
    snd_ctl_elem_id_clear(id);
    snd_ctl_elem_id_set_interface(id, SND_CTL_ELEM_IFACE_MIXER);
    snd_ctl_elem_id_set_numid(id, 4);
    snd_ctl_elem_info_set_id(info, id);
    if (snd_ctl_elem_info(*out_ctl, info) == 0) return true;
    snd_ctl_close(*out_ctl);
    *out_ctl = nullptr;
    return false;
}
#endif

} // namespace

// ============================================================================
// RealHardwareBackend
// ============================================================================
RealHardwareBackend::RealHardwareBackend(RealHwConfig cfg) : cfg_(std::move(cfg)) {
    state_.is_mock = false;
    state_.motors.waist_left_angle = 300;
    state_.motors.waist_right_angle = 300;
}

RealHardwareBackend::~RealHardwareBackend() {
    stop();
}

void RealHardwareBackend::emit_sensor_events(const std::vector<SensorEvent>& evs) {
    if (!accept_events_.load(std::memory_order_acquire) || !on_event_) return;
    for (const auto& se : evs) {
        if (!accept_events_.load(std::memory_order_acquire)) break;
        HaldEvent he;
        he.is_inner = se.is_inner;
        he.code = se.code;
        he.param = se.param;
        on_event_(he);
    }
}

bool RealHardwareBackend::start(EventCallback on_event) {
    stop();
    on_event_ = std::move(on_event);
    accept_events_.store(true, std::memory_order_release);
    next_jack_retry_ms_.store(0, std::memory_order_release);
    mp4_video_active_.store(false, std::memory_order_release);
    display_powered_.store(true, std::memory_order_release);
    low_power_mode_.store(false, std::memory_order_release);
    deep_sleep_hw_dirty_.store(false, std::memory_order_release);
    // Ensure normal clocks/BPU rail at startup (in case a prior instance exited during power-save)
    set_cpu_governor("ondemand");
    set_bpu_power(true);
    mcu_decoder_.reset();
    touch_filter_.reset();
    {
        std::lock_guard<std::mutex> blk(batt_mtx_);
        batt_filter_.reset();
    }

    // Synchronous initial sysfs read BEFORE engine.start() so boot sees real battery & charge_type!
    // Keep batt_filter_ battery_raw unseeded here so sensor_poll_loop tick 0 immediately emits
    // any boot-time critical battery events (INNER_LOW_BATT_OFF / LOW_BATTERY_20) into ev_queue!
    {
        const auto snap = read_sysfs_snapshot();
        std::vector<SensorEvent> init_evs;
        {
            std::lock_guard<std::mutex> blk(batt_mtx_);
            if (snap.charge_type >= 0) batt_filter_.update_charge_type(snap.charge_type, init_evs);
        }
        std::lock_guard<std::mutex> slk(state_mtx_);
        state_.posture_raw = 0;
        state_.pick_fall_enabled = false;
        if (snap.charge_type >= 0) state_.charge_type = snap.charge_type;
        if (snap.charge_status >= 0) state_.charge_status = snap.charge_status;
        if (snap.battery_raw_pct >= 0) state_.battery_raw_pct = snap.battery_raw_pct;
        if (snap.battery_calibrated_pct >= 0) state_.battery_calibrated_pct = snap.battery_calibrated_pct;
        if (snap.touch_gpio == 0 || snap.touch_gpio == 1) state_.touch_gpio = snap.touch_gpio;
    }

    if (cfg_.enable_display) {
        // Clear LCD panel standby if taking over from stock MII_app SLEEP/CHARGE_FG
        set_panel_standby(false);
        display_.init();
        display_.set_face_theme(&face_theme_);
    }
    if (cfg_.enable_audio) {
        const float b = audio_boost_.load(std::memory_order_acquire);
        jack_audio_.set_output_boost(b, b * 1.65f);
        if (ensure_jack_open(/*force_now=*/true)) {
            LOONA_LOGI("hald.audio", "Native libjack.so.0 audio client connected (%u Hz, mic=%s, boost=%.2fx)",
                       jack_audio_.sample_rate(), jack_audio_.has_capture() ? "yes" : "no",
                       static_cast<double>(b));
        } else {
            LOONA_LOGW("hald.audio", "Initial JACK open failed; will retry with 2s cooldown");
        }
    }
    leds_.open();

    // Start LPC54113 SPI transport + unsolicited event decoder
    mcu_.set_unsolicited_callback([this](const SpiFrame& f) {
        // Exact match to msg::msg_process @ 0xfadd70: MUST send empty 0x0039 ACK back to MCU!
        if (f.cmd_id == static_cast<uint16_t>(McuCmd::ReportHeadDownLowest)) {
            mcu_.send_raw(McuCmd::ReportHeadDownLowest, nullptr, 0);
        }
        std::vector<SensorEvent> evs;
        {
            std::lock_guard<std::mutex> lk(mcu_dec_mtx_);
            mcu_decoder_.decode_frame(f, now_steady_ms(), evs);
        }
        if (f.cmd_id == static_cast<uint16_t>(McuCmd::ReportRobotStatus) && f.payload.size() >= 2) {
            std::lock_guard<std::mutex> lk(state_mtx_);
            state_.posture_raw = static_cast<int>(f.payload[1]);
        }
        emit_sensor_events(evs);
    });
    // Reuse cached CW2015 battery % in MCU heartbeat (zero extra sysfs open/read/close every 500 ms)
    mcu_.set_battery_provider([this]() -> uint8_t {
        std::lock_guard<std::mutex> lk(state_mtx_);
        int p = state_.battery_calibrated_pct;
        if (p < 0) p = 50;
        if (p > 100) p = 100;
        return static_cast<uint8_t>(p);
    });
    if (!mcu_.start(cfg_.spi_dev, cfg_.lpc_int, 2000000, /*enable_heartbeat=*/true)) {
        LOONA_LOGW("hald.mcu", "LPC54113 SPI start failed on %s", cfg_.spi_dev.c_str());
    }

    // Start TH1520 Audio DSP with async KWS (0x0222), DOA (0x0221), & sound events (0x0393..0x0396)
    // Exact stock parity (touch_power_kws.clean.c:2137-2151): 0x0220 clears VOA only and NEVER
    // emits INNER_WAKEUP_START (which would wipe per-animation KWS threshold before 0x0222 arrives!).
    if (cfg_.enable_th1520 && th1520_.open(cfg_.th1520_dev, 115200)) {
        std::string th_ver;
        (void)th1520_.get_version(th_ver, 250);
        size_t applied_phrases = 0;
        bool th_ok = th1520_.init_kws_fullspeed(kTh1520ThreshFullspeed, 250, &applied_phrases);
        std::vector<Th1520WakePhrase> custom_boot_phrases;
        {
            std::lock_guard<std::mutex> lk(state_mtx_);
            custom_boot_phrases = custom_wake_phrases_;
        }
        if (!custom_boot_phrases.empty()) {
            size_t custom_applied = 0;
            if (th1520_.set_work_param_phrases(kTh1520ThreshFullspeed, custom_boot_phrases, &custom_applied, 250)) {
                applied_phrases = custom_applied;
            }
        }
        th1520_asr_inited_.store(th_ok, std::memory_order_release);
        {
            std::lock_guard<std::mutex> lk(state_mtx_);
            state_.th1520_version = th_ver;
            state_.th1520_kws_phrases = applied_phrases;
        }
        if (th_ok) {
            LOONA_LOGI("hald.th1520", "TH1520 ready: version=%s mode=fullspeed thresh=%.2f phrases=%zu",
                       th_ver.empty() ? "unknown" : th_ver.c_str(),
                       static_cast<double>(kTh1520ThreshFullspeed), applied_phrases);
        } else {
            LOONA_LOGW("hald.th1520", "TH1520 boot KWS init incomplete (version=%s phrases=%zu; will auto-retry on mode change)",
                       th_ver.empty() ? "unknown" : th_ver.c_str(), applied_phrases);
        }
        (void)start_th1520_rx();
    }

    // Start PowerKey /dev/input/event0 monitor
    pwrkey_.start(
        [this](const SensorEvent& se) {
            if (!accept_events_.load(std::memory_order_acquire) || !on_event_) return;
            HaldEvent he;
            he.is_inner = se.is_inner;
            he.code = se.code;
            he.param = se.param;
            on_event_(he);
        },
        cfg_.pwrkey_dev);

    running_.store(true, std::memory_order_release);
    {
        std::lock_guard<std::mutex> tlk(tts_stage_mtx_);
        tts_feeder_stop_ = false;
        tts_stage_buf_.clear();
        tts_stage_head_ = 0;
    }
    try {
        sensor_thread_ = std::thread(&RealHardwareBackend::sensor_poll_loop, this);
        tts_feeder_thread_ = std::thread(&RealHardwareBackend::tts_feeder_loop, this);
    } catch (...) {
        running_.store(false, std::memory_order_release);
        stop();
        return false;
    }
    return true;
}

bool RealHardwareBackend::start_th1520_rx() {
    return th1520_.start_async_rx(
        [this](const Th1520KwsEvent& kws) {
            if (!accept_events_.load(std::memory_order_acquire) || !on_event_) return;
            HaldEvent he;
            he.is_inner = true;
            he.code = EventCode::INNER_WAKEUP_CON;
            he.param.resize(4);
            std::memcpy(he.param.data(), &kws.confidence, 4);
            he.has_doa = kws.has_doa;
            he.doa_body_deg = kws.doa_body_deg;
            on_event_(he);
        },
        [this](uint16_t, int16_t body_deg) {
            if (!accept_events_.load(std::memory_order_acquire) || !on_event_) return;
            HaldEvent he;
            he.is_inner = true;
            he.code = EventCode::INNER_DELAYED_DOA;
            he.has_doa = true;
            he.doa_body_deg = body_deg;
            on_event_(he);
        },
        [this](int32_t sound_ev) {
            if (!accept_events_.load(std::memory_order_acquire) || !on_event_) return;
            // Exact match to th1520::process_rsp @ 0x1097440: 0x0393..0x0396 emit InnerEvent!
            HaldEvent he;
            he.is_inner = true;
            he.code = sound_ev;
            on_event_(he);
        },
        nullptr);
}

void RealHardwareBackend::stop() {
    // Gate out all event emissions FIRST so no in-flight callback fires during teardown
    accept_events_.store(false, std::memory_order_release);
    {
        std::lock_guard<std::mutex> tlk(tts_stage_mtx_);
        tts_feeder_stop_ = true;
        tts_stage_buf_.clear();
        tts_stage_head_ = 0;
    }
    tts_stage_cv_.notify_all();
    if (tts_feeder_thread_.joinable()) tts_feeder_thread_.join();
    if (running_.exchange(false, std::memory_order_acq_rel)) {
        if (sensor_thread_.joinable()) sensor_thread_.join();
    }
    pwrkey_.stop();
    th1520_.close();
    mcu_.set_unsolicited_callback(nullptr);
    // Stop active playback while MCU is still up so preemption stop-line flushes cleanly
    stop_playback();
    if (mcu_.is_running()) {
        mcu_.stop_wheels();
        mcu_.send_script_stop_line();
        mcu_.flush_tx(200);
        mcu_.stop();
    }
    leds_.set_both(0, 0, /*force=*/true);
    leds_.close();
    jack_audio_.close();
    display_.close();
    if (deep_sleep_hw_dirty_.load(std::memory_order_acquire)) {
        restore_after_deep_sleep(/*keep_low_power=*/false);
    }
    if (low_power_mode_.exchange(false, std::memory_order_acq_rel)) {
        set_cpu_governor("ondemand");
        set_bpu_power(true);
    }
}

void RealHardwareBackend::sensor_poll_loop() {
    try {
    // Persistent-FD readers: ZERO popen/fork/open/close per tick!
    // Matches stock rates: GPIO27 touch @ 10 ms, charge_type @ 100 ms, CW2015 battery @ 3000 ms
    static constexpr const char* kChgTypePath = "/sys/devices/platform/soc/a5009000.i2c/i2c-0/0-0032/charge_type";
    static constexpr const char* kChgStatPath = "/sys/devices/platform/soc/a5009000.i2c/i2c-0/0-0032/charge_status";
    static constexpr const char* kBattPath1   = "/sys/class/i2c-dev/i2c-0/device/0-0062/cw2015_cur_percent";
    static constexpr const char* kBattPath2   = "/sys/bus/i2c/devices/i2c-0/0-0062/cw2015_cur_percent";

    SysfsGpioReader touch_fd;
    touch_fd.open();

    SysfsIntReader charge_type_fd;
    charge_type_fd.open(kChgTypePath);
    SysfsIntReader charge_status_fd;
    charge_status_fd.open(kChgStatPath);
    SysfsIntReader batt_fd;
    if (!batt_fd.open(kBattPath1)) {
        batt_fd.open(kBattPath2);
    }

    int64_t next_charge_ms = 0;
    int64_t next_batt_ms   = 0;
    int64_t next_reopen_ms = 0;
    int touch_err_cnt = 0;
    int chg_err_cnt = 0;
    int batt_err_cnt = 0;
    std::vector<SensorEvent> evs;
    evs.reserve(8);

    while (running_.load(std::memory_order_acquire)) {
        if (sensor_poll_paused_.load(std::memory_order_acquire)) {
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
            continue;
        }
        const auto tick_start = std::chrono::steady_clock::now();
        const int64_t t_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                 tick_start.time_since_epoch())
                                 .count();
        evs.clear();

        // Periodically retry opening any sysfs FD or recover dead TH1520 async RX thread
        if (t_ms >= next_reopen_ms) {
            next_reopen_ms = t_ms + 2000;
            if (!touch_fd.is_open()) touch_fd.open();
            if (!charge_type_fd.is_open()) charge_type_fd.open(kChgTypePath);
            if (!charge_status_fd.is_open()) charge_status_fd.open(kChgStatPath);
            if (!batt_fd.is_open() && !batt_fd.open(kBattPath1)) batt_fd.open(kBattPath2);
            if (cfg_.enable_th1520 && (!th1520_.is_open() || !th1520_.is_async_running())) {
                if (th1520_.is_open()) { // logged once; a port that does not open is tried again quietly
                    LOONA_LOGW("hald.th1520", "TH1520 async RX stopped unexpectedly; reopening %s", cfg_.th1520_dev.c_str());
                    th1520_.close();
                }
                th1520_asr_inited_.store(false, std::memory_order_release);
                if (th1520_.open(cfg_.th1520_dev, 115200)) {
                    (void)start_th1520_rx();
                    bool full = true;
                    float thr = kTh1520ThreshFullspeed;
                    {
                        std::lock_guard<std::mutex> lk(state_mtx_);
                        full = state_.th1520_fullspeed;
                        thr = state_.th1520_thresh;
                    }
                    (void)set_th1520_mode(full, thr);
                }
            }
        }

        // 1. Touch GPIO27 @ 10 ms
        int g = touch_fd.read();
        if (g == 0 || g == 1) {
            touch_err_cnt = 0;
            touch_filter_.update(g, t_ms, evs);
            std::lock_guard<std::mutex> lk(state_mtx_);
            state_.touch_gpio = g;
        } else {
            touch_filter_.tick(t_ms, evs);
            if (++touch_err_cnt == 50) {
                LOONA_LOGW("hald.sensor", "GPIO27 touch read failed 50x consecutively; reopening fd");
                touch_fd.close();
                touch_err_cnt = 0;
            }
        }

        // 2. MCU ear-shake timer ticks @ 10 ms
        {
            std::lock_guard<std::mutex> lk(mcu_dec_mtx_);
            mcu_decoder_.tick(t_ms, evs);
        }

        const bool low_power = low_power_mode_.load(std::memory_order_acquire);
        const int64_t chg_period_ms  = low_power ? 500 : 100;
        const int64_t batt_period_ms = low_power ? 5000 : 3000;
        const int64_t tick_period_ms = low_power ? 50 : 10;

        // 3. Charger @ 100 ms active / 500 ms low-power (zero popen!)
        if (t_ms >= next_charge_ms || (!low_power && next_charge_ms - t_ms > 100)) {
            next_charge_ms = t_ms + chg_period_ms;
            int ct = -1;
            int cs = -1;
            if (charge_type_fd.read(ct)) {
                chg_err_cnt = 0;
                {
                    std::lock_guard<std::mutex> blk(batt_mtx_);
                    batt_filter_.update_charge_type(ct, evs);
                }
                std::lock_guard<std::mutex> lk(state_mtx_);
                state_.charge_type = ct;
            } else if (++chg_err_cnt == 10) {
                LOONA_LOGW("hald.sensor", "charge_type sysfs read failed 10x; reopening fd");
                charge_type_fd.close();
                chg_err_cnt = 0;
            }
            if (charge_status_fd.read(cs)) {
                std::lock_guard<std::mutex> lk(state_mtx_);
                state_.charge_status = cs;
            }
        }

        // 4. Battery CW2015 @ 3000 ms active / 5000 ms low-power
        if (t_ms >= next_batt_ms || (!low_power && next_batt_ms - t_ms > 3000)) {
            next_batt_ms = t_ms + batt_period_ms;
            int raw = -1;
            if (batt_fd.read(raw) && raw >= 0) {
                batt_err_cnt = 0;
                const uint16_t raw16 = static_cast<uint16_t>(std::min(raw, 65535));
                {
                    std::lock_guard<std::mutex> blk(batt_mtx_);
                    batt_filter_.update_battery_raw(raw16, evs);
                }
                std::lock_guard<std::mutex> lk(state_mtx_);
                state_.battery_raw_pct = raw;
                state_.battery_calibrated_pct = static_cast<int>(calibrate_battery_percent(raw16));
            } else if (++batt_err_cnt == 5) {
                LOONA_LOGW("hald.sensor", "CW2015 battery sysfs read failed 5x; reopening fd");
                batt_fd.close();
                batt_err_cnt = 0;
            }
        }

        if (!evs.empty()) {
            emit_sensor_events(evs);
        }

        std::this_thread::sleep_until(tick_start + std::chrono::milliseconds(tick_period_ms));
    }
    } catch (const std::exception& e) {
        std::fprintf(stderr, "[hald] sensor_poll_loop exception: %s\n", e.what());
    } catch (...) {}
}

bool RealHardwareBackend::query_motors(MotorTelemetry& out, int timeout_ms) {
    if (!mcu_.query_motors(out, timeout_ms)) return false;
    std::lock_guard<std::mutex> lk(state_mtx_);
    state_.motors = out;
    return true;
}

bool RealHardwareBackend::query_imu(ImuSample& out, int timeout_ms) {
    if (!mcu_.query_imu(out, timeout_ms)) return false;
    std::lock_guard<std::mutex> lk(state_mtx_);
    state_.imu = out;
    return true;
}

bool RealHardwareBackend::query_imu_yaw(int16_t& out_yaw, int timeout_ms) {
    if (!mcu_.query_imu_yaw(out_yaw, timeout_ms)) return false;
    std::lock_guard<std::mutex> lk(state_mtx_);
    state_.imu_yaw = out_yaw;
    return true;
}

bool RealHardwareBackend::query_odometry(std::array<uint8_t, 6>& out_odom, int timeout_ms) {
    return mcu_.query_odometry(out_odom, timeout_ms);
}

bool RealHardwareBackend::query_status(int& raw_code, int& mapped_status, int timeout_ms) {
    return mcu_.query_status(raw_code, mapped_status, timeout_ms);
}

uint32_t RealHardwareBackend::motion_commands() const { return mcu_.motion_commands(); }

HardwareSensorState RealHardwareBackend::sensor_state() const {
    std::lock_guard<std::mutex> lk(state_mtx_);
    return state_;
}

bool RealHardwareBackend::set_wheel_left_speed(int16_t left) {
    left = std::max<int16_t>(kWheelDevMin, std::min<int16_t>(kWheelDevMax, left));
    uint8_t p[2];
    write_le16(p, left);
    return mcu_.send_raw(McuCmd::WheelLeftSetSpeed, p, 2);
}
bool RealHardwareBackend::set_wheel_right_speed(int16_t right) {
    right = std::max<int16_t>(kWheelDevMin, std::min<int16_t>(kWheelDevMax, right));
    uint8_t p[2];
    write_le16(p, right);
    return mcu_.send_raw(McuCmd::WheelRightSetSpeed, p, 2);
}
bool RealHardwareBackend::set_wheel_speeds_full(int16_t left, int16_t right) {
    return mcu_.set_wheel_speeds_full(left, right);
}
bool RealHardwareBackend::stop_wheels() { return mcu_.stop_wheels(); }
bool RealHardwareBackend::lock_wheel_left(bool lock) {
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.wheel_left_locked = lock;
    }
    return mcu_.lock_wheel_left(lock);
}
bool RealHardwareBackend::lock_wheel_right(bool lock) {
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.wheel_right_locked = lock;
    }
    return mcu_.lock_wheel_right(lock);
}
bool RealHardwareBackend::lock_wheels(bool l, bool r) {
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.wheel_left_locked = l;
        state_.wheel_right_locked = r;
    }
    return mcu_.lock_wheels(l, r);
}
bool RealHardwareBackend::set_waist_left_angle(int16_t l) { return mcu_.set_waist_left_angle(l); }
bool RealHardwareBackend::set_waist_right_angle(int16_t r) { return mcu_.set_waist_right_angle(r); }
bool RealHardwareBackend::set_waist_angles(int16_t l, int16_t r) { return mcu_.set_waist_angles(l, r); }
bool RealHardwareBackend::set_ear_left_angle(int16_t l) {
    l = std::max<int16_t>(kEarAngleMin, std::min<int16_t>(kEarAngleMax, l));
    uint8_t p[2];
    write_le16(p, l);
    return mcu_.send_raw(McuCmd::EarLeftSetAngle, p, 2);
}
bool RealHardwareBackend::set_ear_right_angle(int16_t r) {
    r = std::max<int16_t>(kEarAngleMin, std::min<int16_t>(kEarAngleMax, r));
    uint8_t p[2];
    write_le16(p, r);
    return mcu_.send_raw(McuCmd::EarRightSetAngle, p, 2);
}
bool RealHardwareBackend::set_ear_angles(int16_t l, int16_t r) { return mcu_.set_ear_angles(l, r); }
bool RealHardwareBackend::turn_to_angle(int16_t deg) { return mcu_.turn_to_angle(deg); }
bool RealHardwareBackend::set_follow_mode(bool en) { return mcu_.set_follow_mode(en, 20); }
bool RealHardwareBackend::set_odom_mode(bool en) { return mcu_.set_odom_mode(en, 20); }
bool RealHardwareBackend::send_mcu_raw(McuCmd cmd, const uint8_t* data, size_t len) {
    return mcu_.send_raw(cmd, data, len);
}
bool RealHardwareBackend::send_mcu_query_raw(McuCmd cmd,
                                             const uint8_t* tx,
                                             size_t tx_len,
                                             std::vector<uint8_t>& rx_out,
                                             int timeout_ms) {
    return mcu_.send_and_wait_raw(cmd, tx, tx_len, rx_out, timeout_ms);
}
bool RealHardwareBackend::set_ear_leds(uint8_t left, uint8_t right) {
    if (left > 100) left = 100;
    if (right > 100) right = 100;
    const bool ok = leds_.is_open() ? leds_.set_both(left, right, /*force=*/true)
                                    : set_both_ear_leds(left, right);
    if (ok) {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.left_led_pwm = left;
        state_.right_led_pwm = right;
    }
    return ok;
}
bool RealHardwareBackend::set_lcd_brightness(uint8_t val) {
    if (val > 100) val = 100;
    if (val > 0 && !display_powered_.load(std::memory_order_acquire) && cfg_.enable_display) {
        set_panel_standby(false);
    }
    if (!set_lcd_backlight(val)) return false;
    display_powered_.store(val > 0, std::memory_order_release);
    if (val == 0 && cfg_.enable_display) {
        display_.clear_black();
        set_panel_standby(true);
    }
    std::lock_guard<std::mutex> lk(state_mtx_);
    state_.lcd_brightness = val;
    return true;
}
bool RealHardwareBackend::get_lcd_brightness(uint8_t& out_val) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    out_val = static_cast<uint8_t>(std::max(0, std::min(100, state_.lcd_brightness)));
    return true;
}
bool RealHardwareBackend::sleep_mcu() {
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.pick_fall_enabled = false;
    }
    // Lpc54113Client::sleep_mcu() atomically stops threads, sends 0x000d as final SPI frame, and closes fds
    return mcu_.sleep_mcu();
}
bool RealHardwareBackend::wake_mcu() {
    if (cfg_.enable_display) {
        set_panel_standby(false);
    }
    if (mcu_.is_running()) return true;
    {
        std::lock_guard<std::mutex> lk(mcu_dec_mtx_);
        mcu_decoder_.reset();
    }
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.posture_raw = 0;
        state_.pick_fall_enabled = false;
    }
    return mcu_.start(cfg_.spi_dev, cfg_.lpc_int, 2000000, /*enable_heartbeat=*/true);
}
bool RealHardwareBackend::reinit_display_after_resume() {
    if (!cfg_.enable_display) return true;
    set_panel_standby(false);
    const bool ok = display_.reinit_vot();
    int br = 80;
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        br = std::max(10, std::min(100, state_.lcd_brightness));
    }
    set_lcd_backlight(static_cast<uint8_t>(br));
    display_powered_.store(true, std::memory_order_release);
    return ok;
}
void RealHardwareBackend::set_sensor_poll_paused(bool paused) {
    sensor_poll_paused_.store(paused, std::memory_order_release);
}
int RealHardwareBackend::run_deep_sleep_cycle(int seconds) {
#ifndef __linux__
    (void)seconds;
    return -1;
#else
    const int sec = std::max(5, std::min(300, seconds));
    (void)::unlink("/tmp/wakeup_src");

    // Pre-suspend rail cuts (zero extra shell forks for sysfs rails, matching stock settings::low_power)
    set_lcd_backlight(0);
    set_bpu_power(false);
    poweroff_camera_sysfs();
    set_panel_standby(true);
    deep_sleep_hw_dirty_.store(true, std::memory_order_release);

    char cmd[256];
    std::snprintf(
        cmd, sizeof(cmd),
        "wl PM 2 2>/dev/null; sleep 0.2; rtcwake -s %d -m mem",
        sec);

    LOONA_LOGI("hald.sleep", "Entering kernel Suspend-to-RAM (rtcwake -s %d -m mem)", sec);
    const int st = ::system(cmd);
    const bool rtc_ok = (st >= 0 && WIFEXITED(st) && WEXITSTATUS(st) == 0);

    if (!rtc_ok) {
        LOONA_LOGW("hald.sleep", "rtcwake -s %d -m mem returned status=%d; aborting deep sleep loop", sec, st);
        restore_after_deep_sleep(/*keep_low_power=*/true);
        return -1;
    }

    // Read /tmp/wakeup_src (retry 5x @ 5 ms, matching stock controller_sleep)
    int wake_src = 0;
    for (int attempt = 0; attempt < 5; ++attempt) {
        FILE* fp = std::fopen("/tmp/wakeup_src", "r");
        if (fp) {
            int val = 0;
            const bool parsed = (std::fscanf(fp, "%d", &val) == 1);
            std::fclose(fp);
            if (parsed) {
                wake_src = val;
                break;
            }
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }
    LOONA_LOGI("hald.sleep", "Resumed from Suspend-to-RAM (wakeup_src=%d)", wake_src);

    // On any real wake source (Wi-Fi/PowerKey/USB/Dock/KWS/Touch), bring Wi-Fi (wl PM 0) and
    // quiet MIPI DSI/HB_VOT back immediately so HTTPS/SSH responds sub-second and LCD is ready
    // without flashing backlight or waking camera/BPU. On silent 120s RTC ticks (wake_src == 0),
    // skip hardware re-init so consecutive suspend chunks stay ultra-cool (~35-40 C).
    if (wake_src != 0) {
        restore_after_deep_sleep(/*keep_low_power=*/true);
    }
    return wake_src;
#endif
}

void RealHardwareBackend::restore_after_deep_sleep(bool keep_low_power) {
#ifndef __linux__
    (void)keep_low_power;
    return;
#else
    if (deep_sleep_hw_dirty_.exchange(false, std::memory_order_acq_rel)) {
        // Bring Wi-Fi out of PM 2 FIRST so incoming HTTPS/SSH connections respond immediately
        (void)::system(
            "wl PM 0 2>/dev/null; sleep 0.2; "
            "echo 0 > /sys/devices/virtual/graphics/iar_cdev/iar_backlight 2>/dev/null; "
            "echo 0 > /sys/devices/virtual/graphics/iar_cdev/iar_panel_standby 2>/dev/null; "
            "echo dsi320p > /sys/devices/virtual/graphics/iar_cdev/iar_test_attr 2>/dev/null; "
            "/usr/bin/x3dispinit /etc/iar/iar_xj3_mipi320p.json 2>/dev/null; "
            "echo start > /sys/devices/virtual/graphics/iar_cdev/iar_test_attr 2>/dev/null");
        if (cfg_.enable_display) {
            (void)display_.reinit_vot();
            if (keep_low_power) {
                set_panel_standby(true);
            }
        }
        if (::access("/usr/sbin/lease_check.sh", X_OK) == 0) {
            (void)::system("/usr/sbin/lease_check.sh >/dev/null 2>&1 &");
        }
    }
    if (!keep_low_power) {
        poweron_camera_sysfs();
        set_cpu_governor("ondemand");
        set_bpu_power(true);
        low_power_mode_.store(false, std::memory_order_release);
        th1520_asr_inited_.store(false, std::memory_order_release);
        if (cfg_.enable_display) {
            set_panel_standby(false);
        }
    }
#endif
}
bool RealHardwareBackend::send_script_stop_line() { return mcu_.send_script_stop_line(); }
bool RealHardwareBackend::set_pick_fall_detection(bool enable) {
    const bool ok = mcu_.set_pick_fall_detection(enable);
    if (ok) {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.pick_fall_enabled = enable;
    }
    return ok;
}
bool RealHardwareBackend::unlock_waist_motor() { return mcu_.unlock_waist_motor(15); }

bool RealHardwareBackend::set_th1520_mode(bool fullspeed, float thresh) {
    std::lock_guard<std::mutex> op_lk(th1520_op_mtx_);
    std::vector<Th1520WakePhrase> active_phrases;
    const float eff_thresh = fullspeed ? thresh : std::max(thresh, kTh1520ThreshOneway);
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.th1520_fullspeed = fullspeed;
        state_.th1520_thresh = eff_thresh;
        active_phrases = custom_wake_phrases_;
    }
    if (active_phrases.empty()) {
        active_phrases = th1520_default_wake_phrases();
    }
    // In low-power oneway sleep/charge mode, never let negative per-phrase offsets weaken the 0.85 floor.
    if (!fullspeed) {
        for (auto& p : active_phrases) {
            if (p.thresh_offset < 0.0f) p.thresh_offset = 0.0f;
        }
    }
    if (!th1520_.is_open()) return false;

    auto apply_once = [&](bool& out_asr, bool& out_mode, bool& out_wp, size_t& out_phrases) {
        out_asr = true;
        if (!th1520_asr_inited_.load(std::memory_order_acquire)) {
            out_asr = th1520_.set_asr(250);
        }
        out_mode = false;
        out_wp = false;
        out_phrases = 0;
        if (fullspeed) {
            for (int attempt = 0; attempt < 2; ++attempt) {
                if (th1520_.set_fullspeed(300)) { out_mode = true; break; }
                std::this_thread::sleep_for(std::chrono::milliseconds(50));
            }
            for (int attempt = 0; attempt < 2; ++attempt) {
                if (th1520_.set_work_param_phrases(eff_thresh, active_phrases, &out_phrases, 300)) {
                    out_wp = true;
                    break;
                }
                std::this_thread::sleep_for(std::chrono::milliseconds(40));
            }
        } else {
            // TH1520 stops answering SetWorkParam (0x0134) once inside low-power oneway mode!
            // Program the strict sleep/charge threshold BEFORE entering oneway; if already in oneway,
            // briefly wake to fullspeed so SetWorkParam takes effect, then re-enter oneway.
            out_wp = th1520_.set_work_param_phrases(eff_thresh, active_phrases, &out_phrases, 300);
            if (!out_wp) {
                (void)th1520_.set_fullspeed(300);
                std::this_thread::sleep_for(std::chrono::milliseconds(40));
                out_wp = th1520_.set_work_param_phrases(eff_thresh, active_phrases, &out_phrases, 300);
            }
            for (int attempt = 0; attempt < 2; ++attempt) {
                if (th1520_.set_oneway(300)) { out_mode = true; break; }
                std::this_thread::sleep_for(std::chrono::milliseconds(50));
            }
        }
    };

    bool asr_ok = true;
    bool ok = false;
    bool wp_ok = false;
    size_t applied_phrases = 0;
    apply_once(asr_ok, ok, wp_ok, applied_phrases);

    // After kernel Suspend-to-RAM (rtcwake -m mem), X3M /dev/ttyS3 can go unresponsive until reopened!
    if (!ok && !wp_ok && cfg_.enable_th1520 && !cfg_.th1520_dev.empty()) {
        LOONA_LOGW("hald.th1520", "TH1520 unresponsive on %s; reopening UART after suspend/mode change",
                   cfg_.th1520_dev.c_str());
        th1520_.close();
        th1520_asr_inited_.store(false, std::memory_order_release);
        std::this_thread::sleep_for(std::chrono::milliseconds(40));
        if (th1520_.open(cfg_.th1520_dev, 115200)) {
            (void)start_th1520_rx();
            (void)th1520_.connect(250);
            apply_once(asr_ok, ok, wp_ok, applied_phrases);
        }
    }

    if (wp_ok) {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.th1520_kws_phrases = applied_phrases;
    }
    if (asr_ok && ok && wp_ok) {
        th1520_asr_inited_.store(true, std::memory_order_release);
        LOONA_LOGI("hald.th1520", "set_th1520_mode(%s, %.2f) ok (phrases=%zu)",
                   fullspeed ? "full" : "oneway", static_cast<double>(eff_thresh), applied_phrases);
    } else {
        LOONA_LOGW("hald.th1520", "set_th1520_mode(%s, %.2f) partial failure: asr=%d mode=%d wp=%d phrases=%zu",
                   fullspeed ? "full" : "oneway", static_cast<double>(eff_thresh),
                   asr_ok ? 1 : 0, ok ? 1 : 0, wp_ok ? 1 : 0, applied_phrases);
    }
    return asr_ok && ok && wp_ok;
}

bool RealHardwareBackend::set_th1520_wake_phrases(const std::vector<Th1520WakePhrase>& phrases,
                                                  float thresh,
                                                  size_t* out_applied) {
    std::lock_guard<std::mutex> op_lk(th1520_op_mtx_);
    if (out_applied) *out_applied = 0;
    std::vector<Th1520WakePhrase> sanitized;
    sanitized.reserve(phrases.size());
    for (const auto& p : phrases) {
        if (!p.phonemes.empty()) {
            sanitized.push_back(p);
        }
    }
    float eff_thresh = kTh1520ThreshFullspeed;
    bool want_fullspeed = true;
    std::vector<Th1520WakePhrase> active_phrases;
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        custom_wake_phrases_ = sanitized;
        want_fullspeed = state_.th1520_fullspeed;
        if (thresh > 0.0f && std::isfinite(thresh)) {
            eff_thresh = std::max(0.35f, std::min(0.98f, thresh));
            state_.th1520_thresh = eff_thresh;
        } else {
            eff_thresh = (state_.th1520_thresh > 0.0f && std::isfinite(state_.th1520_thresh))
                             ? state_.th1520_thresh
                             : kTh1520ThreshFullspeed;
        }
        active_phrases = custom_wake_phrases_;
    }
    if (active_phrases.empty()) {
        active_phrases = th1520_default_wake_phrases();
    }
    if (!want_fullspeed) {
        eff_thresh = std::max(eff_thresh, kTh1520ThreshOneway);
        for (auto& p : active_phrases) {
            if (p.thresh_offset < 0.0f) p.thresh_offset = 0.0f;
        }
    }
    if (!th1520_.is_open()) {
        LOONA_LOGW("hald.th1520", "set_th1520_wake_phrases stored %zu phrases while UART closed",
                   active_phrases.size());
        return false;
    }
    auto push_phrases = [&](size_t& out_count) -> bool {
        bool pulsed_full = false;
        if (!want_fullspeed) {
            if (th1520_.set_fullspeed(300)) {
                pulsed_full = true;
                std::this_thread::sleep_for(std::chrono::milliseconds(40));
            }
        }
        bool ok = th1520_.set_work_param_phrases(eff_thresh, active_phrases, &out_count, 300);
        if (!ok && want_fullspeed) {
            std::this_thread::sleep_for(std::chrono::milliseconds(40));
            ok = th1520_.set_work_param_phrases(eff_thresh, active_phrases, &out_count, 300);
        }
        if (!want_fullspeed || pulsed_full) {
            bool still_oneway = false;
            {
                std::lock_guard<std::mutex> lk(state_mtx_);
                still_oneway = !state_.th1520_fullspeed;
            }
            if (still_oneway) {
                for (int attempt = 0; attempt < 2; ++attempt) {
                    if (th1520_.set_oneway(300)) break;
                    std::this_thread::sleep_for(std::chrono::milliseconds(50));
                }
            }
        }
        return ok;
    };

    size_t applied_phrases = 0;
    bool wp_ok = push_phrases(applied_phrases);
    if (!wp_ok && cfg_.enable_th1520 && !cfg_.th1520_dev.empty()) {
        LOONA_LOGW("hald.th1520", "set_th1520_wake_phrases unresponsive on %s; reopening UART",
                   cfg_.th1520_dev.c_str());
        th1520_.close();
        th1520_asr_inited_.store(false, std::memory_order_release);
        std::this_thread::sleep_for(std::chrono::milliseconds(40));
        if (th1520_.open(cfg_.th1520_dev, 115200)) {
            (void)start_th1520_rx();
            (void)th1520_.connect(250);
            (void)th1520_.set_asr(300);
            wp_ok = push_phrases(applied_phrases);
        }
    }
    if (wp_ok) {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.th1520_kws_phrases = applied_phrases;
    }
    if (out_applied) *out_applied = applied_phrases;
    if (wp_ok) {
        LOONA_LOGI("hald.th1520", "set_th1520_wake_phrases(req=%zu, thresh=%.2f) ok (applied=%zu)",
                   active_phrases.size(), static_cast<double>(eff_thresh), applied_phrases);
    } else {
        LOONA_LOGW("hald.th1520", "set_th1520_wake_phrases(req=%zu, thresh=%.2f) failed (applied=%zu)",
                   active_phrases.size(), static_cast<double>(eff_thresh), applied_phrases);
    }
    return wp_ok;
}

std::vector<Th1520WakePhrase> RealHardwareBackend::get_th1520_wake_phrases() const {
    std::lock_guard<std::mutex> lk(state_mtx_);
    return custom_wake_phrases_.empty() ? th1520_default_wake_phrases() : custom_wake_phrases_;
}

bool RealHardwareBackend::set_volume(uint8_t vol) {
    if (vol > 100) vol = 100;
#ifdef LOONA_HAVE_ALSA
    snd_ctl_t* ctl = nullptr;
    snd_ctl_elem_id_t* id = nullptr;
    snd_ctl_elem_info_t* info = nullptr;
    snd_ctl_elem_value_t* val = nullptr;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_info_alloca(&info);
    snd_ctl_elem_value_alloca(&val);
    if (!alsa_open_master_vol(&ctl, id, info)) return false;
    const long min_v = snd_ctl_elem_info_get_min(info);
    const long max_v = snd_ctl_elem_info_get_max(info);
    const unsigned int cnt = snd_ctl_elem_info_get_count(info);
    const long raw = (max_v > min_v)
                         ? (min_v + (static_cast<long>(vol) * (max_v - min_v) + 50L) / 100L)
                         : min_v;
    snd_ctl_elem_value_set_id(val, id);
    for (unsigned int i = 0; i < cnt; ++i) {
        snd_ctl_elem_value_set_integer(val, i, raw);
    }
    const bool ok = (snd_ctl_elem_write(ctl, val) >= 0);
    snd_ctl_close(ctl);
    return ok;
#else
    (void)vol;
    return false;
#endif
}

bool RealHardwareBackend::get_volume(uint8_t& out_vol) {
#ifdef LOONA_HAVE_ALSA
    snd_ctl_t* ctl = nullptr;
    snd_ctl_elem_id_t* id = nullptr;
    snd_ctl_elem_info_t* info = nullptr;
    snd_ctl_elem_value_t* val = nullptr;
    snd_ctl_elem_id_alloca(&id);
    snd_ctl_elem_info_alloca(&info);
    snd_ctl_elem_value_alloca(&val);
    if (!alsa_open_master_vol(&ctl, id, info)) return false;
    const long min_v = snd_ctl_elem_info_get_min(info);
    const long max_v = snd_ctl_elem_info_get_max(info);
    snd_ctl_elem_value_set_id(val, id);
    bool ok = false;
    if (snd_ctl_elem_read(ctl, val) >= 0) {
        const long raw = snd_ctl_elem_value_get_integer(val, 0);
        const long span = max_v - min_v;
        long pct = (span > 0) ? (((raw - min_v) * 100L + span / 2L) / span) : 0L;
        if (pct < 0) pct = 0;
        if (pct > 100) pct = 100;
        out_vol = static_cast<uint8_t>(pct);
        ok = true;
    }
    snd_ctl_close(ctl);
    return ok;
#else
    (void)out_vol;
    return false;
#endif
}

void RealHardwareBackend::set_audio_boost(float boost) {
    boost = std::max(1.0f, std::min(2.5f, boost));
    audio_boost_.store(boost, std::memory_order_release);
    jack_audio_.set_output_boost(boost, boost * 1.65f);
}

void RealHardwareBackend::stop_playback() {
    std::lock_guard<std::mutex> life_lk(play_lifecycle_mtx_);
    std::thread to_join;
    {
        std::lock_guard<std::mutex> lk(play_mtx_);
        play_stop_.store(true, std::memory_order_release);
        play_stop_sig_.trigger();
        if (play_thread_.joinable()) {
            to_join = std::move(play_thread_);
        }
    }
    if (to_join.joinable()) {
        to_join.join();
    }
    if (jack_audio_.is_open()) {
        jack_audio_.clear();
    }
}

bool RealHardwareBackend::ensure_jack_open(bool force_now) {
    if (!cfg_.enable_audio) return false;
    if (jack_audio_.is_open()) return true;
    const int64_t now_ms = now_steady_ms();
    int64_t due = next_jack_retry_ms_.load(std::memory_order_acquire);
    if (!force_now && now_ms < due) return false;
    if (!force_now && !next_jack_retry_ms_.compare_exchange_strong(due, now_ms + 2000, std::memory_order_acq_rel)) {
        return jack_audio_.is_open();
    }
    if (force_now) {
        next_jack_retry_ms_.store(now_ms + 2000, std::memory_order_release);
    }
    return jack_audio_.ensure_open("loona_hald_audio");
}

void RealHardwareBackend::tts_feeder_loop() {
    while (true) {
        std::vector<int16_t> slice;
        {
            std::unique_lock<std::mutex> lk(tts_stage_mtx_);
            tts_stage_cv_.wait_for(lk, std::chrono::milliseconds(15), [this]() {
                return tts_feeder_stop_ || (tts_stage_head_ < tts_stage_buf_.size());
            });
            if (tts_feeder_stop_) break;
            if (tts_stage_head_ >= tts_stage_buf_.size()) continue;
            const size_t avail = tts_stage_buf_.size() - tts_stage_head_;
            const size_t batch = std::min<size_t>(avail, 16384U);
            slice.assign(tts_stage_buf_.begin() + static_cast<ptrdiff_t>(tts_stage_head_),
                         tts_stage_buf_.begin() + static_cast<ptrdiff_t>(tts_stage_head_ + batch));
        }
        if (!ensure_jack_open(false)) {
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
            continue;
        }
        const size_t pushed = jack_audio_.push_tts_s16(slice.data(), slice.size(), 1.0f);
        if (pushed > 0) {
            std::lock_guard<std::mutex> lk(tts_stage_mtx_);
            if (tts_stage_head_ + pushed <= tts_stage_buf_.size()) {
                tts_stage_head_ += pushed;
                if (tts_stage_head_ >= tts_stage_buf_.size()) {
                    tts_stage_buf_.clear();
                    tts_stage_head_ = 0;
                } else if (tts_stage_head_ >= 65536U) {
                    tts_stage_buf_.erase(tts_stage_buf_.begin(),
                                         tts_stage_buf_.begin() + static_cast<ptrdiff_t>(tts_stage_head_));
                    tts_stage_head_ = 0;
                }
            }
        } else {
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        }
    }
}

bool RealHardwareBackend::play_material_async(const ResolvedRsp& rsp,
                                              const std::string& mp4_path,
                                              const std::string& txt_path,
                                              uint32_t mode_id,
                                              std::function<void(uint64_t rsp_id)> on_txt_eof,
                                              std::function<void()> on_mp4_eof) {
    std::lock_guard<std::mutex> life_lk(play_lifecycle_mtx_);
    {
        std::thread to_join;
        {
            std::lock_guard<std::mutex> lk(play_mtx_);
            play_stop_.store(true, std::memory_order_release);
            play_stop_sig_.trigger();
            if (play_thread_.joinable()) {
                to_join = std::move(play_thread_);
            }
        }
        if (to_join.joinable()) {
            to_join.join();
        }
        if (jack_audio_.is_open()) {
            jack_audio_.clear();
        }
    }

    (void)ensure_jack_open(false);

    std::lock_guard<std::mutex> lk(play_mtx_);
    play_stop_.store(false, std::memory_order_release);
    play_stop_sig_.reset();
    {
        std::lock_guard<std::mutex> slk(state_mtx_);
        ++state_.playback_count;
    }

    face_theme_.on_clip_started(rsp.info.rsp_name);
    const uint64_t rid = rsp.info.rsp_id;
    PlayOptions opts;
    opts.enable_video       = cfg_.enable_display && rsp.info.is_mp4;
    opts.enable_audio       = cfg_.enable_audio && rsp.info.is_mp4;
    opts.enable_motors      = rsp.info.is_txt;
    opts.enable_leds        = rsp.info.is_txt;
    opts.stop_motors_on_eof = false;
    opts.is_adjust_waist    = rsp.info.is_adjust_waist;
    opts.mode_id            = static_cast<int>(mode_id);
    opts.txt_delay_ms       = rsp.info.delay_time;
    opts.audio_alsa_dev     = cfg_.alsa_dev;
    opts.shared_leds        = leds_.is_open() ? &leds_ : nullptr;
    opts.shared_jack        = jack_audio_.is_open() ? &jack_audio_ : nullptr;
    opts.stop_signal        = &play_stop_sig_;
    if (on_txt_eof) {
        opts.on_txt_eof = [cb = std::move(on_txt_eof), rid]() { cb(rid); };
    }
    opts.on_mp4_eof = std::move(on_mp4_eof);

    try {
        play_thread_ = std::thread([this, mp4_path, txt_path, opts]() {
            if (opts.enable_video) mp4_video_active_.store(true, std::memory_order_release);
            try {
                play_material_synced(mp4_path, txt_path, &mcu_, &display_, opts, play_stop_);
            } catch (const std::exception& e) {
                LOONA_LOGE("hald.media", "play_thread exception: %s", e.what());
            } catch (...) {}
            if (opts.enable_video) mp4_video_active_.store(false, std::memory_order_release);
        });
    } catch (...) {
        return false;
    }
    return true;
}

bool RealHardwareBackend::present_vivideyes_nv12_320x240(const uint8_t* nv12_320x240) {
    if (!display_.is_ready() || !display_powered_.load(std::memory_order_acquire) ||
        mp4_video_active_.load(std::memory_order_acquire)) {
        return false;
    }
    bool ok = display_.send_nv12_320x240_themed(nv12_320x240);
    if (ok) {
        std::lock_guard<std::mutex> lk(state_mtx_);
        ++state_.vivideyes_frames;
    }
    return ok;
}
bool RealHardwareBackend::present_status_nv12_320x240(const uint8_t* nv12_320x240) {
    if (!display_.is_ready() || !nv12_320x240) return false;
    return display_.send_nv12_320x240_centered(nv12_320x240);
}

bool RealHardwareBackend::play_tts_pcm_s16(const int16_t* samples,
                                           size_t count,
                                           int sample_rate,
                                           bool clear_prior) {
    if (!cfg_.enable_audio || !samples || count == 0 || sample_rate < 8000 || sample_rate > 96000) {
        return false;
    }
    if (!ensure_jack_open(false)) {
        LOONA_LOGW("hald.audio", "play_tts_pcm_s16 failed: JACK client unavailable");
        return false;
    }
    const int dst_sr = static_cast<int>(jack_audio_.sample_rate());
    std::vector<int16_t> resampled;
    const int16_t* src = samples;
    size_t n = count;
    if (sample_rate != dst_sr) {
        resample_linear_s16(samples, count, sample_rate, dst_sr, resampled);
        if (resampled.empty()) return false;
        src = resampled.data();
        n = resampled.size();
    }
    constexpr size_t kMaxStageSamples = 16000U * 120U;
    {
        std::lock_guard<std::mutex> lk(tts_stage_mtx_);
        if (clear_prior) {
            tts_stage_buf_.clear();
            tts_stage_head_ = 0;
            jack_audio_.clear_tts();
        }
        size_t pushed_direct = 0;
        if (tts_stage_head_ >= tts_stage_buf_.size()) {
            pushed_direct = jack_audio_.push_tts_s16(src, n, 1.0f);
        }
        if (pushed_direct < n) {
            const size_t rem = n - pushed_direct;
            const size_t cur_staged = tts_stage_buf_.size() - tts_stage_head_;
            const size_t allow = (cur_staged < kMaxStageSamples) ? std::min(rem, kMaxStageSamples - cur_staged) : 0U;
            if (allow > 0) {
                tts_stage_buf_.insert(tts_stage_buf_.end(), src + pushed_direct, src + pushed_direct + allow);
            }
            if (allow < rem) {
                LOONA_LOGW("hald.audio", "TTS staging cap reached; dropped %zu samples", rem - allow);
            }
        }
    }
    tts_stage_cv_.notify_one();
    return true;
}

bool RealHardwareBackend::play_tts_file(const std::string& path, bool clear_prior) {
    std::vector<int16_t> pcm;
    int sr = 16000;
    if (!load_audio_file_to_s16_mono(path, pcm, sr)) return false;
    return play_tts_pcm_s16(pcm.data(), pcm.size(), sr, clear_prior);
}

void RealHardwareBackend::stop_tts_audio() {
    {
        std::lock_guard<std::mutex> lk(tts_stage_mtx_);
        tts_stage_buf_.clear();
        tts_stage_head_ = 0;
    }
    if (jack_audio_.is_open()) {
        jack_audio_.clear_tts();
    }
}

bool RealHardwareBackend::is_tts_playing() const {
    {
        std::lock_guard<std::mutex> lk(tts_stage_mtx_);
        if (tts_stage_head_ < tts_stage_buf_.size()) return true;
    }
    return jack_audio_.is_open() && jack_audio_.tts_buffered_samples() > 0;
}

int RealHardwareBackend::tts_buffered_ms() const {
    size_t staged = 0;
    {
        std::lock_guard<std::mutex> lk(tts_stage_mtx_);
        if (tts_stage_head_ < tts_stage_buf_.size()) {
            staged = tts_stage_buf_.size() - tts_stage_head_;
        }
    }
    const size_t ring_n = jack_audio_.is_open() ? jack_audio_.tts_buffered_samples() : 0U;
    const unsigned int sr = std::max(8000U, audio_sample_rate());
    return static_cast<int>(((staged + ring_n) * 1000ULL) / sr);
}

bool RealHardwareBackend::has_mic_capture() const {
    return jack_audio_.has_capture();
}

void RealHardwareBackend::set_mic_capture_enabled(bool enable) {
    if (enable) (void)ensure_jack_open(false);
    if (jack_audio_.is_open()) {
        jack_audio_.set_capture_enabled(enable);
    }
}

size_t RealHardwareBackend::pop_mic_s16(int16_t* dst, size_t max_samples) {
    if (!jack_audio_.is_open()) return 0;
    return jack_audio_.pop_capture_s16(dst, max_samples);
}

unsigned int RealHardwareBackend::audio_sample_rate() const {
    return jack_audio_.is_open() ? jack_audio_.sample_rate() : 16000U;
}

void RealHardwareBackend::set_current_mode(uint32_t mode_id) {
    std::lock_guard<std::mutex> lk(batt_mtx_);
    batt_filter_.set_current_mode(static_cast<int>(mode_id));
}

void RealHardwareBackend::set_low_battery_config(const LowBatteryConfig& cfg) {
    std::lock_guard<std::mutex> lk(batt_mtx_);
    BatteryChargerFilter::Config bc;
    bc.auto_recharge_enable = cfg.is_auto_recharge;
    bc.recharge_priority = cfg.recharge_priority;
    bc.recharge_battery = cfg.recharge_battery;
    batt_filter_.set_config(bc);
}

void RealHardwareBackend::set_low_power_mode(bool enable) {
    const bool prev = low_power_mode_.exchange(enable, std::memory_order_acq_rel);
    if (prev == enable) return;
    if (enable) {
        const bool bpu_ok = set_bpu_power(false);
        const bool cpu_ok = set_cpu_governor("powersave");
        LOONA_LOGI("hald.power", "Low-power mode ENABLED (cpu_powersave=%d, bpu_off=%d, poll=50/500ms)",
                   cpu_ok ? 1 : 0, bpu_ok ? 1 : 0);
    } else {
        const bool cpu_ok = set_cpu_governor("ondemand");
        const bool bpu_ok = set_bpu_power(true);
        LOONA_LOGI("hald.power", "Low-power mode DISABLED (cpu_ondemand=%d, bpu_on=%d, poll=10/100ms)",
                   cpu_ok ? 1 : 0, bpu_ok ? 1 : 0);
    }
}

bool RealHardwareBackend::is_low_power_mode() const {
    return low_power_mode_.load(std::memory_order_acquire);
}

void RealHardwareBackend::reset_low_power_cache() {
    low_power_mode_.store(false, std::memory_order_release);
}

// ============================================================================
// MockHardwareBackend (--mock-hw realistic offline simulator)
// ============================================================================
MockHardwareBackend::MockHardwareBackend(double playback_scale)
    : playback_scale_(playback_scale) {
    state_.is_mock = true;
    state_.battery_raw_pct = 85;
    state_.battery_calibrated_pct = static_cast<int>(calibrate_battery_percent(85));
    state_.charge_status = 0;
    state_.charge_type = 0;
    state_.touch_gpio = 1;
    state_.motors.waist_left_angle = 300;
    state_.motors.waist_right_angle = 300;
    state_.motors.ear_left_angle = 1500;
    state_.motors.ear_right_angle = 1500;
    state_.imu.az = 16384; // 1g upright
    state_.th1520_kws_phrases = th1520_default_wake_phrases().size();
}

MockHardwareBackend::~MockHardwareBackend() {
    stop();
}

void MockHardwareBackend::emit_sensor_events(const std::vector<SensorEvent>& evs) {
    if (!on_event_) return;
    for (const auto& se : evs) {
        HaldEvent he;
        he.is_inner = se.is_inner;
        he.code = se.code;
        he.param = se.param;
        on_event_(he);
    }
}

bool MockHardwareBackend::start(EventCallback on_event) {
    stop();
    on_event_ = std::move(on_event);
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        mcu_sleeping_ = false;
        mock_yaw_deg_ = static_cast<double>(state_.imu_yaw);
        touch_filter_.reset();
        mcu_decoder_.reset();
        batt_filter_.reset();
        std::vector<SensorEvent> init_evs;
        batt_filter_.update_charge_type(0, init_evs);
        batt_filter_.update_battery_raw(85, init_evs);
    }
    running_.store(true, std::memory_order_release);
    try {
        mock_tick_thread_ = std::thread([this]() {
            std::vector<SensorEvent> evs;
            int64_t prev_ms = now_steady_ms();
            while (running_.load(std::memory_order_acquire)) {
                std::this_thread::sleep_for(std::chrono::milliseconds(20));
                if (!running_.load(std::memory_order_acquire)) break;
                evs.clear();
                const int64_t t_ms = now_steady_ms();
                const double dt = std::max(0.005, std::min(0.100, static_cast<double>(t_ms - prev_ms) * 0.001));
                prev_ms = t_ms;
                {
                    std::lock_guard<std::mutex> lk(state_mtx_);
                    if (!mcu_sleeping_ &&
                        (state_.motors.wheel_left_speed != 0 || state_.motors.wheel_right_speed != 0)) {
                        const double vl = wheel_dev_to_mps(state_.motors.wheel_left_speed);
                        const double vr = wheel_dev_to_mps(state_.motors.wheel_right_speed);
                        const double w_radps = (vr - vl) / 0.135;
                        mock_yaw_deg_ += w_radps * (180.0 / 3.14159265358979323846) * dt / kImuYawDegPerCount;
                        while (mock_yaw_deg_ > 180.0) mock_yaw_deg_ -= 360.0;
                        while (mock_yaw_deg_ <= -180.0) mock_yaw_deg_ += 360.0;
                        const int yi = static_cast<int>(std::lround(mock_yaw_deg_));
                        state_.imu_yaw = static_cast<int16_t>(std::max(-180, std::min(180, yi)));
                    }
                    touch_filter_.tick(t_ms, evs);
                    mcu_decoder_.tick(t_ms, evs);
                }
                if (!evs.empty()) emit_sensor_events(evs);
            }
        });
    } catch (...) {
        running_.store(false, std::memory_order_release);
        stop();
        return false;
    }
    return true;
}

void MockHardwareBackend::stop() {
    if (running_.exchange(false, std::memory_order_acq_rel)) {
        if (mock_tick_thread_.joinable()) mock_tick_thread_.join();
    }
    stop_playback();
}

bool MockHardwareBackend::query_motors(MotorTelemetry& out, int) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    out = state_.motors;
    return true;
}

bool MockHardwareBackend::query_imu(ImuSample& out, int) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    out = state_.imu;
    return true;
}

bool MockHardwareBackend::query_imu_yaw(int16_t& out_yaw, int) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    out_yaw = state_.imu_yaw;
    return true;
}

bool MockHardwareBackend::query_odometry(std::array<uint8_t, 6>& out_odom, int) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    out_odom.fill(0);
    write_le16(out_odom.data() + 0, static_cast<int16_t>(odom_l_ & 0xFFFF));
    write_le16(out_odom.data() + 2, static_cast<int16_t>(odom_r_ & 0xFFFF));
    write_le16(out_odom.data() + 4, state_.imu_yaw);
    return true;
}

bool MockHardwareBackend::query_status(int& raw_code, int& mapped_status, int) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    raw_code = state_.posture_raw;
    switch (raw_code) {
        case 0: mapped_status = 1; break;
        case 1:
        case 2: mapped_status = 3; break;
        case 3: mapped_status = 4; break;
        default: mapped_status = 0; break;
    }
    return true;
}

uint32_t MockHardwareBackend::motion_commands() const {
    return mock_motion_commands_.load(std::memory_order_acquire);
}

HardwareSensorState MockHardwareBackend::sensor_state() const {
    std::lock_guard<std::mutex> lk(state_mtx_);
    return state_;
}

bool MockHardwareBackend::set_wheel_left_speed(int16_t left) {
    left = std::max<int16_t>(kWheelDevMin, std::min<int16_t>(kWheelDevMax, left));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.motors.wheel_left_speed = left;
    odom_l_ += left / 10;
    state_.motors.wheel_left_location = static_cast<int16_t>(odom_l_ & 0xFFFF);
    return true;
}

bool MockHardwareBackend::set_wheel_right_speed(int16_t right) {
    right = std::max<int16_t>(kWheelDevMin, std::min<int16_t>(kWheelDevMax, right));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.motors.wheel_right_speed = right;
    odom_r_ += right / 10;
    state_.motors.wheel_right_location = static_cast<int16_t>(odom_r_ & 0xFFFF);
    return true;
}

bool MockHardwareBackend::set_wheel_speeds_full(int16_t left, int16_t right) {
    left = std::max<int16_t>(kWheelDevMin, std::min<int16_t>(kWheelDevMax, left));
    right = std::max<int16_t>(kWheelDevMin, std::min<int16_t>(kWheelDevMax, right));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    if (left != 0 || right != 0) mock_motion_commands_.fetch_add(1, std::memory_order_acq_rel);
    state_.motors.wheel_left_speed = left;
    state_.motors.wheel_right_speed = right;
    odom_l_ += left / 10;
    odom_r_ += right / 10;
    state_.motors.wheel_left_location = static_cast<int16_t>(odom_l_ & 0xFFFF);
    state_.motors.wheel_right_location = static_cast<int16_t>(odom_r_ & 0xFFFF);
    return true;
}

bool MockHardwareBackend::stop_wheels() {
    return set_wheel_speeds_full(0, 0);
}

bool MockHardwareBackend::lock_wheel_left(bool lock) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.wheel_left_locked = lock;
    if (lock) state_.motors.wheel_left_speed = 0;
    return true;
}

bool MockHardwareBackend::lock_wheel_right(bool lock) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.wheel_right_locked = lock;
    if (lock) state_.motors.wheel_right_speed = 0;
    return true;
}

bool MockHardwareBackend::lock_wheels(bool l, bool r) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.wheel_left_locked = l;
    state_.wheel_right_locked = r;
    if (l) state_.motors.wheel_left_speed = 0;
    if (r) state_.motors.wheel_right_speed = 0;
    return true;
}

bool MockHardwareBackend::set_waist_left_angle(int16_t l) {
    l = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistAngleMax, l));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.motors.waist_left_angle = l;
    return true;
}

bool MockHardwareBackend::set_waist_right_angle(int16_t r) {
    r = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistAngleMax, r));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.motors.waist_right_angle = r;
    return true;
}

bool MockHardwareBackend::set_waist_angles(int16_t l, int16_t r) {
    l = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistAngleMax, l));
    r = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistAngleMax, r));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.motors.waist_left_angle = l;
    state_.motors.waist_right_angle = r;
    return true;
}

bool MockHardwareBackend::set_ear_left_angle(int16_t l) {
    l = std::max<int16_t>(kEarAngleMin, std::min<int16_t>(kEarAngleMax, l));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.motors.ear_left_angle = l;
    return true;
}

bool MockHardwareBackend::set_ear_right_angle(int16_t r) {
    r = std::max<int16_t>(kEarAngleMin, std::min<int16_t>(kEarAngleMax, r));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.motors.ear_right_angle = r;
    return true;
}

bool MockHardwareBackend::set_ear_angles(int16_t l, int16_t r) {
    l = std::max<int16_t>(kEarAngleMin, std::min<int16_t>(kEarAngleMax, l));
    r = std::max<int16_t>(kEarAngleMin, std::min<int16_t>(kEarAngleMax, r));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.motors.ear_left_angle = l;
    state_.motors.ear_right_angle = r;
    return true;
}

bool MockHardwareBackend::turn_to_angle(int16_t deg_signed) {
    deg_signed = std::max<int16_t>(-180, std::min<int16_t>(180, deg_signed));
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    if (deg_signed != 0) mock_motion_commands_.fetch_add(1, std::memory_order_acq_rel);
    int yaw = static_cast<int>(state_.imu_yaw) + deg_signed;
    while (yaw > 180) yaw -= 360;
    while (yaw <= -180) yaw += 360;
    state_.imu_yaw = static_cast<int16_t>(yaw);
    mock_yaw_deg_ = static_cast<double>(yaw);
    return true;
}

bool MockHardwareBackend::set_follow_mode(bool) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    return !mcu_sleeping_;
}
bool MockHardwareBackend::set_odom_mode(bool) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    return !mcu_sleeping_;
}
bool MockHardwareBackend::send_mcu_raw(McuCmd, const uint8_t*, size_t) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    return !mcu_sleeping_;
}
bool MockHardwareBackend::send_mcu_query_raw(McuCmd cmd,
                                             const uint8_t*,
                                             size_t,
                                             std::vector<uint8_t>& rx_out,
                                             int) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    if (cmd == McuCmd::QueryImuCorr) {
        // 2 x int16 LE (0, 0) for libIMUCorrection.so callback_read(0x36)
        rx_out = {0, 0, 0, 0};
        return true;
    }
    rx_out.clear();
    return true;
}

bool MockHardwareBackend::set_ear_leds(uint8_t left, uint8_t right) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    state_.left_led_pwm = std::min<uint8_t>(100, left);
    state_.right_led_pwm = std::min<uint8_t>(100, right);
    return true;
}

bool MockHardwareBackend::set_lcd_brightness(uint8_t val) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    brightness_ = std::min<uint8_t>(100, val);
    state_.lcd_brightness = brightness_;
    return true;
}

bool MockHardwareBackend::get_lcd_brightness(uint8_t& out_val) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    out_val = brightness_;
    return true;
}

bool MockHardwareBackend::sleep_mcu() {
    std::lock_guard<std::mutex> lk(state_mtx_);
    mcu_sleeping_ = true;
    state_.pick_fall_enabled = false;
    return true;
}
bool MockHardwareBackend::wake_mcu() {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) {
        mcu_sleeping_ = false;
        mcu_decoder_.reset();
        state_.posture_raw = 0;
        state_.pick_fall_enabled = false;
    }
    return true;
}

int MockHardwareBackend::run_deep_sleep_cycle(int) {
    std::this_thread::sleep_for(std::chrono::milliseconds(700));
    std::lock_guard<std::mutex> lk(state_mtx_);
    return mock_wake_src_;
}

bool MockHardwareBackend::send_script_stop_line() {
    return stop_wheels();
}

bool MockHardwareBackend::set_pick_fall_detection(bool enable) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    if (mcu_sleeping_) return false;
    state_.pick_fall_enabled = enable;
    return true;
}

bool MockHardwareBackend::unlock_waist_motor() {
    std::lock_guard<std::mutex> lk(state_mtx_);
    return !mcu_sleeping_;
}

bool MockHardwareBackend::set_th1520_mode(bool fullspeed, float thresh) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    state_.th1520_fullspeed = fullspeed;
    state_.th1520_thresh = thresh;
    state_.th1520_kws_phrases = custom_wake_phrases_.empty()
                                    ? th1520_default_wake_phrases().size()
                                    : custom_wake_phrases_.size();
    return true;
}

bool MockHardwareBackend::set_th1520_wake_phrases(const std::vector<Th1520WakePhrase>& phrases,
                                                  float thresh,
                                                  size_t* out_applied) {
    if (out_applied) *out_applied = 0;
    std::vector<Th1520WakePhrase> sanitized;
    sanitized.reserve(phrases.size());
    for (const auto& p : phrases) {
        if (!p.phonemes.empty()) {
            sanitized.push_back(p);
        }
    }
    std::lock_guard<std::mutex> lk(state_mtx_);
    custom_wake_phrases_ = sanitized;
    if (thresh > 0.0f && std::isfinite(thresh)) {
        state_.th1520_thresh = std::max(0.35f, std::min(0.98f, thresh));
    }
    const size_t applied = custom_wake_phrases_.empty()
                               ? th1520_default_wake_phrases().size()
                               : custom_wake_phrases_.size();
    state_.th1520_kws_phrases = applied;
    if (out_applied) *out_applied = applied;
    return true;
}

std::vector<Th1520WakePhrase> MockHardwareBackend::get_th1520_wake_phrases() const {
    std::lock_guard<std::mutex> lk(state_mtx_);
    return custom_wake_phrases_.empty() ? th1520_default_wake_phrases() : custom_wake_phrases_;
}

bool MockHardwareBackend::set_volume(uint8_t vol) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    volume_ = std::min<uint8_t>(100, vol);
    return true;
}

bool MockHardwareBackend::get_volume(uint8_t& out_vol) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    out_vol = volume_;
    return true;
}

void MockHardwareBackend::stop_playback() {
    std::lock_guard<std::mutex> life_lk(play_lifecycle_mtx_);
    std::thread to_join;
    {
        std::lock_guard<std::mutex> lk(play_mtx_);
        play_stop_.store(true, std::memory_order_release);
        play_cv_.notify_all();
        if (play_thread_.joinable()) {
            to_join = std::move(play_thread_);
        }
    }
    if (to_join.joinable()) {
        to_join.join();
    }
}

bool MockHardwareBackend::play_material_async(const ResolvedRsp& rsp,
                                              const std::string&,
                                              const std::string& txt_path,
                                              uint32_t mode_id,
                                              std::function<void(uint64_t rsp_id)> on_txt_eof,
                                              std::function<void()> on_mp4_eof) {
    std::lock_guard<std::mutex> life_lk(play_lifecycle_mtx_);
    {
        std::thread to_join;
        {
            std::lock_guard<std::mutex> lk(play_mtx_);
            play_stop_.store(true, std::memory_order_release);
            play_cv_.notify_all();
            if (play_thread_.joinable()) {
                to_join = std::move(play_thread_);
            }
        }
        if (to_join.joinable()) {
            to_join.join();
        }
    }

    // Load real .txt if present on disk so transition math & final waist pose are genuinely exercised!
    TxtScript script;
    bool have_txt = false;
    if (rsp.info.is_txt && !txt_path.empty()) {
        std::string err;
        have_txt = load_txt_script(txt_path, script, err);
    }

    int16_t end_wl = 300;
    int16_t end_wr = 300;
    int sim_ms = 20;
    if (have_txt && !script.frames.empty()) {
        int16_t cur_wl = 300, cur_wr = 300;
        {
            std::lock_guard<std::mutex> lk(state_mtx_);
            cur_wl = state_.motors.waist_left_angle;
            cur_wr = state_.motors.waist_right_angle;
        }
        if (rsp.info.is_adjust_waist == 1) {
            apply_waist_adjust_offset(script, cur_wl);
        } else {
            apply_waist_transition(script, cur_wl, cur_wr, (mode_id == 80) ? 50 : 20);
        }
        end_wl = script.frames.back().motor_words[2];
        end_wr = script.frames.back().motor_words[3];
        sim_ms = std::max(5, static_cast<int>(script.duration_sec() * 1000.0 * playback_scale_));
    } else if (rsp.info.rsp_duration > 0) {
        sim_ms = std::max(5, static_cast<int>(rsp.info.rsp_duration * playback_scale_));
    }

    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        ++state_.playback_count;
    }

    face_theme_.on_clip_started(rsp.info.rsp_name);
    const uint64_t rid = rsp.info.rsp_id;
    const bool is_txt = rsp.info.is_txt;
    const bool is_mp4 = rsp.info.is_mp4;
    const bool has_end_waist = (have_txt && !script.frames.empty());

    std::lock_guard<std::mutex> lk(play_mtx_);
    play_stop_.store(false, std::memory_order_release);
    try {
        play_thread_ = std::thread([this, sim_ms, end_wl, end_wr, has_end_waist, rid, is_txt, is_mp4,
                                    on_txt_eof = std::move(on_txt_eof),
                                    on_mp4_eof = std::move(on_mp4_eof)]() {
            try {
            bool preempted = false;
            {
                std::unique_lock<std::mutex> wlk(play_mtx_);
                play_cv_.wait_for(wlk, std::chrono::milliseconds(sim_ms), [this]() {
                    return play_stop_.load(std::memory_order_acquire) ||
                           !running_.load(std::memory_order_acquire);
                });
                preempted = play_stop_.load(std::memory_order_acquire) ||
                            !running_.load(std::memory_order_acquire);
            }
            if (preempted) {
                stop_wheels();
                return;
            }
            {
                std::lock_guard<std::mutex> slk(state_mtx_);
                if (has_end_waist) {
                    state_.motors.waist_left_angle = end_wl;
                    state_.motors.waist_right_angle = end_wr;
                }
                state_.motors.wheel_left_speed = 0;
                state_.motors.wheel_right_speed = 0;
            }
            if (!play_stop_.load(std::memory_order_acquire) && is_mp4 && on_mp4_eof) on_mp4_eof();
            if (!play_stop_.load(std::memory_order_acquire) && is_txt && on_txt_eof) on_txt_eof(rid);
            } catch (...) {}
        });
    } catch (...) {
        return false;
    }
    return true;
}

bool MockHardwareBackend::present_vivideyes_nv12_320x240(const uint8_t* nv12_320x240) {
    if (!nv12_320x240) return false;
    std::lock_guard<std::mutex> lk(state_mtx_);
    ++state_.vivideyes_frames;
    return true;
}

bool MockHardwareBackend::present_status_nv12_320x240(const uint8_t* nv12_320x240) {
    return nv12_320x240 != nullptr;
}

bool MockHardwareBackend::play_tts_pcm_s16(const int16_t* samples,
                                           size_t count,
                                           int sample_rate,
                                           bool clear_prior) {
    if (!samples || count == 0 || sample_rate < 8000 || sample_rate > 96000) return false;
    const int64_t dur_ms = std::max<int64_t>(
        20, static_cast<int64_t>((count * 1000ULL) / static_cast<uint64_t>(sample_rate)));
    const int64_t scaled_ms = std::max<int64_t>(
        20, static_cast<int64_t>(static_cast<double>(dur_ms) * std::max(0.02, playback_scale_)));
    std::lock_guard<std::mutex> lk(mock_audio_mtx_);
    const int64_t now = now_steady_ms();
    if (clear_prior || mock_tts_end_ms_ < now) {
        mock_tts_end_ms_ = now + scaled_ms;
    } else {
        mock_tts_end_ms_ += scaled_ms;
    }
    return true;
}

bool MockHardwareBackend::play_tts_file(const std::string& path, bool clear_prior) {
    std::vector<int16_t> pcm;
    int sr = 16000;
    if (!load_audio_file_to_s16_mono(path, pcm, sr)) return false;
    return play_tts_pcm_s16(pcm.data(), pcm.size(), sr, clear_prior);
}

void MockHardwareBackend::stop_tts_audio() {
    std::lock_guard<std::mutex> lk(mock_audio_mtx_);
    mock_tts_end_ms_ = 0;
}

bool MockHardwareBackend::is_tts_playing() const {
    std::lock_guard<std::mutex> lk(mock_audio_mtx_);
    return mock_tts_end_ms_ > now_steady_ms();
}

int MockHardwareBackend::tts_buffered_ms() const {
    std::lock_guard<std::mutex> lk(mock_audio_mtx_);
    const int64_t rem = mock_tts_end_ms_ - now_steady_ms();
    return (rem > 0) ? static_cast<int>(rem) : 0;
}

void MockHardwareBackend::set_mic_capture_enabled(bool enable) {
    std::lock_guard<std::mutex> lk(mock_audio_mtx_);
    mock_mic_enabled_ = enable;
    if (!enable) {
        mock_mic_buf_.clear();
        mock_mic_head_ = 0;
    }
}

size_t MockHardwareBackend::pop_mic_s16(int16_t* dst, size_t max_samples) {
    if (!dst || max_samples == 0) return 0;
    std::lock_guard<std::mutex> lk(mock_audio_mtx_);
    if (!mock_mic_enabled_ || mock_mic_head_ >= mock_mic_buf_.size()) return 0;
    const size_t avail = mock_mic_buf_.size() - mock_mic_head_;
    const size_t take = std::min(avail, max_samples);
    std::memcpy(dst, mock_mic_buf_.data() + mock_mic_head_, take * sizeof(int16_t));
    mock_mic_head_ += take;
    if (mock_mic_head_ >= mock_mic_buf_.size()) {
        mock_mic_buf_.clear();
        mock_mic_head_ = 0;
    }
    return take;
}

void MockHardwareBackend::mock_push_mic_s16(const int16_t* samples, size_t count) {
    if (!samples || count == 0) return;
    std::lock_guard<std::mutex> lk(mock_audio_mtx_);
    if (mock_mic_buf_.size() + count > 262144U) return;
    mock_mic_buf_.insert(mock_mic_buf_.end(), samples, samples + count);
}

void MockHardwareBackend::set_current_mode(uint32_t mode_id) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    batt_filter_.set_current_mode(static_cast<int>(mode_id));
}

void MockHardwareBackend::set_low_battery_config(const LowBatteryConfig& cfg) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    BatteryChargerFilter::Config bc;
    bc.auto_recharge_enable = cfg.is_auto_recharge;
    bc.recharge_priority = cfg.recharge_priority;
    bc.recharge_battery = cfg.recharge_battery;
    batt_filter_.set_config(bc);
}

void MockHardwareBackend::set_low_power_mode(bool enable) {
    low_power_mode_.store(enable, std::memory_order_release);
}

bool MockHardwareBackend::is_low_power_mode() const {
    return low_power_mode_.load(std::memory_order_acquire);
}

void MockHardwareBackend::reset_low_power_cache() {
    low_power_mode_.store(false, std::memory_order_release);
}

void MockHardwareBackend::mock_set_battery(int raw_pct, int charge_type) {
    std::vector<SensorEvent> evs;
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        if (charge_type >= 0) {
            state_.charge_type = charge_type;
            state_.charge_status = (charge_type > 0) ? 1 : 0;
            batt_filter_.update_charge_type(charge_type, evs);
        }
        if (raw_pct >= 0) {
            const uint16_t raw16 = static_cast<uint16_t>(std::min(raw_pct, 100));
            state_.battery_raw_pct = raw_pct;
            state_.battery_calibrated_pct = static_cast<int>(calibrate_battery_percent(raw16));
            batt_filter_.update_battery_raw(raw16, evs);
        }
    }
    emit_sensor_events(evs);
}

void MockHardwareBackend::mock_set_touch_gpio(int gpio_val) {
    std::vector<SensorEvent> evs;
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.touch_gpio = gpio_val;
        touch_filter_.update(gpio_val, now_steady_ms(), evs);
    }
    emit_sensor_events(evs);
}

void MockHardwareBackend::mock_set_posture(uint8_t up_down) {
    std::vector<SensorEvent> evs;
    {
        std::lock_guard<std::mutex> lk(state_mtx_);
        state_.posture_raw = static_cast<int>(up_down);
        SpiFrame f;
        f.cmd_id = static_cast<uint16_t>(McuCmd::ReportRobotStatus);
        f.payload = {0, up_down, 0, 0, 0, 0, 0, 0, 0};
        mcu_decoder_.decode_frame(f, now_steady_ms(), evs);
    }
    emit_sensor_events(evs);
}

void MockHardwareBackend::mock_set_waist(int16_t left, int16_t right) {
    std::lock_guard<std::mutex> lk(state_mtx_);
    state_.motors.waist_left_angle = left;
    state_.motors.waist_right_angle = right;
}

} // namespace loona_hal
