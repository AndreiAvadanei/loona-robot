#pragma once

#include "loona_hal/behavior_engine.hpp"
#include "loona_hal/display_player.hpp"
#include "loona_hal/face_theme_engine.hpp"
#include "loona_hal/lpc54113_client.hpp"
#include "loona_hal/material_db.hpp"
#include "loona_hal/sensor_filters.hpp"
#include "loona_hal/sysfs_hw.hpp"
#include "loona_hal/th1520_client.hpp"

#include <array>
#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace loona_hal {

struct HardwareSensorState {
    int battery_raw_pct        = 85;
    int battery_calibrated_pct = 84;
    int charge_status          = 0;
    int charge_type            = 0; // 0=none, 1=USB, 2=dock
    int touch_gpio             = 1; // active-low: 1=released, 0=touched
    int left_led_pwm           = 0;
    int right_led_pwm          = 0;
    int lcd_brightness         = 80;
    int posture_raw            = 0; // 0=upright, 1/2=fallen, 3=picked-up
    bool pick_fall_enabled     = false;
    MotorTelemetry motors{};
    ImuSample imu{};
    int16_t imu_yaw            = 0;
    uint64_t vivideyes_frames  = 0;
    uint64_t playback_count    = 0;
    bool wheel_left_locked     = false;
    bool wheel_right_locked    = false;
    bool th1520_fullspeed      = true;
    float th1520_thresh        = kTh1520ThreshFullspeed;
    std::string th1520_version;
    size_t th1520_kws_phrases  = 0;
    bool is_mock               = false;
};

struct HaldEvent {
    bool is_inner        = false;
    int32_t code         = 0;
    std::vector<uint8_t> param;
    bool has_doa         = false;
    int16_t doa_body_deg = 0;
};

// Abstract hardware interface implemented by RealHardwareBackend and MockHardwareBackend
class IHardwareBackend {
public:
    using EventCallback = std::function<void(const HaldEvent&)>;

    virtual ~IHardwareBackend() = default;

    virtual bool start(EventCallback on_event) = 0;
    virtual void stop() = 0;
    virtual bool is_mock() const = 0;

    // NavigationRead / Telemetry queries
    virtual bool query_motors(MotorTelemetry& out, int timeout_ms = 50) = 0;
    virtual bool query_imu(ImuSample& out, int timeout_ms = 50) = 0;
    virtual bool query_imu_yaw(int16_t& out_yaw, int timeout_ms = 50) = 0;
    virtual bool query_odometry(std::array<uint8_t, 6>& out_odom, int timeout_ms = 50) = 0;
    virtual bool query_status(int& raw_code, int& mapped_status, int timeout_ms = 50) = 0;
    virtual HardwareSensorState sensor_state() const = 0;
    // Changes whenever anything commands the wheels: lets SLAM notice that the robot moved without it
    virtual uint32_t motion_commands() const { return 0; }

