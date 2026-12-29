#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <vector>

namespace loona_hal {

// Verified LPC54113 SPI command IDs (1.2.82.MII_app)
enum class McuCmd : uint16_t {
    ScriptLine           = 0x0001, // 22B (11 x int16 LE): cols[2..12] of .txt @ 100 Hz
    QueryImu             = 0x0005, // RX >= 12B: 6 x int16 LE (ax,ay,az,gx,gy,gz)
    QueryMotors          = 0x0006, // RX >= 16B: speeds, waist, ears, wheel encoders
    QueryStatus          = 0x0007, // RX >= 14B: LE16[12..13] posture status
    WheelTurn            = 0x0009, // TX: wheel target-angle turn packet (WRITE_WHEEL_TURN)
    SleepMcu             = 0x000d, // TX: 0B empty payload (after stopping heartbeat+SPI)
    Heartbeat            = 0x000e, // TX 1B: calibrated battery % (1..100), every 500 ms
    EarLeftSetAngle      = 0x0011, // TX 2B int16 LE (0..3000)
    EarRightSetAngle     = 0x0012, // TX 2B int16 LE (0..3000)
    ImuCaliWrite         = 0x0013, // Query TX: 1B status + 24B 6xfloat calibration (controller_imu_calibration)
    WheelDirect          = 0x0015, // TX: direct wheel/motion control (WRITE_COMMAND 38 / IMUCorrection 0x15)
    QueryImuYaw          = 0x0016, // RX >= 2B: int16 LE IMU yaw (READ_COMMAND 4)
    ImuCorrCmd19         = 0x0019, // TX 4B: 2xint16 LE from libIMUCorrection.so
    TurnToAngle          = 0x001b, // TX 2B int16 LE: DOA body turn (-180..+180 deg)
    WheelLeftSetSpeed    = 0x0021, // TX 2B int16 LE (-1024..+1023)
    WheelRightSetSpeed   = 0x0022, // TX 2B int16 LE (-1024..+1023)
    WaistLeftSetAngle    = 0x0023, // TX 2B int16 LE (0..1200)
    WaistRightSetAngle   = 0x0024, // TX 2B int16 LE (0..1200)
    WheelLeftLock        = 0x0025, // TX 1B uint8
    WheelRightLock       = 0x0026, // TX 1B uint8
    EarsSetAngleWait     = 0x0027, // TX 4B: left_i16, right_i16
    WaistSetAngleAll     = 0x002a, // TX 4B: left_i16, right_i16 (LAN_CONTROL / IMUCorrection waist ramp)
    WaistRightSetWait    = 0x002d, // TX 2B int16 LE
    QueryImuCorr         = 0x0036, // Query RX >= 4B: 2xint16 LE for libIMUCorrection.so callback_read(0x36)
    UnlockWaistMotor     = 0x0045, // Query TX 1B {0x01} (15ms, up to 3 retries)
    FollowModeSwitch     = 0x0047, // Query TX 1B {0/1} (20ms, up to 3 retries; algs 405/410/413)
    ToggleOdomMode       = 0x0048, // Query TX 1B {0/1} (20ms, up to 3 retries; algs 430/431)
    QueryOdometry        = 0x0049, // RX >= 6B: cumulative wheel odometry (READ_COMMAND 6)

