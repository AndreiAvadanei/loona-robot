#pragma once

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <vector>

namespace loona_hal {

class Lpc54113Client;
class SysfsLedController;
class FaceThemeEngine;

// Condition-variable backed stop signal for <0.1 ms playback preemption
class StopSignal {
public:
    void reset() {
        std::lock_guard<std::mutex> lk(mtx_);
        stopped_.store(false, std::memory_order_release);
    }

    void trigger() {
        std::function<void()> hook;
        {
            std::lock_guard<std::mutex> lk(mtx_);
            stopped_.store(true, std::memory_order_release);
            hook = on_trigger_;
        }
        cv_.notify_all();
        if (hook) {
            try { hook(); } catch (...) {}
        }
    }

    // Registers an optional callback invoked when trigger() fires (use weak_ptr captures for safety)
    void set_on_trigger(std::function<void()> fn) {
        bool already = false;
        std::function<void()> fire_fn;
        {
            std::lock_guard<std::mutex> lk(mtx_);
            on_trigger_ = std::move(fn);
            already = stopped_.load(std::memory_order_acquire);
            if (already) fire_fn = on_trigger_;
        }
        if (already && fire_fn) {
            try { fire_fn(); } catch (...) {}
        }
    }

    void clear_on_trigger() {
        std::lock_guard<std::mutex> lk(mtx_);
        on_trigger_ = nullptr;
    }

    bool stopped() const {
        return stopped_.load(std::memory_order_acquire);
    }

    void wait_until(std::chrono::steady_clock::time_point target,
                    const std::atomic<bool>& stop_flag) {
        std::unique_lock<std::mutex> lk(mtx_);
        while (!stopped_.load(std::memory_order_acquire) &&
               !stop_flag.load(std::memory_order_acquire)) {
            const auto now = std::chrono::steady_clock::now();
            if (now >= target) break;
            const auto step = std::min(target, now + std::chrono::milliseconds(50));
            cv_.wait_until(lk, step, [&]() {
                return stopped_.load(std::memory_order_acquire) ||
                       stop_flag.load(std::memory_order_acquire);
            });
        }
    }

private:
    std::mutex mtx_;
    std::condition_variable cv_;
    std::atomic<bool> stopped_{false};
    std::function<void()> on_trigger_;
};

// 320x256 NV12 -> 256x320 NV12 90-degree clockwise rotation (tiled + AArch64 NEON)
void rotate_nv12_320x256_cw90(const uint8_t* src_nv12, uint8_t* dst_nv12);

// Direct 320x240 NV12 (VividEyes) -> 256x320 NV12 CW90 rotation into the visible HB_VOT
// crop columns x' in [0..239] (zero intermediate padding copy, zero 8px crop/bar offset!)
void rotate_nv12_320x240_cw90_to_256x320(const uint8_t* src_nv12, uint8_t* dst_nv12);

// Fused single-pass 320x256 YUV420P -> 256x320 NV12 CW90 rotation (tiled + AArch64 NEON).
// Skips sws_scale completely for all standard Loona 320x256 yuv420p .mp4 animations!
void yuv420p_to_nv12_cw90(const uint8_t* src_y, int y_stride,
                          const uint8_t* src_u, int u_stride,
                          const uint8_t* src_v, int v_stride,
                          uint8_t* dst_nv12);

// Hardware MIPI display backend using /lib/hbmedia/libhbmedia.so (HB_VOT_*) via dlopen,
// double-buffered (64-byte aligned), with graceful fallback to /dev/fb0.
class DisplayOutput {
public:
    DisplayOutput() = default;
    ~DisplayOutput();

    DisplayOutput(const DisplayOutput&) = delete;
    DisplayOutput& operator=(const DisplayOutput&) = delete;

    bool init();
    // Post-Suspend-to-RAM HB_VOT hardware pipeline re-initialization (matches lv_port_disp_vot_reinit_perf @ 0x11d9750)
    bool reinit_vot();
    void close();
    bool is_ready() const;
    std::string backend_name() const;

    // Attach optional real-time FaceThemeEngine (transforms MP4 & VividEyes, never Screen Studio cards)
    void set_face_theme(FaceThemeEngine* theme);