    // NavigationWrite / Actuator commands (always physically clamped)
    virtual bool set_wheel_left_speed(int16_t left) = 0;
    virtual bool set_wheel_right_speed(int16_t right) = 0;
    virtual bool set_wheel_speeds_full(int16_t left, int16_t right) = 0;
    virtual bool stop_wheels() = 0;
    virtual bool lock_wheel_left(bool lock) = 0;
    virtual bool lock_wheel_right(bool lock) = 0;
    virtual bool lock_wheels(bool lock_left, bool lock_right) = 0;
    virtual bool set_waist_left_angle(int16_t left) = 0;
    virtual bool set_waist_right_angle(int16_t right) = 0;
    virtual bool set_waist_angles(int16_t left, int16_t right) = 0;
    virtual bool set_ear_left_angle(int16_t left) = 0;
    virtual bool set_ear_right_angle(int16_t right) = 0;
    virtual bool set_ear_angles(int16_t left, int16_t right) = 0;
    virtual bool turn_to_angle(int16_t deg_signed) = 0;
    virtual bool set_follow_mode(bool enable) = 0;
    virtual bool set_odom_mode(bool enable) = 0;
    virtual bool send_mcu_raw(McuCmd cmd, const uint8_t* data, size_t len) = 0;
    virtual bool send_mcu_query_raw(McuCmd cmd,
                                    const uint8_t* tx,
                                    size_t tx_len,
                                    std::vector<uint8_t>& rx_out,
                                    int timeout_ms = 100) {
        (void)cmd; (void)tx; (void)tx_len; (void)rx_out; (void)timeout_ms;
        return false;
    }
    virtual bool set_ear_leds(uint8_t left, uint8_t right) = 0;
    virtual bool set_lcd_brightness(uint8_t val) { (void)val; return true; }
    virtual bool get_lcd_brightness(uint8_t& out_val) { out_val = 80; return true; }
    virtual bool sleep_mcu() { return true; }
    virtual bool wake_mcu() { return true; }
    virtual bool reinit_display_after_resume() { return true; }
    // Executes real Linux kernel Suspend-to-RAM (rtcwake -s <sec> -m mem).
    // Returns /tmp/wakeup_src code (0=RTC, 1=PowerKey, 2=USB, 3=Dock, 4=TH1520, 5=Wi-Fi, 6=Touch) or -1 on error.
    // On wake_src != 0, Wi-Fi (wl PM 0) & quiet display pipeline are restored immediately; on wake_src == 0
    // hardware stays quiet until the caller either loops back to rtcwake or calls restore_after_deep_sleep().
    virtual int run_deep_sleep_cycle(int seconds) { (void)seconds; return 1; }
    virtual void restore_after_deep_sleep(bool keep_low_power = false) { (void)keep_low_power; }
    virtual void set_sensor_poll_paused(bool paused) { (void)paused; }
    virtual bool send_script_stop_line() = 0;
    virtual bool set_pick_fall_detection(bool enable) { (void)enable; return true; }
    virtual bool unlock_waist_motor() { return true; }

    // TH1520 audio DSP mode, live multilingual wake phrases & ALSA speaker volume (Master Playback Volume numid=4)
    virtual bool set_th1520_mode(bool fullspeed, float thresh) = 0;
    virtual bool set_th1520_wake_phrases(const std::vector<Th1520WakePhrase>& phrases,
                                         float thresh = -1.0f,
                                         size_t* out_applied = nullptr) = 0;
    virtual std::vector<Th1520WakePhrase> get_th1520_wake_phrases() const {
        return th1520_default_wake_phrases();
    }
    virtual bool set_volume(uint8_t vol) = 0;
    virtual bool get_volume(uint8_t& out_vol) = 0;
    // Live distortion-free speaker loudness boost (1.0 .. 2.5, default 1.6 -> anim=boost, tts=boost*1.65 + tanh soft-limiter)
    virtual void set_audio_boost(float boost) {
        boost = std::max(1.0f, std::min(2.5f, boost));
        audio_boost_.store(boost, std::memory_order_release);
    }
    // Loudness of the robot's own sounds (not speech) relative to normal, 0..1
    virtual void set_background_gain(float gain) { (void)gain; }
    virtual float get_audio_boost() const {
        return audio_boost_.load(std::memory_order_acquire);
    }

    // Preemptible 3-stream animation playback (.mp4 + audio + .txt)
    virtual bool play_material_async(const ResolvedRsp& rsp,
                                     const std::string& mp4_path,
                                     const std::string& txt_path,
                                     uint32_t mode_id,
                                     std::function<void(uint64_t rsp_id)> on_txt_eof,
                                     std::function<void()> on_mp4_eof) = 0;
    virtual void stop_playback() = 0;

    // Direct zero-LVGL VividEyes / Status UI 320x240 NV12 frame render
    virtual bool present_vivideyes_nv12_320x240(const uint8_t* nv12_320x240) = 0;
    virtual bool present_status_nv12_320x240(const uint8_t* nv12_320x240) {
        return present_vivideyes_nv12_320x240(nv12_320x240);
    }

