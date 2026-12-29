#include "loona_hal/display_player.hpp"
#include "loona_hal/lpc54113_client.hpp"
#include "loona_hal/spi_protocol.hpp"
#include "loona_hal/sysfs_hw.hpp"
#include "loona_hal/th1520_client.hpp"
#include "loona_hal/txt_script.hpp"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dirent.h>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>
#include <vector>

namespace {

using namespace loona_hal;

std::atomic<bool> g_stop{false};

void on_signal(int) {
    g_stop.store(true, std::memory_order_release);
}

int64_t now_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

void sleep_ms_interruptible(int total_ms) {
    int slept = 0;
    while (slept < total_ms && !g_stop.load(std::memory_order_acquire)) {
        const int step = std::min(20, total_ms - slept);
        std::this_thread::sleep_for(std::chrono::milliseconds(step));
        slept += step;
    }
}

bool parse_int_arg(const char* s, int& out) {
    if (!s || *s == '\0') return false;
    errno = 0;
    char* end = nullptr;
    long v = std::strtol(s, &end, 10);
    if (end == s || *end != '\0' || errno == ERANGE || v < -2147483647L - 1L || v > 2147483647L) {
        return false;
    }
    out = static_cast<int>(v);
    return true;
}

bool parse_double_arg(const char* s, double& out) {
    if (!s || *s == '\0') return false;
    errno = 0;
    char* end = nullptr;
    double v = std::strtod(s, &end);
    if (end == s || *end != '\0' || errno == ERANGE || !std::isfinite(v)) {
        return false;
    }
    out = v;
    return true;
}

bool file_exists(const std::string& p) {
    struct stat st {};
    return ::stat(p.c_str(), &st) == 0 && S_ISREG(st.st_mode);
}

bool dir_exists(const std::string& p) {
    struct stat st {};
    return ::stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode);
}

std::string find_default_material_root() {
    // 1. Standard symlink used by 1.5.22.MII -> /app/MII/resource/material/1.2.70.MII.material
    const std::string symlink_path = "/app/MII/1.5.22.MII/resource/material";
    if (dir_exists(symlink_path)) {
        return symlink_path;
    }
    // 2. Auto-pick highest versioned *.MII.material directory under /app/MII/resource/material
    const std::string base_dir = "/app/MII/resource/material";
    DIR* d = ::opendir(base_dir.c_str());
    if (d) {
        std::string best;
        while (auto* ent = ::readdir(d)) {
            std::string name = ent->d_name;
            if (name.find(".MII.material") != std::string::npos) {
                std::string full = base_dir + "/" + name;
                if (dir_exists(full) && name > best) {
                    best = name;
                }
            }
        }
        ::closedir(d);
        if (!best.empty()) return base_dir + "/" + best;
    }
    return symlink_path;
}

const char* gesture_name(TouchGesture g) {
    switch (g) {
        case TouchGesture::TouchStart: return "TOUCH_START";
        case TouchGesture::Tap:        return "TAP";
        case TouchGesture::DoubleTap:  return "DOUBLE_TAP";
        case TouchGesture::Petting:    return "PETTING";
        case TouchGesture::TouchEnd:   return "TOUCH_END";
        default:                       return "";
    }
}

void print_usage(const char* prog) {
    std::printf(
        "loona-hald-poc — Clean-room Loona Hardware Abstraction Layer PoC\n"
        "Usage: %s <command> [options]\n\n"
        "Commands:\n"
        "  --self-test\n"
        "      Run offline SPI/TH1520/battery/NV12/YUV420P protocol self-tests.\n\n"
        "  --bench-mp4 <path.mp4> [--frames N]\n"
        "      Benchmark in-process H.264/AAC decode + NEON/tiled YUV420P->CW90 NV12.\n\n"
        "  --check-hbmedia\n"
        "      Verify RTLD_NOW dlopen of libhbmedia.so + libiar.so + all HB_VOT_* symbols.\n\n"
        "  sensors [--watch] [--interval-ms 200] [--no-spi]\n"
        "      Read wheel encoders, speeds, waist/ear angles, 6-axis IMU, posture,\n"
        "      CW2015 battery, charge state, GPIO27 touch/petting sensor, CPU temp.\n\n"
        "  led <left 0..100> <right 0..100>\n"
        "      Set left and right ear LED PWM brightness.\n\n"
        "  led-demo [--cycles 2]\n"
        "      Run smooth ear LED breathing + alternating test.\n\n"
        "  move [--wheels <L> <R>] [--ears <L> <R>] [--waist <L> <R>] [--ms 600] [--demo]\n"
        "      Move wheels (-400..400), ears (0..3000), waist (0..1200) with auto-stop.\n\n"
        "  th1520 [--dev /dev/ttyS3] [--set-volume <0..100>] [--scene static|dynamic]\n"
        "      Probe T-Head TH1520 Audio DSP over UART (connect, volume, scene).\n\n"
        "  play <material_name_or_dir> [--material-root DIR] [--audio-dev default|loop2jack]\n"
        "       [--fps N] [--no-video] [--no-audio] [--no-motors] [--no-leds]\n"
        "      Play synchronized .mp4 (MIPI display + speaker) + .txt (100 Hz motors + LEDs).\n\n"
        "  list-materials [filter] [--material-root DIR]\n"
        "      List available animations in the material directory.\n",
        prog);
}