    // Sends a 320x256 landscape NV12 frame (rotated 90 deg CW to 256x320)
    bool send_nv12_320x256(const uint8_t* nv12_320x256);

    // Zero-LVGL fast path for Status UI / Screen Studio (320x240 NV12, NEVER themed!)
    bool send_nv12_320x240_centered(const uint8_t* nv12_320x240);

    // Zero-LVGL fast path for libvivideyes.so (320x240 NV12 @ 25 FPS, applies FaceThemeEngine if active)
    bool send_nv12_320x240_themed(const uint8_t* nv12_320x240);

    // Zero-intermediate fast path directly from FFmpeg YUV420P AVFrame planes
    bool send_yuv420p_320x256(const uint8_t* y, int y_stride,
                              const uint8_t* u, int u_stride,
                              const uint8_t* v, int v_stride);

    // Clears screen to black
    void clear_black();

private:
    bool init_vot();
    bool init_fb();
    void close_locked();
    void clear_black_locked();
    bool send_nv12_320x256_locked(const uint8_t* nv12_320x256);
    bool present_rotated_buffer(const uint8_t* rot_nv12, uint32_t fb_vis_w = 256);

    mutable std::mutex present_mtx_;
    void* hbmedia_dl_ = nullptr;
    std::vector<void*> preload_dl_;
    bool vot_ready_   = false;
    int  fb_fd_       = -1;
    void* fb_map_     = nullptr;
    size_t fb_size_   = 0;
    uint32_t fb_w_    = 0;
    uint32_t fb_h_    = 0;
    uint32_t fb_bpp_  = 0;
    uint32_t fb_stride_ = 0;
    size_t fb_pan_off_ = 0;
    uint8_t fb_b_off_ = 0;
    uint8_t fb_g_off_ = 1;
    uint8_t fb_r_off_ = 2;
    uint8_t fb_a_off_ = 3;

    // Double-buffered 64-byte aligned NV12 buffers (256*320*3/2 = 122,880 B each)
    uint8_t* rot_buf_[2] = {nullptr, nullptr};
    int back_idx_ = 0;
    FaceThemeEngine* face_theme_ = nullptr;

#ifdef __linux__
    // Function pointers loaded from libhbmedia.so
    int (*fn_set_pub_attr_)(int, const void*)        = nullptr;
    int (*fn_enable_)(int)                           = nullptr;
    int (*fn_disable_)(int)                          = nullptr;
    int (*fn_set_layer_attr_)(int, const void*)      = nullptr;
    int (*fn_enable_layer_)(int)                     = nullptr;
    int (*fn_disable_layer_)(int)                    = nullptr;
    int (*fn_set_chn_attr_)(int, int, const void*)   = nullptr;
    int (*fn_set_chn_crop_)(int, int, const void*)   = nullptr;
    int (*fn_enable_chn_)(int, int)                  = nullptr;
    int (*fn_disable_chn_)(int, int)                 = nullptr; // optional
    int (*fn_show_chn_)(int, int)                    = nullptr;
    int (*fn_hide_chn_)(int, int)                    = nullptr;
#endif
    int (*fn_send_frame_)(int, int, const void*, int) = nullptr;
};

// Runtime-dlopen native libjack.so.0 duplex audio client (matches stock jackPlayer @ 0xc42f00..0xc45800):
// - Zero compile-time libjack-dev dependency (dlopen("libjack.so.0", RTLD_LAZY | RTLD_LOCAL))
// - JackNoStartServer: never spawns a stray jackd; cleanly falls back to ALSA if jackd is absent
// - Dual lock-free SPSC output ringbuffers: animation audio (ring_) + TTS voice (tts_ring_)
//   with automatic 0.15x animation ducking whenever TTS is playing + instant preemption clear
// - Lock-free SPSC mic capture ringbuffer (cap_ring_) from system:capture_1 (0% idle overhead)
class JackAudioClient {
public:
    static constexpr size_t kRingCap    = 262144; // power of 2 (~16.38s @ 16 kHz)
    static constexpr size_t kTtsRingCap = 524288; // power of 2 (~32.77s @ 16 kHz)
    static constexpr size_t kCapRingCap = 131072; // power of 2 (~8.19s @ 16 kHz)

    JackAudioClient();
    ~JackAudioClient();

