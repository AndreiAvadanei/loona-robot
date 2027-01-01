#include "loona_hal/display_player.hpp"
#include "loona_hal/rotating_logger.hpp"
#include <sys/stat.h>
#include <sys/time.h>
#include <dirent.h>
#include <unistd.h>
#include "loona_hal/spi_protocol.hpp"
#include "loona_hal/sysfs_hw.hpp"
#include "loona_hal/th1520_client.hpp"
#include "loona_hal/txt_script.hpp"
#include "../src/supertonic_nfkd_table.hpp"
#include "rootfs.hpp"

#include <cassert>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <limits>
#include <string>
#include <thread>
#include <unistd.h>
#include <vector>

using namespace loona_hal;

// Reference bit-by-bit CRC-16/CCITT-FALSE matching msg::crc16 @ 0xfae1b0
static uint16_t reference_crc16_bitbybit(const uint8_t* data, size_t len) {
    uint16_t crc = 0xFFFF;
    for (size_t i = 0; i < len; ++i) {
        crc = static_cast<uint16_t>(crc ^ (static_cast<uint16_t>(data[i]) << 8));
        for (int b = 0; b < 8; ++b) {
            crc = (crc & 0x8000U) ? static_cast<uint16_t>((static_cast<uint32_t>(crc) << 1) ^ 0x1021U)
                                  : static_cast<uint16_t>(static_cast<uint32_t>(crc) << 1);
        }
    }
    return crc;
}

static void test_spi_crc16() {
    // Standard CCITT-FALSE test vector: "123456789" -> 0x29B1
    const uint8_t v[] = {'1','2','3','4','5','6','7','8','9'};
    uint16_t crc = spi_crc16(v, sizeof(v));
    assert(crc == 0x29B1);
    assert(crc == reference_crc16_bitbybit(v, sizeof(v)));

    // Appending big-endian CRC yields 0x0000 when re-hashed (verified msg::msg_unpack property)
    std::vector<uint8_t> with_crc(v, v + sizeof(v));
    with_crc.push_back(static_cast<uint8_t>(crc >> 8));
    with_crc.push_back(static_cast<uint8_t>(crc & 0xFF));
    assert(spi_crc16(with_crc) == 0);

    // Exhaustive single-byte and pseudo-random equivalence against bit-by-bit reference
    for (int i = 0; i < 256; ++i) {
        uint8_t b = static_cast<uint8_t>(i);
        assert(spi_crc16(&b, 1) == reference_crc16_bitbybit(&b, 1));
    }
    std::vector<uint8_t> rnd(513);
    for (size_t i = 0; i < rnd.size(); ++i) {
        rnd[i] = static_cast<uint8_t>((i * 73 + 19) & 0xFF);
    }
    assert(spi_crc16(rnd) == reference_crc16_bitbybit(rnd.data(), rnd.size()));
    // Null/empty guard (L1)
    assert(spi_crc16(nullptr, 10) == 0xFFFF);
    assert(spi_crc16(nullptr, 0) == 0xFFFF);
    std::printf("[PASS] test_spi_crc16 (LUT exact match vs bit-by-bit + null guard)\n");
}

static void test_spi_framing_and_escaping() {
    // Include ALL 4 bytes escaped by msg::msg_packet: 0x7A, 0x7C, 0x7E, 0xFF + neighbors
    std::vector<uint8_t> payload = {
        0x00, 0x01, 0x79, 0x7A, 0x7B, 0x7C, 0x7D, 0x7E, 0x7F, 0xFE, 0xFF
    };
    auto wire = spi_encode_frame(0x0006, 0xAABBCCDD, payload);
    assert(wire.front() == SPI_FRAME_START);
    assert((wire.size() & 1U) == 0); // 16-bit aligned

    // Verify zero-alloc spi_encode_frame_into produces identical wire bytes + checks capacity
    uint8_t stack_wire[128];
    size_t n = spi_encode_frame_into(0x0006, 0xAABBCCDD, payload.data(), payload.size(),
                                     stack_wire, sizeof(stack_wire));
    assert(n == wire.size());
    assert(std::memcmp(stack_wire, wire.data(), n) == 0);
    assert(spi_encode_frame_into(0x0006, 0xAABBCCDD, payload.data(), payload.size(),
                                 stack_wire, 8) == 0);
    // Null payload with non-zero length must fail safely
    assert(spi_encode_frame_into(0x0006, 1, nullptr, 4, stack_wire, sizeof(stack_wire)) == 0);
    // Null/empty feed must be a safe no-op
    SpiStreamUnpacker null_u;
    null_u.feed(nullptr, 10, nullptr);
    assert(null_u.valid_frames() == 0 && null_u.crc_errors() == 0);

    // Verify no unescaped 0x7E, 0x7C, or 0xFF appears inside the body
    size_t end_pos = wire.size() - ((wire.back() == SPI_IDLE_PAD) ? 2 : 1);
    assert(wire[end_pos] == SPI_FRAME_END);
    for (size_t i = 1; i < end_pos; ++i) {
        if (wire[i] == SPI_FRAME_ESC) {
            ++i; // skip escaped byte
            continue;
        }
        assert(wire[i] != SPI_FRAME_START);
        assert(wire[i] != SPI_FRAME_END);
        assert(wire[i] != 0xFF);
    }

    // Feed in 14-byte chunks (matching LPC54113 kSpiChunkBytes) + 1 byte at a time
    SpiStreamUnpacker unpacker;
    std::vector<uint8_t> stream = {0xFF, 0xFF, 0xFF};
    stream.insert(stream.end(), wire.begin(), wire.end());
    stream.push_back(0xFF);
    stream.push_back(0xFF);

    std::vector<SpiFrame> frames;
    for (size_t off = 0; off < stream.size(); off += kSpiChunkBytes) {
        size_t chunk = std::min(kSpiChunkBytes, stream.size() - off);
        unpacker.feed(stream.data() + off, chunk, [&](const SpiFrame& f) { frames.push_back(f); });
    }
    assert(frames.size() == 1);
    assert(frames[0].cmd_id == 0x0006);
    assert(frames[0].seq == 0xAABBCCDD);
    assert(frames[0].payload == payload);
    assert(unpacker.valid_frames() == 1);
    assert(unpacker.crc_errors() == 0);

    // Corrupt a byte inside the frame -> must be rejected as CRC error
    auto bad = wire;
    bad[3] ^= 0x01;
    unpacker.feed(bad.data(), bad.size(), [&](const SpiFrame& f) { frames.push_back(f); });
    assert(frames.size() == 1);
    assert(unpacker.crc_errors() == 1);

    // Long 0xFF idle run + truncated start (0x7E resync) + two back-to-back frames (tests memchr path)
    std::vector<uint8_t> burst(200, SPI_IDLE_PAD);
    burst.push_back(SPI_FRAME_START);
    burst.push_back(0x11); // truncated frame, followed immediately by real frame start
    burst.insert(burst.end(), wire.begin(), wire.end());
    auto wire2 = spi_encode_frame(0x0005, 0x00000042, {1, 2, 3, 4});
    burst.insert(burst.end(), wire2.begin(), wire2.end());
    burst.insert(burst.end(), 64, SPI_IDLE_PAD);
    frames.clear();
    unpacker.feed(burst.data(), burst.size(), [&](const SpiFrame& f) { frames.push_back(f); });
    assert(frames.size() == 2);
    assert(frames[0].cmd_id == 0x0006 && frames[1].cmd_id == 0x0005 && frames[1].seq == 0x42);

    // Regression M3 + Live-hardware LPC54113 parity:
    //  1. Truncation right after 0x7A followed by 0x7E resyncs & decodes next frame.
    //  2. Real LPC54113 RX frames do NOT escape 0xFF (negative int16 high bytes appear as raw 0xFF
    //     between 0x7E and 0x7C) — must decode cleanly with crc_errors == 0!
    {
        SpiStreamUnpacker u2;
        std::vector<SpiFrame> f2;
        std::vector<uint8_t> s2 = {SPI_FRAME_START, 0x01, SPI_FRAME_ESC};
        s2.insert(s2.end(), wire2.begin(), wire2.end());

        // Real live-captured LPC54113 IMU (0x0005) payload containing raw unescaped 0xFF bytes:
        // pl = 31 fc fc ff e0 00 a0 fb 18 01 2e ff
        std::vector<uint8_t> raw_imu_body = {
            0x05, 0x00,             // cmd = 0x0005 (IMU)
            0x07, 0x00, 0x00, 0x00, // seq = 7
            0x31, 0xFC, 0xFC, 0xFF, // ax=-975, ay=-4 (raw 0xFF!)
            0xE0, 0x00, 0xA0, 0xFB, // az=+224, gx=-1120
            0x18, 0x01, 0x2E, 0xFF  // gy=+280, gz=-210 (raw 0xFF!)
        };
        const uint16_t raw_crc = spi_crc16(raw_imu_body);
        s2.push_back(SPI_FRAME_START);
        s2.insert(s2.end(), raw_imu_body.begin(), raw_imu_body.end());
        s2.push_back(static_cast<uint8_t>((raw_crc >> 8) & 0xFF));
        s2.push_back(static_cast<uint8_t>(raw_crc & 0xFF));
        s2.push_back(SPI_FRAME_END);

        s2.insert(s2.end(), wire.begin(), wire.end());
        u2.feed(s2.data(), s2.size(), [&](const SpiFrame& fr) { f2.push_back(fr); });
        assert(f2.size() == 3);
        assert(f2[0].cmd_id == 0x0005 && f2[1].cmd_id == 0x0005 && f2[1].seq == 7 && f2[2].cmd_id == 0x0006);
        ImuSample raw_imu{};
        assert(decode_imu_sample(f2[1].payload, raw_imu));
        assert(raw_imu.ax == -975 && raw_imu.ay == -4 && raw_imu.az == 224);
        assert(raw_imu.gx == -1120 && raw_imu.gy == 280 && raw_imu.gz == -210);
        assert(u2.crc_errors() == 1); // only the truncated 0x7A prefix

        // Unescaped frame overflow (> kMaxFrameBytes = 4096) must also increment crc_errors_
        std::vector<uint8_t> ovf(4200, 0x42);
        ovf[0] = SPI_FRAME_START;
        u2.feed(ovf.data(), ovf.size(), [&](const SpiFrame&) {});
        assert(u2.crc_errors() == 2);
    }
    std::printf("[PASS] test_spi_framing_and_escaping (incl. zero-alloc + memchr + live unescaped 0xFF RX)\n");
}