int run_self_test() {
    // 1. SPI encode/decode with all 4 escape characters (0x7A, 0x7C, 0x7E, 0xFF)
    std::vector<uint8_t> tricky = {0x00, 0x7A, 0x7B, 0x7C, 0x7D, 0x7E, 0xFE, 0xFF, 0x42};
    auto wire = spi_encode_frame(0x0021, 0x12345678, tricky);
    if ((wire.size() & 1U) != 0) {
        std::fprintf(stderr, "FAIL: SPI wire frame must be even length!\n");
        return 1;
    }
    SpiStreamUnpacker unpacker;
    int got = 0;
    SpiFrame decoded;
    unpacker.feed(wire.data(), wire.size(), [&](const SpiFrame& f) {
        decoded = f;
        ++got;
    });
    if (got != 1 || decoded.cmd_id != 0x0021 || decoded.seq != 0x12345678 ||
        decoded.payload != tricky) {
        std::fprintf(stderr, "FAIL: SPI roundtrip mismatch (got=%d)\n", got);
        return 1;
    }

    // 2. Stop line payload check (22 bytes, byte 12 == 0x63)
    auto stop_p = build_script_stop_payload();
    if (stop_p.size() != 22 || stop_p[12] != 99 || stop_p[13] != 0) {
        std::fprintf(stderr, "FAIL: script stop payload invalid\n");
        return 1;
    }

    // 3. TH1520 TX framing (bytes [10..13] == 0) + RX CRC32 parse roundtrip
    auto th_tx = th1520_build_frame(static_cast<uint16_t>(Th1520Cmd::SetVolume), 0, {0x03, 0x50}, false);
    if (th_tx.size() != 16 || th_tx[10] != 0 || th_tx[11] != 0 || th_tx[12] != 0 || th_tx[13] != 0) {
        std::fprintf(stderr, "FAIL: TH1520 TX header bytes [10..13] must be 0\n");
        return 1;
    }
    auto th_rx = th1520_build_frame(0x0212, 0, {0x01, 0x00}, true);
    std::vector<uint8_t> rx = {0xAA, 0xBB}; // junk prefix
    rx.insert(rx.end(), th_rx.begin(), th_rx.end());
    Th1520Frame tf;
    if (!th1520_try_parse_frame(rx, tf) || tf.cmd != 0x0212 || tf.payload.size() != 2 ||
        tf.payload[0] != 0x01) {
        std::fprintf(stderr, "FAIL: TH1520 RX CRC32 roundtrip mismatch\n");
        return 1;
    }

    // 4. Battery calibration curve
    if (calibrate_battery_percent(100) != 100 || calibrate_battery_percent(10) != 1 ||
        calibrate_battery_percent(50) != 45) {
        std::fprintf(stderr, "FAIL: battery calibration mismatch (50 -> %u)\n",
                     calibrate_battery_percent(50));
        return 1;
    }

    // 5. NV12 + fused YUV420P 320x256 -> 256x320 CW90 rotation check
    std::vector<uint8_t> src(320 * 256 * 3 / 2, 0), dst(256 * 320 * 3 / 2, 0);
    src[0] = 0xAB;                       // TL (x=0,y=0) -> dst (x'=255,y'=0)
    src[255 * 320 + 319] = 0xCD;         // BR (x=319,y=255) -> dst (x'=0,y'=319)
    rotate_nv12_320x256_cw90(src.data(), dst.data());
    if (dst[255] != 0xAB || dst[319 * 256] != 0xCD) {
        std::fprintf(stderr, "FAIL: NV12 CW90 rotation mismatch\n");
        return 1;
    }

    std::vector<uint8_t> yp(320 * 256, 0), up(160 * 128, 0), vp(160 * 128, 0);
    yp[0] = 0xAB;
    yp[255 * 320 + 319] = 0xCD;
    up[0] = 0x33;
    vp[0] = 0x77;
    std::fill(dst.begin(), dst.end(), 0);
    yuv420p_to_nv12_cw90(yp.data(), 320, up.data(), 160, vp.data(), 160, dst.data());
    if (dst[255] != 0xAB || dst[319 * 256] != 0xCD ||
        dst[256 * 320 + 127 * 2] != 0x33 || dst[256 * 320 + 127 * 2 + 1] != 0x77) {
        std::fprintf(stderr, "FAIL: fused YUV420P->NV12 CW90 mismatch\n");
        return 1;
    }

    std::printf("SELF-TEST PASS (SPI/CRC16-LUT/14B-chunk, script stop, TH1520 TX0/RX-CRC32, battery, NEON/tiled YUV420P->NV12 CW90, av=%s)\n",
                has_inprocess_av_support() ? "in-process" : "disabled");
    return 0;
}

