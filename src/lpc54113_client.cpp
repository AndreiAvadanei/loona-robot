#include "loona_hal/lpc54113_client.hpp"
#include "loona_hal/sysfs_hw.hpp"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <unistd.h>

#ifdef __linux__
#include <linux/spi/spidev.h>
#include <semaphore.h>
#include <sys/ioctl.h>
#endif

namespace loona_hal {

namespace {

#ifdef __linux__
sem_t g_lpc_irq_sem;
std::once_flag g_lpc_sem_once;
std::atomic<bool> g_lpc_sem_ready{false};

void lpc_sigusr1_trampoline(int, siginfo_t*, void*) {
    Lpc54113Client::handle_sigusr1();
}
#endif

} // namespace

void Lpc54113Client::handle_sigusr1() {
#ifdef __linux__
    if (g_lpc_sem_ready.load(std::memory_order_acquire)) {
        sem_post(&g_lpc_irq_sem);
    }
#endif
}

Lpc54113Client::Lpc54113Client() = default;

Lpc54113Client::~Lpc54113Client() {
    stop();
}

void Lpc54113Client::set_battery_provider(std::function<uint8_t()> fn) {
    std::lock_guard<std::mutex> lk(status_mtx_);
    battery_provider_ = std::move(fn);
}

void Lpc54113Client::set_unsolicited_callback(std::function<void(const SpiFrame&)> cb) {
    std::lock_guard<std::mutex> lk(status_mtx_);
    unsolicited_cb_ = std::move(cb);
}

UnsolicitedStatus Lpc54113Client::latest_unsolicited() const {
    std::lock_guard<std::mutex> lk(status_mtx_);
    return unsolicited_;
}

bool Lpc54113Client::start(const std::string& spi_dev,
                           const std::string& int_dev,
                           uint32_t speed_hz,
                           bool enable_heartbeat) {
#ifndef __linux__
    (void)spi_dev;
    (void)int_dev;
    (void)speed_hz;
    (void)enable_heartbeat;
    std::fprintf(stderr, "[lpc54113] SPI hardware is only available on Linux target.\n");
    return false;
#else
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    stop_locked();
    {
        std::lock_guard<std::mutex> rlk(release_mtx_);
        wheel_release_.reset();
    }
    if (speed_hz == 0) {
        std::fprintf(stderr, "[lpc54113] invalid speed_hz = 0\n");
        return false;
    }
    speed_hz_ = speed_hz;
    enable_heartbeat_ = enable_heartbeat;

    // 1. Register SIGUSR1 handler BEFORE opening /dev/lpc54113 so an immediately asserted
    //    MCU IRQ cannot terminate the process with default SIGUSR1 disposition.
    if (!int_dev.empty()) {
        std::call_once(g_lpc_sem_once, []() {
            sem_init(&g_lpc_irq_sem, 0, 0);
            g_lpc_sem_ready.store(true, std::memory_order_release);
        });
        // Drain any stale wakeup tokens left from a prior stop()
        while (sem_trywait(&g_lpc_irq_sem) == 0) {}
        struct sigaction sa {};
        sigemptyset(&sa.sa_mask);
        sa.sa_sigaction = lpc_sigusr1_trampoline;
        sa.sa_flags = SA_SIGINFO | SA_RESTART;
        sigaction(SIGUSR1, &sa, nullptr);

        lpc_fd_ = ::open(int_dev.c_str(), O_RDWR | O_CLOEXEC);
        if (lpc_fd_ >= 0) {
            irq_mode_ = true;
        } else {
            std::perror("[lpc54113] open /dev/lpc54113 (falling back to polling)");
            irq_mode_ = false;
        }
    }

    // 2. Open and configure /dev/spidev2.0 (SPI_MODE_0, 8 bits, 2 MHz)
    spi_fd_ = ::open(spi_dev.c_str(), O_RDWR | O_CLOEXEC);
    if (spi_fd_ < 0) {
        std::perror("[lpc54113] open spidev");
        stop_locked();
        return false;
    }

    uint32_t mode = SPI_MODE_0;
    uint8_t bits = 8;
    if (ioctl(spi_fd_, SPI_IOC_WR_MODE32, &mode) < 0 ||
        ioctl(spi_fd_, SPI_IOC_WR_BITS_PER_WORD, &bits) < 0 ||
        ioctl(spi_fd_, SPI_IOC_WR_MAX_SPEED_HZ, &speed_hz_) < 0) {
        std::perror("[lpc54113] spidev ioctl config");
        stop_locked();
        return false;
    }

    {
        std::lock_guard<std::mutex> lk(tx_mtx_);
        tx_head_ = 0;
        tx_tail_ = 0;
        tx_count_ = 0;
        tx_in_flight_ = false;
        tx_drain_waiters_ = 0;
    }
    unpacker_.reset();
    running_.store(true, std::memory_order_release);

    try {
        transfer_thread_ = std::thread(&Lpc54113Client::transfer_loop, this);
        if (irq_mode_) {
            irq_thread_ = std::thread(&Lpc54113Client::irq_rx_loop, this);
        }
        if (enable_heartbeat_) {
            heartbeat_thread_ = std::thread(&Lpc54113Client::heartbeat_loop, this);
        }
    } catch (...) {
        stop_locked();
        return false;
    }
    return true;
#endif
}

bool Lpc54113Client::flush_tx(int timeout_ms) {
    if (!running_.load(std::memory_order_acquire)) return false;
    if (timeout_ms < 0) timeout_ms = 0;
    std::unique_lock<std::mutex> lk(tx_mtx_);
    if (tx_count_ == 0 && !tx_in_flight_) return true;
    ++tx_drain_waiters_;
    tx_drain_cv_.wait_for(lk, std::chrono::milliseconds(timeout_ms), [this]() {
        return !running_.load(std::memory_order_acquire) || (tx_count_ == 0 && !tx_in_flight_);
    });
    --tx_drain_waiters_;
    return tx_count_ == 0 && !tx_in_flight_;
}

void Lpc54113Client::stop() {
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    stop_locked();
}

void Lpc54113Client::stop_threads_locked() {
    if (running_.exchange(false, std::memory_order_acq_rel)) {
        // Lock mutexes around condition notifications to prevent lost wakeups
        {
            std::lock_guard<std::mutex> tlk(tx_mtx_);
        }
        tx_cv_.notify_all();
        tx_drain_cv_.notify_all();
        {
            std::lock_guard<std::mutex> hlk(hb_mtx_);
        }
        hb_cv_.notify_all();
        // Wake pending RPC waiters BEFORE joining heartbeat_thread_ (no 30 ms stall;
        // do NOT zero pending_waiters_ here so unwinding callers balance fetch_sub cleanly!)
        {
            std::lock_guard<std::mutex> lk(wait_mtx_);
            for (auto& slot : wait_pool_) {
                if (slot.in_use) {
                    std::lock_guard<std::mutex> rlk(slot.mtx);
                    slot.cv.notify_all();
                }
            }
            for (auto& kv : waiting_overflow_) {
                std::lock_guard<std::mutex> rlk(kv.second->mtx);
                kv.second->cv.notify_all();
            }
        }
#ifdef __linux__
        if (g_lpc_sem_ready.load(std::memory_order_acquire)) {
            sem_post(&g_lpc_irq_sem);
        }
#endif
    }
    const auto self_id = std::this_thread::get_id();
    if (heartbeat_thread_.joinable() && heartbeat_thread_.get_id() != self_id) heartbeat_thread_.join();
    if (irq_thread_.joinable() && irq_thread_.get_id() != self_id) irq_thread_.join();
    if (transfer_thread_.joinable() && transfer_thread_.get_id() != self_id) transfer_thread_.join();
}

void Lpc54113Client::stop_locked() {
    stop_threads_locked();
    if (spi_fd_ >= 0) {
        ::close(spi_fd_);
        spi_fd_ = -1;
    }
    if (lpc_fd_ >= 0) {
        ::close(lpc_fd_);
        lpc_fd_ = -1;
    }
    irq_mode_ = false;
}

// Exact match to spi_transmission::transfer(vector, vector) @ 0xfae3e0 + 0xfae3a0:
// Splits EVERY transaction into <= 14-byte chunks (LPC54113 Flexcomm 16-byte FIFO),
// issuing SPI_IOC_MESSAGE(1) with cs_change = 1 per chunk, retrying on EINTR (SIGUSR1).
// Returns total bytes transferred (so partial RX chunks before an error are never lost).
size_t Lpc54113Client::spi_xfer_chunked(const uint8_t* tx, uint8_t* rx, size_t len, bool ignore_running) {
#ifdef __linux__
    if (spi_fd_ < 0 || len == 0) return 0;
    size_t off = 0;
    while (off < len) {
        const size_t chunk = std::min(kSpiChunkBytes, len - off);
        struct spi_ioc_transfer tr {};
        tr.tx_buf = reinterpret_cast<uintptr_t>(tx + off);
        tr.rx_buf = reinterpret_cast<uintptr_t>(rx + off);
        tr.len = static_cast<uint32_t>(chunk);
        tr.speed_hz = 0; // use fd configured 2 MHz
        tr.delay_usecs = 0;
        tr.bits_per_word = 0;
        tr.cs_change = 1; // exact match to 0xfae3a0
        int rc;
        do {
            rc = ioctl(spi_fd_, SPI_IOC_MESSAGE(1), &tr);
        } while (rc < 0 && errno == EINTR && (ignore_running || running_.load(std::memory_order_acquire)));
        if (rc <= 0) {
            return off;
        }
        const size_t got = std::min(chunk, static_cast<size_t>(rc));
        off += got;
        if (got < chunk) {
            return off;
        }
    }
    return off;
#else
    (void)tx;
    (void)rx;
    (void)len;
    (void)ignore_running;
    return 0;
#endif
}

bool Lpc54113Client::enqueue_tx_bytes(const uint8_t* wire, size_t len) {
    if (!wire || len == 0 || len > kTxMaxBytes) return false;
    {
        std::lock_guard<std::mutex> lk(tx_mtx_);
        if (!running_.load(std::memory_order_acquire)) return false;
        if (tx_count_ == kTxRingCap) {
            // Drop oldest packet on overflow to bound latency
            tx_head_ = (tx_head_ + 1) % kTxRingCap;
            --tx_count_;
        }
        TxSlot& slot = tx_ring_[tx_tail_];
        slot.len = static_cast<uint16_t>(len);
        std::memcpy(slot.data, wire, len);
        tx_tail_ = (tx_tail_ + 1) % kTxRingCap;
        ++tx_count_;
    }
    tx_cv_.notify_one();
    return true;
}

void Lpc54113Client::irq_rx_loop() {
#ifdef __linux__
    // Pre-filled 256B idle buffer (zero per-IRQ heap allocation)
    std::array<uint8_t, 256> idle_rx_clock;
    idle_rx_clock.fill(SPI_IDLE_PAD);
    while (running_.load(std::memory_order_acquire)) {
        int rc = sem_wait(&g_lpc_irq_sem);
        if (!running_.load(std::memory_order_acquire)) break;
        if (rc == 0) {
            // Drain coalesced semaphores so we don't flood TX ring
            while (sem_trywait(&g_lpc_irq_sem) == 0) {}
            // Push 256 bytes of 0xFF to clock out MCU's RX buffer
            // (matches spi_transmission::notify_rx_oneshot_entry @ 0xfb1480)
            enqueue_tx_bytes(idle_rx_clock.data(), idle_rx_clock.size());
        }
    }
#endif
}

void Lpc54113Client::transfer_loop() {
    uint8_t tx_buf[kTxMaxBytes];
    uint8_t rx_buf[kTxMaxBytes];

    while (running_.load(std::memory_order_acquire)) {
        size_t tx_len = 0;
        const bool has_waiters = pending_waiters_.load(std::memory_order_acquire) > 0;

        {
            std::unique_lock<std::mutex> lk(tx_mtx_);
            if (tx_count_ == 0) {
                tx_in_flight_ = false;
                if (tx_drain_waiters_ > 0) tx_drain_cv_.notify_all();
                auto wait_dur = (has_waiters || !irq_mode_)
                                    ? std::chrono::milliseconds(4)
                                    : std::chrono::milliseconds(50);
                tx_cv_.wait_for(lk, wait_dur, [this]() {
                    return !running_.load(std::memory_order_acquire) || tx_count_ > 0;
                });
            }
            if (!running_.load(std::memory_order_acquire)) break;
            if (tx_count_ > 0) {
                const TxSlot& slot = tx_ring_[tx_head_];
                tx_len = slot.len;
                std::memcpy(tx_buf, slot.data, tx_len);
                tx_head_ = (tx_head_ + 1) % kTxRingCap;
                --tx_count_;
                tx_in_flight_ = true;
            }
        }

        if (tx_len == 0) {
            const bool cur_waiters = pending_waiters_.load(std::memory_order_acquire) > 0;
            if (!irq_mode_ || cur_waiters) {
                tx_len = cur_waiters ? 128 : 32;
                std::memset(tx_buf, SPI_IDLE_PAD, tx_len);
            } else {
                continue;
            }
        }

        // Ensure even transfer length for LPC54113 DMA
        if ((tx_len & 1U) != 0 && tx_len < kTxMaxBytes) {
            tx_buf[tx_len++] = SPI_IDLE_PAD;
        }

        const size_t rx_n = spi_xfer_chunked(tx_buf, rx_buf, tx_len);
        if (rx_n > 0) {
            unpacker_.feed(rx_buf, rx_n,
                           [this](const SpiFrame& f) { on_decoded_frame(f); });
        }

        {
            std::lock_guard<std::mutex> lk(tx_mtx_);
            tx_in_flight_ = false;
            if (tx_count_ == 0 && tx_drain_waiters_ > 0) {
                tx_drain_cv_.notify_all();
            }
        }
    }
}

void Lpc54113Client::on_decoded_frame(const SpiFrame& frame) {
    // 1. Check fixed zero-alloc pool first, then overflow map, for matching msg_seq
    PendingReply* pool_hit = nullptr;
    std::shared_ptr<PendingReply> overflow_hit;
    if (pending_waiters_.load(std::memory_order_acquire) > 0) {
        std::lock_guard<std::mutex> lk(wait_mtx_);
        for (auto& slot : wait_pool_) {
            if (slot.in_use && slot.seq == frame.seq) {
                pool_hit = &slot;
                // Keep slot.in_use == true until caller finishes reading under slot.mtx,
                // but signal ready immediately inside slot.mtx below.
                break;
            }
        }
        if (pool_hit) {
            std::lock_guard<std::mutex> rlk(pool_hit->mtx);
            if (!pool_hit->ready) {
                pool_hit->payload = frame.payload;
                pool_hit->ready = true;
                pool_hit->cv.notify_one();
            }
            return;
        }
        auto it = waiting_overflow_.find(frame.seq);
        if (it != waiting_overflow_.end()) {
            overflow_hit = it->second;
            waiting_overflow_.erase(it);
        }
    }
    if (overflow_hit) {
        {
            std::lock_guard<std::mutex> rlk(overflow_hit->mtx);
            overflow_hit->payload = frame.payload;
            overflow_hit->ready = true;
        }
        overflow_hit->cv.notify_one();
        return;
    }

    // 2. Otherwise handle unsolicited MCU reports (msg::msg_process)
    std::function<void(const SpiFrame&)> cb;
    {
        std::lock_guard<std::mutex> lk(status_mtx_);
        unsolicited_.rx_count++;
        if (frame.cmd_id == static_cast<uint16_t>(McuCmd::ReportRobotStatus) &&
            frame.payload.size() >= 2) {
            unsolicited_.valid = true;
            unsolicited_.flags0 = frame.payload[0];
            unsolicited_.up_down = frame.payload[1];
            unsolicited_.posture = frame.payload[1]; // exact match to msg_process: payload[1] is posture (up_down)
        } else if (frame.cmd_id == static_cast<uint16_t>(McuCmd::ReportHeadDownLowest) &&
                   !frame.payload.empty()) {
            unsolicited_.valid = true;
            unsolicited_.head_lowest = frame.payload[0];
        }
        cb = unsolicited_cb_;
    }
    if (cb) {
        try {
            cb(frame);
        } catch (...) {
            // Never allow user callback exceptions to terminate the SPI worker thread
        }
    }
}

void Lpc54113Client::heartbeat_loop() {
    std::vector<uint8_t> reply;
    reply.reserve(16);
    while (running_.load(std::memory_order_acquire)) {
        std::function<uint8_t()> provider;
        {
            std::lock_guard<std::mutex> lk(status_mtx_);
            provider = battery_provider_;
        }
        uint8_t batt = 50;
        try {
            batt = provider ? provider() : read_calibrated_battery_percent();
        } catch (...) {
            batt = 50;
        }
        if (batt > 100) batt = 100;

        reply.clear();
        send_and_wait_raw(McuCmd::Heartbeat, &batt, 1, reply, 20);

        std::unique_lock<std::mutex> hlk(hb_mtx_);
        hb_cv_.wait_for(hlk, std::chrono::milliseconds(500), [this]() {
            return !running_.load(std::memory_order_acquire);
        });
    }
}

bool Lpc54113Client::note_motion(McuCmd cmd, const uint8_t* payload, size_t payload_len) {
    size_t wheel_bytes = 0; // leading bytes that are non-zero only if the wheels turn
    switch (cmd) {
        case McuCmd::ScriptLine:         wheel_bytes = 4; break; // left, right wheel speed
        case McuCmd::WheelLeftSetSpeed:
        case McuCmd::WheelRightSetSpeed:
        case McuCmd::TurnToAngle:        wheel_bytes = 2; break;
        case McuCmd::FollowModeSwitch:   wheel_bytes = 1; break;
        case McuCmd::WheelTurn:
        case McuCmd::WheelDirect:        wheel_bytes = payload_len; break;
        default: return false;
    }
    for (size_t i = 0; payload && i < std::min(wheel_bytes, payload_len); ++i) {
        if (payload[i] != 0) {
            motion_commands_.fetch_add(1, std::memory_order_acq_rel);
            return true;
        }
    }
    return false;
}

bool Lpc54113Client::send_raw(McuCmd cmd, const uint8_t* payload, size_t payload_len) {
    if (!running_.load(std::memory_order_acquire)) return false;
    const bool moves = note_motion(cmd, payload, payload_len);
    std::lock_guard<std::mutex> rlk(release_mtx_);
    if (wheel_release_.before_send(cmd, payload, payload_len, moves)) {
        const auto release = wheel_release_.release_payload();
        encode_and_enqueue(McuCmd::ScriptLine, release.data(), release.size());
    }
    return encode_and_enqueue(cmd, payload, payload_len);
}

bool Lpc54113Client::encode_and_enqueue(McuCmd cmd, const uint8_t* payload, size_t payload_len) {
    uint8_t wire[kTxMaxBytes];
    const uint32_t seq = seq_.fetch_add(1, std::memory_order_relaxed);
    const size_t n = spi_encode_frame_into(static_cast<uint16_t>(cmd), seq,
                                           payload, payload_len, wire, sizeof(wire));
    if (n == 0) return false;
    return enqueue_tx_bytes(wire, n);
}

bool Lpc54113Client::send_and_wait_raw(McuCmd cmd,
                                       const uint8_t* payload,
                                       size_t payload_len,
                                       std::vector<uint8_t>& reply_payload,
                                       int timeout_ms) {
    reply_payload.clear();
    if (!running_.load(std::memory_order_acquire)) return false;
    if (note_motion(cmd, payload, payload_len)) {
        std::lock_guard<std::mutex> rlk(release_mtx_);
        if (wheel_release_.before_send(cmd, payload, payload_len, true)) {
            const auto release = wheel_release_.release_payload();
            encode_and_enqueue(McuCmd::ScriptLine, release.data(), release.size());
        }
    }
    if (timeout_ms < 0) timeout_ms = 0;
    const uint32_t seq = seq_.fetch_add(1, std::memory_order_relaxed);

    // Zero-allocation fast path: claim one of the 8 pre-allocated wait slots
    PendingReply* slot = nullptr;
    std::shared_ptr<PendingReply> overflow;
    {
        std::lock_guard<std::mutex> lk(wait_mtx_);
        if (!running_.load(std::memory_order_acquire)) return false;
        for (auto& s : wait_pool_) {
            if (!s.in_use) {
                s.in_use = true;
                s.ready = false;
                s.seq = seq;
                s.payload.clear();
                slot = &s;
                break;
            }
        }
        if (!slot) {
            overflow = std::make_shared<PendingReply>();
            overflow->seq = seq;
            waiting_overflow_[seq] = overflow;
        }
        pending_waiters_.fetch_add(1, std::memory_order_release);
    }

    auto release_waiter = [&]() {
        std::lock_guard<std::mutex> lk(wait_mtx_);
        if (slot) {
            slot->in_use = false;
            slot->ready = false;
            slot->seq = 0;
        } else {
            waiting_overflow_.erase(seq);
        }
        pending_waiters_.fetch_sub(1, std::memory_order_release);
    };

    uint8_t wire[kTxMaxBytes];
    const size_t n = spi_encode_frame_into(static_cast<uint16_t>(cmd), seq,
                                           payload, payload_len, wire, sizeof(wire));
    if (n == 0 || !enqueue_tx_bytes(wire, n)) {
        release_waiter();
        return false;
    }

    PendingReply* target = slot ? slot : overflow.get();
    bool ok = false;
    {
        std::unique_lock<std::mutex> rlk(target->mtx);
        ok = target->cv.wait_for(rlk, std::chrono::milliseconds(timeout_ms),
                                 [&]() {
                                     return target->ready ||
                                            !running_.load(std::memory_order_acquire);
                                 });
        if (ok && target->ready) {
            reply_payload = std::move(target->payload);
        } else {
            ok = false;
        }
    }

    release_waiter();
    return ok;
}

bool Lpc54113Client::query_motors(MotorTelemetry& out, int timeout_ms) {
    std::vector<uint8_t> reply;
    if (!send_and_wait(McuCmd::QueryMotors, {}, reply, timeout_ms)) {
        return false;
    }
    return decode_motor_telemetry(reply, out);
}

bool Lpc54113Client::query_imu(ImuSample& out, int timeout_ms) {
    std::vector<uint8_t> reply;
    if (!send_and_wait(McuCmd::QueryImu, {}, reply, timeout_ms)) {
        return false;
    }
    return decode_imu_sample(reply, out);
}

bool Lpc54113Client::query_imu_yaw(int16_t& out_yaw, int timeout_ms) {
    std::vector<uint8_t> reply;
    if (!send_and_wait(McuCmd::QueryImuYaw, {}, reply, timeout_ms) || reply.size() < 2) {
        return false;
    }
    out_yaw = read_le16(reply.data());
    return true;
}

bool Lpc54113Client::query_odometry(std::array<uint8_t, 6>& out_odom, int timeout_ms) {
    std::vector<uint8_t> reply;
    if (!send_and_wait(McuCmd::QueryOdometry, {}, reply, timeout_ms) || reply.size() < 6) {
        return false;
    }
    std::memcpy(out_odom.data(), reply.data(), 6);
    return true;
}

bool Lpc54113Client::query_status(int& raw_code, int& mapped_status, int timeout_ms) {
    std::vector<uint8_t> reply;
    if (!send_and_wait(McuCmd::QueryStatus, {}, reply, timeout_ms)) {
        return false;
    }
    return decode_posture_status(reply, raw_code, mapped_status);
}

bool Lpc54113Client::set_wheel_speeds(int16_t left, int16_t right) {
    // Conservative PoC speed clamp to protect hardware during bench testing
    left = std::max<int16_t>(-kWheelPoCClamp, std::min<int16_t>(kWheelPoCClamp, left));
    right = std::max<int16_t>(-kWheelPoCClamp, std::min<int16_t>(kWheelPoCClamp, right));
    return set_wheel_speeds_full(left, right);
}

bool Lpc54113Client::set_wheel_speeds_full(int16_t left, int16_t right) {
    left = std::max<int16_t>(kWheelDevMin, std::min<int16_t>(kWheelDevMax, left));
    right = std::max<int16_t>(kWheelDevMin, std::min<int16_t>(kWheelDevMax, right));
    uint8_t pl[2], pr[2];
    write_le16(pl, left);
    write_le16(pr, right);
    bool a = send_raw(McuCmd::WheelLeftSetSpeed, pl, 2);
    bool b = send_raw(McuCmd::WheelRightSetSpeed, pr, 2);
    return a && b;
}

bool Lpc54113Client::stop_wheels() {
    return set_wheel_speeds_full(0, 0);
}

bool Lpc54113Client::lock_wheel_left(bool lock) {
    uint8_t l = static_cast<uint8_t>(lock ? 1 : 0);
    return send_raw(McuCmd::WheelLeftLock, &l, 1);
}

bool Lpc54113Client::lock_wheel_right(bool lock) {
    uint8_t r = static_cast<uint8_t>(lock ? 1 : 0);
    return send_raw(McuCmd::WheelRightLock, &r, 1);
}

bool Lpc54113Client::lock_wheels(bool lock_left, bool lock_right) {
    bool a = lock_wheel_left(lock_left);
    bool b = lock_wheel_right(lock_right);
    return a && b;
}

bool Lpc54113Client::set_ear_angles(int16_t left, int16_t right) {
    left = std::max<int16_t>(kEarAngleMin, std::min<int16_t>(kEarAngleMax, left));
    right = std::max<int16_t>(kEarAngleMin, std::min<int16_t>(kEarAngleMax, right));
    uint8_t pl[2], pr[2];
    write_le16(pl, left);
    write_le16(pr, right);
    bool a = send_raw(McuCmd::EarLeftSetAngle, pl, 2);
    bool b = send_raw(McuCmd::EarRightSetAngle, pr, 2);
    return a && b;
}

bool Lpc54113Client::set_waist_angles(int16_t left, int16_t right) {
    left = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistAngleMax, left));
    right = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistAngleMax, right));
    uint8_t p[4];
    write_le16(p + 0, left);
    write_le16(p + 2, right);
    return send_raw(McuCmd::WaistSetAngleAll, p, 4);
}