static void test_motor_and_imu_decoders() {
    // cmd 6 telemetry: 8 int16 LE fields
    std::vector<uint8_t> mot_raw;
    append_le16(mot_raw, -120); // wheel_left_speed
    append_le16(mot_raw,  135); // wheel_right_speed
    append_le16(mot_raw,  400); // waist_left_angle
    append_le16(mot_raw,  405); // waist_right_angle
    append_le16(mot_raw, 1500); // ear_left_angle
    append_le16(mot_raw, 1495); // ear_right_angle
    append_le16(mot_raw, 4096); // wheel_left_location
    append_le16(mot_raw, -512); // wheel_right_location

    MotorTelemetry mt{};
    assert(decode_motor_telemetry(mot_raw, mt));
    assert(mt.wheel_left_speed == -120);
    assert(mt.wheel_right_speed == 135);
    assert(mt.waist_left_angle == 400);
    assert(mt.waist_right_angle == 405);
    assert(mt.ear_left_angle == 1500);
    assert(mt.ear_right_angle == 1495);
    assert(mt.wheel_left_location == 4096);
    assert(mt.wheel_right_location == -512);

    // cmd 5 IMU: 6 int16 LE fields
    std::vector<uint8_t> imu_raw;
    append_le16(imu_raw, 100);
    append_le16(imu_raw, -200);
    append_le16(imu_raw, 16384);
    append_le16(imu_raw, 5);
    append_le16(imu_raw, -7);
    append_le16(imu_raw, 12);

    ImuSample imu{};
    assert(decode_imu_sample(imu_raw, imu));
    assert(imu.ax == 100 && imu.ay == -200 && imu.az == 16384);
    assert(imu.gx == 5 && imu.gy == -7 && imu.gz == 12);

    // cmd 7 status: LE16 at offset 12
    std::vector<uint8_t> st_raw(14, 0);
    st_raw[12] = 3; // fallen -> mapped 4
    int raw_c = 0, mapped = 0;
    assert(decode_posture_status(st_raw, raw_c, mapped));
    assert(raw_c == 3 && mapped == 4);

    // Wheel velocity calibration curve (libNavigation_algorithm.so)
    assert(wheel_mps_to_dev(0.0) == 0);
    assert(wheel_mps_to_dev(std::numeric_limits<double>::quiet_NaN()) == 0);
    assert(wheel_mps_to_dev(std::numeric_limits<double>::infinity()) == 0);
    assert(std::fabs(wheel_dev_to_mps(0)) < 1e-6);
    assert(wheel_mps_to_dev(2.0) == kWheelDevMax);
    assert(wheel_mps_to_dev(-2.0) == kWheelDevMin);
    int16_t d_quarter = wheel_mps_to_dev(0.25);
    assert(d_quarter > 50 && d_quarter < 90);

    // stop line
    auto sl = build_script_stop_payload();
    assert(sl.size() == 22);
    assert(read_le16(sl.data() + 12) == 99);

    // pick/fall detection toggle (exact match to pick_fall_oper::open/close @ 0x10bd230)
    auto pf_open = build_pick_fall_payload(true);
    assert(pf_open.size() == 22);
    assert(read_le16(pf_open.data() + 12) == 101);
    assert(read_le16(pf_open.data() + 14) == 0);
    for (size_t i = 0; i < 22; ++i) {
        if (i != 12) assert(pf_open[i] == 0);
    }
    auto pf_close = build_pick_fall_payload(false);
    assert(pf_close.size() == 22);
    assert(read_le16(pf_close.data() + 12) == 101);
    assert(read_le16(pf_close.data() + 14) == 1);
    for (size_t i = 0; i < 22; ++i) {
        if (i != 12 && i != 14) assert(pf_close[i] == 0);
    }

    // A stop line blocks the wheels; the next motion command must be preceded by one release line
    WheelReleaseTracker tr;
    const uint8_t go[2] = {60, 0};
    auto wheel = [&](bool moves) { return tr.before_send(McuCmd::WheelLeftSetSpeed, go, 2, moves); };
    auto script = [&](const std::vector<uint8_t>& p) { return tr.before_send(McuCmd::ScriptLine, p.data(), p.size(), false); };
    bool r = wheel(true);
    assert(r); // state unknown after a start
    r = wheel(true);
    assert(!r);
    r = script(pf_open);
    assert(!r);
    script(sl);
    r = wheel(false);
    assert(!r); // stopping needs no release
    r = wheel(true);
    assert(r);
    assert(tr.release_payload() == pf_open); // keeps pickup detection as it was
    script(sl);
    script(std::vector<uint8_t>(22, 0)); // an ordinary animation line does not release
    r = wheel(true);
    assert(r);
    script(pf_close);
    r = wheel(true);
    assert(!r);
    assert(tr.release_payload() == pf_close);
    (void)r;
    std::printf("[PASS] test_motor_and_imu_decoders\n");
}