int cmd_bench_mp4(int argc, char** argv) {
    if (argc < 3) {
        std::fprintf(stderr, "Usage: %s --bench-mp4 <path.mp4> [--frames N]\n", argv[0]);
        return 1;
    }
    std::string mp4 = argv[2];
    uint64_t max_frames = 0;
    for (int i = 3; i < argc; ++i) {
        if (std::strcmp(argv[i], "--frames") == 0) {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "[bench-mp4] Missing argument for --frames\n");
                return 1;
            }
            int f = 0;
            if (!parse_int_arg(argv[++i], f) || f < 0) {
                std::fprintf(stderr, "[bench-mp4] Invalid --frames value\n");
                return 1;
            }
            max_frames = static_cast<uint64_t>(f);
        } else {
            std::fprintf(stderr, "[bench-mp4] Unknown option: %s\n", argv[i]);
            return 1;
        }
    }
    Mp4BenchStats st;
    std::string err;
    if (!benchmark_mp4_decode(mp4, max_frames, st, err)) {
        std::fprintf(stderr, "[bench-mp4] FAIL: %s\n", err.c_str());
        return 1;
    }
    const double fps = st.total_ms > 0.0 ? (static_cast<double>(st.video_frames) * 1000.0 / st.total_ms) : 0.0;
    const double ms_per_rot = st.video_frames > 0 ? (st.video_rotate_ms / static_cast<double>(st.video_frames)) : 0.0;
    const double ms_per_dec = st.video_frames > 0 ? (st.video_decode_ms / static_cast<double>(st.video_frames)) : 0.0;
    std::printf("[bench-mp4] %s (%dx%d, fast_yuv=%s)\n"
                "  Video frames : %llu (%.1f fps overall)\n"
                "  Audio samples: %llu mono S16_LE samples (audio decode %.2f ms)\n"
                "  Avg H.264 dec: %.3f ms/frame | Avg YUV420P->NV12 CW90: %.3f ms/frame\n"
                "  Total elapsed: %.2f ms\n",
                mp4.c_str(), st.video_w, st.video_h, st.used_fast_yuv_path ? "yes" : "no",
                static_cast<unsigned long long>(st.video_frames), fps,
                static_cast<unsigned long long>(st.audio_samples), st.audio_decode_ms,
                ms_per_dec, ms_per_rot, st.total_ms);
    return 0;
}