    JackAudioClient(const JackAudioClient&) = delete;
    JackAudioClient& operator=(const JackAudioClient&) = delete;

    bool open(const std::string& client_name = "loona_hald_audio");
    // Lock-guarded reconnect: returns true immediately if already open & healthy (never tears down live client)
    bool ensure_open(const std::string& client_name = "loona_hald_audio");
    void close();
    bool is_open() const {
        return active_.load(std::memory_order_acquire) &&
               !shutdown_seen_.load(std::memory_order_acquire);
    }
    bool has_capture() const {
        return is_open() && capture_connected_.load(std::memory_order_acquire);
    }
    unsigned int sample_rate() const { return sample_rate_.load(std::memory_order_acquire); }

    // Animation audio producer API (thread-safe via producer_mtx_; RT callback is 100% lock-free)
    size_t push_s16(const int16_t* samples, size_t count, float gain = 1.0f);
    void clear(); // instant lock-free preemption drop (RT callback skips all prior queued samples)
    size_t buffered_samples() const;

    // Dedicated TTS/voice output channel (ducks animation audio automatically; instant barge-in clear)
    size_t push_tts_s16(const int16_t* samples, size_t count, float gain = 1.0f);
    void clear_tts();
    size_t tts_buffered_samples() const;

    // Microphone capture API (single consumer thread; RT callback pushes only when enabled)
    void set_capture_enabled(bool enable);
    bool is_capture_enabled() const { return cap_enabled_.load(std::memory_order_acquire); }
    size_t pop_capture_s16(int16_t* dst, size_t max_samples);

    // Live speaker loudness boost + smooth tanh soft-limiter (anim_gain=1.0..2.5, tts_gain=1.0..4.2).
    // Default (1.0, 1.0) is pure unity passthrough (backward-compatible with existing unit tests).
    void set_output_boost(float anim_gain, float tts_gain);
    // Quieter robot sounds while music from another program plays. Applied after the limiter, so 0.5 is half of what
    // is normally heard; speech is not touched.
    void set_background_gain(float g) {
        background_gain_.store(std::max(0.0f, std::min(1.0f, g)), std::memory_order_release);
    }
    float anim_boost() const { return anim_boost_.load(std::memory_order_acquire); }
    float tts_boost() const  { return tts_boost_.load(std::memory_order_acquire); }
    // Steady-clock ms of most recent genuinely audible speaker output (peak + RMS) on animation / TTS channels
    int64_t last_anim_audio_ms() const { return last_anim_audio_ms_.load(std::memory_order_acquire); }
    int64_t last_anim_loud_ms() const  { return last_anim_loud_ms_.load(std::memory_order_acquire); }
    int64_t last_tts_audio_ms() const  { return last_tts_audio_ms_.load(std::memory_order_acquire); }

    // Direct RT-side helpers (called by jack_process_cb AND unit/TSan tests)
    size_t pop_floats_rt(float* dst, size_t nframes);
    size_t pop_mixed_floats_rt(float* dst, size_t nframes);
    size_t push_capture_floats_rt(const float* src, size_t nframes);

private:
    bool open_locked(const std::string& client_name);
    void close_locked();
    static int jack_process_cb(uint32_t nframes, void* arg);
    static void jack_shutdown_cb(void* arg);

    mutable std::mutex producer_mtx_;
    mutable std::mutex tts_producer_mtx_;
    mutable std::mutex cap_consumer_mtx_;
    void* jack_dl_     = nullptr;
    void* client_      = nullptr;
    void* out_port_    = nullptr;
    void* in_port_     = nullptr;
    std::atomic<bool> active_{false};
    std::atomic<bool> capture_connected_{false};
    std::atomic<bool> shutdown_seen_{false};
    std::atomic<unsigned int> sample_rate_{16000U};

    // Function pointers from libjack.so.0
    int   (*fn_deactivate_)(void*) = nullptr;
    int   (*fn_close_)(void*)      = nullptr;
    void* (*fn_port_get_buffer_)(void*, uint32_t) = nullptr;

    // SPSC Ring 1: Animation audio output
    std::vector<float> ring_;
    std::atomic<uint64_t> write_pos_{0};
    std::atomic<uint64_t> drop_target_{0};
    std::atomic<uint64_t> read_pos_{0};

