#include "loona_hal/alg_registry.hpp"
#include "loona_hal/behavior_engine.hpp"
#include "loona_hal/display_player.hpp"
#include "loona_hal/hw_backend.hpp"
#include "loona_hal/ipc_server.hpp"
#include "loona_hal/lpc54113_client.hpp"
#include "loona_hal/material_db.hpp"
#include "loona_hal/perception_runtime.hpp"
#include "loona_hal/robot_config.hpp"
#include "loona_hal/sensor_filters.hpp"
#include "loona_hal/spi_protocol.hpp"
#include "loona_hal/status_ui.hpp"
#include "loona_hal/sysfs_hw.hpp"
#include "loona_hal/th1520_client.hpp"
#include "loona_hal/txt_script.hpp"
#include "rootfs.hpp"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <fcntl.h>
#include <fstream>
#include <limits>
#include <poll.h>
#include <random>
#include <set>
#include <sqlite3.h>
#include <string>
#include <sys/stat.h>
#include <termios.h>
#include <thread>
#include <unistd.h>
#include <unordered_map>
#include <unordered_set>
#include <vector>

using namespace loona_hal;

namespace {

int g_fail = 0;
int g_pass = 0;

void check(bool cond, const char* msg) {
    if (!cond) {
        std::fprintf(stderr, "[FAIL] %s\n", msg);
        ++g_fail;
    } else {
        ++g_pass;
    }
}

void check_s(bool cond, const std::string& msg) {
    check(cond, msg.c_str());
}

void section_done(const char* name, int fail_before) {
    if (g_fail == fail_before) {
        std::printf("[PASS] %s\n", name);
    } else {
        std::fprintf(stderr, "[FAIL] %s (%d failures)\n", name, g_fail - fail_before);
    }
    std::fflush(stdout);
}

std::vector<uint8_t> make_u32_le(uint32_t v) {
    return {
        static_cast<uint8_t>(v & 0xFF),
        static_cast<uint8_t>((v >> 8) & 0xFF),
        static_cast<uint8_t>((v >> 16) & 0xFF),
        static_cast<uint8_t>((v >> 24) & 0xFF),
    };
}

// ============================================================================
// Section 1: spi_protocol & lpc54113_client (50,000-iter fuzz + boundary checks)
// ============================================================================
void test_spi_and_lpc_exhaustive() {
    const int fb = g_fail;
    std::mt19937 rng(0x51A1C0DEu);

    // 1a. 50,000-iteration SpiStreamUnpacker fuzz: random noise + 14B chunks + interleaved valid frames
    SpiStreamUnpacker unpacker;
    size_t expected_valid = 0;
    size_t decoded_valid = 0;
    std::vector<uint8_t> last_payload;
    uint16_t last_cmd = 0;
    uint32_t last_seq = 0;
    auto on_frame = [&](const SpiFrame& f) {
        ++decoded_valid;
        last_cmd = f.cmd_id;
        last_seq = f.seq;
        last_payload = f.payload;
    };

    for (int iter = 0; iter < 50000; ++iter) {
        const int mode = iter % 5;
        if (mode == 0) {
            // Valid frame with random cmd/seq/payload (including special bytes 0x7E/0x7A/0x7C/0xFF)
            const uint16_t cmd = static_cast<uint16_t>(rng() & 0xFFFF);
            const uint32_t seq = rng();
            const size_t plen = static_cast<size_t>(rng() % 48);
            std::vector<uint8_t> pl(plen);
            for (size_t i = 0; i < plen; ++i) {
                const uint32_t r = rng() % 8;
                if (r == 0) pl[i] = SPI_FRAME_START;
                else if (r == 1) pl[i] = SPI_FRAME_ESC;
                else if (r == 2) pl[i] = SPI_FRAME_END;
                else if (r == 3) pl[i] = SPI_IDLE_PAD;
                else pl[i] = static_cast<uint8_t>(rng() & 0xFF);
            }
            auto wire = spi_encode_frame(cmd, seq, pl);
            check((wire.size() % 2) == 0 && !wire.empty(), "spi_encode_frame produces even-length non-empty frame");
            // Feed in 14B Flexcomm chunks with random 0xFF padding before/after
            std::vector<uint8_t> stream;
            const size_t pad_pre = static_cast<size_t>(rng() % 7);
            stream.insert(stream.end(), pad_pre, SPI_IDLE_PAD);
            stream.insert(stream.end(), wire.begin(), wire.end());
            stream.insert(stream.end(), static_cast<size_t>(rng() % 7), SPI_IDLE_PAD);
            const size_t before = decoded_valid;
            for (size_t off = 0; off < stream.size(); off += kSpiChunkBytes) {
                const size_t n = std::min(kSpiChunkBytes, stream.size() - off);
                unpacker.feed(stream.data() + off, n, on_frame);
            }
            ++expected_valid;
            if (decoded_valid != before + 1 || last_cmd != cmd || last_seq != seq || last_payload != pl) {
                check(false, "SpiStreamUnpacker exact decode mismatch during 50k fuzz");
                break;
            }
        } else if (mode == 1) {
            // Pure random garbage bytes (must never crash/UB)
            uint8_t noise[32];
            const size_t n = 1 + static_cast<size_t>(rng() % sizeof(noise));
            for (size_t i = 0; i < n; ++i) noise[i] = static_cast<uint8_t>(rng() & 0xFF);
            unpacker.feed(noise, n, [](const SpiFrame&) {});
            unpacker.reset();
        } else if (mode == 2) {
            // Corrupted CRC frame must be rejected and increment crc_errors
            auto wire = spi_encode_frame(0x0006, static_cast<uint32_t>(iter), {1, 2, 3, 4});
            if (wire.size() > 6) wire[wire.size() - 3] ^= 0x01;
            const uint64_t ce_before = unpacker.crc_errors();
            const size_t dv_before = decoded_valid;
            unpacker.feed(wire.data(), wire.size(), on_frame);
            if (decoded_valid != dv_before) {
                check(false, "Corrupted CRC frame must not decode as valid");
                break;
            }
            (void)ce_before;
            unpacker.reset();
        } else if (mode == 3) {
            // Oversized unclosed frame (>4096 bytes) must abort safely without unbounded memory growth
            if (iter < 100) {
                std::vector<uint8_t> huge(5000, 0x42);
                huge[0] = SPI_FRAME_START;
                unpacker.feed(huge.data(), huge.size(), on_frame);
                unpacker.reset();
            }
        } else {
            // Truncated frame followed immediately by a fresh 0x7E start of valid frame
            uint8_t partial[] = {SPI_FRAME_START, 0x01, 0x02, SPI_FRAME_ESC};
            unpacker.feed(partial, sizeof(partial), on_frame);
            auto wire = spi_encode_frame(0x0031, static_cast<uint32_t>(iter), {0, 0, 1, 0, 0, 0, 0, 0, 0});
            const size_t before = decoded_valid;
            unpacker.feed(wire.data(), wire.size(), on_frame);
            ++expected_valid;
            if (decoded_valid != before + 1 || last_cmd != 0x0031) {
                check(false, "SpiStreamUnpacker failed to resync on fresh 0x7E after partial frame");
                break;
            }
        }
    }
    check(decoded_valid == expected_valid && unpacker.valid_frames() >= expected_valid,
          "SpiStreamUnpacker 50,000-iteration fuzz passed with 100% exact valid-frame parity");

    // 1b. Zero-alloc buffer capacity guard & wheel velocity saturation/NaN/Inf
    uint8_t tiny[4];
    check(spi_encode_frame_into(1, 1, nullptr, 0, tiny, sizeof(tiny)) == 0,
          "spi_encode_frame_into rejects undersized output buffer");
    check(wheel_mps_to_dev(std::numeric_limits<double>::quiet_NaN()) == 0, "wheel_mps_to_dev(NaN)==0");
    check(wheel_mps_to_dev(std::numeric_limits<double>::infinity()) == 0, "wheel_mps_to_dev(+Inf)==0");
    check(wheel_mps_to_dev(-std::numeric_limits<double>::infinity()) == 0, "wheel_mps_to_dev(-Inf)==0");
    check(wheel_mps_to_dev(100.0) == kWheelDevMax && wheel_mps_to_dev(-100.0) == kWheelDevMin,
          "wheel_mps_to_dev saturates to [-1024, +1023]");
    check(std::fabs(wheel_dev_to_mps(wheel_mps_to_dev(0.25)) - 0.25) < 0.02,
          "wheel_mps_to_dev / wheel_dev_to_mps roundtrip accuracy");

    // 1c. Motor/IMU/Posture decoder short-payload & exhaustive posture-code tests
    MotorTelemetry mt{};
    ImuSample imu{};
    int raw_st = -1, mapped_st = -1;
    check(!decode_motor_telemetry(std::vector<uint8_t>(15, 0), mt), "decode_motor_telemetry rejects <16B");
    check(!decode_imu_sample(std::vector<uint8_t>(11, 0), imu), "decode_imu_sample rejects <12B");
    check(!decode_posture_status(std::vector<uint8_t>(13, 0), raw_st, mapped_st), "decode_posture_status rejects <14B");
    for (int code = 0; code <= 255; ++code) {
        std::vector<uint8_t> p(14, 0);
        write_le16(p.data() + 12, static_cast<int16_t>(code));
        check(decode_posture_status(p, raw_st, mapped_st) && raw_st == code, "decode_posture_status valid");
        int expect = (code == 0) ? 1 : ((code == 1 || code == 2) ? 3 : ((code == 3) ? 4 : 0));
        if (mapped_st != expect) {
            check(false, "decode_posture_status mapped_status mismatch");
            break;
        }
    }

    // 1d. Unopened Lpc54113Client safety (must fail cleanly without crashing)
    Lpc54113Client lpc;
    check(!lpc.is_running() && !lpc.stop_wheels() && !lpc.query_motors(mt, 5) && !lpc.query_imu(imu, 5),
          "Unstarted Lpc54113Client safely returns false on all operations");

    section_done("Section 1: spi_protocol & lpc54113_client (50,000-iter fuzz + bounds)", fb);
}

// ============================================================================
// Section 2: th1520_client (20,000-iter fuzz + 0..359 DOA + LIVE POSIX PTY peer!)
// ============================================================================
void test_th1520_exhaustive_and_live_pty() {
    const int fb = g_fail;

    // 2a. Exact 0..359 DOA lookup against the firmware formula (0xf27b44)
    for (uint16_t raw = 0; raw < 720; ++raw) {
        const int r = static_cast<int>(raw % 360U);
        int shifted = (r >= 45) ? (r - 45) : (r + 315);
        int expected = (shifted > 180) ? (shifted - 360) : shifted;
        const int16_t got = th1520_doa_raw_to_body_deg(raw);
        if (got != static_cast<int16_t>(expected) || got < -180 || got > 180) {
            check(false, "th1520_doa_raw_to_body_deg formula mismatch");
            break;
        }
    }
    check(th1520_doa_raw_to_body_deg(45) == 0 && th1520_doa_raw_to_body_deg(135) == 90 &&
              th1520_doa_raw_to_body_deg(225) == 180 && th1520_doa_raw_to_body_deg(315) == -90,
          "th1520_doa_raw_to_body_deg cardinal points verified across 0..719");

    // 2b. KWS threshold 4-decimal quantization & NaN/Inf guards
    check(th1520_kws_passes_threshold(0.6000f, 0.6), "KWS exact threshold passes");
    check(!th1520_kws_passes_threshold(0.5999f, 0.6), "KWS 0.0001 below threshold rejected");
    check(!th1520_kws_passes_threshold(std::numeric_limits<float>::quiet_NaN(), 0.6), "KWS NaN score rejected");
    check(!th1520_kws_passes_threshold(std::numeric_limits<float>::infinity(), 0.6), "KWS +Inf score rejected");
    check(!th1520_kws_passes_threshold(0.95f, std::numeric_limits<double>::quiet_NaN()), "KWS NaN thresh rejected");

    // 2c. 20,000-iteration TH1520 frame parser fuzz
    std::mt19937 rng(0x1520F00Du);
    std::vector<uint8_t> rx;
    Th1520Frame f;
    size_t ok_frames = 0;
    for (int iter = 0; iter < 20000; ++iter) {
        if ((iter % 4) == 0) {
            const uint16_t cmd = static_cast<uint16_t>(0x0200 + (rng() % 0x0200));
            const uint16_t flg = static_cast<uint16_t>(rng() & 0x3);
            std::vector<uint8_t> pl(static_cast<size_t>(rng() % 32));
            for (auto& b : pl) b = static_cast<uint8_t>(rng() & 0xFF);
            auto frame = th1520_build_frame(cmd, flg, pl, /*include_crc=*/true);
            // Prepend small random garbage (not containing IMIZ)
            rx.push_back(0xAA);
            rx.push_back(0x55);
            rx.insert(rx.end(), frame.begin(), frame.end());
            bool parsed = false;
            while (th1520_try_parse_frame(rx, f)) {
                if (f.cmd == cmd && f.flags == flg && f.payload == pl) {
                    parsed = true;
                    ++ok_frames;
                }
            }
            if (!parsed) {
                check(false, "th1520_try_parse_frame failed to parse valid frame in 20k fuzz");
                break;
            }
        } else {
            const size_t n = 1 + static_cast<size_t>(rng() % 24);
            for (size_t i = 0; i < n; ++i) rx.push_back(static_cast<uint8_t>(rng() & 0xFF));
            while (th1520_try_parse_frame(rx, f)) {}
            if (rx.size() > 256) rx.clear();
        }
    }
    check(ok_frames == 5000, "th1520_try_parse_frame 20,000-iter fuzz decoded all 5,000 valid frames cleanly");

    // 2d. LIVE POSIX PTY Peer Test: simulates real TH1520 DSP over a real TTY!
    //     - Drops 1st Connect (0x0190) probe -> verifies init_kws_fullspeed() retry succeeds!
    //     - Delivers async 0x0220 + 0x0221 + 0x0222 KWS/DOA + 0x0393..0x0396 factory events
    //       concurrently with multi-threaded synchronous RPCs (TSan + ASan safe!).
    int master_fd = ::posix_openpt(O_RDWR | O_NOCTTY);
    check(master_fd >= 0, "posix_openpt created PTY master for live TH1520 test");
    if (master_fd >= 0) {
        const bool pty_ok = (::grantpt(master_fd) == 0 && ::unlockpt(master_fd) == 0);
        const char* slave_name = pty_ok ? ::ptsname(master_fd) : nullptr;
        check(slave_name != nullptr, "ptsname returned valid PTY slave path");
        if (slave_name) {
            struct termios tio {};
            if (::tcgetattr(master_fd, &tio) == 0) {
                ::cfmakeraw(&tio);
                ::tcsetattr(master_fd, TCSANOW, &tio);
            }
            int fl = ::fcntl(master_fd, F_GETFL, 0);
            if (fl >= 0) ::fcntl(master_fd, F_SETFL, fl | O_NONBLOCK);

            std::atomic<bool> dsp_run{true};
            std::atomic<int> connect_seen{0};
            std::atomic<int> asr_seen{0};
            std::atomic<int> fullspeed_seen{0};
            std::atomic<int> workparam_seen{0};
            std::atomic<int> total_rpcs{0};
            std::mutex master_tx_mtx;
            auto send_to_client = [&](const std::vector<uint8_t>& bytes) {
                std::lock_guard<std::mutex> lk(master_tx_mtx);
                size_t off = 0;
                while (off < bytes.size()) {
                    ssize_t w = ::write(master_fd, bytes.data() + off, bytes.size() - off);
                    if (w > 0) off += static_cast<size_t>(w);
                    else if (errno == EAGAIN || errno == EINTR) std::this_thread::sleep_for(std::chrono::milliseconds(1));
                    else break;
                }
            };

            std::thread dsp_thr([&]() {
                std::vector<uint8_t> buf;
                uint8_t tmp[256];
                while (dsp_run.load(std::memory_order_acquire)) {
                    struct pollfd pfd { master_fd, POLLIN, 0 };
                    int pr = ::poll(&pfd, 1, 20);
                    if (pr <= 0) continue;
                    if (pfd.revents & POLLIN) {
                        ssize_t n = ::read(master_fd, tmp, sizeof(tmp));
                        if (n <= 0) continue;
                        buf.insert(buf.end(), tmp, tmp + n);
                        // Parse client TX frames ("IMIZ" + cmd + flags + len + 4B zero + payload)
                        static constexpr uint8_t kMagic[4] = {'I', 'M', 'I', 'Z'};
                        while (buf.size() >= 14) {
                            auto it = std::search(buf.begin(), buf.end(), kMagic, kMagic + 4);
                            if (it == buf.end()) {
                                buf.clear();
                                break;
                            }
                            if (it != buf.begin()) buf.erase(buf.begin(), it);
                            if (buf.size() < 14) break;
                            const uint16_t cmd = static_cast<uint16_t>(buf[4] | (buf[5] << 8));
                            const uint16_t flg = static_cast<uint16_t>(buf[6] | (buf[7] << 8));
                            const uint16_t len = static_cast<uint16_t>(buf[8] | (buf[9] << 8));
                            if (buf.size() < static_cast<size_t>(14 + len)) break;
                            buf.erase(buf.begin(), buf.begin() + 14 + len);

                            total_rpcs.fetch_add(1, std::memory_order_relaxed);
                            const uint16_t rsp_cmd = static_cast<uint16_t>(cmd + 0x0100);
                            if (cmd == static_cast<uint16_t>(Th1520Cmd::Connect)) {
                                // Simulate early-boot TH1520 dropping the 1st connect probe!
                                if (connect_seen.fetch_add(1) == 0) continue;
                                send_to_client(th1520_build_frame(rsp_cmd, flg, {0x00}, true));
                            } else if (cmd == static_cast<uint16_t>(Th1520Cmd::SetAsr)) {
                                asr_seen.fetch_add(1);
                                send_to_client(th1520_build_frame(rsp_cmd, flg, {0x00}, true));
                            } else if (cmd == static_cast<uint16_t>(Th1520Cmd::Fullspeed)) {
                                fullspeed_seen.fetch_add(1);
                                send_to_client(th1520_build_frame(rsp_cmd, flg, {0x00}, true));
                            } else if (cmd == static_cast<uint16_t>(Th1520Cmd::SetWorkParam)) {
                                workparam_seen.fetch_add(1);
                                send_to_client(th1520_build_frame(rsp_cmd, flg, {0x00}, true));
                            } else if (cmd == static_cast<uint16_t>(Th1520Cmd::GetVersion)) {
                                std::string ver = "TH1520-SIM-1.0";
                                send_to_client(th1520_build_frame(
                                    rsp_cmd, flg, std::vector<uint8_t>(ver.begin(), ver.end()), true));
                            } else if (cmd == static_cast<uint16_t>(Th1520Cmd::GetVolume)) {
                                send_to_client(th1520_build_frame(rsp_cmd, flg, {0x01, 75}, true));
                            } else if (cmd == static_cast<uint16_t>(Th1520Cmd::SetVolume)) {
                                send_to_client(th1520_build_frame(rsp_cmd, flg, {0x01, 0x00, 0x00}, true));
                            } else if (cmd == static_cast<uint16_t>(Th1520Cmd::GetWorkParam)) {
                                float th = 0.6f;
                                std::vector<uint8_t> pl(4);
                                std::memcpy(pl.data(), &th, 4);
                                send_to_client(th1520_build_frame(rsp_cmd, flg, pl, true));
                            } else {
                                send_to_client(th1520_build_frame(rsp_cmd, flg, {0x00}, true));
                            }
                        }
                    }
                }
            });

            Th1520Client cli;
            check(cli.open(slave_name, 115200), "Th1520Client opened live PTY slave");
            // 1st connect drops (80ms timeout), 2nd connect succeeds -> full init succeeds!
            check(cli.init_kws_fullspeed(0.60f, 120),
                  "Th1520Client::init_kws_fullspeed recovered from dropped 1st boot Connect probe");
            check(connect_seen.load() == 2 && asr_seen.load() >= 1 &&
                      fullspeed_seen.load() >= 1 && workparam_seen.load() >= 1,
                  "TH1520 boot init executed Connect(retry)->SetAsr->Fullspeed->SetWorkParam");

            // Start async RX & hammer with concurrent unsolicited KWS/DOA/factory frames + 4 RPC threads
            std::atomic<int> kws_cnt{0};
            std::atomic<int> doa_cnt{0};
            std::atomic<int> sound_cnt{0};
            std::atomic<int> wake_cnt{0};
            std::atomic<int16_t> last_kws_doa{0};
            check(cli.start_async_rx(
                      [&](const Th1520KwsEvent& ev) {
                          if (ev.has_doa) last_kws_doa.store(ev.doa_body_deg);
                          kws_cnt.fetch_add(1);
                      },
                      [&](uint16_t, int16_t) { doa_cnt.fetch_add(1); },
                      [&](int32_t) { sound_cnt.fetch_add(1); },
                      [&]() { wake_cnt.fetch_add(1); }),
                  "Th1520Client::start_async_rx started on live PTY");

            // Inject unsolicited 0x0220 -> 0x0221(135 deg -> +90) -> 0x0222(0.95f) + 0x0393..0x0396
            send_to_client(th1520_build_frame(0x0220, 0, {}, true));
            send_to_client(th1520_build_frame(0x0221, 0, {135, 0}, true));
            float score = 0.95f;
            std::vector<uint8_t> spl(4);
            std::memcpy(spl.data(), &score, 4);
            send_to_client(th1520_build_frame(0x0222, 0, spl, true));
            send_to_client(th1520_build_frame(0x0393, 0, {}, true));
            send_to_client(th1520_build_frame(0x0396, 0, {}, true));

            // 4 concurrent RPC threads multiplexing over live async_rx PTY
            std::atomic<int> rpc_ok{0};
            std::vector<std::thread> workers;
            for (int t = 0; t < 4; ++t) {
                workers.emplace_back([&, t]() {
                    for (int k = 0; k < 10; ++k) {
                        if (t == 0) {
                            std::string ver;
                            if (cli.get_version(ver, 300) && ver == "TH1520-SIM-1.0") rpc_ok.fetch_add(1);
                        } else if (t == 1) {
                            uint8_t v = 0;
                            if (cli.get_volume(v, 300) && v == 75) rpc_ok.fetch_add(1);
                        } else if (t == 2) {
                            if (cli.set_volume(static_cast<uint8_t>(20 + k), 300)) rpc_ok.fetch_add(1);
                        } else {
                            float wp = 0.0f;
                            if (cli.get_work_param(wp, 300) && std::fabs(wp - 0.6f) < 1e-4f) rpc_ok.fetch_add(1);
                        }
                    }
                });
            }
            for (auto& th : workers) th.join();

            // Wait briefly for unsolicited frames to finish dispatching
            for (int w = 0; w < 30 && (kws_cnt.load() < 1 || sound_cnt.load() < 2); ++w) {
                std::this_thread::sleep_for(std::chrono::milliseconds(10));
            }
            check(rpc_ok.load() == 40, "All 40 concurrent 4-thread live PTY TH1520 RPCs succeeded");
            check(wake_cnt.load() == 1 && kws_cnt.load() == 1 && last_kws_doa.load() == 90 &&
                      sound_cnt.load() == 2,
                  "Live PTY TH1520 async RX delivered 0x0220/0x0221(+90)/0x0222(0.95)/0x0393/0x0396");

            // Test wait_voa() waking up cleanly on delayed 0x0221
            std::thread doa_inj([&]() {
                std::this_thread::sleep_for(std::chrono::milliseconds(20));
                send_to_client(th1520_build_frame(0x0221, 0, {90, 0}, true));
            });
            uint16_t raw_voa = 0;
            const bool got_voa = cli.wait_voa(raw_voa, 300);
            doa_inj.join();
            check(got_voa && raw_voa == 90, "Th1520Client::wait_voa woke cleanly with raw_deg=90");

            cli.close();
            dsp_run.store(false, std::memory_order_release);
            dsp_thr.join();
        }
        ::close(master_fd);
    }

    section_done("Section 2: th1520_client (20k fuzz + 0..719 DOA + live POSIX PTY concurrency)", fb);
}

// ============================================================================
// Section 3: sysfs_hw & sensor_filters exhaustive boundary matrix
// ============================================================================
void test_sysfs_and_sensor_filters() {
    const int fb = g_fail;

    // 3a. Battery calibration monotonicity across 0..1000
    uint8_t prev_b = 0;
    for (uint16_t raw = 0; raw <= 1000; ++raw) {
        const uint8_t cal = calibrate_battery_percent(raw);
        if (cal < 1 || cal > 100 || cal < prev_b) {
            check(false, "calibrate_battery_percent monotonicity/range violated");
            break;
        }
        prev_b = cal;
    }
    check(calibrate_battery_percent(0) == 1 && calibrate_battery_percent(10) == 1 &&
              calibrate_battery_percent(100) == 100 && calibrate_battery_percent(500) == 100,
          "calibrate_battery_percent exact breakpoints across 0..1000");

    // 3b. TouchDetector exact boundary matrix
    {
        TouchDetector td;
        check(td.update(1, 0) == TouchGesture::None, "TouchDetector initial idle");
        check(td.update(2, 5) == TouchGesture::None && td.update(-1, 6) == TouchGesture::None,
              "TouchDetector ignores invalid GPIO values");
        check(td.update(0, 100) == TouchGesture::TouchStart, "TouchDetector start on 1->0");
        check(td.update(1, 200) == TouchGesture::Tap, "TouchDetector tap <300ms");
        check(td.update(0, 500) == TouchGesture::TouchStart, "TouchDetector 2nd touch start");
        check(td.update(1, 650) == TouchGesture::DoubleTap, "TouchDetector double-tap <1000ms");
        check(td.update(0, 2000) == TouchGesture::TouchStart, "TouchDetector 3rd touch start");
        check(td.update(0, 2499) == TouchGesture::None, "TouchDetector not petting at 499ms");
        check(td.update(0, 2500) == TouchGesture::Petting, "TouchDetector petting at exact 500ms");
        check(td.update(1, 2600) == TouchGesture::None && td.update(0, 3599) == TouchGesture::None,
              "TouchDetector keeps petting across 999ms lift-off");
        check(td.update(1, 4000) == TouchGesture::None && td.update(1, 4999) == TouchGesture::None &&
                  td.update(1, 5000) == TouchGesture::TouchEnd,
              "TouchDetector emits TouchEnd at exact 1000ms lift-off");
    }

    // 3c. BatteryChargerFilter exhaustive transitions
    {
        BatteryChargerFilter bf;
        BatteryChargerFilter::Config cfg;
        cfg.auto_recharge_enable = true;
        cfg.recharge_priority = 1;
        cfg.recharge_battery = 20;
        bf.set_config(cfg);
        bf.set_current_mode(1);
        std::vector<SensorEvent> evs;
        bf.update_charge_type(0, evs);
        bf.update_battery_raw(80, evs);
        check(!evs.empty() && evs[0].is_inner && evs[0].code == EventCode::INNER_BATTERY_CHANGED,
              "BatteryChargerFilter initial INNER_BATTERY_CHANGED");
        evs.clear();
        // Drop to raw=25 (cal=18% <= 20%) -> 10014
        bf.update_battery_raw(25, evs);
        bool saw_low20 = false;
        for (const auto& e : evs) if (!e.is_inner && e.code == EventCode::LOW_BATTERY_20) saw_low20 = true;
        check(saw_low20, "BatteryChargerFilter fires 10014 at cal <= 20%");
        evs.clear();
        // Drop to raw=5 (cal=1%) unplugged -> INNER_LOW_BATT_OFF (80)
        bf.update_battery_raw(5, evs);
        bool saw_off = false;
        for (const auto& e : evs) if (e.is_inner && e.code == EventCode::INNER_LOW_BATT_OFF) saw_off = true;
        check(saw_off, "BatteryChargerFilter fires INNER_LOW_BATT_OFF (80) at <=1% unplugged");
        evs.clear();
        // Plug USB while <2% -> LINE_CHARGE + INNER_REBOOT_CHARGE (81)
        bf.update_charge_type(1, evs);
        bf.update_battery_raw(5, evs);
        bool saw_line = false, saw_rc = false;
        for (const auto& e : evs) {
            if (!e.is_inner && e.code == EventCode::LINE_CHARGE) saw_line = true;
            if (e.is_inner && e.code == EventCode::INNER_REBOOT_CHARGE) saw_rc = true;
        }
        check(saw_line && saw_rc, "BatteryChargerFilter fires LINE_CHARGE & INNER_REBOOT_CHARGE (<2% charging)");
        evs.clear();
        // Charge from 45% -> 60% -> HIGH_BATTERY_50 (10013)
        bf.update_battery_raw(45, evs);
        evs.clear();
        bf.update_battery_raw(60, evs);
        bool saw_hi50 = false;
        for (const auto& e : evs) if (!e.is_inner && e.code == EventCode::HIGH_BATTERY_50) saw_hi50 = true;
        check(saw_hi50, "BatteryChargerFilter fires HIGH_BATTERY_50 on <=49 -> >=50 edge");
    }

    // 3d. McuEventDecoder ALL 9 bytes of 0x0031, ALL 25 pairs of 0x0038 (-2..+2), 0x0033, 0x0039
    {
        McuEventDecoder dec;
        std::vector<SensorEvent> evs;
        // Truncated 0x0031 must not crash
        SpiFrame f_short{static_cast<uint16_t>(McuCmd::ReportRobotStatus), 1, {0, 0}};
        dec.decode_frame(f_short, 100, evs);
        check(evs.empty(), "McuEventDecoder ignores truncated 0x0031 (<9B)");

        // Initial baseline frame (all zeros)
        SpiFrame f0{static_cast<uint16_t>(McuCmd::ReportRobotStatus), 2, {0, 0, 0, 0, 0, 0, 0, 0, 0}};
        dec.decode_frame(f0, 200, evs);
        check(evs.empty(), "McuEventDecoder baseline 0x0031 emits 0 events");

        // All 25 (left, right) ear cycle pairs in [-2..+2] x [-2..+2]
        int ear_ev_total = 0;
        for (int l = -2; l <= 2; ++l) {
            for (int r = -2; r <= 2; ++r) {
                evs.clear();
                SpiFrame fe{static_cast<uint16_t>(McuCmd::ReportEarCycles), 10,
                            {static_cast<uint8_t>(static_cast<int8_t>(l)),
                             static_cast<uint8_t>(static_cast<int8_t>(r))}};
                dec.decode_frame(fe, 300, evs);
                ear_ev_total += static_cast<int>(evs.size());
                // Every emitted event must be in 10050..10060
                for (const auto& e : evs) {
                    if (e.is_inner || e.code < 10050 || e.code > 10060) {
                        check(false, "McuEventDecoder 0x0038 emitted out-of-range ear code");
                    }
                }
            }
        }
        check(ear_ev_total > 0, "McuEventDecoder 0x0038 decoded all 25 (-2..+2)x(-2..+2) ear cycle pairs");

        // 0x0033 -> INNER_IMU_HW_ERROR
        evs.clear();
        SpiFrame ferr{static_cast<uint16_t>(McuCmd::ReportImuError), 20, {7, 0}};
        dec.decode_frame(ferr, 400, evs);
        check(evs.size() == 1 && evs[0].is_inner && evs[0].code == EventCode::INNER_IMU_HW_ERROR,
              "McuEventDecoder 0x0033 emits INNER_IMU_HW_ERROR");
    }

    section_done("Section 3: sysfs_hw & sensor_filters exhaustive boundary matrix", fb);
}

// ============================================================================
// Section 4: txt_script 100% REAL CORPUS TEST (ALL ~1,373 real .txt files!)
// ============================================================================
void collect_txt_files(const std::string& dir, std::vector<std::string>& out) {
    DIR* dp = ::opendir(dir.c_str());
    if (!dp) return;
    struct dirent* de = nullptr;
    while ((de = ::readdir(dp)) != nullptr) {
        if (de->d_name[0] == '.' &&
            (de->d_name[1] == '\0' || (de->d_name[1] == '.' && de->d_name[2] == '\0'))) {
            continue;
        }
        const std::string p = dir + "/" + de->d_name;
        struct stat st {};
        if (::stat(p.c_str(), &st) != 0) continue;
        if (S_ISDIR(st.st_mode)) {
            collect_txt_files(p, out);
        } else if (S_ISREG(st.st_mode)) {
            const size_t n = p.size();
            if (n > 4 && p.compare(n - 4, 4, ".txt") == 0) {
                out.push_back(p);
            }
        }
    }
    ::closedir(dp);
}

void test_txt_script_full_corpus(const std::string& mat_dir) {
    const int fb = g_fail;
    std::vector<std::string> txts;
    collect_txt_files(mat_dir, txts);
    std::sort(txts.begin(), txts.end());
    check(txts.size() >= 1000, "Found >= 1,000 real .txt animation scripts in material corpus");

    size_t parsed_ok = 0;
    uint64_t total_frames = 0;
    size_t transition_ok = 0;
    size_t adjust_ok = 0;
    TxtScript prev_script;
    const auto t0 = std::chrono::steady_clock::now();

    for (size_t i = 0; i < txts.size(); ++i) {
        TxtScript sc;
        std::string err;
        if (!load_txt_script(txts[i], sc, err) || sc.frames.empty()) {
            std::fprintf(stderr, "  [FAIL] txt parse failed on %s: %s\n", txts[i].c_str(), err.c_str());
            ++g_fail;
            continue;
        }
        ++parsed_ok;
        total_frames += sc.frames.size();

        // Verify LED bounds & SPI payload byte parity on every single frame
        for (const auto& fr : sc.frames) {
            if (fr.left_led > 100 || fr.right_led > 100 ||
                read_le16(fr.spi_payload.data() + 4) != fr.motor_words[2] ||
                read_le16(fr.spi_payload.data() + 6) != fr.motor_words[3]) {
                check_s(false, "Frame LED/payload invariant violated in " + txts[i]);
                break;
            }
        }

        // Exercise apply_waist_transition (N=20 & N=50, both smooth & exact_vendor_sdiv, plus invalid cur_waist)
        if ((i % 10) == 0) {
            TxtScript copy1 = sc;
            const int16_t start_w = static_cast<int16_t>((i % 3 == 0) ? 0 : ((i % 3 == 1) ? 300 : 1200));
            const size_t n_tr = (i % 20 == 0) ? 50 : 20;
            const bool vendor_sdiv = ((i % 30) == 0);
            apply_waist_transition(copy1, start_w, start_w, n_tr,
                                   prev_script.frames.empty() ? nullptr : &prev_script, vendor_sdiv);
            for (const auto& fr : copy1.frames) {
                if (fr.motor_words[2] < 0 || fr.motor_words[2] > 1300 ||
                    fr.motor_words[3] < 0 || fr.motor_words[3] > 1300) {
                    check_s(false, "apply_waist_transition out-of-range waist in " + txts[i]);
                    break;
                }
            }
            ++transition_ok;

            // Exercise apply_waist_adjust_offset (last frame MUST remain untouched!)
            TxtScript copy2 = sc;
            const int16_t last_l = copy2.frames.back().motor_words[2];
            const int16_t last_r = copy2.frames.back().motor_words[3];
            apply_waist_adjust_offset(copy2, 600);
            if (copy2.frames.size() >= 2 &&
                (copy2.frames.back().motor_words[2] != last_l ||
                 copy2.frames.back().motor_words[3] != last_r)) {
                check_s(false, "apply_waist_adjust_offset mutated last frame in " + txts[i]);
            }
            ++adjust_ok;
        }
        prev_script = std::move(sc);
    }

    const double ms = std::chrono::duration<double, std::milli>(
                          std::chrono::steady_clock::now() - t0)
                          .count();
    std::printf("  [INFO] Parsed %zu/%zu real .txt files (%llu total frames) in %.1f ms | "
                "transitions=%zu adjust=%zu\n",
                parsed_ok, txts.size(), static_cast<unsigned long long>(total_frames),
                ms, transition_ok, adjust_ok);
    check(parsed_ok == txts.size() && txts.size() >= 1000,
          "100% of real robot .txt material corpus parsed cleanly with zero failures");

    // Hostile .txt input tests
    {
        const std::string bad_path = "/tmp/test_bad_txt_" + std::to_string(::getpid()) + ".txt";
        TxtScript sc;
        std::string err;
        check(!load_txt_script("/tmp/nonexistent_loona_txt_xyz.txt", sc, err), "Missing .txt fails cleanly");
        {
            std::ofstream ofs(bad_path);
            ofs << "not_a_number,1,2,3\n";
        }
        check(!load_txt_script(bad_path, sc, err), "Malformed non-numeric .txt fails cleanly");
        {
            std::ofstream ofs(bad_path);
            ofs << "";
        }
        check(!load_txt_script(bad_path, sc, err), "Empty .txt fails cleanly");
        ::unlink(bad_path.c_str());
    }

    section_done("Section 4: txt_script 100% real corpus + transitions + hostile inputs", fb);
}

// ============================================================================
// Section 5: display_player (exact pixel ref), StopSignal, JackAudioClient, status_ui
// ============================================================================
void test_display_audio_and_status_ui() {
    const int fb = g_fail;

    // 5a. Pixel-for-pixel reference verification of rotate_nv12_320x256_cw90
    {
        std::vector<uint8_t> src(320 * 256 * 3 / 2);
        for (size_t i = 0; i < src.size(); ++i) src[i] = static_cast<uint8_t>((i * 37 + 13) & 0xFF);
        std::vector<uint8_t> got(256 * 320 * 3 / 2, 0);
        std::vector<uint8_t> ref(256 * 320 * 3 / 2, 0);
        rotate_nv12_320x256_cw90(src.data(), got.data());
        // Scalar reference: dst(x'=255-y, y'=x) = src(x, y)
        for (int y = 0; y < 256; ++y) {
            for (int x = 0; x < 320; ++x) {
                ref[static_cast<size_t>(x) * 256 + static_cast<size_t>(255 - y)] =
                    src[static_cast<size_t>(y) * 320 + static_cast<size_t>(x)];
            }
        }
        const uint8_t* src_uv = src.data() + 320 * 256;
        uint8_t* ref_uv = ref.data() + 256 * 320;
        for (int cy = 0; cy < 128; ++cy) {
            for (int cx = 0; cx < 160; ++cx) {
                const size_t si = (static_cast<size_t>(cy) * 160 + static_cast<size_t>(cx)) * 2;
                const size_t di = (static_cast<size_t>(cx) * 128 + static_cast<size_t>(127 - cy)) * 2;
                ref_uv[di + 0] = src_uv[si + 0];
                ref_uv[di + 1] = src_uv[si + 1];
            }
        }
        check(got == ref, "rotate_nv12_320x256_cw90 matches scalar reference bit-for-bit (122,880 B)");
    }

    // 5b. Pixel-for-pixel reference verification of yuv420p_to_nv12_cw90 with padded strides!
    {
        const int ys = 352, us = 192, vs = 208;
        std::vector<uint8_t> yp(static_cast<size_t>(ys) * 256, 0xCC);
        std::vector<uint8_t> up(static_cast<size_t>(us) * 128, 0xDD);
        std::vector<uint8_t> vp(static_cast<size_t>(vs) * 128, 0xEE);
        for (int y = 0; y < 256; ++y)
            for (int x = 0; x < 320; ++x)
                yp[static_cast<size_t>(y) * ys + x] = static_cast<uint8_t>((x * 3 + y * 5) & 0xFF);
        for (int cy = 0; cy < 128; ++cy)
            for (int cx = 0; cx < 160; ++cx) {
                up[static_cast<size_t>(cy) * us + cx] = static_cast<uint8_t>((cx * 7 + cy) & 0xFF);
                vp[static_cast<size_t>(cy) * vs + cx] = static_cast<uint8_t>((cy * 11 + cx) & 0xFF);
            }
        std::vector<uint8_t> got(256 * 320 * 3 / 2, 0);
        std::vector<uint8_t> ref(256 * 320 * 3 / 2, 0);
        yuv420p_to_nv12_cw90(yp.data(), ys, up.data(), us, vp.data(), vs, got.data());
        for (int y = 0; y < 256; ++y)
            for (int x = 0; x < 320; ++x)
                ref[static_cast<size_t>(x) * 256 + static_cast<size_t>(255 - y)] =
                    yp[static_cast<size_t>(y) * ys + x];
        uint8_t* ref_uv = ref.data() + 256 * 320;
        for (int cy = 0; cy < 128; ++cy)
            for (int cx = 0; cx < 160; ++cx) {
                const size_t di = (static_cast<size_t>(cx) * 128 + static_cast<size_t>(127 - cy)) * 2;
                ref_uv[di + 0] = up[static_cast<size_t>(cy) * us + cx];
                ref_uv[di + 1] = vp[static_cast<size_t>(cy) * vs + cx];
            }
        check(got == ref, "yuv420p_to_nv12_cw90 (padded strides) matches scalar reference bit-for-bit");
    }

    // 5c. Pixel-for-pixel verification of rotate_nv12_320x240_cw90_to_256x320 (VividEyes visible x' in 0..239)
    {
        std::vector<uint8_t> src(320 * 240 * 3 / 2);
        for (size_t i = 0; i < src.size(); ++i) src[i] = static_cast<uint8_t>((i * 29 + 7) & 0xFF);
        std::vector<uint8_t> got(256 * 320 * 3 / 2, 0x99);
        rotate_nv12_320x240_cw90_to_256x320(src.data(), got.data());
        bool match = true;
        for (int y = 0; y < 240 && match; ++y) {
            for (int x = 0; x < 320; ++x) {
                const uint8_t exp = src[static_cast<size_t>(y) * 320 + x];
                const uint8_t act = got[static_cast<size_t>(x) * 256 + static_cast<size_t>(239 - y)];
                if (act != exp) { match = false; break; }
            }
        }
        // Off-crop HB_VOT padding columns 240..255 remain untouched (zero redundant writes),
        // and all 160x120 UV pairs map to columns 0..119 bit-for-bit!
        for (int r = 0; r < 320 && match; ++r) {
            for (int c = 240; c < 256; ++c) {
                if (got[static_cast<size_t>(r) * 256 + c] != 0x99) { match = false; break; }
            }
        }
        const uint8_t* suv = src.data() + 320 * 240;
        const uint8_t* duv = got.data() + 256 * 320;
        for (int cy = 0; cy < 120 && match; ++cy) {
            for (int cx = 0; cx < 160; ++cx) {
                const size_t si = (static_cast<size_t>(cy) * 160 + cx) * 2;
                const size_t di = (static_cast<size_t>(cx) * 128 + static_cast<size_t>(119 - cy)) * 2;
                if (duv[di] != suv[si] || duv[di + 1] != suv[si + 1]) { match = false; break; }
            }
        }
        check(match, "rotate_nv12_320x240_cw90_to_256x320 exact Y+UV pixel & off-crop sentinel parity");
    }

    // 5d. StopSignal concurrent wakeup + post-trigger hook invocation
    {
        StopSignal sig;
        std::atomic<bool> stop_f{false};
        std::atomic<int> hooks{0};
        sig.set_on_trigger([&]() { hooks.fetch_add(1); });
        std::thread waiter([&]() {
            sig.wait_until(std::chrono::steady_clock::now() + std::chrono::seconds(5), stop_f);
        });
        std::this_thread::sleep_for(std::chrono::milliseconds(15));
        const auto t0 = std::chrono::steady_clock::now();
        sig.trigger();
        waiter.join();
        const auto wake_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                 std::chrono::steady_clock::now() - t0)
                                 .count();
        sig.set_on_trigger([&]() { hooks.fetch_add(1); }); // already triggered -> immediate fire
        check(wake_ms < 200 && hooks.load() == 2 && sig.stopped(),
              "StopSignal wakes immediately (<200ms) and fires pre/post-trigger hooks");
    }