int cmd_sensors(int argc, char** argv) {
    bool watch = false;
    bool use_spi = true;
    int interval_ms = 200;
    for (int i = 2; i < argc; ++i) {
        if (std::strcmp(argv[i], "--watch") == 0) watch = true;
        else if (std::strcmp(argv[i], "--no-spi") == 0) use_spi = false;
        else if (std::strcmp(argv[i], "--interval-ms") == 0) {
            int iv = 0;
            if (i + 1 >= argc || !parse_int_arg(argv[++i], iv) || iv < 1) {
                std::fprintf(stderr, "[sensors] Invalid --interval-ms value\n");
                return 1;
            }
            interval_ms = std::max(20, std::min(3600000, iv));
        } else {
            std::fprintf(stderr, "[sensors] Unknown option: %s\n", argv[i]);
            return 1;
        }
    }

    SysfsGpioReader gpio_reader;
    gpio_reader.open();

    Lpc54113Client mcu;
    bool spi_ok = false;
    if (use_spi) {
        spi_ok = mcu.start();
        if (!spi_ok) {
            std::fprintf(stderr, "[sensors] Warning: SPI unavailable, showing sysfs only.\n");
        } else {
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        }
    }

    TouchDetector touch;
    do {
        auto sys = read_sysfs_snapshot();
        int cur_touch = gpio_reader.read();
        if (cur_touch >= 0) sys.touch_gpio = cur_touch;
        TouchGesture g = touch.update(sys.touch_gpio, now_ms());

        MotorTelemetry mot{};
        ImuSample imu{};
        int raw_st = -1, map_st = -1;
        bool ok_mot = spi_ok && mcu.query_motors(mot, 80);
        bool ok_imu = spi_ok && mcu.query_imu(imu, 80);
        bool ok_st  = spi_ok && mcu.query_status(raw_st, map_st, 80);

        if (g != TouchGesture::None) {
            std::printf("BAT: raw=%d%% cal=%d%% chg_st=%d chg_type=%d | CPU=%.1fC | LED=(L:%d,R:%d) | TOUCH=%d [%s]\n",
                        sys.battery_raw_pct, sys.battery_calibrated_pct,
                        sys.charge_status, sys.charge_type, sys.cpu_temp_c,
                        sys.left_led_pwm, sys.right_led_pwm, sys.touch_gpio, gesture_name(g));
        } else {
            std::printf("BAT: raw=%d%% cal=%d%% chg_st=%d chg_type=%d | CPU=%.1fC | LED=(L:%d,R:%d) | TOUCH=%d\n",
                        sys.battery_raw_pct, sys.battery_calibrated_pct,
                        sys.charge_status, sys.charge_type, sys.cpu_temp_c,
                        sys.left_led_pwm, sys.right_led_pwm, sys.touch_gpio);
        }

        if (ok_mot) {
            std::printf("  MOTORS: enc=(L:%d, R:%d) spd=(L:%d, R:%d) waist=(L:%d, R:%d) ear=(L:%d, R:%d)\n",
                        mot.wheel_left_location, mot.wheel_right_location,
                        mot.wheel_left_speed, mot.wheel_right_speed,
                        mot.waist_left_angle, mot.waist_right_angle,
                        mot.ear_left_angle, mot.ear_right_angle);
        } else if (spi_ok) {
            std::printf("  MOTORS: <timeout>\n");
        }

        if (ok_imu) {
            std::printf("  IMU:    acc=(%d, %d, %d) gyro=(%d, %d, %d)\n",
                        imu.ax, imu.ay, imu.az, imu.gx, imu.gy, imu.gz);
        } else if (spi_ok) {
            std::printf("  IMU:    <timeout>\n");
        }

        if (ok_st) {
            auto uns = mcu.latest_unsolicited();
            std::printf("  STATUS: posture_raw=%d mapped=%d | spi_rx_ok=%llu crc_err=%llu | uns_rx=%llu up_down=%u\n",
                        raw_st, map_st,
                        static_cast<unsigned long long>(mcu.valid_rx_frames()),
                        static_cast<unsigned long long>(mcu.crc_error_count()),
                        static_cast<unsigned long long>(uns.rx_count),
                        uns.up_down);
        }
        std::fflush(stdout);

        if (!watch) break;
        // Poll touch at 10 ms granularity using persistent pread() FD
        int64_t slept = 0;
        while (slept < static_cast<int64_t>(interval_ms) && !g_stop.load(std::memory_order_acquire)) {
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
            slept += 10;
            TouchGesture tg = touch.update(gpio_reader.read(), now_ms());
            if (tg != TouchGesture::None) {
                std::printf("  >>> TOUCH EVENT: %s\n", gesture_name(tg));
                std::fflush(stdout);
            }
        }
    } while (watch && !g_stop.load(std::memory_order_acquire));

    mcu.stop();
    return 0;
}

int cmd_led(int argc, char** argv) {
    if (argc != 4) {
        std::fprintf(stderr, "Usage: %s led <left 0..100> <right 0..100>\n", argv[0]);
        return 1;
    }
    int l = 0, r = 0;
    if (!parse_int_arg(argv[2], l) || !parse_int_arg(argv[3], r)) {
        std::fprintf(stderr, "[led] Invalid brightness values (expected integers 0..100)\n");
        return 1;
    }
    l = std::max(0, std::min(100, l));
    r = std::max(0, std::min(100, r));
    bool ok = set_both_ear_leds(static_cast<uint8_t>(l), static_cast<uint8_t>(r));
    std::printf("[led] Set L=%d R=%d -> %s\n", l, r, ok ? "OK" : "FAILED");
    return ok ? 0 : 1;
}