    // Dedicated duplex voice audio (TTS playback with auto-ducking + JACK mic capture)
    virtual bool play_tts_pcm_s16(const int16_t* samples,
                                  size_t count,
                                  int sample_rate = 16000,
                                  bool clear_prior = true) {
        (void)samples; (void)count; (void)sample_rate; (void)clear_prior;
        return false;
    }
    virtual bool play_tts_file(const std::string& path, bool clear_prior = true) {
        (void)path; (void)clear_prior;
        return false;
    }
    virtual void stop_tts_audio() {}
    virtual bool is_tts_playing() const { return false; }
    virtual int tts_buffered_ms() const { return 0; }
    virtual int64_t last_anim_audio_ms() const { return 0; }
    virtual int64_t last_anim_loud_ms() const { return 0; }
    virtual int64_t last_tts_audio_ms() const { return 0; }
    virtual bool has_mic_capture() const { return false; }
    virtual void set_mic_capture_enabled(bool enable) { (void)enable; }
    virtual size_t pop_mic_s16(int16_t* dst, size_t max_samples) {
        (void)dst; (void)max_samples;
        return 0;
    }
    virtual unsigned int audio_sample_rate() const { return 16000U; }

    // Notify hardware sensor filters (e.g. BatteryChargerFilter) of active controller mode & config
    virtual void set_current_mode(uint32_t mode_id) { (void)mode_id; }
    virtual void set_low_battery_config(const LowBatteryConfig& cfg) { (void)cfg; }

    // Non-suspend low-power mode (CHARGE_FG / SLEEP): CPU powersave, BPU off, slower I2C polling
    virtual void set_low_power_mode(bool enable) { (void)enable; }
    virtual bool is_low_power_mode() const { return false; }
    virtual void reset_low_power_cache() {}

    // Real-time procedural eye & face theme engine (available on both real & mock HW)
    FaceThemeEngine& face_theme() { return face_theme_; }
    const FaceThemeEngine& face_theme() const { return face_theme_; }

    // Mock-only sensor & mic injection hooks (no-op on real hardware)
    virtual void mock_set_battery(int raw_pct, int charge_type) { (void)raw_pct; (void)charge_type; }
    virtual void mock_set_touch_gpio(int gpio_val) { (void)gpio_val; }
    virtual void mock_set_posture(uint8_t up_down) { (void)up_down; }
    virtual void mock_set_waist(int16_t left, int16_t right) { (void)left; (void)right; }
    virtual void mock_push_mic_s16(const int16_t* samples, size_t count) {
        (void)samples; (void)count;
    }

protected:
    FaceThemeEngine face_theme_;
    std::atomic<float> audio_boost_{1.6f};
};

struct RealHwConfig {
    std::string spi_dev    = "/dev/spidev2.0";
    std::string lpc_int    = "/dev/lpc54113";
    std::string th1520_dev = "/dev/ttyS3";
    std::string pwrkey_dev = "/dev/input/event0";
    std::string alsa_dev   = "loop2jack";
    bool enable_display    = true;
    bool enable_audio      = true;
    bool enable_th1520     = true;
};

class RealHardwareBackend final : public IHardwareBackend {
public:
    explicit RealHardwareBackend(RealHwConfig cfg = {});
    ~RealHardwareBackend() override;

    bool start(EventCallback on_event) override;
    void stop() override;
    bool is_mock() const override { return false; }

    bool query_motors(MotorTelemetry& out, int timeout_ms = 50) override;
    bool query_imu(ImuSample& out, int timeout_ms = 50) override;
    bool query_imu_yaw(int16_t& out_yaw, int timeout_ms = 50) override;
    bool query_odometry(std::array<uint8_t, 6>& out_odom, int timeout_ms = 50) override;
    bool query_status(int& raw_code, int& mapped_status, int timeout_ms = 50) override;
    HardwareSensorState sensor_state() const override;
    uint32_t motion_commands() const override;