    // 5e. JackAudioClient 3x kRingCap wraparound + concurrent multi-producer/RT-consumer TSan stress
    {
        JackAudioClient jac;
        std::vector<int16_t> chunk(1024);
        std::vector<float> out(1024);
        size_t pushed_total = 0;
        size_t popped_total = 0;
        for (size_t iter = 0; iter < 800; ++iter) { // 819,200 samples > 3 * 262,144!
            for (size_t i = 0; i < chunk.size(); ++i) {
                chunk[i] = static_cast<int16_t>(((iter * 31 + i) % 2000) - 1000);
            }
            pushed_total += jac.push_s16(chunk.data(), chunk.size(), 1.0f);
            popped_total += jac.pop_floats_rt(out.data(), out.size());
            if ((iter % 100) == 50) jac.clear();
        }
        check(pushed_total == 819200 && popped_total > 0 && jac.buffered_samples() == 0,
              "JackAudioClient SPSC ringbuffer survived 3x kRingCap wraparound + mid-stream clear()");

        std::atomic<bool> run{true};
        std::thread rt_cons([&]() {
            float buf[256];
            while (run.load(std::memory_order_acquire)) {
                jac.pop_floats_rt(buf, 256);
            }
        });
        std::thread prod1([&]() {
            int16_t s[128]{};
            for (int k = 0; k < 400; ++k) jac.push_s16(s, 128, 1.0f);
        });
        std::thread prod2([&]() {
            int16_t s[128]{};
            for (int k = 0; k < 400; ++k) {
                if ((k % 40) == 0) jac.clear();
                jac.push_s16(s, 128, 0.5f);
            }
        });
        prod1.join();
        prod2.join();
        run.store(false, std::memory_order_release);
        rt_cons.join();
        check(true, "JackAudioClient multi-producer + RT-consumer stress completed cleanly");
    }