    // Unsolicited MCU -> Linux reports (msg::msg_process)
    ReportImuRegs        = 0x002f,
    ReportImuSample      = 0x0030,
    ReportRobotStatus    = 0x0031, // pickup/putdown, fall, ear rotate/pull, push, waist
    ReportImuGyro        = 0x0032,
    ReportImuError       = 0x0033,
    ReportImuCalib       = 0x0034,
    ReportHwError        = 0x0035,
    ReportEarCycles      = 0x0038,
    ReportHeadDownLowest = 0x0039,
};

constexpr uint8_t SPI_FRAME_START = 0x7E; // '~'
constexpr uint8_t SPI_FRAME_ESC   = 0x7A; // 'z'
constexpr uint8_t SPI_FRAME_END   = 0x7C; // '|'
constexpr uint8_t SPI_IDLE_PAD    = 0xFF;

// Verified from spi_transmission::transfer @ 0xfae3e0:
// Every SPI transaction is split into 14-byte chunks (LPC54113 Flexcomm 16B FIFO limit)
constexpr size_t kSpiChunkBytes = 14;

// Verified physical motor ranges from libNavigation_algorithm.so, libtransition_generator.so,
// and scan of all 1,470 real material .txt scripts:
//   - Wheels: -1024..+1023 (scripts -1000..+1000; PoC manual clamp +-400)
//   - Waist:  0..1300 (scripts 0..1270, TransitionGenerator validates <= 1300; manual clamp 0..1200)
//   - Ears:   -100..3543 in scripts; conservative manual clamp 0..3000 (center ~1500)
constexpr int16_t kWheelDevMin       = -1024;
constexpr int16_t kWheelDevMax       =  1023;
constexpr int16_t kWheelPoCClamp     =   400; // conservative PoC limit (~1.2 m/s)
constexpr int16_t kWaistAngleMin     =     0;
constexpr int16_t kWaistAngleMax     =  1200;
constexpr int16_t kWaistTransitionMax = 1300; // exact 0x514 limit in libtransition_generator.so
constexpr int16_t kEarAngleMin       =     0;
constexpr int16_t kEarAngleMax       =  3000;

struct SpiFrame {
    uint16_t cmd_id = 0;
    uint32_t seq    = 0;
    std::vector<uint8_t> payload; // stripped of 6B header and 2B CRC16
};

// Table-driven CRC-16/CCITT-FALSE (poly 0x1021, init 0xFFFF, MSB-first, no final XOR)
// Exact bit-for-bit match to msg::crc16 @ 0xfae1b0
uint16_t spi_crc16(const uint8_t* data, size_t len);
inline uint16_t spi_crc16(const std::vector<uint8_t>& buf) {
    return spi_crc16(buf.data(), buf.size());
}

// Zero-allocation wire encoder matching msg::msg_packet @ 0xfaea10.
// Writes framed, byte-stuffed, even-aligned bytes into out_buf (capacity >= out_cap).
// Returns encoded byte count, or 0 if out_cap is insufficient.
size_t spi_encode_frame_into(uint16_t cmd_id,
                             uint32_t seq,
                             const uint8_t* payload,
                             size_t payload_len,
                             uint8_t* out_buf,
                             size_t out_cap);

// Convenience vector-returning encoder
std::vector<uint8_t> spi_encode_frame(uint16_t cmd_id,
                                      uint32_t seq,
                                      const std::vector<uint8_t>& payload);

// Streaming stateful decoder matching msg::msg_unpack @ 0xfb6450 (reuses internal buffers)
class SpiStreamUnpacker {
public:
    using FrameCallback = std::function<void(const SpiFrame&)>;

    SpiStreamUnpacker();
    void feed(const uint8_t* data, size_t len, const FrameCallback& on_frame);
    void reset();