int cmd_led_demo(int argc, char** argv) {
    int cycles = 2;
    for (int i = 2; i < argc; ++i) {
        if (std::strcmp(argv[i], "--cycles") == 0) {
            if (i + 1 >= argc || !parse_int_arg(argv[++i], cycles) || cycles < 1) {
                std::fprintf(stderr, "[led-demo] Invalid --cycles value (expected >= 1)\n");
                return 1;
            }
        } else {
            std::fprintf(stderr, "[led-demo] Unknown option: %s\n", argv[i]);
            return 1;
        }
    }
    SysfsLedController leds;
    if (!leds.open()) {
        std::fprintf(stderr, "[led-demo] Failed to open ear LED PWM sysfs attributes.\n");
        return 1;
    }
    std::printf("[led-demo] Running %d breathing + alternating cycles...\n", cycles);
    for (int c = 0; c < cycles && !g_stop.load(std::memory_order_acquire); ++c) {
        for (int s = 0; s <= 40 && !g_stop.load(std::memory_order_acquire); ++s) {
            double phase = static_cast<double>(s) / 40.0 * 3.14159265;
            uint8_t lv = static_cast<uint8_t>(std::lround(std::sin(phase) * 100.0));
            uint8_t rv = (c % 2 == 0) ? lv : static_cast<uint8_t>(100 - lv);
            leds.set_both(lv, rv);
            sleep_ms_interruptible(30);
        }
    }
    leds.set_both(50, 50);
    std::printf("[led-demo] Done.\n");
    return 0;
}

int cmd_move(int argc, char** argv) {
    bool do_wheels = false, do_ears = false, do_waist = false, do_demo = false;
    int wl = 0, wr = 0, el = 0, er = 0, hl = 0, hr = 0;
    int dur_ms = 600;

    for (int i = 2; i < argc; ++i) {
        if (std::strcmp(argv[i], "--wheels") == 0) {
            if (i + 2 >= argc || !parse_int_arg(argv[i + 1], wl) || !parse_int_arg(argv[i + 2], wr)) {
                std::fprintf(stderr, "[move] --wheels requires two integer speeds (-400..400)\n");
                return 1;
            }
            i += 2;
            do_wheels = true;
        } else if (std::strcmp(argv[i], "--ears") == 0) {
            if (i + 2 >= argc || !parse_int_arg(argv[i + 1], el) || !parse_int_arg(argv[i + 2], er)) {
                std::fprintf(stderr, "[move] --ears requires two integer angles (0..3000)\n");
                return 1;
            }
            i += 2;
            do_ears = true;
        } else if (std::strcmp(argv[i], "--waist") == 0) {
            if (i + 2 >= argc || !parse_int_arg(argv[i + 1], hl) || !parse_int_arg(argv[i + 2], hr)) {
                std::fprintf(stderr, "[move] --waist requires two integer angles (0..1200)\n");
                return 1;
            }
            i += 2;
            do_waist = true;
        } else if (std::strcmp(argv[i], "--ms") == 0) {
            int ms = 0;
            if (i + 1 >= argc || !parse_int_arg(argv[++i], ms) || ms < 1) {
                std::fprintf(stderr, "[move] Invalid --ms value (expected 50..5000)\n");
                return 1;
            }
            dur_ms = std::max(50, std::min(5000, ms));
        } else if (std::strcmp(argv[i], "--demo") == 0) {
            do_demo = true;
        } else {
            std::fprintf(stderr, "[move] Unknown option: %s\n", argv[i]);
            return 1;
        }
    }

    if (!do_wheels && !do_ears && !do_waist && !do_demo) {
        std::fprintf(stderr, "Specify --wheels, --ears, --waist, or --demo\n");
        return 1;
    }

    // Clamp in int range BEFORE narrowing to int16_t to avoid wraparound on huge CLI inputs
    wl = std::max<int>(-kWheelPoCClamp, std::min<int>(kWheelPoCClamp, wl));
    wr = std::max<int>(-kWheelPoCClamp, std::min<int>(kWheelPoCClamp, wr));
    el = std::max<int>(kEarAngleMin, std::min<int>(kEarAngleMax, el));
    er = std::max<int>(kEarAngleMin, std::min<int>(kEarAngleMax, er));
    hl = std::max<int>(kWaistAngleMin, std::min<int>(kWaistAngleMax, hl));
    hr = std::max<int>(kWaistAngleMin, std::min<int>(kWaistAngleMax, hr));

    Lpc54113Client mcu;
    if (!mcu.start()) {
        std::fprintf(stderr, "[move] Failed to start LPC54113 SPI client.\n");
        return 1;
    }
    sleep_ms_interruptible(80);

    if (do_demo) {
        // Verified ranges: ears 0..3000 (center ~1500), waist 0..900 (mid ~400), wheels -400..400
        std::printf("[move] Gentle bench demo: ear wiggle (1100<->1900) -> LED blink -> micro wheel nudge...\n");
        if (!g_stop.load(std::memory_order_acquire)) {
            set_both_ear_leds(100, 10);
            mcu.set_ear_angles(1100, 1900);
            sleep_ms_interruptible(400);
        }
        if (!g_stop.load(std::memory_order_acquire)) {
            set_both_ear_leds(10, 100);
            mcu.set_ear_angles(1900, 1100);
            sleep_ms_interruptible(400);
        }
        if (!g_stop.load(std::memory_order_acquire)) {
            set_both_ear_leds(80, 80);
            mcu.set_ear_angles(1500, 1500);
            sleep_ms_interruptible(300);
        }
        if (!g_stop.load(std::memory_order_acquire)) {
            std::printf("[move] Gentle wheel spin (+60 / -60 for 400ms)...\n");
            mcu.set_wheel_speeds(60, -60);
            sleep_ms_interruptible(400);
            mcu.stop_wheels();
        }
    } else if (!g_stop.load(std::memory_order_acquire)) {
        if (do_ears) {
            std::printf("[move] Ears -> L=%d R=%d (clamped 0..3000)\n", el, er);
            mcu.set_ear_angles(static_cast<int16_t>(el), static_cast<int16_t>(er));
        }
        if (do_waist) {
            std::printf("[move] Waist -> L=%d R=%d (clamped 0..1200)\n", hl, hr);
            mcu.set_waist_angles(static_cast<int16_t>(hl), static_cast<int16_t>(hr));
        }
        if (do_wheels) {
            std::printf("[move] Wheels -> L=%d R=%d for %d ms (clamped -400..400)\n", wl, wr, dur_ms);
            mcu.set_wheel_speeds(static_cast<int16_t>(wl), static_cast<int16_t>(wr));
            sleep_ms_interruptible(dur_ms);
            mcu.stop_wheels();
        } else {
            sleep_ms_interruptible(dur_ms);
        }
    }

    // Always leave wheels safely stopped and flush SPI TX queue before closing
    mcu.stop_wheels();
    mcu.send_script_stop_line();
    mcu.flush_tx(200);
    mcu.stop();
    std::printf("[move] Complete (motors safely stopped).\n");
    return 0;
}