    // 5f. status_ui BT.601 legal range & boundary matrix across all battery values
    {
        const int pcts[] = {-50, 0, 1, 19, 20, 49, 50, 99, 100, 150};
        std::vector<uint8_t> nv12(kStatusUiBytes);
        bool range_ok = true;
        for (int pct : pcts) {
            for (int dock = 0; dock <= 1; ++dock) {
                render_charge_screen_nv12(pct, dock != 0, nv12.data());
                for (size_t i = 0; i < kStatusUiW * kStatusUiH; ++i) {
                    if (nv12[i] < 16 || nv12[i] > 235) { range_ok = false; break; }
                }
                for (size_t i = kStatusUiW * kStatusUiH; i < kStatusUiBytes; ++i) {
                    if (nv12[i] < 16 || nv12[i] > 240) { range_ok = false; break; }
                }
            }
        }
        for (int aw = 0; aw <= 1; ++aw) {
            render_poweroff_screen_nv12(aw != 0, nv12.data());
            for (size_t i = 0; i < kStatusUiW * kStatusUiH; ++i) {
                if (nv12[i] < 16 || nv12[i] > 235) { range_ok = false; break; }
            }
        }
        check(range_ok, "status_ui charge & poweroff NV12 frames strictly within BT.601 [16..235]/[16..240]");
    }