    bool set_wheel_left_speed(int16_t left) override;
    bool set_wheel_right_speed(int16_t right) override;
    bool set_wheel_speeds_full(int16_t left, int16_t right) override;
    bool stop_wheels() override;
    bool lock_wheel_left(bool lock) override;
    bool lock_wheel_right(bool lock) override;
    bool lock_wheels(bool lock_left, bool lock_right) override;
    bool set_waist_left_angle(int16_t left) override;
    bool set_waist_right_angle(int16_t right) override;
    bool set_waist_angles(int16_t left, int16_t right) override;
    bool set_ear_left_angle(int16_t left) override;
    bool set_ear_right_angle(int16_t right) override;
    bool set_ear_angles(int16_t left, int16_t right) override;
    bool turn_to_angle(int16_t deg_signed) override;
    bool set_follow_mode(bool enable) override;
    bool set_odom_mode(bool enable) override;
    bool send_mcu_raw(McuCmd cmd, const uint8_t* data, size_t len) override;
    bool send_mcu_query_raw(McuCmd cmd,
                            const uint8_t* tx,
                            size_t tx_len,
                            std::vector<uint8_t>& rx_out,
                            int timeout_ms = 100) override;
    bool set_ear_leds(uint8_t left, uint8_t right) override;
    bool set_lcd_brightness(uint8_t val) override;
    bool get_lcd_brightness(uint8_t& out_val) override;
    bool sleep_mcu() override;
    bool wake_mcu() override;
    bool reinit_display_after_resume() override;
    int run_deep_sleep_cycle(int seconds) override;
    void restore_after_deep_sleep(bool keep_low_power = false) override;
    void set_sensor_poll_paused(bool paused) override;
    bool send_script_stop_line() override;
    bool set_pick_fall_detection(bool enable) override;
    bool unlock_waist_motor() override;

    bool set_th1520_mode(bool fullspeed, float thresh) override;
    bool set_th1520_wake_phrases(const std::vector<Th1520WakePhrase>& phrases,
                                 float thresh = -1.0f,
                                 size_t* out_applied = nullptr) override;
    std::vector<Th1520WakePhrase> get_th1520_wake_phrases() const override;
    bool set_volume(uint8_t vol) override;
    bool get_volume(uint8_t& out_vol) override;
    void set_audio_boost(float boost) override;
    void set_background_gain(float gain) override { jack_audio_.set_background_gain(gain); }

    bool play_material_async(const ResolvedRsp& rsp,
                             const std::string& mp4_path,
                             const std::string& txt_path,
                             uint32_t mode_id,
                             std::function<void(uint64_t rsp_id)> on_txt_eof,
                             std::function<void()> on_mp4_eof) override;
    void stop_playback() override;
    bool present_vivideyes_nv12_320x240(const uint8_t* nv12_320x240) override;
    bool present_status_nv12_320x240(const uint8_t* nv12_320x240) override;
    bool play_tts_pcm_s16(const int16_t* samples,
                          size_t count,
                          int sample_rate = 16000,
                          bool clear_prior = true) override;
    bool play_tts_file(const std::string& path, bool clear_prior = true) override;
    void stop_tts_audio() override;
    bool is_tts_playing() const override;
    int tts_buffered_ms() const override;
    int64_t last_anim_audio_ms() const override { return jack_audio_.last_anim_audio_ms(); }
    int64_t last_anim_loud_ms() const override { return jack_audio_.last_anim_loud_ms(); }
    int64_t last_tts_audio_ms() const override { return jack_audio_.last_tts_audio_ms(); }
    bool has_mic_capture() const override;
    void set_mic_capture_enabled(bool enable) override;
    size_t pop_mic_s16(int16_t* dst, size_t max_samples) override;
    unsigned int audio_sample_rate() const override;
    void set_current_mode(uint32_t mode_id) override;
    void set_low_battery_config(const LowBatteryConfig& cfg) override;
    void set_low_power_mode(bool enable) override;
    bool is_low_power_mode() const override;
    void reset_low_power_cache() override;

private:
    void sensor_poll_loop();
    void tts_feeder_loop();
    bool start_th1520_rx();
    bool ensure_jack_open(bool force_now = false);
    void emit_sensor_events(const std::vector<SensorEvent>& evs);