static void test_th1520_protocol() {
    // TX command matches MII_app verbatim: bytes [10..13] == 0x00000000
    auto f1 = th1520_build_frame(static_cast<uint16_t>(Th1520Cmd::Connect), 0);
    assert(f1.size() == 14);
    assert(f1[0] == 'I' && f1[1] == 'M' && f1[2] == 'I' && f1[3] == 'Z');
    assert(f1[4] == 0x90 && f1[5] == 0x01); // 0x0190
    assert(f1[10] == 0 && f1[11] == 0 && f1[12] == 0 && f1[13] == 0);

    // SetVolume TX matches th1520::set_volume @ 0x1095890 verbatim (16 bytes)
    auto f_vol = th1520_build_frame(static_cast<uint16_t>(Th1520Cmd::SetVolume), 0, {0x03, 0x42});
    assert(f_vol.size() == 16);
    assert(f_vol[8] == 2 && f_vol[9] == 0);
    assert(f_vol[10] == 0 && f_vol[11] == 0 && f_vol[12] == 0 && f_vol[13] == 0);
    assert(f_vol[14] == 0x03 && f_vol[15] == 0x42);

    // DSP->Linux RX response uses "ZIMI" magic + th1520_crc32 in bytes [10..13]
    auto rsp = th1520_build_frame(0x0211, 0, {0x01, 0x4B}, /*include_crc=*/true);
    assert(rsp[0] == 'Z' && rsp[1] == 'I' && rsp[2] == 'M' && rsp[3] == 'I');
    std::vector<uint8_t> buf = {0x00, 'Z', 'I', 'X', 0x37}; // junk + partial magic
    buf.insert(buf.end(), rsp.begin(), rsp.end());
    Th1520Frame parsed;
    assert(th1520_try_parse_frame(buf, parsed));
    assert(parsed.cmd == 0x0211);
    assert(parsed.payload.size() == 2 && parsed.payload[0] == 1 && parsed.payload[1] == 0x4B);
    assert(buf.empty());

    // Exact byte-for-byte live silicon captures from real TH1520 ("1.1.26.MII.th1520")
    {
        std::vector<uint8_t> live_ver = {
            0x5A, 0x49, 0x4D, 0x49, 0x14, 0x02, 0x00, 0x00, 0x11, 0x00,
            0x40, 0xE3, 0x27, 0x12,
            '1','.','1','.','2','6','.','M','I','I','.','t','h','1','5','2','0'
        };
        Th1520Frame vf;
        assert(th1520_try_parse_frame(live_ver, vf));
        assert(vf.cmd == 0x0214 && vf.flags == 0);
        std::string vstr(vf.payload.begin(), vf.payload.end());
        assert(vstr == "1.1.26.MII.th1520");

        std::vector<uint8_t> live_vol = {
            0x5A, 0x49, 0x4D, 0x49, 0x11, 0x02, 0x00, 0x00, 0x02, 0x00,
            0x1F, 0x33, 0x05, 0x23, 0x01, 0x21
        };
        Th1520Frame volf;
        assert(th1520_try_parse_frame(live_vol, volf));
        assert(volf.cmd == 0x0211 && volf.payload.size() == 2 && volf.payload[0] == 1 && volf.payload[1] == 33);
    }

    // Corrupted RX CRC must be rejected
    auto bad_rsp = rsp;
    bad_rsp[10] ^= 0xFF;
    assert(!th1520_try_parse_frame(bad_rsp, parsed));

    // Defensive guards: null CRC input, oversized TX payload, and NaN/Inf KWS thresholds (H3)
    assert(th1520_crc32(nullptr, 10) == 0);
    std::vector<uint8_t> huge_pl(65536, 0);
    assert(th1520_build_frame(0x0112, 0, huge_pl).empty());
    assert(!th1520_kws_passes_threshold(std::numeric_limits<float>::quiet_NaN(), 0.9));
    assert(!th1520_kws_passes_threshold(std::numeric_limits<float>::quiet_NaN(), 0.0));
    assert(!th1520_kws_passes_threshold(std::numeric_limits<float>::infinity(), 0.9));
    assert(!th1520_kws_passes_threshold(-std::numeric_limits<float>::infinity(), 0.0));
    assert(!th1520_kws_passes_threshold(0.95f, std::numeric_limits<double>::quiet_NaN()));

    // Multilingual multi-phrase SetWorkParam payload (e.g. Polish + universal EN)
    {
        std::vector<Th1520WakePhrase> pl_phrases = {
            {"hh ah l ow l uw n ah", 0.0f, 1},
            {"ch eh sh ch l uw n ah", -0.05f, 1},
        };
        auto pl_bytes = th1520_build_multi_work_param_payload(0.65f, pl_phrases);
        std::string pl_str(pl_bytes.begin(), pl_bytes.end());
        assert(pl_str == "words=hh ah l ow l uw n ah,ch eh sh ch l uw n ah;thresh=0.650,0.600;major=1,1;\n");
    }
    std::printf("[PASS] test_th1520_protocol (TX=0 CRC, RX=th1520_crc32, NaN/Inf KWS guard, multi-phrase verified)\n");
}