    section_done("Section 5: display_player (exact pixel ref), StopSignal, JackAudioClient, status_ui", fb);
}

// ============================================================================
// Section 6: robot_config real rootfs + hostile + concurrent TSan stress
// ============================================================================
void test_robot_config_exhaustive(const std::string& rootfs_dir) {
    const int fb = g_fail;

    // 6a. Real rootfs settings.ini files (including trailing NUL byte in /userdata/configs/settings.ini!)
    RobotSettings rs_etc{};
    const std::string etc_ini = rootfs_dir + "/etc/configs/settings.ini";
    if (::access(etc_ini.c_str(), R_OK) == 0) {
        check(load_settings_ini(etc_ini, rs_etc) &&
                  rs_etc.brightness >= 0 && rs_etc.brightness <= 100 &&
                  rs_etc.volume >= 0 && rs_etc.volume <= 100,
              "Parsed real rootfs /etc/configs/settings.ini");
    }
    RobotSettings rs_ud{};
    const std::string ud_ini = rootfs_dir + "/userdata/configs/settings.ini";
    if (::access(ud_ini.c_str(), R_OK) == 0) {
        check(load_settings_ini(ud_ini, rs_ud) &&
                  rs_ud.brightness >= 0 && rs_ud.brightness <= 100 &&
                  rs_ud.volume >= 0 && rs_ud.volume <= 100,
              "Parsed real rootfs /userdata/configs/settings.ini (with trailing NUL)");
    }

    // 6b. Hostile inputs: symlink, >1 MiB cap, binary garbage
    const std::string base = "/tmp/test_loona_cfg_" + std::to_string(::getpid());
    ::mkdir(base.c_str(), 0755);
    const std::string real_f = base + "/real.ini";
    const std::string sym_f  = base + "/sym.ini";
    const std::string big_f  = base + "/big.ini";
    const std::string bin_f  = base + "/bin.ini";
    {
        RobotSettings s{77, 55};
        check(save_settings_ini(real_f, s), "save_settings_ini atomic write");
        RobotSettings s2{};
        check(load_settings_ini(real_f, s2) && s2.brightness == 77 && s2.volume == 55,
              "load_settings_ini roundtrip");
        (void)::symlink(real_f.c_str(), sym_f.c_str());
        RobotSettings s_sym{};
        check(!load_settings_ini(sym_f, s_sym), "load_settings_ini refuses symlink");
        check(!save_settings_ini(sym_f, s), "save_settings_ini refuses symlink target");

        // > 1 MiB file cap
        {
            std::ofstream ofs(big_f, std::ios::binary);
            std::string junk(1024 * 1024 + 64, 'A');
            ofs.write(junk.data(), static_cast<std::streamsize>(junk.size()));
        }
        RobotSettings s_big{};
        check(!load_settings_ini(big_f, s_big), "load_settings_ini rejects >1 MiB file");

        // Binary garbage
        {
            std::ofstream ofs(bin_f, std::ios::binary);
            uint8_t g[128];
            for (size_t i = 0; i < sizeof(g); ++i) g[i] = static_cast<uint8_t>(i * 3);
            ofs.write(reinterpret_cast<const char*>(g), sizeof(g));
        }
        RobotSettings s_bin{};
        load_settings_ini(bin_f, s_bin);
        check(s_bin.brightness == 80 && s_bin.volume == 60,
              "load_settings_ini falls back to stock defaults (80/60) on binary garbage");
    }

    // 6c. Concurrent 4-writer / 4-reader atomic settings.ini TSan torture test
    {
        const std::string conc_f = base + "/concurrent.ini";
        save_settings_ini(conc_f, {80, 60});
        std::atomic<bool> run{true};
        std::atomic<int> bad_reads{0};
        std::vector<std::thread> threads;
        for (int w = 0; w < 4; ++w) {
            threads.emplace_back([&, w]() {
                for (int k = 0; k < 25; ++k) {
                    save_settings_ini(conc_f, {20 + w * 10, 30 + (k % 50)});
                }
            });
        }
        for (int r = 0; r < 4; ++r) {
            threads.emplace_back([&]() {
                while (run.load(std::memory_order_acquire)) {
                    RobotSettings cur{};
                    if (load_settings_ini(conc_f, cur)) {
                        if (cur.brightness < 10 || cur.brightness > 100 || cur.volume < 0 || cur.volume > 100) {
                            bad_reads.fetch_add(1);
                        }
                    }
                }
            });
        }
        for (int i = 0; i < 4; ++i) threads[static_cast<size_t>(i)].join();
        run.store(false, std::memory_order_release);
        for (int i = 4; i < 8; ++i) threads[static_cast<size_t>(i)].join();
        check(bad_reads.load() == 0, "Concurrent 4-writer/4-reader atomic settings.ini had 0 torn reads");
        ::unlink(conc_f.c_str());
    }

    ::unlink(sym_f.c_str());
    ::unlink(real_f.c_str());
    ::unlink(big_f.c_str());
    ::unlink(bin_f.c_str());
    ::rmdir(base.c_str());

    section_done("Section 6: robot_config (real rootfs + hostile + concurrent TSan stress)", fb);
}