    RealHwConfig cfg_;
    EventCallback on_event_;
    std::atomic<bool> running_{false};
    std::atomic<bool> accept_events_{false};
    std::atomic<bool> th1520_asr_inited_{false};
    std::atomic<int64_t> next_jack_retry_ms_{0};
    std::atomic<bool> mp4_video_active_{false};
    std::atomic<bool> display_powered_{true};
    std::atomic<bool> sensor_poll_paused_{false};
    std::atomic<bool> low_power_mode_{false};
    std::atomic<bool> deep_sleep_hw_dirty_{false};

    Lpc54113Client mcu_;
    Th1520Client th1520_;
    DisplayOutput display_;
    JackAudioClient jack_audio_;
    SysfsLedController leds_;
    PowerKeyMonitor pwrkey_;

    std::mutex mcu_dec_mtx_;
    McuEventDecoder mcu_decoder_;
    TouchFlagFilter touch_filter_;
    std::mutex batt_mtx_;
    BatteryChargerFilter batt_filter_;

    std::thread sensor_thread_;

    // Non-blocking TTS staging queue + feeder thread so arbitrary-length TTS (>32s) never truncates
    mutable std::mutex tts_stage_mtx_;
    std::condition_variable tts_stage_cv_;
    std::vector<int16_t> tts_stage_buf_;
    size_t tts_stage_head_ = 0;
    bool tts_feeder_stop_ = false;
    std::thread tts_feeder_thread_;

    std::mutex play_lifecycle_mtx_; // serializes stop_playback / play_material_async (no thread overwrite!)
    std::mutex th1520_op_mtx_;      // serializes multi-step fullspeed/oneway + SetWorkParam sequences
    std::mutex play_mtx_;
    StopSignal play_stop_sig_;
    std::atomic<bool> play_stop_{false};
    std::thread play_thread_;

    mutable std::mutex state_mtx_;
    HardwareSensorState state_{};
    std::vector<Th1520WakePhrase> custom_wake_phrases_;
};

// Realistic offline simulator (--mock-hw) for 100% offline integration testing & benchmarking
class MockHardwareBackend : public IHardwareBackend { // tests derive from it to script sensor faults
public:
    // playback_scale: 0.01 = 100x faster animation playback in tests; 0.0 = instant 5ms playback
    explicit MockHardwareBackend(double playback_scale = 0.02);
    ~MockHardwareBackend() override;

    bool start(EventCallback on_event) override;
    void stop() override;
    bool is_mock() const override { return true; }

    bool query_motors(MotorTelemetry& out, int timeout_ms = 50) override;
    bool query_imu(ImuSample& out, int timeout_ms = 50) override;
    bool query_imu_yaw(int16_t& out_yaw, int timeout_ms = 50) override;
    bool query_odometry(std::array<uint8_t, 6>& out_odom, int timeout_ms = 50) override;
    bool query_status(int& raw_code, int& mapped_status, int timeout_ms = 50) override;
    HardwareSensorState sensor_state() const override;
    uint32_t motion_commands() const override;

    bool set_wheel_left_speed(int16_t left) override;
    bool set_wheel_right_speed(int16_t right) override;
    bool set_wheel_speeds_full(int16_t left, int16_t right) override;
    bool stop_wheels() override;
    bool lock_wheel_left(bool lock) override;
    bool lock_wheel_right(bool lock) override;
    bool lock_wheels(bool lock_left, bool lock_right) override;
    bool set_waist_left_angle(int16_t left) override;
    bool set_waist_right_angle(int16_t right) override;
    bool set_waist_angles(int16_t left, int16_t right) override;
    bool set_ear_left_angle(int16_t left) override;
    bool set_ear_right_angle(int16_t right) override;
    bool set_ear_angles(int16_t left, int16_t right) override;
    bool turn_to_angle(int16_t deg_signed) override;
    bool set_follow_mode(bool enable) override;
    bool set_odom_mode(bool enable) override;
    bool send_mcu_raw(McuCmd cmd, const uint8_t* data, size_t len) override;
    bool send_mcu_query_raw(McuCmd cmd,
                            const uint8_t* tx,
                            size_t tx_len,
                            std::vector<uint8_t>& rx_out,
                            int timeout_ms = 100) override;
    bool set_ear_leds(uint8_t left, uint8_t right) override;
    bool set_lcd_brightness(uint8_t val) override;
    bool get_lcd_brightness(uint8_t& out_val) override;
    bool sleep_mcu() override;
    bool wake_mcu() override;
    bool reinit_display_after_resume() override { return true; }
    int run_deep_sleep_cycle(int seconds) override;
    void set_sensor_poll_paused(bool paused) override { (void)paused; }
    bool send_script_stop_line() override;
    bool set_pick_fall_detection(bool enable) override;
    bool unlock_waist_motor() override;