bool Lpc54113Client::set_waist_left_angle(int16_t left) {
    left = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistAngleMax, left));
    uint8_t p[2];
    write_le16(p, left);
    return send_raw(McuCmd::WaistLeftSetAngle, p, 2);
}

bool Lpc54113Client::set_waist_right_angle(int16_t right) {
    right = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistAngleMax, right));
    uint8_t p[2];
    write_le16(p, right);
    return send_raw(McuCmd::WaistRightSetAngle, p, 2);
}

bool Lpc54113Client::turn_to_angle(int16_t deg_signed) {
    deg_signed = std::max<int16_t>(-180, std::min<int16_t>(180, deg_signed));
    uint8_t p[2];
    write_le16(p, deg_signed);
    return send_raw(McuCmd::TurnToAngle, p, 2);
}

bool Lpc54113Client::set_follow_mode(bool enable, int timeout_ms) {
    // Exact match to AlgInteraction/410/413: SPI cmd 0x0047, 1B {0/1}, 20 ms timeout, up to 3 retries
    const uint8_t v = static_cast<uint8_t>(enable ? 1 : 0);
    std::vector<uint8_t> reply;
    const int per_try_ms = std::max(20, timeout_ms);
    for (int attempt = 0; attempt < 3 && running_.load(std::memory_order_acquire); ++attempt) {
        if (send_and_wait_raw(McuCmd::FollowModeSwitch, &v, 1, reply, per_try_ms)) {
            return true;
        }
    }
    return false;
}