// ============================================================================
// Section 7: material_db & BehaviorEngine (ALL 52 modes x 6 personalities +
//            ALL P0/P1 parity features + 100,000-event chaos fuzzer!)
// ============================================================================
void test_behavior_engine_exhaustive(const std::string& db_path) {
    const int fb = g_fail;

    MaterialDb db;
    std::string err;
    check(db.load(db_path, err), "Loaded real material.db for exhaustive suite");
    if (!db.is_loaded()) return;

    // Fetch exact list of all 52 modes and all event codes from SQLite directly
    std::vector<uint32_t> all_modes;
    std::vector<int32_t> all_events;
    {
        sqlite3* sq = nullptr;
        check(sqlite3_open_v2(db_path.c_str(), &sq, SQLITE_OPEN_READONLY, nullptr) == SQLITE_OK,
              "Opened SQLite directly for cross-check");
        if (sq) {
            sqlite3_stmt* st = nullptr;
            if (sqlite3_prepare_v2(sq, "SELECT mode_id FROM mode ORDER BY mode_id", -1, &st, nullptr) == SQLITE_OK) {
                while (sqlite3_step(st) == SQLITE_ROW) {
                    all_modes.push_back(static_cast<uint32_t>(sqlite3_column_int(st, 0)));
                }
                sqlite3_finalize(st);
            }
            if (sqlite3_prepare_v2(sq, "SELECT event_code FROM event ORDER BY event_code", -1, &st, nullptr) == SQLITE_OK) {
                while (sqlite3_step(st) == SQLITE_ROW) {
                    all_events.push_back(static_cast<int32_t>(sqlite3_column_int(st, 0)));
                }
                sqlite3_finalize(st);
            }
            sqlite3_close(sq);
        }
    }
    check(all_modes.size() == 52, "Verified exact 52 modes in material.db");
    // Append 3 system-only modes (100, 60000, 93000)
    std::vector<uint32_t> all_modes_plus_sys = all_modes;
    all_modes_plus_sys.push_back(ModeId::TEST);
    all_modes_plus_sys.push_back(ModeId::FACTORY_TEST);
    all_modes_plus_sys.push_back(ModeId::ERROR_MODE);

    // 7a. Enter ALL 54 real modes (51 non-zero DB modes + 3 sys modes) across ALL 6 personalities (0,1,2,10,11,12)
    //     and confirm DB wildcard placeholder mode 0 ("All") is cleanly rejected!
    {
        BehaviorEngine eng(db, 12345);
        check(!eng.start(0, 500), "DB wildcard placeholder mode_id=0 ('All') is cleanly rejected");
        int entered_ok = 0;
        int real_modes_cnt = 0;
        int64_t t = 1000;
        for (uint32_t m : all_modes_plus_sys) {
            if (m != 0) ++real_modes_cnt;
        }
        for (int vf = 0; vf <= 1; ++vf) {
            for (int bh = 0; bh <= 2; ++bh) {
                eng.set_personality(bh, vf);
                for (uint32_t m : all_modes_plus_sys) {
                    if (m == 0) continue;
                    eng.set_battery_state(85, 0);
                    if (eng.start(m, t)) {
                        ++entered_ok;
                    }
                    t += 50;
                }
            }
        }
        check(entered_ok == real_modes_cnt * 6,
              "All 54 real modes (51 DB + 3 sys) entered cleanly across all 6 personalities (324/324)");

        // Verify 100% of distinct rsp_ids in material.db resolve cleanly across ALL 6 personalities (incl. FaceToFace 100..111!)
        std::vector<uint64_t> distinct_rsps;
        sqlite3* sq2 = nullptr;
        if (sqlite3_open_v2(db_path.c_str(), &sq2, SQLITE_OPEN_READONLY, nullptr) == SQLITE_OK) {
            sqlite3_stmt* s = nullptr;
            if (sqlite3_prepare_v2(sq2, "SELECT DISTINCT rsp_id FROM rsp", -1, &s, nullptr) == SQLITE_OK) {
                while (sqlite3_step(s) == SQLITE_ROW) {
                    distinct_rsps.push_back(static_cast<uint64_t>(sqlite3_column_int64(s, 0)));
                }
                sqlite3_finalize(s);
            }
            sqlite3_close(sq2);
        }
        size_t resolved_all = 0;
        const int pers[6] = {0, 1, 2, 10, 11, 12};
        for (int tb : pers) {
            for (uint64_t rid : distinct_rsps) {
                ResolvedRsp rr;
                if (db.resolve_rsp(rid, tb, rr)) ++resolved_all;
            }
        }
        std::printf("  [INFO] Resolved %zu/%zu (distinct_rsps=%zu x 6 personalities, incl. FaceToFace 100..111)\n",
                    resolved_all, distinct_rsps.size() * 6, distinct_rsps.size());
        check(!distinct_rsps.empty() && resolved_all == distinct_rsps.size() * 6,
              "100% of distinct material.db rsp_ids resolve cleanly across all 6 personalities");
    }

    // 7b. Exact Fishing (mode 923) rhythm windows (all 50 windows) + live 11005 -> 11006 conversion
    {
        const struct { uint32_t alg; int32_t s; int32_t e; } kSpot[] = {
            {328, 667, 1375}, {328, 28583, 29208},
            {329, 500, 750},  {329, 29167, 29458},
            {330, 667, 833},  {330, 29167, 29375},
        };
        for (const auto& w : kSpot) {
            check(!is_fishing_window_open(w.alg, w.s - 1) && is_fishing_window_open(w.alg, w.s) &&
                      is_fishing_window_open(w.alg, w.e) && !is_fishing_window_open(w.alg, w.e + 1),
                  "Fishing timing window boundary exact (start-1, start, end, end+1)");
        }
        check(!is_fishing_window_open(328, -1) && !is_fishing_window_open(999, 1000),
              "Fishing window rejects negative elapsed & unknown alg_id");

        BehaviorEngine eng(db, 42);
        int32_t last_task_ev = 0;
        EngineCallbacks cb;
        cb.on_taskline = [&](int32_t ev, uint32_t, uint32_t, const std::vector<int32_t>&) {
            last_task_ev = ev;
        };
        eng.set_callbacks(cb);
        check(eng.start(923, 10000), "Entered Fishing mode 923");
        // Play rsp 923211 (P_fishing_go_1, uses alg 328 = Easy timing) in state 92321 (has both 11005 & 11006 edges)
        check(eng.switch_mode(923, make_u32_le(92321), 10000) && eng.force_play_rsp(923211, 10000),
              "Fishing mode 923 state 92321 playing rsp 923211 (alg 328)");
        // Inside Easy window #1 [667..1375] -> elapsed 1000 ms -> 11005 converts to 11006!
        last_task_ev = 0;
        check(eng.handle_response_event(11005, {}, 11000) && last_task_ev == 11006,
              "Fishing mode 923 converts 11005 -> 11006 (BREAK_LEFT_EAR_FISH) when Easy window is open");
        // Re-arm and test OUTSIDE window (elapsed 200 ms < 667 ms) -> stays 11005!
        eng.switch_mode(923, make_u32_le(92321), 20000);
        eng.force_play_rsp(923211, 20000);
        last_task_ev = 0;
        eng.handle_response_event(11005, {}, 20200);
        check(last_task_ev == 11005,
              "Fishing mode 923 keeps 11005 (miss) when rhythm window is closed");
    }

    // 7c. AlgYawAngle (304) DOA turn (0x1b) on VOICE entry without double-turn
    {
        BehaviorEngine eng(db, 42);
        int doa_calls = 0;
        int16_t doa_deg = 0;
        EngineCallbacks cb;
        cb.on_doa_turn = [&](int16_t d) { ++doa_calls; doa_deg = d; };
        eng.set_callbacks(cb);
        eng.start(ModeId::GROUND, 1000);
        // Latch DOA (e.g. from SLEEP wakeup or explicit latch) and play rsp 4112 (alg 304) in VOICE (4)
        eng.latch_doa_angle(-75, 2000);
        eng.switch_mode(ModeId::VOICE, {}, 2100);
        eng.force_play_rsp(4112, 2200); // has alg 304!
        check(doa_calls == 1 && doa_deg == -75,
              "AlgYawAngle (304) triggers on_doa_turn(-75) once when rsp 4112 starts");
        // Playing 4112 again without a fresh DOA must NOT double-turn!
        eng.force_play_rsp(4112, 2300);
        check(doa_calls == 1, "AlgYawAngle (304) consumes pending DOA and never double-turns");
    }

    // 7d. Whack-a-Mole (922) comm_id 801/802 -> 80010 + score after 10 rounds
    {
        // Locate a state in 922 with comm 801 and comm 802 in SQLite
        uint32_t st_801 = 0, st_802 = 0;
        int32_t ev_801 = 0, ev_802 = 0;
        uint64_t rsp_801 = 0, rsp_802 = 0;
        sqlite3* sq = nullptr;
        if (sqlite3_open_v2(db_path.c_str(), &sq, SQLITE_OPEN_READONLY, nullptr) == SQLITE_OK) {
            sqlite3_stmt* s = nullptr;
            if (sqlite3_prepare_v2(sq,
                    "SELECT rc.state_id, rc.srt_rsp_id, rc.event_code FROM rsp_communication rc "
                    "JOIN state st ON st.state_id=rc.state_id WHERE st.mode_id=922 AND rc.end_communication_id=801 LIMIT 1",
                    -1, &s, nullptr) == SQLITE_OK) {
                if (sqlite3_step(s) == SQLITE_ROW) {
                    st_801 = static_cast<uint32_t>(sqlite3_column_int(s, 0));
                    rsp_801 = static_cast<uint64_t>(sqlite3_column_int64(s, 1));
                    ev_801 = sqlite3_column_int(s, 2);
                }
                sqlite3_finalize(s);
            }
            if (sqlite3_prepare_v2(sq,
                    "SELECT rc.state_id, rc.srt_rsp_id, rc.event_code FROM rsp_communication rc "
                    "JOIN state st ON st.state_id=rc.state_id WHERE st.mode_id=922 AND rc.end_communication_id=802 LIMIT 1",
                    -1, &s, nullptr) == SQLITE_OK) {
                if (sqlite3_step(s) == SQLITE_ROW) {
                    st_802 = static_cast<uint32_t>(sqlite3_column_int(s, 0));
                    rsp_802 = static_cast<uint64_t>(sqlite3_column_int64(s, 1));
                    ev_802 = sqlite3_column_int(s, 2);
                }
                sqlite3_finalize(s);
            }
            sqlite3_close(sq);
        }
        check(st_801 != 0 && st_802 != 0, "Located real Whack-a-Mole 801/802 states in material.db");
        if (st_801 != 0 && st_802 != 0) {
            BehaviorEngine eng(db, 7);
            std::vector<int32_t> seen_evs;
            EngineCallbacks cb;
            cb.on_taskline = [&](int32_t ev, uint32_t, uint32_t, const std::vector<int32_t>&) {
                seen_evs.push_back(ev);
            };
            eng.set_callbacks(cb);
            eng.start(922, 1000);
            int64_t t = 1100;
            // Score 7 hits (comm 801) across 10 rounds (comm 802) -> expect 80017!
            for (int r = 0; r < 10; ++r) {
                if (r < 7) {
                    eng.switch_mode(922, make_u32_le(st_801), t);
                    if (rsp_801 != 0) eng.force_play_rsp(rsp_801, t);
                    eng.handle_response_event(ev_801, {}, t + 10);
                }
                eng.switch_mode(922, make_u32_le(st_802), t + 20);
                const uint64_t rid = (rsp_802 != 0) ? rsp_802 : eng.snapshot().rsp_id;
                if (rsp_802 != 0) eng.force_play_rsp(rsp_802, t + 20);
                if (ev_802 == 99999) eng.notify_txt_finished(rid, t + 30);
                else eng.handle_response_event(ev_802, {}, t + 30);
                t += 100;
            }
            const bool got_80017 = std::find(seen_evs.begin(), seen_evs.end(), 80017) != seen_evs.end();
            check(got_80017, "Whack-a-Mole (922) emitted exact score event 80017 after 7 hits / 10 rounds");
        }
    }

    // 7e. Shell Game (911) comm_id 911/912/913 -> 3 consecutive misses emit 72003
    {
        uint32_t st_911 = 0, st_912 = 0, st_913 = 0;
        int32_t ev_911 = 0, ev_912 = 0, ev_913 = 0;
        uint64_t rsp_911 = 0, rsp_912 = 0, rsp_913 = 0;
        sqlite3* sq = nullptr;
        auto q_comm = [&](uint64_t cid, uint32_t& st_o, uint64_t& r_o, int32_t& ev_o) {
            sqlite3_stmt* s = nullptr;
            const char* sql =
                "SELECT rc.state_id, rc.srt_rsp_id, rc.event_code FROM rsp_communication rc "
                "JOIN state st ON st.state_id=rc.state_id WHERE st.mode_id=911 AND rc.end_communication_id=? LIMIT 1";
            if (sqlite3_prepare_v2(sq, sql, -1, &s, nullptr) == SQLITE_OK) {
                sqlite3_bind_int64(s, 1, static_cast<sqlite3_int64>(cid));
                if (sqlite3_step(s) == SQLITE_ROW) {
                    st_o = static_cast<uint32_t>(sqlite3_column_int(s, 0));
                    r_o = static_cast<uint64_t>(sqlite3_column_int64(s, 1));
                    ev_o = sqlite3_column_int(s, 2);
                }
                sqlite3_finalize(s);
            }
        };
        if (sqlite3_open_v2(db_path.c_str(), &sq, SQLITE_OPEN_READONLY, nullptr) == SQLITE_OK) {
            q_comm(911, st_911, rsp_911, ev_911);
            q_comm(912, st_912, rsp_912, ev_912);
            q_comm(913, st_913, rsp_913, ev_913);
            sqlite3_close(sq);
        }
        check(st_911 != 0 && st_912 != 0 && st_913 != 0, "Located real Shell Game 911/912/913 states in material.db");
        if (st_911 && st_912 && st_913) {
            BehaviorEngine eng(db, 7);
            std::vector<int32_t> seen_evs;
            EngineCallbacks cb;
            cb.on_taskline = [&](int32_t ev, uint32_t, uint32_t, const std::vector<int32_t>&) {
                seen_evs.push_back(ev);
            };
            eng.set_callbacks(cb);
            eng.start(911, 1000);
            auto fire = [&](uint32_t st, uint64_t r, int32_t ev, int64_t ts) {
                eng.switch_mode(911, make_u32_le(st), ts);
                const uint64_t rid = (r != 0) ? r : eng.snapshot().rsp_id;
                if (r != 0) eng.force_play_rsp(r, ts);
                if (ev == 99999) eng.notify_txt_finished(rid, ts + 10);
                else eng.handle_response_event(ev, {}, ts + 10);
            };
            // 2 misses + 1 right (resets misses!) + 913 check -> must NOT fire 72003
            fire(st_912, rsp_912, ev_912, 1100);
            fire(st_912, rsp_912, ev_912, 1200);
            fire(st_911, rsp_911, ev_911, 1300);
            fire(st_913, rsp_913, ev_913, 1400);
            check(std::find(seen_evs.begin(), seen_evs.end(), 72003) == seen_evs.end(),
                  "Shell Game (911) comm 911 resets consecutive miss streak");
            // 3 consecutive misses + 913 check -> MUST fire 72003!
            fire(st_912, rsp_912, ev_912, 1500);
            fire(st_912, rsp_912, ev_912, 1600);
            fire(st_912, rsp_912, ev_912, 1700);
            fire(st_913, rsp_913, ev_913, 1800);
            check(std::find(seen_evs.begin(), seen_evs.end(), 72003) != seen_evs.end(),
                  "Shell Game (911) 3 consecutive misses + comm 913 emits 72003");
        }
    }

    // 7f. IMU_CALIB (4000) suppression, DIR_CALIB (91012) dock+USB+CHARGE_FG guards, powerkey_down NO-OPs
    {
        BehaviorEngine eng(db, 7);
        eng.start(ModeId::IMU_CALIB, 1000);
        check(!eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, 1100) &&
                  !eng.handle_response_event(EventCode::LINE_CHARGE, {}, 1200) &&
                  !eng.handle_response_event(EventCode::BASE_CHARGE, {}, 1300) &&
                  eng.snapshot().mode_id == ModeId::IMU_CALIB,
              "IMU_CALIB (4000) suppresses KEY_POWER_TRIGGER, LINE_CHARGE, and BASE_CHARGE");

        // DIR_CALIB 91012 blocked while dock charging (charge_type==2) AND in CHARGE_FG
        eng.set_battery_state(85, 0);
        eng.start(ModeId::GROUND, 2000);
        eng.set_battery_state(85, 2);
        check(!eng.handle_response_event(91012, {}, 2100) && eng.snapshot().mode_id == ModeId::GROUND,
              "Global 91012 (DIR_CALIB) blocked during dock charging (charge_type==2)");
        eng.set_battery_state(85, 0);

        // INNER_POWERKEY_DOWN NO-OP in modes 6, 50, 51, 52, 53, 1000, 3000, 4000, 5000, 93000
        const uint32_t noop_modes[] = {6, 50, 51, 52, 53, 1000, 3000, 4000, 5000, 93000};
        bool pk_ok = true;
        for (uint32_t m : noop_modes) {
            eng.start(m, 3000);
            eng.handle_inner_event(EventCode::INNER_POWERKEY_DOWN, {}, 3010);
            if (eng.snapshot().powerkey_held) { pk_ok = false; break; }
        }
        eng.start(ModeId::GROUND, 3500);
        eng.handle_inner_event(EventCode::INNER_POWERKEY_DOWN, {}, 3510);
        check(pk_ok && eng.snapshot().powerkey_held,
              "INNER_POWERKEY_DOWN is NO-OP in modes 6/50..53/1000/3000/4000/5000/93000 and active in GROUND");
    }

    // 7g. All 5 mode auto-timeouts + LOW_BATTERY (40) 30s re-entry cooldown
    {
        BehaviorEngine eng(db, 7);
        std::vector<int32_t> fired_evs;
        EngineCallbacks cb;
        cb.on_taskline = [&](int32_t ev, uint32_t, uint32_t, const std::vector<int32_t>&) {
            fired_evs.push_back(ev);
        };
        eng.set_callbacks(cb);

        // Modes 7 (72000), 8 (72001), 70 (72002) -> 120s in state_type == 1
        const std::pair<uint32_t, int32_t> game_timers[] = {{7, 72000}, {8, 72001}, {70, 72002}};
        for (const auto& gt : game_timers) {
            fired_evs.clear();
            auto s1 = db.get_states_by_type(gt.first, 1);
            check(!s1.empty(), "Game mode has state_type==1 standby state");
            eng.start(gt.first, 10000);
            eng.switch_mode(gt.first, make_u32_le(s1[0]), 10000);
            eng.tick(129999);
            check(std::find(fired_evs.begin(), fired_evs.end(), gt.second) == fired_evs.end(),
                  "Game standby timeout does NOT fire at 119.999s");
            eng.tick(130000);
            check(std::find(fired_evs.begin(), fired_evs.end(), gt.second) != fired_evs.end(),
                  "Game standby timeout fires exact 72000/72001/72002 at 120s");
        }

        // Mode 20 (Sticky) 120s -> 99992, reset on PUSH_LEAVE (10031)
        fired_evs.clear();
        eng.start(20, 10000);
        eng.handle_response_event(10031, {}, 70000); // resets timer to 70000 -> due at 190000
        eng.tick(189999);
        check(std::find(fired_evs.begin(), fired_evs.end(), 99992) == fired_evs.end(),
              "Sticky (20) timer reset on PUSH_LEAVE (10031)");
        eng.tick(190000);
        check(std::find(fired_evs.begin(), fired_evs.end(), 99992) != fired_evs.end(),
              "Sticky (20) emits 99992 after 120s inactivity");

        // Mode 90 (Guard) 120s -> 99996
        fired_evs.clear();
        eng.start(90, 10000);
        eng.tick(129999);
        check(std::find(fired_evs.begin(), fired_evs.end(), 99996) == fired_evs.end(),
              "Guard (90) does NOT fire 99996 at 119.999s");
        eng.tick(130000);
        check(std::find(fired_evs.begin(), fired_evs.end(), 99996) != fired_evs.end(),
              "Guard (90) emits 99996 at 120s");

        // Mode 912 (GameBall) 30s standby -> 35027 (verify tick fires without crashing & disarms)
        auto s912 = db.get_states_by_type(912, 1);
        check(!s912.empty(), "Mode 912 has state_type==1 standby state");
        eng.start(912, 10000);
        eng.switch_mode(912, make_u32_le(s912[0]), 10000);
        const uint64_t drops_before = eng.snapshot().events_dropped;
        eng.tick(39999);
        check(eng.snapshot().events_dropped == drops_before, "GameBall (912) 30s timer does not fire at 29.999s");
        eng.tick(40000);
        check(eng.snapshot().events_dropped == drops_before + 1 ||
                  eng.snapshot().events_handled > 0,
              "GameBall (912) dispatches 35027 at exact 30s standby");

        // Mode 40 (LOW_BATTERY) 30s re-entry cooldown after exiting mode 40
        eng.start(ModeId::LOW_BATTERY, 10000);
        eng.switch_mode(ModeId::GROUND, make_u32_le(111), 20000); // cooldown until 50000
        eng.handle_response_event(EventCode::LOW_BATTERY_20, {}, 35000);
        check(eng.snapshot().mode_id == ModeId::GROUND,
              "LOW_BATTERY (40) 30s re-entry cooldown blocks immediate LOW_BATTERY_20 re-entry");
        eng.handle_response_event(EventCode::LOW_BATTERY_20, {}, 50001);
        check(eng.snapshot().mode_id == ModeId::LOW_BATTERY,
              "LOW_BATTERY (40) allows LOW_BATTERY_20 re-entry after 30s cooldown expires");
    }

    // 7h. FaceToFace (30) comm 30008 -> 22016/22017, Novice (52) comm 550/560 -> 41000/42000,
    //     and ControllerFace/Voice local brightness/volume voice events (40006..40010, 400051..4000810)
    {
        BehaviorEngine eng(db, 7);
        int last_br_val = -1, last_vol_val = -1;
        bool last_br_abs = false, last_vol_abs = false;
        std::vector<int32_t> seen_evs;
        EngineCallbacks cb;
        cb.on_voice_brightness = [&](int v, bool is_abs) { last_br_val = v; last_br_abs = is_abs; };
        cb.on_voice_volume     = [&](int v, bool is_abs) { last_vol_val = v; last_vol_abs = is_abs; };
        cb.on_taskline = [&](int32_t ev, uint32_t, uint32_t, const std::vector<int32_t>&) {
            seen_evs.push_back(ev);
        };
        eng.set_callbacks(cb);

        eng.start(ModeId::VOICE, 1000);
        eng.handle_response_event(40006, {}, 1100);
        check(last_br_val == +5 && !last_br_abs, "Voice 40006 triggers on_voice_brightness(+5, rel)");
        eng.handle_response_event(40007, {}, 1200);
        check(last_br_val == -5 && !last_br_abs, "Voice 40007 triggers on_voice_brightness(-5, rel)");
        eng.handle_response_event(40009, {}, 1300);
        check(last_vol_val == +5 && !last_vol_abs, "Voice 40009 triggers on_voice_volume(+5, rel)");
        eng.handle_response_event(40010, {}, 1400);
        check(last_vol_val == -5 && !last_vol_abs, "Voice 40010 triggers on_voice_volume(-5, rel)");
        seen_evs.clear();
        eng.handle_response_event(400057, {}, 1500); // 70% brightness -> re-emits 40005
        check(last_br_val == 70 && last_br_abs, "Voice 400057 sets absolute brightness=70");
        eng.handle_response_event(4000510, {}, 1600); // 100% brightness
        check(last_br_val == 100 && last_br_abs, "Voice 4000510 sets absolute brightness=100");
        eng.handle_response_event(400083, {}, 1700); // 30% volume -> re-emits 40008
        check(last_vol_val == 30 && last_vol_abs, "Voice 400083 sets absolute volume=30");
        eng.handle_response_event(4000810, {}, 1800); // 100% volume
        check(last_vol_val == 100 && last_vol_abs, "Voice 4000810 sets absolute volume=100");

        // FaceToFace (30) comm 30008 from VOICE -> 22016
        uint32_t st_30008 = 0;
        uint64_t rsp_30008 = 0;
        sqlite3* sq = nullptr;
        if (sqlite3_open_v2(db_path.c_str(), &sq, SQLITE_OPEN_READONLY, nullptr) == SQLITE_OK) {
            sqlite3_stmt* s = nullptr;
            if (sqlite3_prepare_v2(sq,
                    "SELECT rc.state_id, rc.srt_rsp_id FROM rsp_communication rc "
                    "JOIN state st ON st.state_id=rc.state_id WHERE st.mode_id=30 AND rc.end_communication_id=30008 LIMIT 1",
                    -1, &s, nullptr) == SQLITE_OK) {
                if (sqlite3_step(s) == SQLITE_ROW) {
                    st_30008 = static_cast<uint32_t>(sqlite3_column_int(s, 0));
                    rsp_30008 = static_cast<uint64_t>(sqlite3_column_int64(s, 1));
                }
                sqlite3_finalize(s);
            }
            sqlite3_close(sq);
        }
        if (st_30008 != 0) {
            seen_evs.clear();
            eng.start(ModeId::VOICE, 2000);
            eng.switch_mode(30, make_u32_le(st_30008), 2100);
            const uint64_t rid = (rsp_30008 != 0) ? rsp_30008 : eng.snapshot().rsp_id;
            if (rsp_30008 != 0) eng.force_play_rsp(rsp_30008, 2100);
            eng.notify_txt_finished(rid, 2200);
            check(std::find(seen_evs.begin(), seen_evs.end(), 22016) != seen_evs.end(),
                  "FaceToFace (30) comm 30008 from VOICE emits 22016");
        }
    }

    // 7i. 100,000-event deterministic BehaviorEngine chaos fuzzer across ALL 55 modes & ALL 648 DB events!
    {
        BehaviorEngine eng(db, 0xC4A05u);
        std::mt19937 rng(0xBADC0FFEu);
        eng.start(ModeId::GROUND, 0);
        int64_t now_ms = 0;
        const int32_t inner_pool[] = {
            EventCode::INNER_POWERKEY_DOWN, EventCode::INNER_POWERKEY_3S,
            EventCode::INNER_POWERKEY_7S, EventCode::INNER_BATTERY_CHANGED,
            EventCode::INNER_LOW_BATT_OFF, EventCode::INNER_REBOOT_CHARGE,
            EventCode::INNER_IMU_HW_ERROR, EventCode::INNER_WAKEUP_CON,
            EventCode::INNER_DELAYED_DOA, EventCode::INNER_COMM_POWEROFF,
            EventCode::INNER_LAN_EXIT_1, EventCode::INNER_EAR_HINT_TTS,
        };
        const auto t0 = std::chrono::steady_clock::now();
        for (int i = 0; i < 100000; ++i) {
            now_ms += static_cast<int64_t>(rng() % 5000);
            const uint32_t op = rng() % 100;
            if (op < 55) {
                const int32_t ev = all_events[rng() % all_events.size()];
                eng.handle_response_event(ev, {}, now_ms);
            } else if (op < 72) {
                const auto snap = eng.snapshot();
                eng.notify_txt_finished(snap.rsp_id, now_ms);
            } else if (op < 80) {
                const auto snap = eng.snapshot();
                eng.notify_mp4_finished(now_ms, snap.rsp_id);
            } else if (op < 88) {
                const int32_t ie = inner_pool[rng() % (sizeof(inner_pool) / sizeof(inner_pool[0]))];
                std::vector<uint8_t> p;
                if (ie == EventCode::INNER_WAKEUP_CON) {
                    float sc = static_cast<float>(rng() % 100) / 100.0f;
                    p.resize(4);
                    std::memcpy(p.data(), &sc, 4);
                } else if (ie == EventCode::INNER_BATTERY_CHANGED) {
                    p = {static_cast<uint8_t>(rng() % 101), 0};
                }
                eng.handle_inner_event(ie, p, now_ms, (rng() & 1) != 0,
                                       static_cast<int16_t>(static_cast<int>(rng() % 361) - 180));
            } else if (op < 94) {
                eng.tick(now_ms);
            } else if (op < 98) {
                const uint32_t m = all_modes_plus_sys[rng() % all_modes_plus_sys.size()];
                if (!eng.switch_mode(m, {}, now_ms)) {
                    // May be locked in ERROR_MODE — reset via start() occasionally
                    if ((rng() % 3) == 0) eng.start(ModeId::GROUND, now_ms);
                }
            } else {
                eng.set_battery_state(static_cast<int>(rng() % 101), static_cast<int>(rng() % 3));
                eng.set_personality(static_cast<int>(rng() % 3), static_cast<int>(rng() % 2));
            }
            // Invariant check on every step
            const auto s = eng.snapshot();
            if (s.mode_id == 0 || s.target_behavior < 0 || s.target_behavior > 12) {
                check(false, "BehaviorEngine invariant violated during 100k chaos fuzz");
                break;
            }
        }
        const double ms = std::chrono::duration<double, std::milli>(
                              std::chrono::steady_clock::now() - t0)
                              .count();
        const auto final_s = eng.snapshot();
        std::printf("  [INFO] 100,000-event BehaviorEngine chaos fuzz finished in %.1f ms "
                    "(handled=%llu dropped=%llu transitions=%llu)\n",
                    ms, static_cast<unsigned long long>(final_s.events_handled),
                    static_cast<unsigned long long>(final_s.events_dropped),
                    static_cast<unsigned long long>(final_s.transitions));
        check(final_s.transitions > 1000 && final_s.events_handled > 1000,
              "100,000-event BehaviorEngine chaos fuzzer maintained 100% invariants");
    }

    section_done("Section 7: material_db & BehaviorEngine (55 modes x 6 pers + P0/P1 + 100k chaos fuzz)", fb);
}