static void test_sysfs_helpers() {
    assert(calibrate_battery_percent(0) == 1);
    assert(calibrate_battery_percent(10) == 1);
    assert(calibrate_battery_percent(50) == 45);
    assert(calibrate_battery_percent(100) == 100);
    assert(calibrate_battery_percent(150) == 100);

    // GPIO27 is ACTIVE-LOW (verified TouchFlagFilter @ 0xeba3d0/0xeba970: 0=touched, 1=idle)
    // Includes 500 ms press confirm for Petting AND 1000 ms release debounce between petting strokes
    TouchDetector td;
    assert(td.update(1, 0) == TouchGesture::None);          // initial idle
    assert(!td.is_touched() && !td.is_petting());
    assert(td.update(0, 100) == TouchGesture::TouchStart);  // finger down (0)
    assert(td.is_touched());
    assert(td.update(1, 220) == TouchGesture::Tap);         // lifted in 120ms (<300ms)
    assert(!td.is_touched());
    assert(td.update(0, 400) == TouchGesture::TouchStart);  // 2nd finger down
    assert(td.update(1, 520) == TouchGesture::DoubleTap);   // 2nd tap within <1000ms
    assert(td.update(0, 2000) == TouchGesture::TouchStart); // long hold start
    assert(td.update(0, 2400) == TouchGesture::None);       // <500ms not petting yet
    assert(td.update(0, 2500) == TouchGesture::Petting);    // >=500ms sustained -> Petting
    assert(td.is_petting());
    // Brief lift-off (300 ms between petting strokes) must NOT break petting!
    assert(td.update(1, 2700) == TouchGesture::None);
    assert(td.update(1, 2950) == TouchGesture::None);
    assert(td.is_petting());
    assert(td.update(0, 3000) == TouchGesture::None);       // hand back on head
    // Sustained release >= 1000 ms finally ends petting
    assert(td.update(1, 3500) == TouchGesture::None);       // release starts
    assert(td.update(1, 4490) == TouchGesture::None);       // 990 ms -> still debouncing
    assert(td.update(1, 4500) == TouchGesture::TouchEnd);   // 1000 ms -> TouchEnd!
    assert(!td.is_petting() && !td.is_touched());
    assert(td.update(2, 4600) == TouchGesture::None);       // invalid gpio value ignored
    assert(td.update(-1, 4700) == TouchGesture::None);
    // Regression W5: strict TouchFlagFilter::filte (0xeba970) parity — 0 ms is NOT a Tap,
    // 1..299 ms IS a Tap, and a 350 ms hold release clears has_last_tap_!
    {
        TouchDetector td0;
        assert(td0.update(1, 0) == TouchGesture::None);
        assert(td0.update(0, 10) == TouchGesture::TouchStart);
        assert(td0.update(1, 10) == TouchGesture::TouchEnd);   // 0 ms -> NOT Tap
        assert(td0.update(0, 20) == TouchGesture::TouchStart);
        assert(td0.update(1, 21) == TouchGesture::Tap);        // 1 ms -> Tap
        // Regression W4: 350 ms hold release must clear has_last_tap_ so subsequent tap is Tap, not DoubleTap
        assert(td0.update(0, 100) == TouchGesture::TouchStart);
        assert(td0.update(1, 450) == TouchGesture::TouchEnd);
        assert(td0.update(0, 550) == TouchGesture::TouchStart);
        assert(td0.update(1, 600) == TouchGesture::Tap);
    }

    // /proc/net/tcp active remote SSH/WebApp session parser (Wake-on-WLAN / CHARGE_FG suspend guard)
    {
        const uint16_t kPorts[] = {2222, 22, 8095, 8443};
        const char* kListenOnly =
            "  sl  local_address rem_address   st tx_queue rx_queue\n"
            "   0: 00000000:20FB 00000000:0000 0A 00000000:00000000\n"
            "   1: 00000000:1F9F 00000000:0000 0A 00000000:00000000\n"
            "   2: 00000000:08AE 00000000:0000 0A 00000000:00000000\n"
            "   3: 6914A8C0:1F9F 0100007F:E001 01 00000000:00000000\n" // loopback 127.0.0.1 ignored
            "   4: 6914A8C0:1F9F FC7BA8C0:E002 06 00000000:00000000\n" // TIME_WAIT ignored
            "   5: 6914A8C0:15B3 FC7BA8C0:E003 01 00000000:00000000\n"; // unrelated port 5555 ignored
        assert(!parse_proc_net_tcp_active(kListenOnly, kPorts, 4));

        const char* kSshActive =
            "  sl  local_address rem_address   st tx_queue rx_queue\n"
            "   0: 6914A8C0:08AE FC7BA8C0:F44F 01 00000000:00000000\n"; // remote SSH :2222
        assert(parse_proc_net_tcp_active(kSshActive, kPorts, 4));

        const char* kHttpsSynRecv =
            "  sl  local_address rem_address   st tx_queue rx_queue\n"
            "   0: 6914A8C0:20FB FC7BA8C0:D123 03 00000000:00000000\n"; // remote HTTPS :8443 SYN_RECV
        assert(parse_proc_net_tcp_active(kHttpsSynRecv, kPorts, 4));

        const char* kIpv6Loopback =
            "  sl  local_address                         remote_address                        st\n"
            "   0: 00000000000000000000000001000000:1F9F 00000000000000000000000001000000:C111 01\n";
        assert(!parse_proc_net_tcp_active(kIpv6Loopback, kPorts, 4));
    }
    std::printf("[PASS] test_sysfs_helpers (active-low GPIO27 + 1000ms petting debounce + battery + tcp guard)\n");
}

// Naive scalar pixel-by-pixel reference for exact bit-for-bit verification
static void reference_yuv420p_to_nv12_cw90(const uint8_t* sy, int ys,
                                           const uint8_t* su, int us,
                                           const uint8_t* sv, int vs,
                                           uint8_t* dst) {
    for (int y = 0; y < 256; ++y) {
        for (int x = 0; x < 320; ++x) {
            dst[x * 256 + (255 - y)] = sy[y * ys + x];
        }
    }
    uint8_t* duv = dst + 256 * 320;
    for (int uy = 0; uy < 128; ++uy) {
        for (int ux = 0; ux < 160; ++ux) {
            size_t di = (static_cast<size_t>(ux) * 128 + static_cast<size_t>(127 - uy)) * 2;
            duv[di]     = su[uy * us + ux];
            duv[di + 1] = sv[uy * vs + ux];
        }
    }
}

static void test_nv12_and_yuv420p_rotation() {
    // Use padded strides (352 / 192) just like FFmpeg H.264 AVFrame linesize!
    constexpr int kYS = 352;
    constexpr int kUS = 192;
    constexpr int kVS = 192;
    std::vector<uint8_t> py(kYS * 256), pu(kUS * 128), pv(kVS * 128);
    std::vector<uint8_t> src_nv12(320 * 256 * 3 / 2);
    for (int y = 0; y < 256; ++y) {
        for (int x = 0; x < 320; ++x) {
            uint8_t v = static_cast<uint8_t>((y * 31 + x * 17 + 7) & 0xFF);
            py[static_cast<size_t>(y) * kYS + static_cast<size_t>(x)] = v;
            src_nv12[static_cast<size_t>(y) * 320 + static_cast<size_t>(x)] = v;
        }
    }
    uint8_t* suv = src_nv12.data() + 320 * 256;
    for (int uy = 0; uy < 128; ++uy) {
        for (int ux = 0; ux < 160; ++ux) {
            uint8_t u = static_cast<uint8_t>((uy * 13 + ux * 29 + 3) & 0xFF);
            uint8_t v = static_cast<uint8_t>((uy * 43 + ux * 11 + 9) & 0xFF);
            pu[static_cast<size_t>(uy) * kUS + static_cast<size_t>(ux)] = u;
            pv[static_cast<size_t>(uy) * kVS + static_cast<size_t>(ux)] = v;
            suv[(static_cast<size_t>(uy) * 160 + static_cast<size_t>(ux)) * 2 + 0] = u;
            suv[(static_cast<size_t>(uy) * 160 + static_cast<size_t>(ux)) * 2 + 1] = v;
        }
    }

    std::vector<uint8_t> ref(256 * 320 * 3 / 2, 0);
    std::vector<uint8_t> out_nv12(256 * 320 * 3 / 2, 0);
    std::vector<uint8_t> out_yuv(256 * 320 * 3 / 2, 0);

    reference_yuv420p_to_nv12_cw90(py.data(), kYS, pu.data(), kUS, pv.data(), kVS, ref.data());
    rotate_nv12_320x256_cw90(src_nv12.data(), out_nv12.data());
    yuv420p_to_nv12_cw90(py.data(), kYS, pu.data(), kUS, pv.data(), kVS, out_yuv.data());

    // Exhaustive bit-for-bit verification of ALL 122,880 bytes!
    assert(out_nv12 == ref);
    assert(out_yuv == ref);

    // Regression C3 + P1: Direct VividEyes 320x240 NV12 -> 256x320 VOT CW90 rotation
    // Must map source y in [0..239] directly to visible HB_VOT crop columns x' = 239 - y in [0..239],
    // leaving cropped columns [240..255] untouched (zero 8px black bar, zero 8px crop!).
    {
        constexpr int kVividH = 240;
        constexpr int kVividUvH = 120;
        std::vector<uint8_t> src_320x240(320 * kVividH * 3 / 2);
        for (int y = 0; y < kVividH; ++y) {
            for (int x = 0; x < 320; ++x) {
                src_320x240[static_cast<size_t>(y) * 320 + static_cast<size_t>(x)] =
                    static_cast<uint8_t>((y * 37 + x * 19 + 5) & 0xFF);
            }
        }
        uint8_t* suv240 = src_320x240.data() + 320 * kVividH;
        for (int uy = 0; uy < kVividUvH; ++uy) {
            for (int ux = 0; ux < 160; ++ux) {
                const size_t si = (static_cast<size_t>(uy) * 160 + static_cast<size_t>(ux)) * 2;
                suv240[si + 0] = static_cast<uint8_t>((uy * 23 + ux * 11 + 1) & 0xFF);
                suv240[si + 1] = static_cast<uint8_t>((uy * 41 + ux * 7 + 3) & 0xFF);
            }
        }
        std::vector<uint8_t> out_240(256 * 320 * 3 / 2, 0xAA);
        std::memset(out_240.data() + 256 * 320, 0xBB, 256 * 320 / 2);
        rotate_nv12_320x240_cw90_to_256x320(src_320x240.data(), out_240.data());

        for (int x = 0; x < 320; ++x) {
            for (int y = 0; y < kVividH; ++y) {
                const uint8_t expect = src_320x240[static_cast<size_t>(y) * 320 + static_cast<size_t>(x)];
                const uint8_t got = out_240[static_cast<size_t>(x) * 256 + static_cast<size_t>(239 - y)];
                assert(got == expect);
            }
            // Cropped HB_VOT padding columns 240..255 must remain untouched
            for (int dx = 240; dx < 256; ++dx) {
                assert(out_240[static_cast<size_t>(x) * 256 + static_cast<size_t>(dx)] == 0xAA);
            }
        }
        const uint8_t* duv240 = out_240.data() + 256 * 320;
        for (int ux = 0; ux < 160; ++ux) {
            for (int uy = 0; uy < kVividUvH; ++uy) {
                const size_t si = (static_cast<size_t>(uy) * 160 + static_cast<size_t>(ux)) * 2;
                const size_t di = (static_cast<size_t>(ux) * 128 + static_cast<size_t>(119 - uy)) * 2;
                assert(duv240[di + 0] == suv240[si + 0]);
                assert(duv240[di + 1] == suv240[si + 1]);
            }
            for (int dux = 120; dux < 128; ++dux) {
                const size_t di = (static_cast<size_t>(ux) * 128 + static_cast<size_t>(dux)) * 2;
                assert(duv240[di + 0] == 0xBB && duv240[di + 1] == 0xBB);
            }
        }
    }

    // Quick micro-benchmark (100 iterations)
    auto t0 = std::chrono::steady_clock::now();
    for (int i = 0; i < 100; ++i) {
        yuv420p_to_nv12_cw90(py.data(), kYS, pu.data(), kUS, pv.data(), kVS, out_yuv.data());
    }
    double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    std::printf("[PASS] test_nv12_and_yuv420p_rotation (122,880 B + VividEyes 320x240->240x320 exact, %.3f ms/frame)\n",
                ms / 100.0);
}