bool Lpc54113Client::set_odom_mode(bool enable, int timeout_ms) {
    // Exact match to AlgExplorationDirection/AlgTeleOperation: SPI cmd 0x0048, 20 ms, up to 3 retries
    const uint8_t v = static_cast<uint8_t>(enable ? 1 : 0);
    std::vector<uint8_t> reply;
    const int per_try_ms = std::max(20, timeout_ms);
    for (int attempt = 0; attempt < 3 && running_.load(std::memory_order_acquire); ++attempt) {
        if (send_and_wait_raw(McuCmd::ToggleOdomMode, &v, 1, reply, per_try_ms)) {
            return true;
        }
    }
    return false;
}

bool Lpc54113Client::sleep_mcu() {
    // Exact match to controller_sleep::usb_board_54113_sleep @ 0xc5dfc0:
    // Stop heartbeat/IRQ/TX threads FIRST so ZERO SPI traffic can toggle CS/SCLK after 0x000d,
    // clock out 0-byte cmd 0x000d as the strictly final SPI frame, then close spi_fd_/lpc_fd_!
    std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
    if (!running_.load(std::memory_order_acquire) && spi_fd_ < 0) {
        return true;
    }
    flush_tx(100);
    stop_threads_locked();

    bool ok = false;
    if (spi_fd_ >= 0) {
        uint8_t wire[64];
        uint8_t rx[64];
        const uint32_t seq = seq_.fetch_add(1, std::memory_order_relaxed);
        const size_t n = spi_encode_frame_into(
            static_cast<uint16_t>(McuCmd::SleepMcu), seq, nullptr, 0, wire, sizeof(wire));
        if (n > 0) {
            ok = (spi_xfer_chunked(wire, rx, n, /*ignore_running=*/true) == n);
        }
    }
    stop_locked();
    return ok;
}