int cmd_th1520(int argc, char** argv) {
    std::string dev = "/dev/ttyS3";
    int set_vol = -1;
    std::string scene;
    for (int i = 2; i < argc; ++i) {
        if (std::strcmp(argv[i], "--dev") == 0) {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "[th1520] Missing argument for --dev\n");
                return 1;
            }
            dev = argv[++i];
        } else if (std::strcmp(argv[i], "--set-volume") == 0) {
            if (i + 1 >= argc || !parse_int_arg(argv[++i], set_vol) || set_vol < 0 || set_vol > 100) {
                std::fprintf(stderr, "[th1520] Invalid --set-volume (expected integer 0..100)\n");
                return 1;
            }
        } else if (std::strcmp(argv[i], "--scene") == 0) {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "[th1520] Missing argument for --scene\n");
                return 1;
            }
            scene = argv[++i];
            if (scene != "static" && scene != "dynamic") {
                std::fprintf(stderr, "[th1520] Invalid --scene '%s' (expected static|dynamic)\n", scene.c_str());
                return 1;
            }
        } else {
            std::fprintf(stderr, "[th1520] Unknown option: %s\n", argv[i]);
            return 1;
        }
    }

    Th1520Client dsp;
    if (!dsp.open(dev, 115200)) {
        std::fprintf(stderr, "[th1520] Failed to open %s\n", dev.c_str());
        return 1;
    }
    std::string ver;
    bool ver_ok = dsp.get_version(ver, 300);
    if (ver_ok) {
        std::printf("[th1520] version(0x0114): %s\n", ver.c_str());
    } else {
        std::printf("[th1520] version(0x0114): TIMEOUT\n");
    }

    uint8_t vol = 0;
    bool vol_ok = dsp.get_volume(vol, 300);
    if (vol_ok) {
        std::printf("[th1520] current volume: %u\n", vol);
    } else {
        std::printf("[th1520] get_volume: TIMEOUT\n");
    }

    bool asr_ok = dsp.set_asr(300);
    bool fs_ok  = dsp.set_fullspeed(300);
    bool wp_ok  = dsp.set_work_param(kTh1520ThreshFullspeed, kDefaultKwsPhonemes, 1, 300);
    std::printf("[th1520] KWS init: set_asr=%s fullspeed=%s work_param=%s\n",
                asr_ok ? "OK" : "FAIL", fs_ok ? "OK" : "FAIL", wp_ok ? "OK" : "FAIL");

    // Note: connect(0x0190) is a boot handshake that does not reply once the DSP is already up.
    bool all_ok = ver_ok && vol_ok && asr_ok && fs_ok && wp_ok;
    if (set_vol >= 0 && set_vol <= 100) {
        bool ok = dsp.set_volume(static_cast<uint8_t>(set_vol), 300);
        std::printf("[th1520] set_volume(%d): %s\n", set_vol, ok ? "OK" : "FAIL");
        all_ok = all_ok && ok;
    }
    if (scene == "static") {
        bool ok = dsp.switch_static_scene(300);
        std::printf("[th1520] switch_static_scene: %s\n", ok ? "OK" : "FAIL");
        all_ok = all_ok && ok;
    } else if (scene == "dynamic") {
        bool ok = dsp.switch_dynamic_scene(300);
        std::printf("[th1520] switch_dynamic_scene: %s\n", ok ? "OK" : "FAIL");
        all_ok = all_ok && ok;
    }
    return all_ok ? 0 : 1;
}