static void test_real_material_txt(const std::string& path) {
    TxtScript sc;
    std::string err;
    auto t0 = std::chrono::steady_clock::now();
    bool ok = load_txt_script(path, sc, err);
    double parse_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    if (!ok) {
        std::fprintf(stderr, "[FAIL] test_real_material_txt: %s\n", err.c_str());
        assert(false);
    }
    assert(sc.frames.size() > 100);
    // Verify pre-packed spi_payload matches motor_words
    for (size_t i = 0; i < 11; ++i) {
        assert(read_le16(sc.frames[0].spi_payload.data() + i * 2) == sc.frames[0].motor_words[i]);
    }
    assert(sc.frames[0].left_led <= 100 && sc.frames[0].right_led <= 100);

    // Waist transition smoothing test (matches libtransition_generator.so)
    {
        TxtScript tr = sc;
        const int16_t target_l = tr.frames[19].motor_words[2] ? tr.frames[19].motor_words[2] : 300;
        const int16_t target_r = tr.frames[19].motor_words[3] ? tr.frames[19].motor_words[3] : 300;
        assert(apply_waist_transition(tr, 100, 800, 20));
        assert(tr.frames[0].motor_words[2] == 100 && tr.frames[0].motor_words[3] == 800);
        assert(tr.frames[19].motor_words[2] == target_l && tr.frames[19].motor_words[3] == target_r);
        // Verify pre-packed spi_payload bytes [4..7] were updated in lockstep
        assert(read_le16(tr.frames[0].spi_payload.data() + 4) == 100);
        assert(read_le16(tr.frames[0].spi_payload.data() + 6) == 800);
        assert(read_le16(tr.frames[10].spi_payload.data() + 4) == tr.frames[10].motor_words[2]);
        assert(read_le16(tr.frames[10].spi_payload.data() + 6) == tr.frames[10].motor_words[3]);
        // Out-of-range waist (>1300 or <0) must reject safely without modifying script (H4)
        assert(!apply_waist_transition(tr, 1500, 300, 20));
        assert(!apply_waist_transition(tr, -1, 300, 20));
        assert(!apply_waist_adjust_offset(tr, 1500));
        assert(!apply_waist_adjust_offset(tr, -1));
    }

    // Negative parser tests: directory, trailing junk on col 13, extra tokens after col 13 (L4), int16 overflow
    {
        TxtScript bad_sc;
        std::string bad_err;
        assert(!load_txt_script("/tmp", bad_sc, bad_err));
        assert(bad_sc.frames.empty());

        std::string tmp_path = "/tmp/loona_hal_bad_txt_" + std::to_string(::getpid()) + ".txt";
        FILE* fp = std::fopen(tmp_path.c_str(), "wb");
        if (fp) {
            std::fputs("10 20 0 0 0 0 0 0 0 0 0 0 0\n"
                       "10 20 0 0 0 0 0 0 0 0 0 0 99abc\n", fp);
            std::fclose(fp);
            assert(!load_txt_script(tmp_path, bad_sc, bad_err));
            assert(bad_sc.frames.empty()); // partial frames cleared on error
            std::remove(tmp_path.c_str());
        }
        fp = std::fopen(tmp_path.c_str(), "wb");
        if (fp) {
            std::fputs("10 20 0 0 0 0 0 0 0 0 0 0 0 999\n", fp);
            std::fclose(fp);
            assert(!load_txt_script(tmp_path, bad_sc, bad_err));
            assert(bad_sc.frames.empty()); // trailing col 14 rejected (L4)
            std::remove(tmp_path.c_str());
        }
        fp = std::fopen(tmp_path.c_str(), "wb");
        if (fp) {
            std::fputs("10 20 0 0 0 0 0 0 0 0 0 0 40000\n", fp);
            std::fclose(fp);
            assert(!load_txt_script(tmp_path, bad_sc, bad_err));
            assert(bad_sc.frames.empty());
            std::remove(tmp_path.c_str());
        }
    }
    std::printf("[PASS] test_real_material_txt (%s: %zu frames, %.2fs, parsed in %.3f ms)\n",
                path.c_str(), sc.frames.size(), sc.duration_sec(), parse_ms);
}

static void test_real_material_mp4(const std::string& mp4_path) {
    if (!has_inprocess_av_support()) {
        std::printf("[SKIP] test_real_material_mp4 (built without LOONA_HAVE_AV)\n");
        return;
    }
    Mp4BenchStats st;
    std::string err;
    bool ok = benchmark_mp4_decode(mp4_path, 48, st, err);
    if (!ok) {
        std::fprintf(stderr, "[FAIL] test_real_material_mp4: %s\n", err.c_str());
        assert(false);
    }
    assert(st.video_w == 320 && st.video_h == 256);
    assert(st.used_fast_yuv_path);
    assert(st.video_frames == 48);
    assert(st.audio_samples > 0);
    std::printf("[PASS] test_real_material_mp4 (%llu frames, %llu pcm samples, dec=%.3fms/f rot=%.3fms/f)\n",
                static_cast<unsigned long long>(st.video_frames),
                static_cast<unsigned long long>(st.audio_samples),
                st.video_decode_ms / static_cast<double>(st.video_frames),
                st.video_rotate_ms / static_cast<double>(st.video_frames));
}