bool Lpc54113Client::send_script_stop_line() {
    static constexpr uint8_t kStopPayload[22] = {
        0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
        0x63, 0x00, // cols[8] = 99 (exact match to SendScriptTool::send_stop_line)
        0, 0, 0, 0, 0, 0, 0, 0
    };
    bool ok1 = send_raw(McuCmd::ScriptLine, kStopPayload, sizeof(kStopPayload));
    if (!running_.load(std::memory_order_acquire)) return false;
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
    bool ok2 = send_raw(McuCmd::ScriptLine, kStopPayload, sizeof(kStopPayload));
    return ok1 && ok2;
}

bool Lpc54113Client::set_pick_fall_detection(bool enable) {
    // Exact match to pick_fall_oper::open/close @ 0x10bd230 & ~pick_fall_opener @ 0x10bd680:
    // 22-byte McuCmd::ScriptLine with cols[8]=101 (0x65) and cols[9]=(enable ? 0 : 1),
    // sent twice separated by 10 ms (with 20 ms settle before close).
    if (!running_.load(std::memory_order_acquire)) return false;
    if (!enable) {
        std::this_thread::sleep_for(std::chrono::milliseconds(20));
        if (!running_.load(std::memory_order_acquire)) return false;
    }
    const auto payload = build_pick_fall_payload(enable);
    const bool ok1 = send_raw(McuCmd::ScriptLine, payload.data(), payload.size());
    if (!running_.load(std::memory_order_acquire)) return false;
    std::this_thread::sleep_for(std::chrono::milliseconds(10));
    const bool ok2 = send_raw(McuCmd::ScriptLine, payload.data(), payload.size());
    (void)flush_tx(50);
    return ok1 && ok2;
}

bool Lpc54113Client::unlock_waist_motor(int timeout_ms) {
    // Exact match to SendScriptTool::unlock_waist_motor @ 0xf0c360:
    // sends 1-byte payload {0x01} on cmd 0x0045 with up to 3 attempts
    const uint8_t unlock_arg = 0x01;
    std::vector<uint8_t> reply;
    const int per_try_ms = std::max(15, timeout_ms);
    for (int attempt = 0; attempt < 3 && running_.load(std::memory_order_acquire); ++attempt) {
        if (send_and_wait_raw(McuCmd::UnlockWaistMotor, &unlock_arg, 1, reply, per_try_ms)) {
            return true;
        }
    }
    return false;
}

} // namespace loona_hal