int cmd_list_materials(int argc, char** argv) {
    std::string root = find_default_material_root();
    std::string filter;
    for (int i = 2; i < argc; ++i) {
        if (std::strcmp(argv[i], "--material-root") == 0) {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "[list-materials] Missing argument for --material-root\n");
                return 1;
            }
            root = argv[++i];
        } else if (argv[i][0] == '-') {
            std::fprintf(stderr, "[list-materials] Unknown option: %s\n", argv[i]);
            return 1;
        } else {
            filter = argv[i];
        }
    }
    DIR* d = ::opendir(root.c_str());
    if (!d) {
        std::perror("[list-materials] opendir");
        return 1;
    }
    std::vector<std::string> names;
    while (auto* ent = ::readdir(d)) {
        if (ent->d_name[0] == '.') continue;
        std::string name = ent->d_name;
        if (!filter.empty() && name.find(filter) == std::string::npos) continue;
        std::string dir = root + "/" + name;
        if (file_exists(dir + "/" + name + ".mp4") && file_exists(dir + "/" + name + ".txt")) {
            names.push_back(name);
        }
    }
    ::closedir(d);
    std::sort(names.begin(), names.end());
    for (const auto& n : names) {
        std::printf("%s\n", n.c_str());
    }
    std::printf("--- Total matched materials (mp4+txt): %zu ---\n", names.size());
    return 0;
}