    bool set_th1520_mode(bool fullspeed, float thresh) override;
    bool set_th1520_wake_phrases(const std::vector<Th1520WakePhrase>& phrases,
                                 float thresh = -1.0f,
                                 size_t* out_applied = nullptr) override;
    std::vector<Th1520WakePhrase> get_th1520_wake_phrases() const override;
    bool set_volume(uint8_t vol) override;
    bool get_volume(uint8_t& out_vol) override;

    bool play_material_async(const ResolvedRsp& rsp,
                             const std::string& mp4_path,
                             const std::string& txt_path,
                             uint32_t mode_id,
                             std::function<void(uint64_t rsp_id)> on_txt_eof,
                             std::function<void()> on_mp4_eof) override;
    void stop_playback() override;
    bool present_vivideyes_nv12_320x240(const uint8_t* nv12_320x240) override;
    bool present_status_nv12_320x240(const uint8_t* nv12_320x240) override;
    bool play_tts_pcm_s16(const int16_t* samples,
                          size_t count,
                          int sample_rate = 16000,
                          bool clear_prior = true) override;
    bool play_tts_file(const std::string& path, bool clear_prior = true) override;
    void stop_tts_audio() override;
    bool is_tts_playing() const override;
    int tts_buffered_ms() const override;
    bool has_mic_capture() const override { return true; }
    void set_mic_capture_enabled(bool enable) override;
    size_t pop_mic_s16(int16_t* dst, size_t max_samples) override;
    unsigned int audio_sample_rate() const override { return 16000U; }
    void set_current_mode(uint32_t mode_id) override;
    void set_low_battery_config(const LowBatteryConfig& cfg) override;
    void set_low_power_mode(bool enable) override;
    bool is_low_power_mode() const override;
    void reset_low_power_cache() override;

    void mock_set_battery(int raw_pct, int charge_type) override;
    void mock_set_touch_gpio(int gpio_val) override;
    void mock_set_posture(uint8_t up_down) override;
    void mock_set_waist(int16_t left, int16_t right) override;
    void mock_push_mic_s16(const int16_t* samples, size_t count) override;

private:
    void emit_sensor_events(const std::vector<SensorEvent>& evs);

    double playback_scale_ = 0.02;
    EventCallback on_event_;
    std::atomic<bool> running_{false};
    std::atomic<bool> low_power_mode_{false};

    mutable std::mutex state_mtx_;
    HardwareSensorState state_{};
    std::vector<Th1520WakePhrase> custom_wake_phrases_;
    uint8_t volume_ = 60;
    uint8_t brightness_ = 80;
    bool mcu_sleeping_ = false;
    int mock_wake_src_ = 1;
    int32_t odom_l_ = 0;
    int32_t odom_r_ = 0;
    double mock_yaw_deg_ = 0.0;
    std::atomic<uint32_t> mock_motion_commands_{0};
    TouchFlagFilter touch_filter_;
    BatteryChargerFilter batt_filter_;
    McuEventDecoder mcu_decoder_;

    std::mutex play_lifecycle_mtx_; // serializes stop_playback / play_material_async (no thread overwrite!)
    std::mutex play_mtx_;
    std::condition_variable play_cv_;
    std::atomic<bool> play_stop_{false};
    std::thread play_thread_;
    std::thread mock_tick_thread_;

    mutable std::mutex mock_audio_mtx_;
    int64_t mock_tts_end_ms_ = 0;
    bool mock_mic_enabled_ = false;
    std::vector<int16_t> mock_mic_buf_;
    size_t mock_mic_head_ = 0;
};

} // namespace loona_hal