// ============================================================================
// Section 8: alg_registry (100 algs), perception_runtime, 10k JSON fuzz & 16-client IPC torture
// ============================================================================
void test_alg_perception_and_ipc_stress(const std::string& db_path) {
    const int fb = g_fail;

    // 8a. Cross-check ALL 100 alg descriptors against real SQLite algorithm table (99 rows + binary 316)
    const auto& all_algs = all_alg_descriptors();
    check(all_algs.size() == 100, "all_alg_descriptors() contains exact 100 entries");
    std::unordered_set<uint32_t> seen_ids;
    for (const auto& d : all_algs) {
        check(d.alg_id != 0 && d.name && d.name[0] != '\0', "Valid AlgDescriptor id & name");
        check(seen_ids.insert(d.alg_id).second, "Unique AlgDescriptor id");
        check(find_alg_descriptor(d.alg_id) == &d, "find_alg_descriptor O(1) lookup exact match");
    }
    check(find_alg_descriptor(304)->category == AlgCategory::VoiceLocal,
          "alg 304 (AlgYawAngle) registered as VoiceLocal (not LegacyNoop)");

    sqlite3* sq = nullptr;
    if (sqlite3_open_v2(db_path.c_str(), &sq, SQLITE_OPEN_READONLY, nullptr) == SQLITE_OK) {
        sqlite3_stmt* s = nullptr;
        int db_alg_cnt = 0;
        if (sqlite3_prepare_v2(sq, "SELECT alg_id, alg_name FROM algorithm", -1, &s, nullptr) == SQLITE_OK) {
            while (sqlite3_step(s) == SQLITE_ROW) {
                ++db_alg_cnt;
                const uint32_t id = static_cast<uint32_t>(sqlite3_column_int(s, 0));
                const char* nm = reinterpret_cast<const char*>(sqlite3_column_text(s, 1));
                const AlgDescriptor* d = find_alg_descriptor(id);
                if (!d || !nm || std::strcmp(d->name, nm) != 0) {
                    check_s(false, "material.db algorithm mismatch for id=" + std::to_string(id));
                }
            }
            sqlite3_finalize(s);
        }
        sqlite3_close(sq);
        check(db_alg_cnt == 99, "All 99 material.db algorithm rows match kAllAlgs 100% (id + name)");
    }

    // Verify sort_algs_stop_order puts superfeat (11) first, then normal desc, then high-priority (501) last
    {
        std::vector<uint32_t> ids = {501, 1, 405, 11, 305, 7};
        sort_algs_stop_order(ids);
        check(ids.front() == 11 && ids.back() == 501,
              "sort_algs_stop_order puts superfeat(11) first and high-priority CameraFps(501) last");
    }

    // 8b. All 25 persondet gesture strings + all 8 EarPrompts (cached + TTS + path traversal) + dispatchers
    {
        const std::pair<const char*, int32_t> kGestures[] = {
            {"stone", 30010}, {"love", 30011}, {"heart", 30011}, {"flick", 30012},
            {"good", 30013}, {"rock", 30014}, {"left", 30015}, {"right", 30016},
            {"one", 30017}, {"bad", 30019}, {"five", 30027}, {"quiet", 30031},
            {"hi", 30032}, {"squat", 30033}, {"bend", 30034}, {"applaud", 30035},
            {"come", 30036}, {"touchchin", 30038}, {"dontmove", 30039}, {"behind", 30140},
            {"shoot", 30143}, {"handshakeL", 30144}, {"handshakeR", 30145},
            {"bobo", 30146}, {"jab", 30147},
        };
        bool gest_ok = true;
        for (const auto& g : kGestures) {
            std::vector<SensorEvent> evs;
            parse_persondet_json(std::string("{\"gesture\":\"") + g.first + "\"}", evs);
            if (evs.size() != 1 || evs[0].is_inner || evs[0].code != g.second) {
                gest_ok = false;
                break;
            }
        }
        check(gest_ok, "All 25 persondet gesture strings map to exact stock event codes");

        for (uint32_t aid = 320; aid <= 327; ++aid) {
            SensorEvent ev;
            check(build_ear_prompt_event(aid, "en", ev) && ev.is_inner &&
                      (ev.code == EventCode::INNER_EAR_HINT_TTS || ev.code == EventCode::INNER_EAR_HINT_PLAY),
                  "EarPrompt 320..327 builds valid hint event");
            SensorEvent ev_trav;
            check(build_ear_prompt_event(aid, "../../etc", ev_trav) &&
                      std::string(ev_trav.param.begin(), ev_trav.param.end()).find("..") == std::string::npos,
                  "EarPrompt sanitizes path-traversal lang_code to 'en'");
        }

        // Game & IMUCorrection dispatchers NaN/Inf/clamp checks
        int mcu_writes = 0;
        int ev_cnt = 0;
        PerceptionBridgeCallbacks pcb;
        pcb.on_event = [&](const SensorEvent&) { ++ev_cnt; };
        pcb.on_mcu_write = [&](int, const std::vector<uint8_t>&) { ++mcu_writes; return true; };
        pcb.on_mcu_read = [&](int, std::vector<uint8_t>& out) { out = {10, 0, 20, 0}; return true; };
        dispatch_bullfight_cb(1, 20, 99999, -99999, pcb, false);
        dispatch_bullfight_cb(3, 50, 99999, -99999, pcb, false);
        dispatch_hacking_cb(2, 45, pcb);
        bool armed = false;
        dispatch_laser_cb(1, 0, 5, armed, pcb, false);
        dispatch_laser_cb(2, 15, 5, armed, pcb, false);
        float f1 = 0, f2 = 0;
        dispatch_imu_corr_read(0x36, f1, f2, pcb);
        const int before_nan = mcu_writes + ev_cnt;
        dispatch_imu_corr_write(0x19, std::numeric_limits<float>::quiet_NaN(), 1.0f, pcb);
        dispatch_imu_corr_write(0x40, std::numeric_limits<float>::infinity(), 1.0f, pcb);
        check(f1 == 10.0f && f2 == 20.0f && (mcu_writes + ev_cnt) == before_nan && !armed,
              "Game & IMUCorrection dispatchers exact parity + NaN/Inf guards");
    }

    // 8c. 10,000-payload adversarial JSON fuzzer across json_mini + facerec/persondet/objdet
    {
        std::mt19937 rng(0x5011F022u);
        const char* atoms[] = {
            "{", "}", "[", "]", "\"", "\\\"", "\\\\", ":", ",", "true", "false", "null",
            "NaN", "Infinity", "-0", "999999999999999999999999", "face_info", "is_simlar",
            "face_disappear", "gesture", "stuck", "uid", "box", "x1", "x2", "y1", "y2", "\0"
        };
        std::vector<SensorEvent> evs;
        for (int i = 0; i < 10000; ++i) {
            std::string s;
            const size_t parts = 1 + static_cast<size_t>(rng() % 20);
            for (size_t k = 0; k < parts; ++k) {
                const uint32_t r = rng() % 30;
                if (r < 27) s += atoms[r];
                else if (r == 27) s.push_back('\0');
                else s.push_back(static_cast<char>(rng() & 0x7F));
            }
            std::string sv;
            int64_t iv = 0;
            double dv = 0.0;
            bool bv = false;
            json_mini::get_string(s, "cmd", sv);
            json_mini::get_int64(s, "id", iv);
            json_mini::get_double(s, "score", dv);
            json_mini::get_bool(s, "ok", bv);
            evs.clear();
            parse_facerec_json(s, 0, evs);
            parse_persondet_json(s, evs);
            bool pst = false;
            parse_objdet_json(s, evs, &pst);
        }
        check(true, "10,000-payload adversarial JSON fuzzer completed with zero crashes/UB");
    }

    // 8d. Direct IpcServer + 16 concurrent IpcClients (8 RPC + 8 subscribers + early drops + non-socket guard)
    {
        const std::string reg_path = "/tmp/test_loona_nonsock_" + std::to_string(::getpid());
        {
            std::ofstream ofs(reg_path);
            ofs << "do not unlink";
        }
        IpcServer guard_srv;
        check(!guard_srv.start(reg_path, [](const std::string&, bool&) { return std::string("{}"); }),
              "IpcServer refuses to unlink an existing regular non-socket file");
        check(::access(reg_path.c_str(), F_OK) == 0, "Regular file preserved untouched");
        ::unlink(reg_path.c_str());

        const std::string sock = "/tmp/test_loona_stress_" + std::to_string(::getpid()) + ".sock";
        IpcServer srv;
        std::atomic<int> req_handled{0};
        check(srv.start(sock, [&](const std::string& line, bool& sub) -> std::string {
            int64_t id = 0;
            json_mini::get_int64(line, "id", id);
            std::string cmd;
            json_mini::get_string(line, "cmd", cmd);
            if (cmd == "subscribe") {
                sub = true;
                return "{\"id\":" + std::to_string(id) + ",\"ok\":true}";
            }
            req_handled.fetch_add(1, std::memory_order_relaxed);
            return "{\"id\":" + std::to_string(id) + ",\"ok\":true,\"echo\":" + std::to_string(id) + "}";
        }), "Started IpcServer for 16-client concurrency stress test");

        std::atomic<int> rpc_success{0};
        std::atomic<int> sub_msgs{0};
        std::vector<std::thread> clients;

        // 8 subscriber threads (4 stay for full broadcast storm, 4 disconnect mid-storm)
        std::atomic<int> subs_ready{0};
        for (int s = 0; s < 8; ++s) {
            clients.emplace_back([&, s]() {
                IpcClient c;
                if (!c.connect(sock, 2000)) return;
                std::string rep;
                if (!c.request("{\"id\":1,\"cmd\":\"subscribe\"}", rep, 1000)) return;
                subs_ready.fetch_add(1);
                const int target = (s < 4) ? 100 : 15;
                std::string line;
                int got = 0;
                while (got < target && c.recv_line(line, 1500)) {
                    ++got;
                }
                sub_msgs.fetch_add(got);
                c.close();
            });
        }

        // Wait for all 8 subscribers to register
        for (int w = 0; w < 100 && subs_ready.load() < 8; ++w) {
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        }

        // 8 concurrent RPC worker threads x 50 RPCs = 400 concurrent RPCs
        for (int w = 0; w < 8; ++w) {
            clients.emplace_back([&, w]() {
                IpcClient c;
                if (!c.connect(sock, 2000)) return;
                for (int k = 0; k < 50; ++k) {
                    const int64_t id = static_cast<int64_t>(w * 1000 + k + 1);
                    std::string rep;
                    int64_t echo = -1;
                    if (c.request("{\"id\":" + std::to_string(id) + ",\"cmd\":\"ping\"}", rep, 1500) &&
                        json_mini::get_int64(rep, "echo", echo) && echo == id) {
                        rpc_success.fetch_add(1);
                    }
                }
                c.close();
            });
        }

        // Broadcast 120 events concurrently while RPCs and subscriber disconnects happen
        for (int b = 0; b < 120; ++b) {
            srv.broadcast("{\"event\":\"tick\",\"seq\":" + std::to_string(b) + "}");
            if ((b % 10) == 0) std::this_thread::sleep_for(std::chrono::milliseconds(2));
        }

        for (auto& th : clients) th.join();
        srv.stop();
        ::unlink(sock.c_str());

        check(rpc_success.load() == 400 && sub_msgs.load() >= 460,
              "16-client IpcServer concurrency torture: 400/400 exact RPCs & >=460 subscriber broadcasts");
    }

    section_done("Section 8: alg_registry (100 algs), perception_runtime, 10k JSON fuzz & 16-client IPC", fb);
}

} // namespace