    // SPSC Ring 2: Dedicated TTS voice output + smooth per-sample ducking envelope (RT-only state)
    std::vector<float> tts_ring_;
    std::atomic<uint64_t> tts_write_pos_{0};
    std::atomic<uint64_t> tts_drop_target_{0};
    std::atomic<uint64_t> tts_read_pos_{0};
    float duck_gain_ = 1.0f;
    int duck_hold_samples_ = 0;
    std::atomic<float> background_gain_{1.0f};
    float background_now_ = 1.0f; // RT-only: follows background_gain_ without a click
    std::atomic<float> anim_boost_{1.0f};
    std::atomic<float> tts_boost_{1.0f};
    std::atomic<int64_t> last_anim_audio_ms_{0};
    std::atomic<int64_t> last_anim_loud_ms_{0};
    std::atomic<int64_t> last_tts_audio_ms_{0};
    std::atomic<uint64_t> cap_overruns_{0};

    // SPSC Ring 3: Microphone input capture (RT producer -> capture worker consumer)
    std::vector<float> cap_ring_;
    std::atomic<bool> cap_enabled_{false};
    std::atomic<uint64_t> cap_write_pos_{0};
    std::atomic<uint64_t> cap_read_pos_{0};
};

struct PlayOptions {
    bool enable_video     = true;
    bool enable_audio     = true;
    bool enable_motors      = true;
    bool enable_leds        = true;
    bool stop_motors_on_eof = true; // true for standalone CLI; false for daemon chained playback (matches SendScriptTool)
    bool prefer_jack        = true; // prefer native libjack.so.0 (~20 ms) over ALSA loop2jack (~128 ms)
    int is_adjust_waist     = 0;    // 1 = delta-shift waist (skip TransitionGenerator); 0 = TransitionGenerator
    int mode_id           = 1;    // 80 (Accompany) uses N=50 transition frames; all others use N=20
    int txt_delay_ms      = 0;    // response_table.delay_time ms offset before starting .txt stream
    double video_fps      = 0.0;  // 0 = auto from MP4 PTS/time_base (fallback 24.0)
    std::string audio_alsa_dev = "loop2jack"; // fallback ALSA device if JACK is unavailable
    SysfsLedController* shared_leds = nullptr; // optional persistent LED controller (avoids re-opening sysfs)
    JackAudioClient* shared_jack    = nullptr; // optional persistent JACK client (zero reconnect gap between clips)
    StopSignal* stop_signal = nullptr;         // optional CV-backed stop signal for instant preemption
    std::function<void()> on_txt_eof; // fired ONLY on normal .txt EOF (emits 99999)
    std::function<void()> on_mp4_eof; // fired ONLY on normal .mp4 EOF (emits 99998)
};

// Synchronized 3-stream animation player (.mp4 video + .mp4 audio + .txt 100 Hz motors/LEDs)
// Uses direct in-process libavformat/libavcodec/libswresample + ALSA libasound.
bool play_material_synced(const std::string& mp4_path,
                          const std::string& txt_path,
                          Lpc54113Client* mcu,
                          DisplayOutput* display,
                          const PlayOptions& opts,
                          std::atomic<bool>& stop_flag);

// Offline MP4 decode + fused YUV420P->CW90 NV12 + AAC->S16_LE benchmark/verifier
// (runs with zero hardware required; used by --bench-mp4 and AArch64 rootfs tests)
struct Mp4BenchStats {
    uint64_t video_frames    = 0;
    uint64_t audio_samples   = 0; // mono S16_LE samples produced
    int video_w              = 0;
    int video_h              = 0;
    bool used_fast_yuv_path  = false;
    double total_ms          = 0.0;
    double video_decode_ms   = 0.0;
    double video_rotate_ms   = 0.0;
    double audio_decode_ms   = 0.0;
};

bool has_inprocess_av_support();
bool verify_hbmedia_dlopen(std::string& detail);
bool verify_jack_dlopen(std::string& detail);
bool benchmark_mp4_decode(const std::string& mp4_path,
                          uint64_t max_video_frames,
                          Mp4BenchStats& stats,
                          std::string& err);

} // namespace loona_hal