    uint64_t valid_frames() const { return valid_frames_.load(std::memory_order_relaxed); }
    uint64_t crc_errors() const { return crc_errors_.load(std::memory_order_relaxed); }

private:
    bool in_frame_ = false;
    bool escaped_  = false;
    std::vector<uint8_t> buf_;
    SpiFrame scratch_frame_;
    std::atomic<uint64_t> valid_frames_{0};
    std::atomic<uint64_t> crc_errors_{0};
};

// Telemetry structures decoded from MCU query replies
struct MotorTelemetry {
    int16_t wheel_left_speed     = 0; // cmd 6 [0..1]
    int16_t wheel_right_speed    = 0; // cmd 6 [2..3]
    int16_t waist_left_angle     = 0; // cmd 6 [4..5]
    int16_t waist_right_angle    = 0; // cmd 6 [6..7]
    int16_t ear_left_angle       = 0; // cmd 6 [8..9]
    int16_t ear_right_angle      = 0; // cmd 6 [10..11]
    int16_t wheel_left_location  = 0; // cmd 6 [12..13] (encoder)
    int16_t wheel_right_location = 0; // cmd 6 [14..15] (encoder)
};

struct ImuSample {
    int16_t ax = 0;
    int16_t ay = 0;
    int16_t az = 0;
    int16_t gx = 0;
    int16_t gy = 0;
    int16_t gz = 0;
};

bool decode_motor_telemetry(const std::vector<uint8_t>& payload, MotorTelemetry& out);
bool decode_imu_sample(const std::vector<uint8_t>& payload, ImuSample& out);
bool decode_posture_status(const std::vector<uint8_t>& payload, int& raw_code, int& mapped_status);

// Build exact 22-byte payload for cmd_id = 0x0001 stop line (cols[8] = 99)
std::vector<uint8_t> build_script_stop_payload();

// Build exact 22-byte payload for cmd_id = 0x0001 pickup/fall detection toggle
// (pick_fall_oper::open/close @ 0x10bd230 in 1.2.82.MII_app: cols[8]=101, cols[9]=enable?0:1)
std::vector<uint8_t> build_pick_fall_payload(bool enable);

// After a script stop line (cols[8] = 99) the MCU ignores every direct wheel command until it gets a pickup/fall
// line (cols[8] = 101, on or off). Measured on the robot: 0 deg without it, 50-130 deg with it, 19 of 19 trials.
class WheelReleaseTracker {
public:
    // Call for each frame, in sending order. True: send release_payload() before this one.
    bool before_send(McuCmd cmd, const uint8_t* payload, size_t len, bool moves_wheels);
    std::vector<uint8_t> release_payload() const { return build_pick_fall_payload(pick_fall_on_); }
    void reset() { held_ = true; pick_fall_on_ = false; }

private:
    bool held_ = true; // unknown after a start: another program may have sent the stop line
    bool pick_fall_on_ = false;
};

// One count of the MCU's yaw (0x0016) is 1.5 degrees. Measured by turning in place past the same walls again:
// 1.48-1.50 at 46 and 100 counts/s, in both directions. It does not wrap at 180.
constexpr double kImuYawDegPerCount = 1.5;

// Exact wheel velocity calibration from libNavigation_algorithm.so
// (convert_wheel_real2dev @ 0x3cf78, convert_wheel_dev2real @ 0x3cee8)
int16_t wheel_mps_to_dev(double speed_mps);
double  wheel_dev_to_mps(int16_t dev_speed);

// Little-endian helpers
inline void write_le16(uint8_t* dst, int16_t v) {
    uint16_t u = static_cast<uint16_t>(v);
    dst[0] = static_cast<uint8_t>(u & 0xFF);
    dst[1] = static_cast<uint8_t>((u >> 8) & 0xFF);
}
inline void append_le16(std::vector<uint8_t>& out, int16_t v) {
    uint16_t u = static_cast<uint16_t>(v);
    out.push_back(static_cast<uint8_t>(u & 0xFF));
    out.push_back(static_cast<uint8_t>((u >> 8) & 0xFF));
}
inline int16_t read_le16(const uint8_t* p) {
    return static_cast<int16_t>(static_cast<uint16_t>(p[0]) |
                                (static_cast<uint16_t>(p[1]) << 8));
}
inline uint32_t read_le32(const uint8_t* p) {
    return static_cast<uint32_t>(p[0]) |
           (static_cast<uint32_t>(p[1]) << 8) |
           (static_cast<uint32_t>(p[2]) << 16) |
           (static_cast<uint32_t>(p[3]) << 24);
}

} // namespace loona_hal