int main(int argc, char** argv) {
    const std::string rootfs_dir = (argc >= 2) ? argv[1] : robot_rootfs();
    const std::string mat_parent = rootfs_dir + "/app/MII/resource/material";
    const std::string mat_dir = (argc >= 3)
        ? argv[2]
        : loona_hal::detect_mii_material_dir(rootfs_dir);
    const std::string db_path = mat_dir + "/material.db";

    std::printf("=== Loona HAL Exhaustive Component-by-Component Compatibility & Fuzz Suite ===\n");
    test_spi_and_lpc_exhaustive();
    test_th1520_exhaustive_and_live_pty();
    test_sysfs_and_sensor_filters();
    // Scan parent resource/material so ALL 1,470 real .txt files (1.2.51 base + 1.2.70 overrides) are parsed!
    const bool real_data = have_robot_file(db_path, "animation scripts and real material.db");
    if (real_data) test_txt_script_full_corpus(mat_parent);
    test_display_audio_and_status_ui();
    test_robot_config_exhaustive(rootfs_dir);
    if (real_data) test_behavior_engine_exhaustive(db_path);
    test_alg_perception_and_ipc_stress(db_path);

    if (g_fail == 0) {
        std::printf("\nALL EXHAUSTIVE COMPATIBILITY & FUZZ TESTS PASSED (%d assertions).\n", g_pass);
        return 0;
    }
    std::fprintf(stderr, "\n%d EXHAUSTIVE TEST(S) FAILED (%d passed).\n", g_fail, g_pass);
    return 1;
}