static void test_jack_ringbuffer() {
    JackAudioClient jc;
    const int16_t s[4] = {0, 16384, -32768, 32767};
    assert(jc.push_s16(s, 4, 1.0f) == 4);
    assert(jc.buffered_samples() == 4);
    float out[6]{};
    assert(jc.pop_floats_rt(out, 6) == 4);
    assert(std::fabs(out[0] - 0.0f) < 1e-6f);
    assert(std::fabs(out[1] - 0.5f) < 1e-5f);
    assert(std::fabs(out[2] + 1.0f) < 1e-5f);
    assert(out[3] > 0.9999f && out[3] <= 1.0f);
    assert(out[4] == 0.0f && out[5] == 0.0f); // silence padded

    // Gain > 1 clamps strictly to [-1.0f, 1.0f] + clear() lock-free drop_target preemption
    assert(jc.push_s16(s, 4, 4.0f) == 4);
    jc.clear();
    assert(jc.buffered_samples() == 0);
    const int16_t s2[2] = {32767, -32768};
    assert(jc.push_s16(s2, 2, 2.0f) == 2);
    float out2[2]{};
    assert(jc.pop_floats_rt(out2, 2) == 2);
    assert(out2[0] == 1.0f && out2[1] == -1.0f);

    // Regression A1: full-ring clear() + push_s16() must respect consumer read_pos_ (zero SPSC race!)
    {
        JackAudioClient jc2;
        std::vector<int16_t> big(JackAudioClient::kRingCap, 12345);
        // Fill entire ring (all kRingCap slots), then clear() WITHOUT draining read_pos_
        assert(jc2.push_s16(big.data(), JackAudioClient::kRingCap, 1.0f) == JackAudioClient::kRingCap);
        assert(jc2.push_s16(big.data(), 16, 1.0f) == 0); // strictly full!
        jc2.clear();
        assert(jc2.buffered_samples() == 0);
        // Before consumer advances read_pos_, producer MUST NOT wrap around and overwrite unread region!
        assert(jc2.push_s16(big.data(), 16, 1.0f) == 0);
        float zbuf[8]{};
        assert(jc2.pop_floats_rt(zbuf, 8) == 0); // consumer catches read_pos_ up to drop_target_
        assert(jc2.push_s16(big.data(), 16, 1.0f) == 16); // now space is safely available!
    }

    // Regression A2: verify_jack_dlopen() must never SIGSEGV on missing library (no double dlerror!)
    {
        std::string jdetail;
        (void)verify_jack_dlopen(jdetail);
        assert(!jdetail.empty());
    }

    // Concurrent SPSC producer/RT-consumer full-ring + frequent clear() stress test (TSan + ASan!)
    std::atomic<bool> done{false};
    std::thread prod([&]() {
        int16_t blk[512];
        for (int i = 0; i < 512; ++i) blk[i] = static_cast<int16_t>((i - 256) * 64);
        for (int iter = 0; iter < 600; ++iter) {
            jc.push_s16(blk, 512, 1.0f);
            if ((iter % 37) == 0) jc.clear();
        }
        done.store(true, std::memory_order_release);
    });
    float tmp[64];
    while (!done.load(std::memory_order_acquire) || jc.buffered_samples() > 0) {
        jc.pop_floats_rt(tmp, 64);
    }
    prod.join();

    // Duplex mixer + smooth click-free ducking (5ms attack -> 0.15x, 80ms hold, 150ms release -> 1.0x) + mic capture SPSC
    {
        JackAudioClient dup;
        std::vector<int16_t> anim(4096, 16384); // constant +0.5
        std::vector<int16_t> tts(256, 8192);    // constant +0.25 for 16 ms @ 16 kHz (well past 5 ms attack!)
        assert(dup.push_s16(anim.data(), anim.size(), 1.0f) == anim.size());
        assert(dup.push_tts_s16(tts.data(), tts.size(), 1.0f) == tts.size());
        assert(dup.tts_buffered_samples() == 256);
        std::vector<float> mix(4096, 0.0f);
        assert(dup.pop_mixed_floats_rt(mix.data(), mix.size()) == 4096);
        // Sample 0 smoothly starts ducking (no abrupt single-sample click!)
        assert(mix[0] > 0.60f && mix[0] < 0.76f);
        // After 5 ms attack (~80 samples), steady-state ducking is anim*0.15 + tts = 0.075 + 0.25 = 0.325
        assert(std::fabs(mix[200] - 0.325f) < 1e-3f);
        // After TTS ends + 83ms hold (~1333 samples) + 150ms release (~2400 samples), anim returns to full +0.5
        assert(std::fabs(mix[4095] - 0.5f) < 1e-3f);
        assert(dup.tts_buffered_samples() == 0);

        // Instant TTS barge-in clear_tts()
        assert(dup.push_tts_s16(anim.data(), 4, 1.0f) == 4);
        dup.clear_tts();
        assert(dup.tts_buffered_samples() == 0);

        // Live speaker boost + C1 tanh soft-limiter (lifts quiet -23dBFS speech while bounding peaks < 0.965)
        {
            JackAudioClient boosted;
            boosted.set_output_boost(1.6f, 2.64f);
            const int16_t quiet_tts[4] = {2214, -2214, 14557, 32767}; // real ElevenLabs RMS & peak + full-scale stress
            assert(boosted.push_tts_s16(quiet_tts, 4, 1.0f) == 4);
            float bout[4]{};
            assert(boosted.pop_mixed_floats_rt(bout, 4) == 4);
            // Quiet sample (2214/32768 = 0.06757) scaled cleanly by 2.64x -> ~0.1784 (linear below 0.65 knee!)
            assert(std::fabs(bout[0] - (2214.0f / 32768.0f) * 2.64f) < 1e-3f);
            assert(std::fabs(bout[1] + bout[0]) < 1e-5f);
            // Peak 14557*2.64/32768 = 1.17 -> smoothly soft-limited into (0.85 .. 0.962) without hard clipping!
            assert(bout[2] > 0.85f && bout[2] < 0.962f);
            // Full-scale 32767*2.64 -> strictly below 0.965 ceiling!
            assert(bout[3] > 0.94f && bout[3] < 0.965f);
            assert(boosted.last_tts_audio_ms() > 0);
            assert(boosted.last_anim_audio_ms() == 0);
        }

        // Audible speaker activity tracking for own-audio KWS protection (silent frames stay 0, loud anim updates timestamp)
        {
            JackAudioClient monitor;
            monitor.set_output_boost(1.6f, 2.64f);
            std::vector<int16_t> silent(256, 120); // ~0.0036 raw * 1.6 = 0.0058 (well below audible gate)
            std::vector<float> out(256, 0.0f);
            assert(monitor.push_s16(silent.data(), silent.size(), 1.0f) == silent.size());
            assert(monitor.pop_mixed_floats_rt(out.data(), out.size()) == silent.size());
            assert(monitor.last_anim_audio_ms() == 0 && monitor.last_tts_audio_ms() == 0);

            // Soft single-sample click / faint idle breath must NOT pin own_audio=1
            std::vector<int16_t> click(256, 0);
            click[10] = 6000; // peak ~0.29 boosted, but frame RMS ~0.018 (< 0.10) -> ignored
            assert(monitor.push_s16(click.data(), click.size(), 1.0f) == click.size());
            assert(monitor.pop_mixed_floats_rt(out.data(), out.size()) == click.size());
            assert(monitor.last_anim_audio_ms() == 0 && monitor.last_anim_loud_ms() == 0 && monitor.last_tts_audio_ms() == 0);

            // Moderate animation sound sets last_anim_audio_ms but NOT last_anim_loud_ms
            std::vector<int16_t> mod(256, 7000); // ~0.21 raw * 1.6 = 0.34 (< 0.72 loud gate, >= 0.32/0.10 mod gate)
            assert(monitor.push_s16(mod.data(), mod.size(), 1.0f) == mod.size());
            assert(monitor.pop_mixed_floats_rt(out.data(), out.size()) == mod.size());
            assert(monitor.last_anim_audio_ms() > 0 && monitor.last_anim_loud_ms() == 0 && monitor.last_tts_audio_ms() == 0);

            std::vector<int16_t> loud(256, 16000); // ~0.49 raw * 1.6 -> soft-limited ~0.77 (trips loud burst gate too)
            assert(monitor.push_s16(loud.data(), loud.size(), 1.0f) == loud.size());
            assert(monitor.pop_mixed_floats_rt(out.data(), out.size()) == loud.size());
            assert(monitor.last_anim_audio_ms() > 0 && monitor.last_anim_loud_ms() > 0 && monitor.last_tts_audio_ms() == 0);
        }

        // Music from another program plays: her sounds are heard at half, loud ones too; her voice stays as it was
        {
            for (const int16_t level : {int16_t(3000), int16_t(30000)}) {
                JackAudioClient usual, quiet;
                usual.set_output_boost(1.6f, 2.64f);
                quiet.set_output_boost(1.6f, 2.64f);
                quiet.set_background_gain(0.5f);
                std::vector<int16_t> snd(4096, level);
                std::vector<float> a(4096), b(4096);
                assert(usual.push_s16(snd.data(), snd.size(), 1.0f) == snd.size());
                assert(quiet.push_s16(snd.data(), snd.size(), 1.0f) == snd.size());
                assert(usual.pop_mixed_floats_rt(a.data(), a.size()) == 4096);
                assert(quiet.pop_mixed_floats_rt(b.data(), b.size()) == 4096);
                assert(std::fabs(b[4000] / a[4000] - 0.5f) < 1e-3f);
                for (size_t i = 1; i < b.size(); ++i) assert(std::fabs(b[i] - b[i - 1]) < 0.01f); // no click

                quiet.set_background_gain(1.0f); // the music ended
                assert(quiet.push_s16(snd.data(), snd.size(), 1.0f) == snd.size());
                assert(quiet.pop_mixed_floats_rt(b.data(), b.size()) == 4096);
                assert(std::fabs(b[4000] - a[4000]) < 1e-4f);
            }
            JackAudioClient usual, quiet;
            quiet.set_background_gain(0.5f);
            std::vector<int16_t> say(512, 8192);
            std::vector<float> a(512), b(512);
            assert(usual.push_tts_s16(say.data(), say.size(), 1.0f) == say.size());
            assert(quiet.push_tts_s16(say.data(), say.size(), 1.0f) == say.size());
            (void)usual.pop_mixed_floats_rt(a.data(), a.size());
            (void)quiet.pop_mixed_floats_rt(b.data(), b.size());
            assert(a == b);
        }

        // Duplex mic capture SPSC float->s16 roundtrip + clamping
        const float mic_in[4] = {0.0f, 0.5f, -1.0f, 1.5f};
        assert(dup.push_capture_floats_rt(mic_in, 4) == 4);
        int16_t mic_out[4]{};
        assert(dup.pop_capture_s16(mic_out, 4) == 4);
        assert(mic_out[0] == 0);
        assert(std::abs(mic_out[1] - 16384) <= 1);
        assert(mic_out[2] <= -32767);
        assert(mic_out[3] == 32767);

        // Concurrent duplex TSan stress (anim producer + tts producer + mic RT producer + RT consumer)
        std::atomic<bool> stop_dup{false};
        std::thread t_tts([&]() {
            int16_t b[256];
            for (int i = 0; i < 256; ++i) b[i] = static_cast<int16_t>(i * 64);
            for (int k = 0; k < 200; ++k) {
                dup.push_tts_s16(b, 256, 1.0f);
                if ((k % 29) == 0) dup.clear_tts();
            }
        });
        std::thread t_cap([&]() {
            int16_t dst[128];
            while (!stop_dup.load(std::memory_order_acquire)) {
                dup.pop_capture_s16(dst, 128);
            }
        });
        float mix_rt[128];
        float cap_rt[128];
        for (int i = 0; i < 128; ++i) cap_rt[i] = 0.25f;
        for (int k = 0; k < 400; ++k) {
            dup.pop_mixed_floats_rt(mix_rt, 128);
            dup.push_capture_floats_rt(cap_rt, 128);
        }
        t_tts.join();
        stop_dup.store(true, std::memory_order_release);
        t_cap.join();
    }
    std::printf("[PASS] test_jack_ringbuffer (SPSC duplex mix/ducking/capture + clear/full-ring + A2 dlopen + TSan stress)\n");
}

