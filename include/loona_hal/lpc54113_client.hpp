#pragma once

#include "loona_hal/spi_protocol.hpp"

#include <array>
#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace loona_hal {

struct UnsolicitedStatus {
    bool valid           = false;
    uint8_t flags0       = 0;
    uint8_t up_down      = 0; // pickup / put-down state
    uint8_t posture      = 0;
    uint8_t head_lowest  = 0;
    uint64_t rx_count    = 0;
};

// Linux SPI transport to NXP LPC54113 Motion MCU (/dev/spidev2.0 + /dev/lpc54113 SIGUSR1)
// Matches MII_app 14-byte chunking (0xfae3e0) with a zero-allocation TX ring buffer.
class Lpc54113Client {
public:
    Lpc54113Client();
    ~Lpc54113Client();

    Lpc54113Client(const Lpc54113Client&) = delete;
    Lpc54113Client& operator=(const Lpc54113Client&) = delete;

    // Opens /dev/spidev2.0 (mode 0, 8b, 2 MHz) and /dev/lpc54113 (SIGUSR1 interrupt),
    // starts TX/RX worker threads and optional 500 ms MCU heartbeat.
    bool start(const std::string& spi_dev = "/dev/spidev2.0",
               const std::string& int_dev = "/dev/lpc54113",
               uint32_t speed_hz = 2000000,
               bool enable_heartbeat = true);

    void stop();
    bool is_running() const { return running_.load(std::memory_order_acquire); }

    // Wait until all queued SPI TX packets have been clocked out onto the bus
    bool flush_tx(int timeout_ms = 200);

    // Zero-allocation fire-and-forget command (mirrors SerialMessage::send)
    bool send_raw(McuCmd cmd, const uint8_t* payload, size_t payload_len);
    bool send(McuCmd cmd, const std::vector<uint8_t>& payload) {
        return send_raw(cmd, payload.data(), payload.size());
    }

    // Request/response matched by msg_seq (mirrors SerialMessage::send_and_wait)
    bool send_and_wait_raw(McuCmd cmd,
                           const uint8_t* payload,
                           size_t payload_len,
                           std::vector<uint8_t>& reply_payload,
                           int timeout_ms = 100);
    bool send_and_wait(McuCmd cmd,
                       const std::vector<uint8_t>& payload,
                       std::vector<uint8_t>& reply_payload,
                       int timeout_ms = 100) {
        return send_and_wait_raw(cmd, payload.data(), payload.size(), reply_payload, timeout_ms);
    }

    bool query_motors(MotorTelemetry& out, int timeout_ms = 100);
    bool query_imu(ImuSample& out, int timeout_ms = 100);
    bool query_imu_yaw(int16_t& out_yaw, int timeout_ms = 100);
    bool query_odometry(std::array<uint8_t, 6>& out_odom, int timeout_ms = 100);
    bool query_status(int& raw_code, int& mapped_status, int timeout_ms = 100);

    // Motor convenience helpers (with verified physical safety bounds)
    bool set_wheel_speeds(int16_t left, int16_t right);      // PoC clamp +-400
    bool set_wheel_speeds_full(int16_t left, int16_t right); // full [-1024, +1023] for navigation
    bool stop_wheels();
    bool lock_wheel_left(bool lock);
    bool lock_wheel_right(bool lock);
    bool lock_wheels(bool lock_left, bool lock_right);
    bool set_ear_angles(int16_t left, int16_t right);
    bool set_waist_angles(int16_t left, int16_t right);
    bool set_waist_left_angle(int16_t left);
    bool set_waist_right_angle(int16_t right);
    bool turn_to_angle(int16_t deg_signed); // MCU 0x001b DOA body orient (-180..+180)
    bool set_follow_mode(bool enable, int timeout_ms = 20);  // MCU 0x0047 (3 retries x 20 ms)
    bool set_odom_mode(bool enable, int timeout_ms = 20);    // MCU 0x0048 (3 retries x 20 ms)
    bool sleep_mcu();                                        // MCU 0x000d (0B empty payload)
    bool send_script_stop_line();
    bool set_pick_fall_detection(bool enable);               // MCU 0x0001 cols[8]=101, cols[9]=0/1 (2x, 10ms)
    bool unlock_waist_motor(int timeout_ms = 50);

