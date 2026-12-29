#include "loona_hal/spi_protocol.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstring>

namespace loona_hal {

namespace {

// Compile-time 256-entry CRC-16/CCITT-FALSE lookup table (~8x faster than bit-by-bit)
constexpr std::array<uint16_t, 256> make_crc16_table() {
    std::array<uint16_t, 256> tbl{};
    for (uint32_t i = 0; i < 256; ++i) {
        uint16_t c = static_cast<uint16_t>(i << 8);
        for (int b = 0; b < 8; ++b) {
            c = (c & 0x8000U) ? static_cast<uint16_t>((static_cast<uint32_t>(c) << 1) ^ 0x1021U)
                              : static_cast<uint16_t>(static_cast<uint32_t>(c) << 1);
        }
        tbl[i] = c;
    }
    return tbl;
}

constexpr std::array<uint16_t, 256> kCrc16Table = make_crc16_table();

inline bool needs_escape(uint8_t b) {
    // Matches msg::msg_packet @ 0xfaea10: escapes 0x7A ('z'), 0x7C ('|'), 0x7E ('~'), 0xFF
    return b == 0xFF || b == 0x7C || (b & 0xFB) == 0x7A;
}

inline bool emit_escaped(uint8_t b, uint8_t* out, size_t& pos, size_t cap) {
    if (needs_escape(b)) {
        if (pos + 2 > cap) return false;
        out[pos++] = SPI_FRAME_ESC;
        out[pos++] = static_cast<uint8_t>(b + 1); // 0xFF wraps to 0x00
    } else {
        if (pos + 1 > cap) return false;
        out[pos++] = b;
    }
    return true;
}

} // namespace

uint16_t spi_crc16(const uint8_t* data, size_t len) {
    if (!data || len == 0) return 0xFFFF;
    uint16_t crc = 0xFFFF;
    for (size_t i = 0; i < len; ++i) {
        crc = static_cast<uint16_t>((crc << 8) ^
                                    kCrc16Table[static_cast<uint8_t>((crc >> 8) ^ data[i])]);
    }
    return crc;
}

size_t spi_encode_frame_into(uint16_t cmd_id,
                             uint32_t seq,
                             const uint8_t* payload,
                             size_t payload_len,
                             uint8_t* out_buf,
                             size_t out_cap) {
    if (!out_buf || out_cap < 4) return 0;
    if (payload_len > 0 && !payload) return 0;

    // 1. Header [cmd_le16][seq_le32]
    const uint8_t hdr[6] = {
        static_cast<uint8_t>(cmd_id & 0xFF),
        static_cast<uint8_t>((cmd_id >> 8) & 0xFF),
        static_cast<uint8_t>(seq & 0xFF),
        static_cast<uint8_t>((seq >> 8) & 0xFF),
        static_cast<uint8_t>((seq >> 16) & 0xFF),
        static_cast<uint8_t>((seq >> 24) & 0xFF),
    };

    // 2. Compute CRC-16 over header + payload in one pass (no intermediate allocation)
    uint16_t crc = 0xFFFF;
    for (uint8_t b : hdr) {
        crc = static_cast<uint16_t>((crc << 8) ^
                                    kCrc16Table[static_cast<uint8_t>((crc >> 8) ^ b)]);
    }
    for (size_t i = 0; i < payload_len; ++i) {
        crc = static_cast<uint16_t>((crc << 8) ^
                                    kCrc16Table[static_cast<uint8_t>((crc >> 8) ^ payload[i])]);
    }
    // Big-endian CRC so spi_crc16(raw_with_crc) == 0
    const uint8_t crc_be[2] = {
        static_cast<uint8_t>((crc >> 8) & 0xFF),
        static_cast<uint8_t>(crc & 0xFF),
    };

    // 3. Emit framed & escaped bytes directly into out_buf
    size_t pos = 0;
    out_buf[pos++] = SPI_FRAME_START;
    for (uint8_t b : hdr) {
        if (!emit_escaped(b, out_buf, pos, out_cap)) return 0;
    }
    for (size_t i = 0; i < payload_len; ++i) {
        if (!emit_escaped(payload[i], out_buf, pos, out_cap)) return 0;
    }
    for (uint8_t b : crc_be) {
        if (!emit_escaped(b, out_buf, pos, out_cap)) return 0;
    }
    if (pos + 1 > out_cap) return 0;
    out_buf[pos++] = SPI_FRAME_END;

    // 16-bit alignment padding for LPC54113 SPI DMA
    if ((pos & 1U) != 0) {
        if (pos + 1 > out_cap) return 0;
        out_buf[pos++] = SPI_IDLE_PAD;
    }
    return pos;
}

std::vector<uint8_t> spi_encode_frame(uint16_t cmd_id,
                                      uint32_t seq,
                                      const std::vector<uint8_t>& payload) {
    const size_t max_len = (6 + payload.size() + 2) * 2 + 3;
    std::vector<uint8_t> wire(max_len);
    const size_t n = spi_encode_frame_into(cmd_id, seq, payload.data(), payload.size(),
                                           wire.data(), wire.size());
    wire.resize(n);
    return wire;
}

SpiStreamUnpacker::SpiStreamUnpacker() {
    buf_.reserve(512);
    scratch_frame_.payload.reserve(256);
}

void SpiStreamUnpacker::reset() {
    in_frame_ = false;
    escaped_ = false;
    buf_.clear();
}

void SpiStreamUnpacker::feed(const uint8_t* data, size_t len, const FrameCallback& on_frame) {
    if (!data || len == 0) return;
    constexpr size_t kMaxFrameBytes = 4096;
    for (size_t i = 0; i < len; ++i) {
        if (!in_frame_) {
            // Fast SIMD scan over 0xFF SPI idle runs (95%+ of bytes during 100 Hz TX)
            const void* found = std::memchr(data + i, SPI_FRAME_START, len - i);
            if (!found) return;
            i = static_cast<size_t>(static_cast<const uint8_t*>(found) - data);
            in_frame_ = true;
            escaped_ = false;
            buf_.clear();
            continue;
        }
        uint8_t b = data[i];

        // 0x7E is NEVER valid unescaped inside a frame (even right after 0x7A): always resync!
        if (b == SPI_FRAME_START) {
            if (!buf_.empty() || escaped_) {
                crc_errors_.fetch_add(1, std::memory_order_relaxed);
            }
            buf_.clear();
            escaped_ = false;
            continue;
        }

        // Note: real LPC54113 firmware does NOT escape 0xFF on RX (e.g. negative int16_t
        // high bytes in IMU/encoder/yaw frames appear as raw 0xFF between 0x7E and 0x7C).
        // Matches stock msg::msg_unpack @ 0x10b6590 verbatim: never abort on raw 0xFF in-frame.

        if (escaped_) {
            buf_.push_back(static_cast<uint8_t>(b - 1)); // 0x00 wraps to 0xFF
            escaped_ = false;
            if (buf_.size() > kMaxFrameBytes) {
                crc_errors_.fetch_add(1, std::memory_order_relaxed);
                reset();
            }
            continue;
        }

        if (b == SPI_FRAME_ESC) {
            escaped_ = true;
            continue;
        }

        if (b == SPI_FRAME_END) {
            in_frame_ = false;
            escaped_ = false;
            if (buf_.size() >= 8 && spi_crc16(buf_) == 0) {
                valid_frames_.fetch_add(1, std::memory_order_relaxed);
                scratch_frame_.cmd_id = static_cast<uint16_t>(
                    static_cast<uint32_t>(buf_[0]) | (static_cast<uint32_t>(buf_[1]) << 8));
                scratch_frame_.seq = read_le32(buf_.data() + 2);
                scratch_frame_.payload.assign(buf_.begin() + 6, buf_.end() - 2);
                buf_.clear();
                if (on_frame) {
                    on_frame(scratch_frame_);
                }
            } else {
                if (!buf_.empty()) {
                    crc_errors_.fetch_add(1, std::memory_order_relaxed);
                }
                buf_.clear();
            }
            continue;
        }

        buf_.push_back(b);
        if (buf_.size() > kMaxFrameBytes) {
            crc_errors_.fetch_add(1, std::memory_order_relaxed);
            reset();
        }
    }
}

bool decode_motor_telemetry(const std::vector<uint8_t>& payload, MotorTelemetry& out) {
    if (payload.size() < 16) {
        return false;
    }
    out.wheel_left_speed     = read_le16(payload.data() + 0);
    out.wheel_right_speed    = read_le16(payload.data() + 2);
    out.waist_left_angle     = read_le16(payload.data() + 4);
    out.waist_right_angle    = read_le16(payload.data() + 6);
    out.ear_left_angle       = read_le16(payload.data() + 8);
    out.ear_right_angle      = read_le16(payload.data() + 10);
    out.wheel_left_location  = read_le16(payload.data() + 12);
    out.wheel_right_location = read_le16(payload.data() + 14);
    return true;
}

bool decode_imu_sample(const std::vector<uint8_t>& payload, ImuSample& out) {
    if (payload.size() < 12) {
        return false;
    }
    out.ax = read_le16(payload.data() + 0);
    out.ay = read_le16(payload.data() + 2);
    out.az = read_le16(payload.data() + 4);
    out.gx = read_le16(payload.data() + 6);
    out.gy = read_le16(payload.data() + 8);
    out.gz = read_le16(payload.data() + 10);
    return true;
}

bool decode_posture_status(const std::vector<uint8_t>& payload, int& raw_code, int& mapped_status) {
    if (payload.size() < 14) {
        return false;
    }
    raw_code = static_cast<int>(read_le16(payload.data() + 12));
    // Exact mapping from TcpGraphicAcceptClient::get_cur_status @ 0xdbefa0
    switch (raw_code) {
        case 0: mapped_status = 1; break; // normal / upright
        case 1:
        case 2: mapped_status = 3; break; // fallen / tipped over
        case 3: mapped_status = 4; break; // picked up
        default: mapped_status = 0; break;
    }
    return true;
}

std::vector<uint8_t> build_script_stop_payload() {
    // Exact match to SendScriptTool::send_stop_line @ 0xf09e30:
    // 22 bytes (0x16), all zero except int16(99) at byte offset 12 (cols[8])
    std::vector<uint8_t> p(22, 0);
    p[12] = 0x63; // 99
    p[13] = 0x00;
    return p;
}

std::vector<uint8_t> build_pick_fall_payload(bool enable) {
    // Exact match to pick_fall_oper::open/close @ 0x10bd230 (.rodata @ 0x1281848):
    // 22 bytes (0x16), all zero except int16(101) at byte offset 12 (cols[8]) and
    // int16(0=open / 1=close) at byte offset 14 (cols[9]).
    std::vector<uint8_t> p(22, 0);
    p[12] = 0x65; // 101
    p[13] = 0x00;
    p[14] = enable ? 0x00 : 0x01;
    p[15] = 0x00;
    return p;
}

bool WheelReleaseTracker::before_send(McuCmd cmd, const uint8_t* payload, size_t len, bool moves_wheels) {
    if (cmd == McuCmd::ScriptLine) {
        if (payload && len >= 16 && payload[13] == 0) {
            if (payload[12] == 99) held_ = true;
            if (payload[12] == 101) {
                held_ = false;
                pick_fall_on_ = payload[14] == 0;
            }
        }
        return false;
    }
    if (!moves_wheels || !held_) return false;
    held_ = false;
    return true;
}

// Exact match to navi_algo::navi_algo_manager::convert_wheel_real2dev @ 0x3cf78
int16_t wheel_mps_to_dev(double speed_mps) {
    if (!std::isfinite(speed_mps)) return 0;
    const double mm_s = speed_mps * 1000.0;
    if (std::fabs(mm_s) > 1500.0) {
        return (mm_s <= 0.0) ? kWheelDevMin : kWheelDevMax;
    }
    const double ratio = 4.2 / (mm_s * 0.001 + 2.1) - 1.0;
    const double dev = -200.0 * std::log(ratio) * 2100.0 / 1500.0;
    const int iv = static_cast<int>(dev);
    return static_cast<int16_t>(std::max<int>(kWheelDevMin, std::min<int>(kWheelDevMax, iv)));
}

// Exact match to navi_algo::navi_algo_manager::convert_wheel_dev2real @ 0x3cee8
double wheel_dev_to_mps(int16_t dev_speed) {
    const double s = 4.2 / (std::exp(-static_cast<double>(dev_speed) / 200.0) + 1.0) - 2.1;
    const double mm_s = s * 1000.0 * 1500.0 / 2100.0;
    return mm_s / 1000.0;
}

} // namespace loona_hal