int cmd_play(int argc, char** argv) {
    if (argc < 3) {
        std::fprintf(stderr, "Usage: %s play <material_name_or_dir> [options]\n", argv[0]);
        return 1;
    }
    std::string target = argv[2];
    std::string root = find_default_material_root();
    PlayOptions opts;

    for (int i = 3; i < argc; ++i) {
        if (std::strcmp(argv[i], "--material-root") == 0) {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "[play] Missing argument for --material-root\n");
                return 1;
            }
            root = argv[++i];
        } else if (std::strcmp(argv[i], "--audio-dev") == 0) {
            if (i + 1 >= argc) {
                std::fprintf(stderr, "[play] Missing argument for --audio-dev\n");
                return 1;
            }
            opts.audio_alsa_dev = argv[++i];
            opts.prefer_jack = (opts.audio_alsa_dev == "jack");
        } else if (std::strcmp(argv[i], "--no-video") == 0) opts.enable_video = false;
        else if (std::strcmp(argv[i], "--no-audio") == 0) opts.enable_audio = false;
        else if (std::strcmp(argv[i], "--no-motors") == 0) opts.enable_motors = false;
        else if (std::strcmp(argv[i], "--no-leds") == 0) opts.enable_leds = false;
        else if (std::strcmp(argv[i], "--fps") == 0) {
            double fps = 0.0;
            if (i + 1 >= argc || !parse_double_arg(argv[++i], fps) || fps < 0.0 || fps > 120.0) {
                std::fprintf(stderr, "[play] Invalid --fps (expected 0..120)\n");
                return 1;
            }
            opts.video_fps = fps;
        } else {
            std::fprintf(stderr, "[play] Unknown option: %s (refusing to run for safety)\n", argv[i]);
            return 1;
        }
    }

    // Resolve material target: supports material name, directory, or direct .mp4/.txt file path
    std::string mp4_path;
    std::string txt_path;
    std::string base;
    if (file_exists(target) && target.size() >= 4) {
        std::string ext = target.substr(target.size() - 4);
        std::string stem = target.substr(0, target.size() - 4);
        auto slash = stem.find_last_of('/');
        base = (slash == std::string::npos) ? stem : stem.substr(slash + 1);
        if (ext == ".mp4") {
            mp4_path = target;
            if (file_exists(stem + ".txt")) txt_path = stem + ".txt";
        } else if (ext == ".txt") {
            txt_path = target;
            if (file_exists(stem + ".mp4")) mp4_path = stem + ".mp4";
        }
    } else {
        std::string mat_dir = dir_exists(target) ? target : (root + "/" + target);
        while (mat_dir.size() > 1 && mat_dir.back() == '/') mat_dir.pop_back();
        auto slash = mat_dir.find_last_of('/');
        base = (slash == std::string::npos) ? mat_dir : mat_dir.substr(slash + 1);
        mp4_path = mat_dir + "/" + base + ".mp4";
        txt_path = mat_dir + "/" + base + ".txt";
        if (!file_exists(mp4_path)) mp4_path.clear();
        if (!file_exists(txt_path)) txt_path.clear();
    }

    if (mp4_path.empty() && txt_path.empty()) {
        std::fprintf(stderr, "[play] Could not find .mp4/.txt for target: %s\n", target.c_str());
        return 1;
    }
    std::printf("[play] Material: %s\n  mp4: %s\n  txt: %s\n",
                base.c_str(),
                mp4_path.empty() ? "<none>" : mp4_path.c_str(),
                txt_path.empty() ? "<none>" : txt_path.c_str());

    DisplayOutput disp;
    if (opts.enable_video && !mp4_path.empty()) {
        if (disp.init()) {
            std::printf("[play] Display initialized: %s\n", disp.backend_name().c_str());
        } else {
            std::fprintf(stderr, "[play] Warning: display init failed; disabling video.\n");
            opts.enable_video = false;
        }
    }

    Lpc54113Client mcu;
    if (opts.enable_motors && !txt_path.empty()) {
        if (mcu.start()) {
            std::printf("[play] LPC54113 SPI started (2 MHz, 14B chunks, 500ms heartbeat).\n");
            std::this_thread::sleep_for(std::chrono::milliseconds(60));
        } else {
            std::fprintf(stderr, "[play] Warning: SPI init failed; disabling motors.\n");
            opts.enable_motors = false;
        }
    }

    bool ok = play_material_synced(mp4_path, txt_path, &mcu, &disp, opts, g_stop);

    if (mcu.is_running()) {
        mcu.stop_wheels();
        mcu.flush_tx(200);
        mcu.stop();
    }
    disp.close();
    return ok ? 0 : 1;
}

} // namespace

int main(int argc, char** argv) {
    // Ignore SIGPIPE (avoid abrupt exit with wheels spinning) and stop cleanly on SIGINT/SIGTERM/SIGHUP
    std::signal(SIGPIPE, SIG_IGN);
    struct sigaction sa {};
    sigemptyset(&sa.sa_mask);
    sa.sa_handler = on_signal;
    sa.sa_flags = 0;
    sigaction(SIGINT, &sa, nullptr);
    sigaction(SIGTERM, &sa, nullptr);
    sigaction(SIGHUP, &sa, nullptr);

    if (argc < 2) {
        print_usage(argv[0]);
        return 1;
    }

    std::string cmd = argv[1];
    if (cmd == "--self-test" || cmd == "self-test") return run_self_test();
    if (cmd == "--bench-mp4" || cmd == "bench-mp4") return cmd_bench_mp4(argc, argv);
    if (cmd == "--check-hbmedia") {
        std::string detail;
        bool ok = verify_hbmedia_dlopen(detail);
        std::printf("[check-hbmedia] %s: %s\n", ok ? "PASS" : "FAIL", detail.c_str());
        return ok ? 0 : 1;
    }
    if (cmd == "--check-jack") {
        std::string detail;
        bool ok = verify_jack_dlopen(detail);
        std::printf("[check-jack] %s: %s\n", ok ? "PASS" : "FAIL", detail.c_str());
        return ok ? 0 : 1;
    }
    if (cmd == "sensors")        return cmd_sensors(argc, argv);
    if (cmd == "led")            return cmd_led(argc, argv);
    if (cmd == "led-demo")       return cmd_led_demo(argc, argv);
    if (cmd == "move")           return cmd_move(argc, argv);
    if (cmd == "th1520")         return cmd_th1520(argc, argv);
    if (cmd == "list-materials") return cmd_list_materials(argc, argv);
    if (cmd == "play")           return cmd_play(argc, argv);

    print_usage(argv[0]);
    return 1;
}