static void test_rotating_logger() {
    const std::string dir = "/tmp/loona_rotlog_test_" + std::to_string(static_cast<long>(::getpid()));
    ::mkdir(dir.c_str(), 0755);

    // Create a fake stale archive (>48h old) that must be purged automatically on init/rotation
    const std::string stale_path = dir + "/unit.log.20240101-000000";
    {
        FILE* f = std::fopen(stale_path.c_str(), "wb");
        assert(f != nullptr);
        std::fputs("stale log line\n", f);
        std::fclose(f);
        struct timeval tvs[2]{};
        tvs[0].tv_sec = static_cast<time_t>(std::time(nullptr)) - 72 * 3600;
        tvs[1].tv_sec = tvs[0].tv_sec;
        assert(::utimes(stale_path.c_str(), tvs) == 0);
    }

    auto& logger = RotatingLogger::instance();
    RotatingLogConfig cfg;
    cfg.dir = dir;
    cfg.file_prefix = "unit.log";
    cfg.max_file_bytes = 4096;
    cfg.max_backup_files = 3;
    cfg.max_age_seconds = 48LL * 3600LL;
    cfg.mirror_stderr = false;
    assert(logger.init(cfg));

    // Stale >48h archive must already be gone
    struct stat st{};
    assert(::stat(stale_path.c_str(), &st) != 0);

    // Emit enough lines (~20 KB) to force >= 4 rotations and exercise max_backup_files cap
    for (int i = 0; i < 180; ++i) {
        logger.logf(LogLevel::Info, "test.rot", "rotating payload line %03d abcdefghijklmnopqrstuvwxyz0123456789_0123456789", i);
    }
    assert(logger.rotations() >= 3);

    // Count remaining unit.log* archives and enforce max_backup_files cap (1 active + <=3 backups)
    int total_files = 0;
    int backup_files = 0;
    DIR* d = ::opendir(dir.c_str());
    assert(d != nullptr);
    while (struct dirent* ent = ::readdir(d)) {
        std::string name(ent->d_name);
        if (name == "unit.log") {
            ++total_files;
        } else if (name.rfind("unit.log.", 0) == 0) {
            ++total_files;
            ++backup_files;
        }
    }
    ::closedir(d);
    assert(total_files >= 2);
    assert(backup_files <= 3);

    logger.shutdown();
    // Cleanup temporary test directory
    d = ::opendir(dir.c_str());
    if (d) {
        while (struct dirent* ent = ::readdir(d)) {
            std::string name(ent->d_name);
            if (name != "." && name != "..") {
                ::unlink((dir + "/" + name).c_str());
            }
        }
        ::closedir(d);
    }
    ::rmdir(dir.c_str());
    std::printf("[PASS] test_rotating_logger (size rotation, max_backup_files cap, 48h expiry pruning)\n");
}