    // Heartbeat battery % provider (defaults to reading sysfs CW2015 if unset)
    void set_battery_provider(std::function<uint8_t()> fn);

    // Optional callback for unsolicited MCU frames
    void set_unsolicited_callback(std::function<void(const SpiFrame&)> cb);

    UnsolicitedStatus latest_unsolicited() const;
    // Grows with every command that can turn the wheels, whoever sent it (scripts, behaviors, navigation)
    uint32_t motion_commands() const { return motion_commands_.load(std::memory_order_acquire); }
    uint64_t valid_rx_frames() const { return unpacker_.valid_frames(); }
    uint64_t crc_error_count() const { return unpacker_.crc_errors(); }

    // Called from POSIX SIGUSR1 signal handler (async-signal-safe)
    static void handle_sigusr1();

private:
    static constexpr size_t kTxRingCap  = 128;
    static constexpr size_t kTxMaxBytes = 288; // handles all frames + 256B IRQ clock-out

    struct TxSlot {
        uint16_t len = 0;
        uint8_t data[kTxMaxBytes];
    };

    struct PendingReply {
        std::mutex mtx;
        std::condition_variable cv;
        bool in_use = false;
        bool ready = false;
        uint32_t seq = 0;
        std::vector<uint8_t> payload;
    };

    static constexpr size_t kWaitPoolSize = 8;

    void stop_threads_locked();
    void stop_locked();
    void transfer_loop();
    void irq_rx_loop();
    void heartbeat_loop();
    size_t spi_xfer_chunked(const uint8_t* tx, uint8_t* rx, size_t len, bool ignore_running = false);
    bool enqueue_tx_bytes(const uint8_t* wire, size_t len);
    void on_decoded_frame(const SpiFrame& frame);
    bool note_motion(McuCmd cmd, const uint8_t* payload, size_t payload_len); // true if it turns the wheels
    bool encode_and_enqueue(McuCmd cmd, const uint8_t* payload, size_t payload_len);

    std::mutex lifecycle_mtx_;
    int spi_fd_ = -1;
    int lpc_fd_ = -1;
#ifdef __linux__
    uint32_t speed_hz_ = 2000000;
    bool enable_heartbeat_ = true;
#endif
    bool irq_mode_ = false;

    std::atomic<bool> running_{false};
    std::atomic<uint32_t> seq_{1};
    std::atomic<uint32_t> pending_waiters_{0};
    std::atomic<uint32_t> motion_commands_{0};
    std::mutex release_mtx_; // keeps the tracker in the same order as the frames
    WheelReleaseTracker wheel_release_;

    std::mutex tx_mtx_;
    std::condition_variable tx_cv_;
    std::condition_variable tx_drain_cv_;
    std::array<TxSlot, kTxRingCap> tx_ring_{};
    size_t tx_head_ = 0;
    size_t tx_tail_ = 0;
    size_t tx_count_ = 0;
    bool tx_in_flight_ = false;
    uint32_t tx_drain_waiters_ = 0;

    std::mutex wait_mtx_;
    std::array<PendingReply, kWaitPoolSize> wait_pool_{};
    std::map<uint32_t, std::shared_ptr<PendingReply>> waiting_overflow_;

    std::mutex hb_mtx_;
    std::condition_variable hb_cv_;

    mutable std::mutex status_mtx_;
    UnsolicitedStatus unsolicited_;
    std::function<void(const SpiFrame&)> unsolicited_cb_;
    std::function<uint8_t()> battery_provider_;

    SpiStreamUnpacker unpacker_;
    std::thread transfer_thread_;
    std::thread irq_thread_;
    std::thread heartbeat_thread_;
};

} // namespace loona_hal