static void test_mii_path_detection() {
    char tmpl[] = "/tmp/loona_mii_paths_test_XXXXXX";
    char* root_c = ::mkdtemp(tmpl);
    assert(root_c != nullptr);
    const std::string root(root_c);
    auto mk = [](const std::string& p) { assert(::mkdir(p.c_str(), 0755) == 0); };
    mk(root + "/app");
    mk(root + "/app/MII");
    mk(root + "/app/MII/1.4.78.MII");
    mk(root + "/app/MII/1.4.78.MII/lib");
    mk(root + "/app/MII/1.5.9.MII");
    mk(root + "/app/MII/1.5.9.MII/lib");
    mk(root + "/app/MII/1.5.27.MII");
    mk(root + "/app/MII/1.5.27.MII/lib");
    mk(root + "/app/MII/1.5.99.MII"); // no lib/ or solution_configs/ -> ignored in favor of 1.5.27
    mk(root + "/app/MII/resource");
    mk(root + "/app/MII/resource/material");
    mk(root + "/app/MII/resource/material/1.2.70.MII.material");
    mk(root + "/app/MII/resource/material/1.2.71.MII.material");
    mk(root + "/app/MII/resource/material/1.2.9.MII.material");
    for (const char* mv : {"1.2.9.MII.material", "1.2.70.MII.material", "1.2.71.MII.material"}) {
        std::string db = root + "/app/MII/resource/material/" + mv + "/material.db";
        FILE* f = std::fopen(db.c_str(), "wb");
        assert(f != nullptr);
        std::fclose(f);
    }

    assert(detect_mii_app_dir(root) == root + "/app/MII/1.5.27.MII");
    assert(detect_mii_material_dir(root) == root + "/app/MII/resource/material/1.2.71.MII.material");
    // Missing rootfs falls back cleanly
    assert(detect_mii_app_dir(root + "/missing") == root + "/missing/app/MII/1.5.22.MII");
    assert(detect_mii_material_dir(root + "/missing") == root + "/missing/app/MII/resource/material/1.2.70.MII.material");

    for (const char* mv : {"1.2.9.MII.material", "1.2.70.MII.material", "1.2.71.MII.material"}) {
        ::unlink((root + "/app/MII/resource/material/" + mv + "/material.db").c_str());
        ::rmdir((root + "/app/MII/resource/material/" + mv).c_str());
    }
    ::rmdir((root + "/app/MII/resource/material").c_str());
    ::rmdir((root + "/app/MII/resource").c_str());
    ::rmdir((root + "/app/MII/1.5.99.MII").c_str());
    for (const char* av : {"1.4.78.MII", "1.5.9.MII", "1.5.27.MII"}) {
        ::rmdir((root + "/app/MII/" + av + "/lib").c_str());
        ::rmdir((root + "/app/MII/" + av).c_str());
    }
    ::rmdir((root + "/app/MII").c_str());
    ::rmdir((root + "/app").c_str());
    ::rmdir(root.c_str());
    std::printf("[PASS] test_mii_path_detection (numeric semver 1.5.9 < 1.5.27, 1.2.70 < 1.2.71)\n");
}

static void test_supertonic_nfkd_table() {
    using namespace supertonic_nfkd;
    assert(kEntryCount >= 3000U);
    assert(kPoolSize > 0U);
    // Table must be strictly sorted for binary search and in-bounds for kPool
    for (size_t i = 0; i < kEntryCount; ++i) {
        if (i > 0) {
            assert(kEntries[i - 1].cp < kEntries[i].cp);
        }
        assert(kEntries[i].len >= 1U);
        assert(static_cast<size_t>(kEntries[i].offset) + kEntries[i].len <= kPoolSize);
    }

    auto expect_seq = [](uint16_t cp, const std::vector<uint16_t>& want) {
        const Entry* e = lookup(cp);
        assert(e != nullptr);
        assert(e->len == want.size());
        for (size_t i = 0; i < want.size(); ++i) {
            assert(kPool[e->offset + i] == want[i]);
        }
    };

    // Polish (ą, ć, ę, ń, ś, ź, ż)
    expect_seq(0x0105, {0x0061, 0x0328}); // ą
    expect_seq(0x0107, {0x0063, 0x0301}); // ć
    expect_seq(0x0119, {0x0065, 0x0328}); // ę
    expect_seq(0x0144, {0x006E, 0x0301}); // ń
    expect_seq(0x015B, {0x0073, 0x0301}); // ś
    expect_seq(0x017A, {0x007A, 0x0301}); // ź
    expect_seq(0x017C, {0x007A, 0x0307}); // ż
    // Romanian standard + legacy cedilla folding (ş/ţ -> s/t + 0x0326)
    expect_seq(0x0103, {0x0061, 0x0306}); // ă
    expect_seq(0x0219, {0x0073, 0x0326}); // ș
    expect_seq(0x021B, {0x0074, 0x0326}); // ț
    expect_seq(0x015F, {0x0073, 0x0326}); // ş -> s + 0x0326
    expect_seq(0x0163, {0x0074, 0x0326}); // ţ -> t + 0x0326
    // Czech, Hungarian, Vietnamese, Russian, Japanese dakuten, Arabic, fullwidth CJK punct
    expect_seq(0x0159, {0x0072, 0x030C}); // ř
    expect_seq(0x0151, {0x006F, 0x030B}); // ő
    expect_seq(0x1EC7, {0x0065, 0x0323, 0x0302}); // ệ (CCC 220 dot-below before CCC 230 circumflex)
    expect_seq(0x0451, {0x0435, 0x0308}); // ё
    expect_seq(0x304C, {0x304B, 0x3099}); // が
    expect_seq(0x0623, {0x0627, 0x0654}); // أ
    expect_seq(0xFF01, {0x0021});         // ！ -> !
    expect_seq(0xFF1F, {0x003F});         // ？ -> ?
    // Non-decomposable codepoints return nullptr
    assert(lookup(0x0041) == nullptr);
    assert(lookup(0x0142) == nullptr); // ł is already directly indexed

    // Hangul algorithmic Jamo decomposition (안 = U+C548 -> L+V+T, 하 = U+D558 -> L+V)
    uint16_t jamo[3]{};
    assert(decompose_hangul(0xC548, jamo) == 3U);
    assert(jamo[0] == 0x110B && jamo[1] == 0x1161 && jamo[2] == 0x11AB);
    assert(decompose_hangul(0xD558, jamo) == 2U);
    assert(jamo[0] == 0x1112 && jamo[1] == 0x1161);
    assert(decompose_hangul(0x0041, jamo) == 0U);
    std::printf("[PASS] test_supertonic_nfkd_table (%zu sorted BMP entries, %zu pool u16s, Hangul Jamo verified)\n",
                kEntryCount, kPoolSize);
}

int main(int argc, char** argv) {
    test_spi_crc16();
    test_spi_framing_and_escaping();
    test_motor_and_imu_decoders();
    test_th1520_protocol();
    test_sysfs_helpers();
    test_nv12_and_yuv420p_rotation();
    test_jack_ringbuffer();
    test_rotating_logger();
    test_mii_path_detection();
    test_supertonic_nfkd_table();
    std::string sample_txt =
        (argc > 1)
            ? argv[1]
            : robot_materials() + "/AST_F_heart_1/AST_F_heart_1.txt";
    if (have_robot_file(sample_txt, "real animation script")) test_real_material_txt(sample_txt);
    std::string sample_mp4 =
        (argc > 2)
            ? argv[2]
            : robot_materials() + "/AST_F_heart_1/AST_F_heart_1.mp4";
    if (have_robot_file(sample_mp4, "real animation video")) test_real_material_mp4(sample_mp4);
    std::printf("ALL UNIT TESTS PASSED!\n");
    return 0;
}
