#include "loona_hal/behavior_engine.hpp"
#include "loona_hal/hw_backend.hpp"
#include "loona_hal/ipc_server.hpp"
#include "loona_hal/material_db.hpp"
#include "loona_hal/robot_config.hpp"
#include "loona_hal/rotating_logger.hpp"
#include "loona_hal/manual_drive.hpp"
#include "loona_hal/mii_paths.hpp"
#include "loona_hal/spatial_motion.hpp"
#include "loona_hal/status_ui.hpp"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <chrono>
#include <climits>
#include <cmath>
#include <condition_variable>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <deque>
#include <fcntl.h>
#include <fstream>
#include <memory>
#include <mutex>
#include <sstream>
#include <string>
#include <sys/file.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <vector>

using namespace loona_hal;

namespace {

std::atomic<bool> g_quit{false};

void on_sig(int) {
    g_quit.store(true, std::memory_order_release);
}

int64_t steady_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
               std::chrono::steady_clock::now().time_since_epoch())
        .count();
}

// Monotonic clock that ALSO advances across Linux Suspend-to-RAM (CLOCK_BOOTTIME)
int64_t boottime_ms() {
#if defined(__linux__) && defined(CLOCK_BOOTTIME)
    struct timespec ts {};
    if (::clock_gettime(CLOCK_BOOTTIME, &ts) == 0) {
        return static_cast<int64_t>(ts.tv_sec) * 1000LL + static_cast<int64_t>(ts.tv_nsec / 1000000LL);
    }
#endif
    return steady_ms();
}

std::string encode_base64(const uint8_t* data, size_t len) {
    if (!data || len == 0) return {};
    static constexpr char kEnc[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    out.reserve(((len + 2U) / 3U) * 4U);
    size_t i = 0;
    while (i + 3U <= len) {
        const uint32_t v = (static_cast<uint32_t>(data[i]) << 16) |
                           (static_cast<uint32_t>(data[i + 1]) << 8) |
                           static_cast<uint32_t>(data[i + 2]);
        out.push_back(kEnc[(v >> 18) & 0x3FU]);
        out.push_back(kEnc[(v >> 12) & 0x3FU]);
        out.push_back(kEnc[(v >> 6) & 0x3FU]);
        out.push_back(kEnc[v & 0x3FU]);
        i += 3U;
    }
    if (i < len) {
        const uint32_t b0 = data[i];
        const uint32_t b1 = (i + 1U < len) ? data[i + 1U] : 0U;
        const uint32_t v = (b0 << 16) | (b1 << 8);
        out.push_back(kEnc[(v >> 18) & 0x3FU]);
        out.push_back(kEnc[(v >> 12) & 0x3FU]);
        out.push_back((i + 1U < len) ? kEnc[(v >> 6) & 0x3FU] : '=');
        out.push_back('=');
    }
    return out;
}

bool decode_base64(const std::string& in, std::vector<uint8_t>& out, size_t max_bytes = 4U * 1024U * 1024U) {
    out.clear();
    if (in.empty()) return true;
    static const int8_t kDec[256] = {
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,62,-1,-1,-1,63,
        52,53,54,55,56,57,58,59,60,61,-1,-1,-1,-2,-1,-1,
        -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9,10,11,12,13,14,
        15,16,17,18,19,20,21,22,23,24,25,-1,-1,-1,-1,-1,
        -1,26,27,28,29,30,31,32,33,34,35,36,37,38,39,40,
        41,42,43,44,45,46,47,48,49,50,51,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,
        -1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1,-1
    };
    out.reserve((in.size() * 3U) / 4U);
    uint32_t acc = 0;
    int bits = 0;
    for (unsigned char ch : in) {
        if (ch == ' ' || ch == '\t' || ch == '\r' || ch == '\n') continue;
        if (ch == '=') break;
        const int8_t v = kDec[ch];
        if (v < 0) return false;
        acc = (acc << 6) | static_cast<uint32_t>(v);
        bits += 6;
        if (bits >= 8) {
            bits -= 8;
            if (out.size() >= max_bytes) return false;
            out.push_back(static_cast<uint8_t>((acc >> bits) & 0xFFU));
        }
    }
    return true;
}

bool is_safe_tmp_output_path(const std::string& p) {
    if (p.empty() || p.find("..") != std::string::npos) return false;
    if (p.compare(0, 5, "/tmp/") == 0 || p.compare(0, 9, "/dev/shm/") == 0) return true;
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

bool write_wav_s16_mono_atomic(const std::string& path,
                               const std::vector<int16_t>& pcm,
                               uint32_t sample_rate) {
    if (!is_safe_tmp_output_path(path)) return false;
    const size_t slash = path.find_last_of('/');
    if (slash == std::string::npos || slash == 0) return false;
    const std::string dir = path.substr(0, slash);
    char dir_real[PATH_MAX];
    if (!::realpath(dir.c_str(), dir_real)) return false;
    const std::string dir_canon = std::string(dir_real) + "/";
    if (!is_safe_tmp_output_path(dir_canon)) return false;
    const std::string base = path.substr(slash + 1);
    if (base.empty() || base.find('/') != std::string::npos) return false;
    static std::atomic<uint64_t> s_tmp_seq{0};
    const std::string dst = dir_canon + base;
    const std::string tmp = dst + ".tmp." + std::to_string(::getpid()) + "." +
                            std::to_string(s_tmp_seq.fetch_add(1, std::memory_order_relaxed) + 1);

    int flags = O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC;
#ifdef O_NOFOLLOW
    flags |= O_NOFOLLOW;
#endif
    int fd = ::open(tmp.c_str(), flags, 0660);
    if (fd < 0) {
        LOONA_LOGW("hald.vad", "write_wav open(%s) failed errno=%d", tmp.c_str(), errno);
        return false;
    }

    const uint32_t data_bytes = static_cast<uint32_t>(pcm.size() * 2U);
    const uint32_t riff_size = 36U + data_bytes;
    const uint32_t byte_rate = sample_rate * 2U;
    uint8_t hdr[44]{};
    std::memcpy(hdr + 0, "RIFF", 4);
    hdr[4] = static_cast<uint8_t>(riff_size & 0xFFU);
    hdr[5] = static_cast<uint8_t>((riff_size >> 8) & 0xFFU);
    hdr[6] = static_cast<uint8_t>((riff_size >> 16) & 0xFFU);
    hdr[7] = static_cast<uint8_t>((riff_size >> 24) & 0xFFU);
    std::memcpy(hdr + 8, "WAVEfmt ", 8);
    hdr[16] = 16; // PCM fmt chunk size
    hdr[20] = 1;  // PCM format
    hdr[22] = 1;  // mono
    hdr[24] = static_cast<uint8_t>(sample_rate & 0xFFU);
    hdr[25] = static_cast<uint8_t>((sample_rate >> 8) & 0xFFU);
    hdr[26] = static_cast<uint8_t>((sample_rate >> 16) & 0xFFU);
    hdr[27] = static_cast<uint8_t>((sample_rate >> 24) & 0xFFU);
    hdr[28] = static_cast<uint8_t>(byte_rate & 0xFFU);
    hdr[29] = static_cast<uint8_t>((byte_rate >> 8) & 0xFFU);
    hdr[30] = static_cast<uint8_t>((byte_rate >> 16) & 0xFFU);
    hdr[31] = static_cast<uint8_t>((byte_rate >> 24) & 0xFFU);
    hdr[32] = 2;  // block align
    hdr[34] = 16; // bits per sample
    std::memcpy(hdr + 36, "data", 4);
    hdr[40] = static_cast<uint8_t>(data_bytes & 0xFFU);
    hdr[41] = static_cast<uint8_t>((data_bytes >> 8) & 0xFFU);
    hdr[42] = static_cast<uint8_t>((data_bytes >> 16) & 0xFFU);
    hdr[43] = static_cast<uint8_t>((data_bytes >> 24) & 0xFFU);

    auto write_all = [&](const uint8_t* p, size_t n) -> bool {
        size_t off = 0;
        while (off < n) {
            ssize_t w = ::write(fd, p + off, n - off);
            if (w <= 0) {
                if (w < 0 && errno == EINTR) continue;
                return false;
            }
            off += static_cast<size_t>(w);
        }
        return true;
    };

    bool ok = write_all(hdr, sizeof(hdr));
    if (ok && !pcm.empty()) {
        ok = write_all(reinterpret_cast<const uint8_t*>(pcm.data()), data_bytes);
    }
    if (::close(fd) != 0) ok = false;
    if (!ok) {
        LOONA_LOGW("hald.vad", "write_wav failed writing %s errno=%d", tmp.c_str(), errno);
        ::unlink(tmp.c_str());
        return false;
    }
    if (::rename(tmp.c_str(), dst.c_str()) != 0) {
        LOONA_LOGW("hald.vad", "write_wav rename(%s -> %s) failed errno=%d", tmp.c_str(), dst.c_str(), errno);
        ::unlink(tmp.c_str());
        return false;
    }
    return true;
}

bool is_observable_sensor_event(int32_t code) {
    switch (code) {
        case EventCode::TOUCH:
        case EventCode::STOP_TOUCH:
        case EventCode::PAT_HEAD:
        case EventCode::STOP_PAT_HEAD:
        case EventCode::PICK_UP:
        case EventCode::RIGHT_POSE:
        case EventCode::FALL:
        case EventCode::PUSH_BODY:
        case EventCode::BREAK_LEFT_EAR:
        case EventCode::BREAK_RIGHT_EAR:
        case EventCode::SUCCESSFUL_GIVE_FIVE:
        case EventCode::LOW_BATTERY_20:
        case EventCode::LINE_CHARGE:
        case EventCode::BASE_CHARGE:
        case EventCode::END_LINE:
        case EventCode::HIGH_BATTERY_50:
        case EventCode::MINI_OBSTACLE:
        case EventCode::SUDDEN_OBSTACLE:
        case EventCode::EDGE_CLIFF:
        case EventCode::STUCK:
        case EventCode::VC_AROUSAL:
        // Vision / Face / Gesture perception events (from loona-perceptiond / material.db)
        case 30000: case 30001: case 30002: case 30003: case 30004: case 30005:
        // All 11 hand gesture codes (alg_registry.cpp: fist, heart, thumbs_up, rock, left, right,
        // thumbs_down, shush, wave_palm, clap, finger_gun) for native music/autonomous gesture control
        case 30010: case 30011: case 30013: case 30014: case 30015: case 30016:
        case 30019: case 30031: case 30032: case 30035: case 30143:
        case 31001: case 31002: case 31003: case 31004: case 31005: case 31006:
        case 32001: case 32005: case 33005: case 34005: case 35005: case 36005:
            return true;
        default:
            return false;
    }
}

// Detached double-fork execv without shell/PATH injection or hanging on PowerOFF's infinite loop
bool spawn_detached_exec(const char* path, char* const argv[]) {
    // Query sysconf BEFORE fork() so child executes strictly async-signal-safe syscalls
    long max_fd = ::sysconf(_SC_OPEN_MAX);
    if (max_fd < 64) max_fd = 1024;
    else if (max_fd > 4096) max_fd = 4096;
    const int close_limit = static_cast<int>(max_fd);

    pid_t p1 = ::fork();
    if (p1 < 0) return false;
    if (p1 == 0) {
        (void)::setsid();
        pid_t p2 = ::fork();
        if (p2 < 0) ::_exit(127);
        if (p2 > 0) ::_exit(0);
#ifdef SIGPIPE
        ::signal(SIGPIPE, SIG_DFL);
#endif
        int devnull = ::open("/dev/null", O_RDWR);
        if (devnull >= 0) {
            (void)::dup2(devnull, STDIN_FILENO);
            (void)::dup2(devnull, STDOUT_FILENO);
            (void)::dup2(devnull, STDERR_FILENO);
            if (devnull > STDERR_FILENO) ::close(devnull);
        }
        for (int fd = 3; fd < close_limit; ++fd) {
            ::close(fd);
        }
        ::execv(path, argv);
        ::_exit(127);
    }
    int st = 0;
    while (::waitpid(p1, &st, 0) < 0 && errno == EINTR) {}
    return true;
}

// Extract a top-level nested JSON object value (e.g. "config": {...}) safely skipping strings
bool extract_nested_json_object(const std::string& json, const char* key, std::string& out) {
    const std::string needle = std::string("\"") + key + "\"";
    const size_t n = json.size();
    size_t i = 0;
    int depth = 0;
    while (i < n) {
        const char c = json[i];
        if (c == '{' || c == '[') { ++depth; ++i; continue; }
        if (c == '}' || c == ']') { if (depth > 0) --depth; ++i; continue; }
        if (c != '"') { ++i; continue; }
        const size_t s = i;
        ++i;
        while (i < n) {
            if (json[i] == '\\') { i += 2; continue; }
            if (json[i] == '"') { ++i; break; }
            ++i;
        }
        if (depth == 1 && (i - s) == needle.size() && json.compare(s, needle.size(), needle) == 0) {
            size_t p = i;
            while (p < n && (json[p] == ' ' || json[p] == '\t' || json[p] == '\r' || json[p] == '\n')) ++p;
            if (p < n && json[p] == ':') {
                ++p;
                while (p < n && (json[p] == ' ' || json[p] == '\t' || json[p] == '\r' || json[p] == '\n')) ++p;
                if (p < n && json[p] == '{') {
                    const size_t b = p;
                    int bd = 0;
                    bool in_s = false;
                    for (; p < n; ++p) {
                        const char ch = json[p];
                        if (in_s) {
                            if (ch == '\\') { ++p; continue; }
                            if (ch == '"') in_s = false;
                            continue;
                        }
                        if (ch == '"') { in_s = true; continue; }
                        if (ch == '{') ++bd;
                        else if (ch == '}') {
                            if (--bd == 0) {
                                out = json.substr(b, p - b + 1);
                                return true;
                            }
                        }
                    }
                }
            }
        }
    }
    return false;
}

// Extract a top-level nested JSON array value (e.g. "phrases": [...]) safely skipping strings
bool extract_nested_json_array(const std::string& json, const char* key, std::string& out) {
    const std::string needle = std::string("\"") + key + "\"";
    const size_t n = json.size();
    size_t i = 0;
    int depth = 0;
    while (i < n) {
        const char c = json[i];
        if (c == '{' || c == '[') { ++depth; ++i; continue; }
        if (c == '}' || c == ']') { if (depth > 0) --depth; ++i; continue; }
        if (c != '"') { ++i; continue; }
        const size_t s = i;
        ++i;
        while (i < n) {
            if (json[i] == '\\') { i += 2; continue; }
            if (json[i] == '"') { ++i; break; }
            ++i;
        }
        if (depth == 1 && (i - s) == needle.size() && json.compare(s, needle.size(), needle) == 0) {
            size_t p = i;
            while (p < n && (json[p] == ' ' || json[p] == '\t' || json[p] == '\r' || json[p] == '\n')) ++p;
            if (p < n && json[p] == ':') {
                ++p;
                while (p < n && (json[p] == ' ' || json[p] == '\t' || json[p] == '\r' || json[p] == '\n')) ++p;
                if (p < n && json[p] == '[') {
                    const size_t b = p;
                    int bd = 0;
                    bool in_s = false;
                    for (; p < n; ++p) {
                        const char ch = json[p];
                        if (in_s) {
                            if (ch == '\\') { ++p; continue; }
                            if (ch == '"') in_s = false;
                            continue;
                        }
                        if (ch == '"') { in_s = true; continue; }
                        if (ch == '[') ++bd;
                        else if (ch == ']') {
                            if (--bd == 0) {
                                out = json.substr(b, p - b + 1);
                                return true;
                            }
                        }
                    }
                }
            }
        }
    }
    return false;
}

// Split a JSON array of objects `[{...},{...}]` into top-level object substrings
bool extract_json_array_objects(const std::string& arr_json, std::vector<std::string>& out_objs) {
    out_objs.clear();
    const size_t n = arr_json.size();
    if (n < 2 || arr_json.front() != '[' || arr_json.back() != ']') return false;
    size_t i = 1;
    while (i + 1 < n) {
        while (i + 1 < n && (arr_json[i] == ' ' || arr_json[i] == '\t' ||
                             arr_json[i] == '\r' || arr_json[i] == '\n' || arr_json[i] == ',')) {
            ++i;
        }
        if (i + 1 >= n) break;
        if (arr_json[i] != '{') return false;
        const size_t start = i;
        int bd = 0;
        bool in_s = false;
        bool closed = false;
        for (; i + 1 < n; ++i) {
            const char ch = arr_json[i];
            if (in_s) {
                if (ch == '\\') { ++i; continue; }
                if (ch == '"') in_s = false;
                continue;
            }
            if (ch == '"') { in_s = true; continue; }
            if (ch == '{') ++bd;
            else if (ch == '}') {
                if (--bd == 0) {
                    out_objs.push_back(arr_json.substr(start, i - start + 1));
                    ++i;
                    closed = true;
                    break;
                }
            }
        }
        if (!closed) return false;
    }
    return true;
}

// Normalize & validate TH1520 ARPAbet phoneme string (rejects empty, delimiters, control/non-ASCII)
bool is_valid_th1520_phoneme(const std::string& tok) {
    // Exact 39 CMU ARPABET phoneme inventory verified in stock 1.1.26.MII.th1520 (sorted).
    static constexpr const char* kValid[39] = {
        "aa", "ae", "ah", "ao", "aw", "ay", "b", "ch", "d", "dh",
        "eh", "er", "ey", "f", "g", "hh", "ih", "iy", "jh", "k",
        "l", "m", "n", "ng", "ow", "oy", "p", "r", "s", "sh",
        "t", "th", "uh", "uw", "v", "w", "y", "z", "zh",
    };
    size_t lo = 0U, hi = 39U;
    while (lo < hi) {
        const size_t mid = lo + (hi - lo) / 2U;
        const int cmp = tok.compare(kValid[mid]);
        if (cmp == 0) return true;
        if (cmp < 0) hi = mid;
        else lo = mid + 1U;
    }
    return false;
}

bool sanitize_wake_phonemes(const std::string& raw, std::string& out) {
    out.clear();
    std::string tok;
    size_t tok_count = 0U;
    const auto flush_tok = [&]() -> bool {
        if (tok.empty()) return true;
        if (!is_valid_th1520_phoneme(tok)) return false;
        if (tok_count >= 24U) return false;
        if (!out.empty()) out.push_back(' ');
        out += tok;
        ++tok_count;
        tok.clear();
        return true;
    };
    for (unsigned char c : raw) {
        if (c == ' ' || c == '\t' || c == '\r' || c == '\n') {
            if (!flush_tok()) {
                out.clear();
                return false;
            }
            continue;
        }
        if (c >= 'A' && c <= 'Z') c = static_cast<unsigned char>(c - 'A' + 'a');
        if (c < 'a' || c > 'z') {
            out.clear();
            return false;
        }
        tok.push_back(static_cast<char>(c));
    }
    if (!flush_tok() || tok_count < 3U || out.size() > 128U) {
        out.clear();
        return false;
    }
    return true;
}

const char* spatial_preempt_reason_for_event(int32_t code, bool& is_cliff_out) {
    is_cliff_out = false;
    switch (code) {
        case EventCode::EDGE_CLIFF:        is_cliff_out = true; return "edge_cliff";
        case EventCode::PICK_UP:           return "pick_up";
        case EventCode::FALL:              return "fall";
        case EventCode::TOUCH:             return "touch";
        case EventCode::PAT_HEAD:          return "pat_head";
        case EventCode::LINE_CHARGE:       return "line_charge";
        case EventCode::BASE_CHARGE:       return "base_charge";
        case EventCode::LOW_BATTERY_20:    return "low_battery";
        case EventCode::KEY_POWER_TRIGGER: return "power_key";
        default: return nullptr;
    }
}

std::string algs_to_json(const std::vector<AlgSpec>& algs) {
    std::ostringstream os;
    os << "[";
    for (size_t i = 0; i < algs.size(); ++i) {
        if (i > 0) os << ",";
        os << "{\"alg_id\":" << algs[i].alg_id << ",\"attr\":" << algs[i].attr_id << "}";
    }
    os << "]";
    return os.str();
}

std::string snapshot_to_json(const BehaviorSnapshot& b,
                             const HardwareSensorState& hw,
                             int64_t uptime_ms,
                             int64_t id,
                             const std::string& face_theme_json = "",
                             bool spatial_active = false,
                             bool stay = false,
                             bool low_power_mode = false) {
    std::ostringstream os;
    os << "{\"id\":" << id << ",\"ok\":true,\"uptime_ms\":" << uptime_ms
       << ",\"mock\":" << (hw.is_mock ? "true" : "false")
       << ",\"mode_id\":" << b.mode_id
       << ",\"last_mode_id\":" << b.last_mode_id
       << ",\"state_id\":" << b.state_id
       << ",\"state_type\":" << b.state_type
       << ",\"rsp_id\":" << b.rsp_id
       << ",\"rsp_name\":\"" << json_mini::escape(b.rsp_name) << "\""
       << ",\"target_behavior\":" << b.target_behavior
       << ",\"wake_up_threshold\":" << b.wake_up_threshold
       << ",\"is_mp4\":" << (b.is_mp4 ? "true" : "false")
       << ",\"is_txt\":" << (b.is_txt ? "true" : "false")
       << ",\"is_adjust_waist\":" << b.is_adjust_waist
       << ",\"active_algs\":" << algs_to_json(b.active_algs)
       << ",\"events_handled\":" << b.events_handled
       << ",\"events_dropped\":" << b.events_dropped
       << ",\"transitions\":" << b.transitions
       << ",\"battery_pct\":" << hw.battery_calibrated_pct
       << ",\"charge_type\":" << hw.charge_type
       << ",\"lcd_brightness\":" << hw.lcd_brightness
       << ",\"touch_gpio\":" << hw.touch_gpio
       << ",\"posture\":" << hw.posture_raw
       << ",\"pick_fall_enabled\":" << (hw.pick_fall_enabled ? "true" : "false")
       << ",\"waist_l\":" << hw.motors.waist_left_angle
       << ",\"waist_r\":" << hw.motors.waist_right_angle
       << ",\"wheel_l\":" << hw.motors.wheel_left_speed
       << ",\"wheel_r\":" << hw.motors.wheel_right_speed
       << ",\"wheel_l_locked\":" << (hw.wheel_left_locked ? "true" : "false")
       << ",\"wheel_r_locked\":" << (hw.wheel_right_locked ? "true" : "false")
       << ",\"imu_yaw\":" << hw.imu_yaw
       << ",\"vivideyes_frames\":" << hw.vivideyes_frames
       << ",\"playback_count\":" << hw.playback_count
       << ",\"th1520_fullspeed\":" << (hw.th1520_fullspeed ? "true" : "false")
       << ",\"th1520_version\":\"" << json_mini::escape(hw.th1520_version) << "\""
       << ",\"th1520_kws_phrases\":" << hw.th1520_kws_phrases
       << ",\"spatial_active\":" << (spatial_active ? "true" : "false")
       << ",\"stay\":" << (stay ? "true" : "false")
       << ",\"low_power_mode\":" << (low_power_mode ? "true" : "false");
    if (!face_theme_json.empty()) {
        os << ",\"face_theme\":" << face_theme_json;
    }
    os << "}";
    return os.str();
}

void print_usage(const char* argv0) {
    std::printf(
        "loona-hald - Clean-room Zero-Cloud Loona HAL + BehaviorEngine Daemon\n"
        "Usage: %s [options]\n"
        "  --mock-hw                Use realistic in-process hardware simulator (offline testing)\n"
        "  --socket <path>          Unix domain socket path (default /tmp/loona_hald.sock)\n"
        "  --db <material.db>       Path to material.db\n"
        "  --materials <dir>        Root directory containing material folders\n"
        "  --acts <dir>             Our own performances (acts.tsv + folders like the material ones)\n"
        "  --behavior <0|1|2>       Personality: 0=quiet, 1=chatty, 2=affectionate (default 0)\n"
        "  --version-flag <0|1>     1 adds +10 astronaut rsp_type shift (default 0)\n"
        "  --start-mode <id>        Initial controller mode (default 1 = Ground)\n"
        "  --playback-scale <f>     Mock playback time scale (default 0.02)\n"
        "  --no-display             Disable display output on real hardware\n"
        "  --no-audio               Disable JACK/ALSA audio output on real hardware\n"
        "  --no-th1520              Disable TH1520 UART on real hardware\n"
        "  --settings-ini <path>    Path to settings.ini (default /userdata/configs/settings.ini)\n"
        "  --config-dir <dir>       Path to MII config dir (default /userdata/MII/config)\n"
        "  --log-dir <dir>          Directory for 2-day rotating hald.log (empty disables file log)\n"
        "  --enable-sys-power       Execute real /usr/bin/PowerOFF & 'reboot charge' on real HW\n"
        "  --enable-deep-sleep      Execute real kernel Suspend-to-RAM (rtcwake -s 120 -m mem) in Mode 16000\n"
        "  --perc-socket <path>     Perception daemon UDS for suspend coordination (default /tmp/loona_perceptiond.sock)\n"
        "  --seed <u32>             Deterministic RNG seed (0 = random_device)\n"
        "  --help                   Show this help\n",
        argv0);
}

} // namespace

int main(int argc, char** argv) {
    bool mock_hw = false;
    std::string sock_path = "/tmp/loona_hald.sock";
    std::string mat_root = detect_mii_material_dir();
    std::string db_path = mat_root + "/material.db";
    const char* home = std::getenv("LOONA_HOME");
    std::string acts_dir = std::string(home && *home ? home : "/userdata/loona_hal") + "/app/loona_core/data/acts";
    int behavior = 0;
    int version_flag = 0;
    bool cli_config_dir = false;
    bool cli_behavior = false;
    bool cli_vflag = false;
    bool enable_sys_power = false;
    bool enable_deep_sleep = false;
    bool enable_charge_deep_sleep = true;
    int charge_sleep_delay_sec = 35; // idle delay in CHARGE_FG before Suspend-to-RAM (after boot/SSH/WebApp quiet)
    double kws_threshold_cap = -1.0; // <0 => auto (0.76 real HW or persisted kws_threshold.json, 0.0 mock stock)
    std::string perc_sock_path = "/tmp/loona_perceptiond.sock";
    std::string settings_ini_path = kDefaultSettingsIniPath;
    std::string config_dir = kDefaultMiiConfigDir;
    std::string log_dir;
    bool cli_log_dir = false;
    uint32_t start_mode = ModeId::GROUND;
    double playback_scale = 0.02;
    uint32_t rng_seed = 0;
    RealHwConfig real_cfg;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--mock-hw") mock_hw = true;
        else if (a == "--socket" && i + 1 < argc) sock_path = argv[++i];
        else if (a == "--db" && i + 1 < argc) db_path = argv[++i];
        else if (a == "--materials" && i + 1 < argc) mat_root = argv[++i];
        else if (a == "--acts" && i + 1 < argc) acts_dir = argv[++i];
        else if (a == "--behavior" && i + 1 < argc) { behavior = std::atoi(argv[++i]); cli_behavior = true; }
        else if (a == "--version-flag" && i + 1 < argc) { version_flag = std::atoi(argv[++i]); cli_vflag = true; }
        else if (a == "--settings-ini" && i + 1 < argc) settings_ini_path = argv[++i];
        else if (a == "--config-dir" && i + 1 < argc) { config_dir = argv[++i]; cli_config_dir = true; }
        else if (a == "--log-dir" && i + 1 < argc) { log_dir = argv[++i]; cli_log_dir = true; }
        else if (a == "--enable-sys-power") enable_sys_power = true;
        else if (a == "--enable-deep-sleep") enable_deep_sleep = true;
        else if (a == "--no-charge-deep-sleep") enable_charge_deep_sleep = false;
        else if (a == "--charge-sleep-delay-sec" && i + 1 < argc) {
            charge_sleep_delay_sec = std::max(0, std::min(3600, std::atoi(argv[++i])));
        }
        else if (a == "--kws-threshold-cap" && i + 1 < argc) {
            double v = std::atof(argv[++i]);
            if (std::isfinite(v)) kws_threshold_cap = (v <= 0.0) ? 0.0 : std::max(0.60, std::min(0.95, v));
        }
        else if (a == "--perc-socket" && i + 1 < argc) perc_sock_path = argv[++i];
        else if (a == "--start-mode" && i + 1 < argc) start_mode = static_cast<uint32_t>(std::strtoul(argv[++i], nullptr, 10));
        else if (a == "--playback-scale" && i + 1 < argc) {
            double ps = std::atof(argv[++i]);
            if (std::isfinite(ps)) {
                playback_scale = std::max(0.0, std::min(100.0, ps));
            }
        }
        else if (a == "--seed" && i + 1 < argc) rng_seed = static_cast<uint32_t>(std::strtoul(argv[++i], nullptr, 10));
        else if (a == "--no-display") real_cfg.enable_display = false;
        else if (a == "--no-audio") real_cfg.enable_audio = false;
        else if (a == "--no-th1520") real_cfg.enable_th1520 = false;
        else if (a == "--help" || a == "-h") {
            print_usage(argv[0]);
            return 0;
        } else {
            std::fprintf(stderr, "[hald] Unknown argument: %s\n", a.c_str());
            return 2;
        }
    }

    // Initialize unified 2-day rotating structured logger (disabled in --mock-hw unless --log-dir passed)
    {
        RotatingLogConfig lcfg;
        lcfg.dir = cli_log_dir ? log_dir : (mock_hw ? std::string() : default_log_dir());
        lcfg.file_prefix = "hald.log";
        lcfg.max_file_bytes = 2U * 1024U * 1024U;
        lcfg.max_backup_files = 6U;
        lcfg.max_age_seconds = 48LL * 3600LL;
        lcfg.min_level = LogLevel::Info;
        lcfg.mirror_stderr = !mock_hw || cli_log_dir;
        RotatingLogger::instance().init(lcfg);
    }

    // Load persistent robot configuration on real hardware (or explicit config path):
    // settings.ini (brightness/volume), low_battery_cfg, behavior_settings_cfg, version_flag
    RobotSettings robot_settings;
    if (!mock_hw) {
        if (!load_settings_ini(settings_ini_path, robot_settings)) {
            load_settings_ini(kFactorySettingsIniPath, robot_settings);
        }
        int cfg_b = behavior, cfg_vf = version_flag;
        if (load_personality_cfg(config_dir, cfg_b, cfg_vf)) {
            if (!cli_behavior) behavior = cfg_b;
            if (!cli_vflag) version_flag = cfg_vf;
        }
    }
    std::mutex cfg_mtx;
    std::mutex disk_save_mtx;
    bool display_powered = true; // guarded by cfg_mtx alongside robot_settings
    std::atomic<bool> last_dock_charged{false};
    std::atomic<bool> deep_sleep_enabled{enable_deep_sleep};
    std::atomic<bool> charge_deep_sleep_enabled{enable_charge_deep_sleep};

    // Ports whose active remote TCP sessions defer CHARGE_FG Suspend-to-RAM and hold Wi-Fi wake open
    std::vector<uint16_t> wake_guard_ports = {2222, 22, 8095, 8443};
    auto add_env_port = [&](const char* env_name) {
        const char* ev = std::getenv(env_name);
        if (!ev || !*ev) return;
        const int p = std::atoi(ev);
        if (p > 0 && p <= 65535) {
            const uint16_t up = static_cast<uint16_t>(p);
            if (std::find(wake_guard_ports.begin(), wake_guard_ports.end(), up) == wake_guard_ports.end()) {
                wake_guard_ports.push_back(up);
            }
        }
    };
    add_env_port("WEB_PORT");
    add_env_port("WEB_HTTPS_PORT");

    std::signal(SIGINT, on_sig);
    std::signal(SIGTERM, on_sig);
#ifdef SIGPIPE
    std::signal(SIGPIPE, SIG_IGN);
#endif

    // 1. Preload material.db ONCE into RAM (O(1) sub-microsecond lookups)
    MaterialDb db;
    std::string db_err;
    if (!db.load(db_path, db_err)) {
        std::fprintf(stderr, "[hald] FATAL: %s\n", db_err.c_str());
        return 1;
    }
    const size_t extra_acts = db.load_extra_acts(acts_dir + "/acts.tsv");
    std::printf("[hald] %zu performances of our own from %s\n", extra_acts, acts_dir.c_str());
    const auto& st = db.stats();
    std::printf("[hald] Preloaded material.db in %.2f ms (modes=%zu states=%zu rsps=%zu "
                "rsp_state=%zu rsp_mode=%zu rsp_rsp=%zu algs=%zu)\n",
                st.load_ms, st.modes, st.states, st.rsps,
                st.rsp_state_edges, st.rsp_mode_edges, st.rsp_rsp_edges, st.algorithms);
    std::fflush(stdout);

    // 2. Construct Hardware Backend (Real or Mock)
    std::unique_ptr<IHardwareBackend> hw;
    if (mock_hw) {
        hw.reset(new MockHardwareBackend(playback_scale));
    } else {
        hw.reset(new RealHardwareBackend(real_cfg));
    }
    const std::string face_theme_path = config_dir + "/face_theme.json";
    if (hw->face_theme().load_json_file(face_theme_path)) {
        LOONA_LOGI("hald.theme", "Loaded persisted face theme from %s: %s",
                   face_theme_path.c_str(), hw->face_theme().status_to_json().c_str());
    }
    const std::string audio_boost_path = config_dir + "/audio_boost.json";
    {
        std::ifstream ab_ifs(audio_boost_path);
        if (ab_ifs.is_open()) {
            std::string ab_txt((std::istreambuf_iterator<char>(ab_ifs)), std::istreambuf_iterator<char>());
            double ab_val = 1.6;
            if (json_mini::get_double(ab_txt, "audio_boost", ab_val)) {
                hw->set_audio_boost(static_cast<float>(ab_val));
                LOONA_LOGI("hald.audio", "Loaded persisted audio_boost=%.2fx from %s",
                           static_cast<double>(hw->get_audio_boost()), audio_boost_path.c_str());
            }
        }
    }
    const std::string kws_threshold_path = config_dir + "/kws_threshold.json";
    if (kws_threshold_cap < 0.0 && (!mock_hw || cli_config_dir)) {
        std::ifstream kt_ifs(kws_threshold_path);
        if (kt_ifs.is_open()) {
            std::string kt_txt((std::istreambuf_iterator<char>(kt_ifs)), std::istreambuf_iterator<char>());
            double kt_val = 0.0;
            if (json_mini::get_double(kt_txt, "kws_threshold", kt_val) && std::isfinite(kt_val)) {
                kws_threshold_cap = (kt_val <= 0.0) ? 0.0 : std::max(0.60, std::min(0.95, kt_val));
                LOONA_LOGI("hald.kws", "Loaded persisted kws_threshold=%.3f from %s",
                           kws_threshold_cap, kws_threshold_path.c_str());
            }
        }
    }
    struct OwnAudioKws { double floor = 0.0; int level = 0; };
    auto compute_own_audio_kws_floor = [&](int64_t now_ms, double rsp_t, double base_cap) -> OwnAudioKws {
        // Measured speaker-to-TH1520 KWS latency is ~150..550 ms. Hold for 600 ms (anim) / 700 ms (TTS)
        // and separate moderate animation audio from genuinely loud squeak bursts (peak>=0.72, rms>=0.24)
        // so normal clips (e.g. gameball/water/stare) don't slam a 0.968 wall on human Romanian wake words.
        constexpr int64_t kAnimAudioHoldMs = 600;
        constexpr int64_t kTtsAudioHoldMs  = 700;
        const int64_t anim_ms      = hw->last_anim_audio_ms();
        const int64_t anim_loud_ms = hw->last_anim_loud_ms();
        const bool recent_anim      = (anim_ms > 0 && now_ms >= anim_ms && (now_ms - anim_ms) <= kAnimAudioHoldMs);
        const bool recent_anim_loud = (anim_loud_ms > 0 && now_ms >= anim_loud_ms && (now_ms - anim_loud_ms) <= kAnimAudioHoldMs);
        const int64_t tts_ms = hw->last_tts_audio_ms();
        const bool recent_tts = hw->is_tts_playing() ||
                                (tts_ms > 0 && now_ms >= tts_ms && (now_ms - tts_ms) <= kTtsAudioHoldMs);
        const double eff_cap = (base_cap > 0.0) ? base_cap : rsp_t;
        const double boost   = static_cast<double>(hw->get_audio_boost());
        const double extra   = std::max(0.0, boost - 1.0);
        if (recent_anim_loud) {
            if (rsp_t <= 0.855) {
                return {std::min(0.88, 0.82 + 0.04 * extra), 2};
            }
            return {std::min(0.93, 0.88 + 0.05 * extra), 2};
        }
        if (recent_tts) {
            return {0.88, 1};
        }
        if (recent_anim) {
            if (rsp_t <= 0.855) {
                return {std::min(0.84, std::max(0.79, eff_cap + 0.03)), 1};
            }
            return {std::min(0.86, std::max(0.81, eff_cap + 0.05)), 1};
        }
        return {0.0, 0};
    };
    std::atomic<bool> theme_music_playing{false};
    std::atomic<bool> theme_live_active{false};
    // "Stay": no roaming and no tricks of her own until somebody lets her go (see stay_tick)
    std::atomic<bool> stay_put{false};

    // 3. Construct BehaviorEngine + IPC Server + Deadlock-Free Async Event Queue
    //    Play threads and hardware sensor threads NEVER lock eng_mtx directly — they enqueue
    //    lightweight events in ~50 ns and wake the main loop, eliminating join/lock AB-BA deadlocks.
    BehaviorEngine engine(db, rng_seed);
    engine.set_personality(behavior, version_flag);
    IpcServer ipc;
    std::mutex eng_mtx;
    std::atomic<bool> tof_sleeping{false};
    std::atomic<bool> camera_sleeping{false};
    const int64_t boot_ms = steady_ms();

    struct QueuedEvent {
        enum class Kind { Hw, TxtEof, Mp4Eof };
        Kind kind = Kind::Hw;
        HaldEvent hw_ev;
        uint64_t finished_rsp_id = 0;

        bool is_critical() const {
            if (kind == Kind::TxtEof || kind == Kind::Mp4Eof) return true;
            const int32_t c = hw_ev.code;
            if (hw_ev.is_inner) {
                return c == EventCode::INNER_POWERKEY_DOWN || c == EventCode::INNER_POWERKEY_3S ||
                       c == EventCode::INNER_POWERKEY_7S || c == EventCode::INNER_LOW_BATT_OFF ||
                       c == EventCode::INNER_REBOOT_CHARGE || c == EventCode::INNER_IMU_HW_ERROR ||
                       c == EventCode::INNER_BATTERY_CHANGED;
            }
            return c == EventCode::KEY_POWER_TRIGGER || c == EventCode::LINE_CHARGE ||
                   c == EventCode::BASE_CHARGE || c == EventCode::END_LINE ||
                   c == EventCode::RESTORE_FACTORY ||
                   c == EventCode::FALL || c == EventCode::PICK_UP || c == EventCode::RIGHT_POSE;
        }
    };
    std::mutex q_mtx;
    std::condition_variable q_cv;
    std::deque<QueuedEvent> ev_queue;
    std::atomic<uint64_t> dropped_queue_events{0};

    auto push_queued = [&](QueuedEvent qe) {
        {
            std::lock_guard<std::mutex> lk(q_mtx);
            constexpr size_t kSoftCap = 1024;
            constexpr size_t kHardCap = 2048;
            if (ev_queue.size() >= kSoftCap) {
                // Priority-preserving eviction: never drop powerkey/charger/EOF before non-critical events!
                bool evicted = false;
                for (auto it = ev_queue.begin(); it != ev_queue.end(); ++it) {
                    if (!it->is_critical()) {
                        ev_queue.erase(it);
                        evicted = true;
                        dropped_queue_events.fetch_add(1, std::memory_order_relaxed);
                        break;
                    }
                }
                if (!evicted) {
                    if (!qe.is_critical()) {
                        dropped_queue_events.fetch_add(1, std::memory_order_relaxed);
                        return;
                    }
                    // Hard cap against critical-event storms (e.g. battery spam while blocked)
                    if (ev_queue.size() >= kHardCap) {
                        bool dropped_batt = false;
                        for (auto it = ev_queue.begin(); it != ev_queue.end(); ++it) {
                            if (it->kind == QueuedEvent::Kind::Hw && it->hw_ev.is_inner &&
                                it->hw_ev.code == EventCode::INNER_BATTERY_CHANGED) {
                                ev_queue.erase(it);
                                dropped_batt = true;
                                break;
                            }
                        }
                        if (!dropped_batt && !ev_queue.empty()) {
                            ev_queue.pop_front();
                        }
                        dropped_queue_events.fetch_add(1, std::memory_order_relaxed);
                    }
                }
            }
            ev_queue.push_back(std::move(qe));
        }
        q_cv.notify_one();
    };

    // Lightweight cancellable SendOs timeline scheduler (exact SendOs::send_os / stop parity)
    class OsScheduler {
    public:
        OsScheduler(IpcServer& ipc_srv, double scale) : ipc_(ipc_srv), scale_(scale) {}
        ~OsScheduler() { stop_current(); }

        void start_timeline(std::vector<OsTimelineEvent> tl) {
            std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
            stop_locked();
            if (tl.empty()) return;
            std::lock_guard<std::mutex> lk(mtx_);
            stop_flag_ = false;
            thr_ = std::thread(&OsScheduler::run, this, std::move(tl));
        }

        void stop_current() {
            std::lock_guard<std::mutex> life_lk(lifecycle_mtx_);
            stop_locked();
        }

    private:
        void stop_locked() {
            std::thread to_join;
            {
                std::lock_guard<std::mutex> lk(mtx_);
                stop_flag_ = true;
                cv_.notify_all();
                if (thr_.joinable()) to_join = std::move(thr_);
            }
            if (to_join.joinable()) to_join.join();
        }
        void emit_os(const OsTimelineEvent& ev, const char* op_str) {
            std::ostringstream os;
            os << "{\"event\":\"os\",\"op\":\"" << op_str << "\",\"os_id\":" << ev.os_id
               << ",\"rsp_type\":" << ev.rsp_type << ",\"time_sec\":" << ev.time_sec << "}";
            ipc_.broadcast(os.str());
        }

        void run(std::vector<OsTimelineEvent> tl) {
            try {
            const auto t0 = std::chrono::steady_clock::now();
            bool active = false;
            OsTimelineEvent last_started{};
            for (const auto& ev : tl) {
                const int64_t wait_ms = static_cast<int64_t>(static_cast<double>(ev.time_sec) * 1000.0 * scale_);
                const auto target = t0 + std::chrono::milliseconds(wait_ms);
                {
                    std::unique_lock<std::mutex> lk(mtx_);
                    cv_.wait_until(lk, target, [this]() { return stop_flag_; });
                    if (stop_flag_) break;
                }
                if (ev.op == 0) {
                    emit_os(ev, "start");
                    active = true;
                    last_started = ev;
                } else {
                    emit_os(ev, "stop");
                    active = false;
                }
            }
            // Match SendOs::stop(): if preempted while an os_id was active, emit immediate stop
            if (active) {
                emit_os(last_started, "stop");
            }
            } catch (...) {}
        }

        IpcServer& ipc_;
        double scale_ = 1.0;
        std::mutex lifecycle_mtx_; // serializes start_timeline/stop_current (zero thread overwrite)
        std::mutex mtx_;
        std::condition_variable cv_;
        bool stop_flag_ = false;
        std::thread thr_;
    };
    OsScheduler os_sched(ipc, mock_hw ? playback_scale : 1.0);

    // Persistent 2-slot ping-pong pread cache for 25 FPS VividEyes 320x240 NV12 SHM handoff.
    // Uses pread() instead of MAP_SHARED mmap so truncating the SHM file NEVER triggers SIGBUS,
    // and validates realpath + file owner UID to block intermediate directory symlink traversal!
    struct VividShmCache {
        enum : size_t { kVividBytes = 320 * 240 * 3 / 2 };
        std::mutex mtx;
        std::string path;
        int64_t mapped_gen = -1;
        int fd = -1;
        std::vector<uint8_t> frame_buf;

        ~VividShmCache() { reset_locked(); }

        static bool is_safe_shm_prefix(const std::string& p) {
            if (p.empty() || p.find("..") != std::string::npos) return false;
            if (p.compare(0, 5, "/tmp/") == 0 || p.compare(0, 9, "/dev/shm/") == 0) return true;
            // Resolve /tmp dynamically (handles Yocto /tmp -> /var/volatile/tmp AND macOS /private/tmp!)
            static const std::string kCanonTmp = []() -> std::string {
                char buf[PATH_MAX];
                if (::realpath("/tmp", buf)) {
                    std::string s(buf);
                    if (!s.empty() && s.back() != '/') s.push_back('/');
                    return s;
                }
                return {};
            }();
            if (!kCanonTmp.empty() && p.compare(0, kCanonTmp.size(), kCanonTmp) == 0) return true;
            return false;
        }

        void reset_locked() {
            if (fd >= 0) {
                ::close(fd);
                fd = -1;
            }
            path.clear();
            mapped_gen = -1;
        }

        bool read_slot_locked(int slot) {
            if (fd < 0) return false;
            if (frame_buf.size() != kVividBytes) frame_buf.resize(kVividBytes);
            const off_t base_off = static_cast<off_t>(slot) * static_cast<off_t>(kVividBytes);
            size_t got = 0;
            while (got < kVividBytes) {
                const ssize_t n = ::pread(fd, frame_buf.data() + got, kVividBytes - got,
                                          base_off + static_cast<off_t>(got));
                if (n < 0) {
                    if (errno == EINTR) continue;
                    return false;
                }
                if (n == 0) return false; // truncated/EOF cleanly handled without SIGBUS!
                got += static_cast<size_t>(n);
            }
            return true;
        }

        bool present(const std::string& shm_path,
                     int slot,
                     int64_t gen,
                     IHardwareBackend& backend) {
            if (!is_safe_shm_prefix(shm_path)) return false;
            if (slot < 0 || slot > 1) slot = 0;
            const size_t need_bytes = static_cast<size_t>(slot + 1) * kVividBytes;
            std::lock_guard<std::mutex> lk(mtx);
            if (fd >= 0 && gen > 0 && path == shm_path && mapped_gen == gen) {
                if (read_slot_locked(slot)) {
                    return backend.present_vivideyes_nv12_320x240(frame_buf.data());
                }
                reset_locked();
                return false;
            }
            reset_locked();

            // Canonicalize entire path to defeat intermediate directory symlinks
            char resolved[PATH_MAX];
            if (!::realpath(shm_path.c_str(), resolved)) return false;
            const std::string canon(resolved);
            if (!is_safe_shm_prefix(canon)) return false;

            int open_flags = O_RDONLY | O_NONBLOCK | O_CLOEXEC;
#ifdef O_NOFOLLOW
            open_flags |= O_NOFOLLOW;
#endif
            int nfd = ::open(canon.c_str(), open_flags);
            if (nfd < 0) return false;
            struct stat sst {};
            const uid_t my_uid = ::geteuid();
            if (::fstat(nfd, &sst) != 0 || !S_ISREG(sst.st_mode) ||
                (sst.st_uid != my_uid && sst.st_uid != 0) ||
                sst.st_size < 0 || static_cast<size_t>(sst.st_size) < need_bytes) {
                ::close(nfd);
                return false;
            }
            fd = nfd;
            path = shm_path;
            mapped_gen = (gen > 0) ? gen : -1;
            if (!read_slot_locked(slot)) {
                reset_locked();
                return false;
            }
            return backend.present_vivideyes_nv12_320x240(frame_buf.data());
        }
    };
    VividShmCache vivid_shm_cache;

    // Dedicated non-blocking microphone capture + adaptive RMS VAD worker (streams from JACK
    // system:capture_1 @ 16 kHz, writes WAV atomically, broadcasts capture_done over IPC).
    struct CaptureReq {
        uint64_t seq = 0;
        std::string path = "/tmp/loona_utt.wav";
        int max_ms = 8000;
        int silence_ms = 650;
        int start_timeout_ms = 5000;
        int min_speech_ms = 220;
        int rms_thresh = 450;
        int echo_tail_ms = 160;
    };

    class MicCaptureWorker {
    public:
        MicCaptureWorker(IHardwareBackend& hw, IpcServer& ipc)
            : hw_(hw), ipc_(ipc), thr_(&MicCaptureWorker::loop, this) {}
        ~MicCaptureWorker() { stop(); }

        uint64_t start(CaptureReq req) {
            uint64_t dropped_seq = 0;
            uint64_t s = 0;
            {
                std::lock_guard<std::mutex> lk(mtx_);
                if (has_pending_) {
                    dropped_seq = pending_.seq;
                }
                s = ++next_seq_;
                req.seq = s;
                pending_ = std::move(req);
                has_pending_ = true;
                pending_flag_.store(true, std::memory_order_release);
                cancel_cur_.store(true, std::memory_order_release);
            }
            cv_.notify_one();
            if (dropped_seq > 0) {
                ipc_.broadcast("{\"event\":\"capture_done\",\"seq\":" + std::to_string(dropped_seq) +
                               ",\"ok\":false,\"speech_detected\":false,\"cancelled\":true,"
                               "\"err\":\"superseded\"}");
            }
            return s;
        }

        void cancel() {
            uint64_t dropped_seq = 0;
            {
                std::lock_guard<std::mutex> lk(mtx_);
                if (has_pending_) {
                    dropped_seq = pending_.seq;
                    has_pending_ = false;
                }
                pending_flag_.store(false, std::memory_order_release);
                cancel_cur_.store(true, std::memory_order_release);
            }
            cv_.notify_one();
            if (dropped_seq > 0) {
                ipc_.broadcast("{\"event\":\"capture_done\",\"seq\":" + std::to_string(dropped_seq) +
                               ",\"ok\":false,\"speech_detected\":false,\"cancelled\":true,"
                               "\"err\":\"cancelled\"}");
            }
        }

        bool is_capturing() const {
            return active_.load(std::memory_order_acquire) || pending_flag_.load(std::memory_order_acquire);
        }

        void stop() {
            {
                std::lock_guard<std::mutex> lk(mtx_);
                if (stop_flag_) return;
                stop_flag_ = true;
                has_pending_ = false;
                cancel_cur_.store(true, std::memory_order_release);
            }
            cv_.notify_all();
            if (thr_.joinable()) thr_.join();
        }

    private:
        void loop() {
            try {
            while (true) {
                CaptureReq req;
                {
                    std::unique_lock<std::mutex> lk(mtx_);
                    cv_.wait(lk, [this]() { return stop_flag_ || has_pending_; });
                    if (stop_flag_) break;
                    req = std::move(pending_);
                    has_pending_ = false;
                    pending_flag_.store(false, std::memory_order_release);
                    cancel_cur_.store(false, std::memory_order_release);
                    active_.store(true, std::memory_order_release);
                }

                run_capture(req);
                active_.store(false, std::memory_order_release);
            }
            } catch (...) {}
        }

        void run_capture(const CaptureReq& req) {
            const uint32_t sr = std::max<uint32_t>(8000U, std::min<uint32_t>(48000U, hw_.audio_sample_rate()));
            const size_t frame_n = std::max<size_t>(160U, static_cast<size_t>(sr / 50U)); // 20 ms frame

            if (!hw_.has_mic_capture()) {
                LOONA_LOGW("hald.vad", "capture seq=%llu failed: mic_unavailable",
                           static_cast<unsigned long long>(req.seq));
                ipc_.broadcast("{\"event\":\"capture_done\",\"seq\":" + std::to_string(req.seq) +
                               ",\"ok\":false,\"speech_detected\":false,\"cancelled\":false,"
                               "\"err\":\"mic_unavailable\"}");
                return;
            }

            // Wait optional echo tail if TTS just finished (interruptible)
            if (req.echo_tail_ms > 0) {
                int waited = 0;
                while (waited < req.echo_tail_ms && !cancel_cur_.load(std::memory_order_acquire)) {
                    std::this_thread::sleep_for(std::chrono::milliseconds(20));
                    waited += 20;
                }
            }

            hw_.set_mic_capture_enabled(true);
            std::deque<std::vector<int16_t>> preroll;
            constexpr size_t kPrerollFrames = 10; // 200 ms lookback
            std::vector<int16_t> out_pcm;
            out_pcm.reserve(static_cast<size_t>(sr) * 4U);

            const int64_t t0 = steady_ms();
            double noise_floor = 0.0;
            int noise_frames = 0;
            int speech_consec = 0;
            bool speech_started = false;
            int voiced_ms = 0;      // Strictly voiced speech duration (excludes preroll & trailing silence!)
            int silence_run_ms = 0;
            int peak_rms = 0;
            int last_dyn_thresh = req.rms_thresh;
            bool cancelled = false;

            while (true) {
                if (cancel_cur_.load(std::memory_order_acquire)) {
                    cancelled = true;
                    break;
                }
                const int64_t elapsed = steady_ms() - t0;
                if (elapsed >= req.max_ms) break;
                if (!speech_started && elapsed >= req.start_timeout_ms) break;

                // Drain available mic audio in 20 ms frames
                std::vector<int16_t> frame(frame_n, 0);
                size_t got = 0;
                int wait_loops = 0;
                while (got < frame_n && !cancel_cur_.load(std::memory_order_acquire) && wait_loops < 15) {
                    const size_t n = hw_.pop_mic_s16(frame.data() + got, frame_n - got);
                    got += n;
                    if (got < frame_n) {
                        std::this_thread::sleep_for(std::chrono::milliseconds(5));
                        ++wait_loops;
                    }
                }
                if (cancel_cur_.load(std::memory_order_acquire)) {
                    cancelled = true;
                    break;
                }
                if (got == 0) {
                    hw_.set_mic_capture_enabled(true); // the live stream, ending late, may have switched it off
                    continue;
                }
                const int actual_ms = std::max(1, static_cast<int>((got * 1000ULL) / sr));

                // Compute DC-removed AC RMS so any MEMS/DSP DC offset can NEVER false-trigger VAD!
                double mean = 0.0;
                for (size_t i = 0; i < got; ++i) mean += static_cast<double>(frame[i]);
                mean /= static_cast<double>(got);
                double sum_sq = 0.0;
                for (size_t i = 0; i < got; ++i) {
                    const double s = static_cast<double>(frame[i]) - mean;
                    sum_sq += s * s;
                }
                const int rms = static_cast<int>(std::sqrt(sum_sq / static_cast<double>(got)));
                if (rms > peak_rms) peak_rms = rms;

                // Adaptive ambient noise floor strictly from quiet/non-speech frames
                // (never let immediate loud speech at t=0 pollute the noise floor!).
                if (!speech_started) {
                    const int loud_cap = std::max(req.rms_thresh * 2, 1200);
                    if (noise_frames < 8 && rms < loud_cap) {
                        noise_floor = (noise_floor * noise_frames + static_cast<double>(rms)) /
                                      static_cast<double>(noise_frames + 1);
                        ++noise_frames;
                    } else if (noise_frames > 0 && rms < static_cast<int>(noise_floor * 1.8) + 150) {
                        noise_floor = noise_floor * 0.90 + static_cast<double>(rms) * 0.10;
                    }
                }

                const int dyn_thresh = std::max(req.rms_thresh,
                                                (noise_frames > 0) ? (static_cast<int>(noise_floor * 2.4) + 120) : req.rms_thresh);
                last_dyn_thresh = dyn_thresh;
                const bool is_voice = (rms >= dyn_thresh);

                if (!speech_started) {
                    if (preroll.size() >= kPrerollFrames) preroll.pop_front();
                    preroll.push_back(std::vector<int16_t>(frame.begin(), frame.begin() + static_cast<ptrdiff_t>(got)));
                    if (is_voice) {
                        ++speech_consec;
                        if (speech_consec >= 3) {
                            speech_started = true;
                            for (const auto& pf : preroll) {
                                out_pcm.insert(out_pcm.end(), pf.begin(), pf.end());
                            }
                            preroll.clear();
                            voiced_ms = actual_ms * 3; // strictly the 3 confirmed voice frames (60 ms), NOT silent preroll!
                            silence_run_ms = 0;
                        }
                    } else {
                        speech_consec = 0;
                    }
                } else {
                    out_pcm.insert(out_pcm.end(), frame.begin(), frame.begin() + static_cast<ptrdiff_t>(got));
                    if (is_voice) {
                        voiced_ms += actual_ms;
                        silence_run_ms = 0;
                    } else {
                        silence_run_ms += actual_ms;
                        if (silence_run_ms >= req.silence_ms) {
                            if (voiced_ms >= req.min_speech_ms) {
                                break;
                            }
                            // Transient click/thump (< min_speech_ms): discard and resume waiting for real speech!
                            speech_started = false;
                            speech_consec = 0;
                            voiced_ms = 0;
                            silence_run_ms = 0;
                            out_pcm.clear();
                            preroll.clear();
                        }
                    }
                }
            }

            hw_.set_mic_capture_enabled(false);

            const int dur_ms = static_cast<int>((out_pcm.size() * 1000ULL) / sr);
            const bool valid_speech = speech_started && !cancelled && voiced_ms >= req.min_speech_ms;
            bool wrote_ok = false;
            if (valid_speech && !out_pcm.empty()) {
                wrote_ok = write_wav_s16_mono_atomic(req.path, out_pcm, sr);
            }

            LOONA_LOGI("hald.vad",
                       "capture seq=%llu speech=%d cancelled=%d voiced=%dms dur=%dms peak=%d floor=%d thr=%d sr=%u",
                       static_cast<unsigned long long>(req.seq),
                       (valid_speech && wrote_ok) ? 1 : 0, cancelled ? 1 : 0,
                       voiced_ms, dur_ms, peak_rms, static_cast<int>(noise_floor), last_dyn_thresh, sr);

            std::ostringstream os;
            os << "{\"event\":\"capture_done\",\"seq\":" << req.seq
               << ",\"ok\":" << ((!cancelled && (!valid_speech || wrote_ok)) ? "true" : "false")
               << ",\"speech_detected\":" << ((valid_speech && wrote_ok) ? "true" : "false")
               << ",\"cancelled\":" << (cancelled ? "true" : "false")
               << ",\"voiced_ms\":" << voiced_ms
               << ",\"duration_ms\":" << dur_ms
               << ",\"peak_rms\":" << peak_rms
               << ",\"noise_floor\":" << static_cast<int>(noise_floor)
               << ",\"path\":\"" << json_mini::escape(req.path) << "\"}";
            ipc_.broadcast(os.str());
        }

        IHardwareBackend& hw_;
        IpcServer& ipc_;
        std::mutex mtx_;
        std::condition_variable cv_;
        CaptureReq pending_;
        uint64_t next_seq_ = 0;
        bool has_pending_ = false;
        bool stop_flag_ = false;
        std::atomic<bool> cancel_cur_{false};
        std::atomic<bool> active_{false};
        std::atomic<bool> pending_flag_{false};
        std::thread thr_;
    };
    MicCaptureWorker capture_worker(*hw, ipc);

    // Continuous 40 ms 16 kHz PCM mic stream worker for native Gemini Live Voice (streams ONLY to kSubMic clients;
    // zero arecord forks, auto-stops JACK capture if all mic clients disconnect!)
    class MicStreamWorker {
    public:
        MicStreamWorker(IHardwareBackend& hw, IpcServer& ipc)
            : hw_(hw), ipc_(ipc), thr_(&MicStreamWorker::loop, this) {}
        ~MicStreamWorker() { stop(); }

        void enable(bool on) {
            {
                std::lock_guard<std::mutex> lk(mtx_);
                enabled_ = on;
            }
            cv_.notify_one();
        }

        bool is_streaming() const {
            return streaming_.load(std::memory_order_acquire);
        }

        void stop() {
            {
                std::lock_guard<std::mutex> lk(mtx_);
                if (stop_flag_) return;
                stop_flag_ = true;
                enabled_ = false;
            }
            cv_.notify_all();
            if (thr_.joinable()) thr_.join();
        }

    private:
        void loop() {
            try {
            while (true) {
                {
                    std::unique_lock<std::mutex> lk(mtx_);
                    cv_.wait(lk, [this]() { return stop_flag_ || enabled_; });
                    if (stop_flag_) break;
                }
                if (!hw_.has_mic_capture()) {
                    std::this_thread::sleep_for(std::chrono::milliseconds(100));
                    continue;
                }
                hw_.set_mic_capture_enabled(true);
                streaming_.store(true, std::memory_order_release);
                const uint32_t sr = std::max<uint32_t>(8000U, std::min<uint32_t>(48000U, hw_.audio_sample_rate()));
                const size_t chunk_n = std::max<size_t>(320U, static_cast<size_t>(sr / 25U)); // 40 ms (640 @ 16kHz)
                std::vector<int16_t> frame(chunk_n, 0);
                size_t got = 0;
                int no_sub_ticks = 0;
                int silent_ticks = 0;

                while (true) {
                    {
                        std::lock_guard<std::mutex> lk(mtx_);
                        if (stop_flag_ || !enabled_) break;
                    }
                    if (ipc_.mic_subscriber_count() == 0) {
                        if (++no_sub_ticks > 20) {
                            std::lock_guard<std::mutex> lk(mtx_);
                            enabled_ = false;
                            break;
                        }
                        std::this_thread::sleep_for(std::chrono::milliseconds(10));
                        continue;
                    }
                    no_sub_ticks = 0;
                    const size_t n = hw_.pop_mic_s16(frame.data() + got, chunk_n - got);
                    got += n;
                    if (n > 0) {
                        silent_ticks = 0;
                    } else if (++silent_ticks >= 20) {
                        // A cancelled capture that ended late, or a jackd restart, has switched the microphone off
                        silent_ticks = 0;
                        hw_.set_mic_capture_enabled(true);
                    }
                    if (got < chunk_n) {
                        std::this_thread::sleep_for(std::chrono::milliseconds(5));
                        continue;
                    }
                    double mean = 0.0;
                    for (size_t i = 0; i < got; ++i) mean += static_cast<double>(frame[i]);
                    mean /= static_cast<double>(got);
                    double sum_sq = 0.0;
                    for (size_t i = 0; i < got; ++i) {
                        const double s = static_cast<double>(frame[i]) - mean;
                        sum_sq += s * s;
                    }
                    const int rms = static_cast<int>(std::sqrt(sum_sq / static_cast<double>(got)));
                    const std::string b64 = encode_base64(
                        reinterpret_cast<const uint8_t*>(frame.data()), got * sizeof(int16_t));
                    std::ostringstream os;
                    os << "{\"event\":\"mic_pcm\",\"sample_rate\":" << sr
                       << ",\"rms\":" << rms
                       << ",\"tts_buffered_ms\":" << hw_.tts_buffered_ms()
                       << ",\"pcm_b64\":\"" << b64 << "\"}";
                    ipc_.broadcast_mic(os.str());
                    got = 0;
                }
                hw_.set_mic_capture_enabled(false);
                streaming_.store(false, std::memory_order_release);
            }
            } catch (...) {}
        }

        IHardwareBackend& hw_;
        IpcServer& ipc_;
        std::mutex mtx_;
        std::condition_variable cv_;
        bool enabled_ = false;
        bool stop_flag_ = false;
        std::atomic<bool> streaming_{false};
        std::thread thr_;
    };
    MicStreamWorker mic_stream_worker(*hw, ipc);

    // Real kernel Suspend-to-RAM (rtcwake -s 120 -m mem) supervisor for Mode 16000 (SLEEP).
    // Runs on a dedicated thread so HwActionWorker & IPC never block across 120s chunks.
    class DeepSleepWorker {
    public:
        DeepSleepWorker(IHardwareBackend& hw,
                        IpcServer& ipc,
                        std::string perc_sock,
                        std::atomic<bool>& enabled_flag,
                        std::atomic<bool>& charge_enabled_flag,
                        int64_t boot_ms,
                        int64_t charge_idle_ms,
                        std::function<uint32_t()> get_mode_fn,
                        std::function<bool()> is_session_busy_fn,
                        std::function<bool(int)> should_wake_dock_full_fn,
                        std::function<bool(int, int)> should_wake_charge_voice_fn,
                        std::function<bool()> in_not_disturb_fn,
                        std::function<void(int32_t, bool, std::vector<uint8_t>)> inject_ev_fn)
            : hw_(hw),
              ipc_(ipc),
              perc_sock_(std::move(perc_sock)),
              enabled_flag_(enabled_flag),
              charge_enabled_flag_(charge_enabled_flag),
              boot_ms_(boot_ms),
              charge_idle_ms_(charge_idle_ms),
              get_mode_fn_(std::move(get_mode_fn)),
              is_session_busy_fn_(std::move(is_session_busy_fn)),
              should_wake_dock_full_fn_(std::move(should_wake_dock_full_fn)),
              should_wake_charge_voice_fn_(std::move(should_wake_charge_voice_fn)),
              in_not_disturb_fn_(std::move(in_not_disturb_fn)),
              inject_ev_fn_(std::move(inject_ev_fn)),
              thr_(&DeepSleepWorker::loop, this) {}
        ~DeepSleepWorker() { stop(); }

        void request_enter() {
            last_enter_ms_.store(steady_ms(), std::memory_order_release);
            {
                std::lock_guard<std::mutex> lk(mtx_);
                want_sleep_ = true;
                cancel_cur_ = false;
            }
            cv_.notify_one();
        }

        void notify_activity() {
            last_activity_ms_.store(steady_ms(), std::memory_order_release);
        }

        // From falling asleep until a second after everything runs again
        bool waking_up() const { return restoring_.load() || steady_ms() - restored_ms_.load() < 1000; }

        void request_cancel() {
            {
                std::lock_guard<std::mutex> lk(mtx_);
                want_sleep_ = false;
                cancel_cur_ = true;
            }
            cv_.notify_one();
        }

        void stop() {
            {
                std::lock_guard<std::mutex> lk(mtx_);
                if (stop_flag_) return;
                stop_flag_ = true;
                want_sleep_ = false;
                cancel_cur_ = true;
            }
            cv_.notify_all();
            if (thr_.joinable()) thr_.join();
        }

    private:
        void notify_perception_suspend(bool suspend, bool keep_camera_sleep = false) {
            if (perc_sock_.empty()) return;
            IpcClient pc;
            if (!pc.connect(perc_sock_, 500)) return;
            std::string rep;
            const std::string req = std::string("{\"id\":1,\"cmd\":\"prepare_suspend\",\"suspend\":") +
                                    (suspend ? "true" : "false") +
                                    (keep_camera_sleep ? ",\"keep_camera_sleep\":true}" : "}");
            (void)pc.request(req, rep, 2500);
            pc.close();
        }

        bool mode_allows_deep_sleep(uint32_t m) const {
            if (!enabled_flag_.load(std::memory_order_acquire)) return false;
            if (m == ModeId::SLEEP) return true;
            if (m == ModeId::CHARGE_FG && charge_enabled_flag_.load(std::memory_order_acquire)) return true;
            return false;
        }

        void loop() {
            try {
            while (true) {
                {
                    std::unique_lock<std::mutex> lk(mtx_);
                    cv_.wait(lk, [this]() { return stop_flag_ || want_sleep_; });
                    if (stop_flag_) break;
                    want_sleep_ = false;
                }
                if (!enabled_flag_.load(std::memory_order_acquire)) {
                    continue;
                }
                // Wait 2.5 s so HwActionWorker finishes SleepState (MCU 0x000d) + TH1520 oneway + backlight off
                {
                    std::unique_lock<std::mutex> lk(mtx_);
                    if (cv_.wait_for(lk, std::chrono::milliseconds(2500),
                                     [this]() { return stop_flag_ || cancel_cur_; })) {
                        continue;
                    }
                }
                uint32_t mode0 = get_mode_fn_();
                if (g_quit.load(std::memory_order_acquire) || !mode_allows_deep_sleep(mode0)) {
                    continue;
                }
                if (mode0 == ModeId::SLEEP && hw_.sensor_state().charge_type != 0) {
                    continue;
                }

                // In CHARGE_FG: wait for boot grace (so start_stack/switch_version finish cleanly),
                // idle delay (35s after entering CHARGE_FG / last user activity), and zero active
                // remote SSH/WebApp sessions (plus 30s cooldown after the last session closes).
                if (mode0 == ModeId::CHARGE_FG) {
                    const int64_t boot_grace_ms = hw_.is_mock() ? 0LL : 45000LL;
                    const int64_t idle_grace_ms = hw_.is_mock() ? 100LL : charge_idle_ms_;
                    const int64_t sess_cool_ms  = hw_.is_mock() ? 0LL : 30000LL;
                    int64_t last_sess_ms = -1000000LL;
                    bool logged_defer = false;
                    bool aborted = false;
                    while (!stop_flag_ && !g_quit.load(std::memory_order_acquire)) {
                        {
                            std::lock_guard<std::mutex> lk(mtx_);
                            if (cancel_cur_) { aborted = true; break; }
                        }
                        mode0 = get_mode_fn_();
                        if (!mode_allows_deep_sleep(mode0)) { aborted = true; break; }
                        if (mode0 == ModeId::SLEEP) break; // transitioned to SLEEP while waiting

                        const int64_t now = steady_ms();
                        const bool busy = is_session_busy_fn_();
                        if (busy) {
                            last_sess_ms = now;
                            if (!logged_defer) {
                                LOONA_LOGI("hald.sleep",
                                           "CHARGE_FG Suspend-to-RAM deferred: active SSH/WebApp/audio session");
                                logged_defer = true;
                            }
                        }
                        const int64_t enter_ms = last_enter_ms_.load(std::memory_order_acquire);
                        const int64_t act_ms   = last_activity_ms_.load(std::memory_order_acquire);
                        const bool boot_ok = (now - boot_ms_) >= boot_grace_ms;
                        const bool idle_ok = (now - std::max(enter_ms, act_ms)) >= idle_grace_ms;
                        const bool sess_ok = !busy && ((now - last_sess_ms) >= sess_cool_ms);
                        if (boot_ok && idle_ok && sess_ok) {
                            if (logged_defer) {
                                LOONA_LOGI("hald.sleep",
                                           "CHARGE_FG session idle -> entering Suspend-to-RAM");
                            }
                            break;
                        }
                        std::unique_lock<std::mutex> lk(mtx_);
                        if (cv_.wait_for(lk, std::chrono::milliseconds(hw_.is_mock() ? 50 : 1000),
                                         [this]() { return stop_flag_ || cancel_cur_; })) {
                            aborted = true;
                            break;
                        }
                    }
                    if (aborted || g_quit.load(std::memory_order_acquire) || !mode_allows_deep_sleep(get_mode_fn_())) {
                        continue;
                    }
                }

                // 1. Stop camera + ToF in perceptiond & pause sysfs polling across kernel suspend
                restoring_.store(true);
                notify_perception_suspend(true);
                bool perc_suspended = true;
                bool perc_camera_asleep = true;
                hw_.set_sensor_poll_paused(true);

                const int64_t sleep_boot_start_ms = boottime_ms();
                int final_wake_src = -1;
                bool timeout_2h = false;
                bool woke_in_charge = (get_mode_fn_() == ModeId::CHARGE_FG);

                while (!stop_flag_ && !g_quit.load(std::memory_order_acquire)) {
                    {
                        std::lock_guard<std::mutex> lk(mtx_);
                        if (cancel_cur_) break;
                    }
                    const uint32_t cur_m = get_mode_fn_();
                    if (!mode_allows_deep_sleep(cur_m)) {
                        break;
                    }
                    const bool in_charge = (cur_m == ModeId::CHARGE_FG);
                    woke_in_charge = in_charge;

                    const int wsrc = hw_.run_deep_sleep_cycle(120);
                    ipc_.broadcast("{\"event\":\"deep_sleep_resume\",\"wakeup_src\":" + std::to_string(wsrc) + "}");
                    if (wsrc < 0) {
                        // Suspend failed (e.g. missing rtcwake/permissions) — abort cleanly without spinning!
                        final_wake_src = -1;
                        break;
                    }
                    bool rtc_session_busy = false;
                    if (wsrc == 0) {
                        // RTC 120 s chunk expired
                        const auto snap = read_sysfs_snapshot();
                        if (!in_charge) {
                            // SLEEP: check charger plug-in & exact 2-hour (7,200,000 ms) auto-poweroff
                            if (snap.charge_type == 1) {
                                final_wake_src = 2;
                                break;
                            }
                            if (snap.charge_type == 2) {
                                final_wake_src = 3;
                                break;
                            }
                            if ((boottime_ms() - sleep_boot_start_ms) >= 7200000LL) {
                                timeout_2h = true;
                                final_wake_src = 0;
                                break;
                            }
                            if (is_session_busy_fn_()) {
                                hw_.restore_after_deep_sleep(/*keep_low_power=*/true);
                                rtc_session_busy = true;
                            } else {
                                continue; // next 120 s suspend chunk (zero display/camera/BPU churn)
                            }
                        } else {
                            // CHARGE_FG: NEVER auto-poweroff at 2h; check unplug, dock auto-drive-out (only when enabled & outside DND!), or <2%
                            if (snap.charge_type == 0) {
                                final_wake_src = 7; // unplugged during suspend -> END_LINE
                                break;
                            }
                            if ((snap.charge_type == 2 && should_wake_dock_full_fn_(snap.battery_calibrated_pct)) ||
                                (snap.battery_calibrated_pct >= 0 && snap.battery_calibrated_pct < 2)) {
                                final_wake_src = 8; // let sensor poll + BehaviorEngine check full/critical battery
                                break;
                            }
                            if (is_session_busy_fn_()) {
                                // Rare race: TCP client connected right as RTC woke -> handle as Wi-Fi wake
                                hw_.restore_after_deep_sleep(/*keep_low_power=*/true);
                                rtc_session_busy = true;
                            } else {
                                continue; // next 120 s suspend chunk (keeps SoC at ~35-40 C)
                            }
                        }
                    }
                    if (wsrc == 5 || rtc_session_busy) {
                        // Wi-Fi OOB wake (Web Studio :8095/:8443, SSH :2222, or WoL Magic Packet):
                        // clear perceptiond suspended flag (while keeping camera/ToF asleep) so an
                        // immediate Wake/Ground command from Web Studio never races against suspended=true,
                        // then hold awake for 25s initial grace + while any SSH/WebApp/audio session stays active.
                        if (perc_suspended) {
                            notify_perception_suspend(false, /*keep_camera_sleep=*/true);
                            perc_suspended = false;
                            perc_camera_asleep = true;
                        }
                        hw_.set_sensor_poll_paused(false);
                        const int64_t wake_start_ms = steady_ms();
                        const int64_t init_grace_ms = hw_.is_mock() ? 5000LL : 25000LL;
                        const int64_t cool_ms       = hw_.is_mock() ? 5000LL : 30000LL;
                        int64_t last_busy_ms = wake_start_ms;
                        bool saw_client = false;
                        bool woke_by_cmd = false;
                        int unplug_or_plug_src = 0;

                        while (!stop_flag_ && !g_quit.load(std::memory_order_acquire)) {
                            {
                                std::unique_lock<std::mutex> lk(mtx_);
                                if (cv_.wait_for(lk, std::chrono::milliseconds(200),
                                                 [this]() { return stop_flag_ || cancel_cur_; })) {
                                    woke_by_cmd = true;
                                    break;
                                }
                            }
                            // Never hold mtx_ across get_mode_fn_() (which locks eng_mtx)
                            const uint32_t m_now = get_mode_fn_();
                            if (!mode_allows_deep_sleep(m_now)) {
                                woke_by_cmd = true;
                                break;
                            }
                            const int cur_ct = hw_.sensor_state().charge_type;
                            if (m_now == ModeId::CHARGE_FG && cur_ct == 0) {
                                unplug_or_plug_src = 7;
                                break;
                            }
                            if (m_now == ModeId::SLEEP && cur_ct != 0) {
                                unplug_or_plug_src = (cur_ct == 2) ? 3 : 2;
                                break;
                            }
                            const int64_t now = steady_ms();
                            if (is_session_busy_fn_()) {
                                last_busy_ms = now;
                                if (!saw_client) {
                                    saw_client = true;
                                    LOONA_LOGI("hald.sleep",
                                               "Wi-Fi wake: active SSH/WebApp session -> staying awake");
                                }
                            }
                            const int64_t act_ms = last_activity_ms_.load(std::memory_order_acquire);
                            if (act_ms > last_busy_ms) last_busy_ms = act_ms;

                            if ((now - wake_start_ms) >= init_grace_ms && (now - last_busy_ms) >= cool_ms) {
                                break;
                            }
                        }
                        if (unplug_or_plug_src != 0) {
                            final_wake_src = unplug_or_plug_src;
                            break;
                        }
                        if (woke_by_cmd) {
                            final_wake_src = 5;
                            break;
                        }
                        LOONA_LOGI("hald.sleep",
                                   "Wi-Fi wake idle timeout (no active SSH/WebApp) -> re-entering Suspend-to-RAM");
                        notify_perception_suspend(true);
                        perc_suspended = true;
                        perc_camera_asleep = true;
                        hw_.set_sensor_poll_paused(true);
                        continue;
                    }
                    if (wsrc == 4) {
                        if (in_charge) {
                            // TH1520 KWS wake while charging: only wake display/MCU/camera/perception if
                            // dock voice-exit is actually allowed right now (outside DND, dock-charged,
                            // hello-drive-out enabled, and battery >= threshold). Otherwise stay dark and sleep.
                            int cur_ct = 0;
                            int cur_batt = -1;
                            if (hw_.is_mock()) {
                                const auto ss = hw_.sensor_state();
                                cur_ct = ss.charge_type;
                                cur_batt = ss.battery_calibrated_pct;
                            } else {
                                const auto snap = read_sysfs_snapshot();
                                cur_ct = snap.charge_type;
                                cur_batt = snap.battery_calibrated_pct;
                            }
                            if (cur_ct == 0) {
                                final_wake_src = 7; // unplugged during suspend -> END_LINE
                                break;
                            }
                            if (!should_wake_charge_voice_fn_(cur_ct, cur_batt)) {
                                LOONA_LOGI("hald.sleep",
                                           "CHARGE_FG TH1520 wake suppressed (DND/config; ct=%d batt=%d%%) -> re-entering Suspend-to-RAM",
                                           cur_ct, cur_batt);
                                continue;
                            }
                        } else if (in_not_disturb_fn_()) {
                            // SLEEP mode during Do Not Disturb: suppress TH1520 KWS wake completely
                            // (physical PowerKey, Touch, USB/Dock, and WebApp/SSH still wake normally).
                            LOONA_LOGI("hald.sleep",
                                       "SLEEP TH1520 wake suppressed (Do Not Disturb) -> re-entering Suspend-to-RAM");
                            continue;
                        }
                    }
                    // Hardware wake source: 1=PowerKey, 2=USB, 3=Dock, 4=TH1520 KWS, 6=Touch
                    final_wake_src = wsrc;
                    break;
                }

                // 2. Restore hardware & perception cleanly (keep low-power when staying in CHARGE_FG!)
                hw_.set_sensor_poll_paused(false);
                const uint32_t post_mode = get_mode_fn_();
                const bool still_in_charge = (post_mode == ModeId::CHARGE_FG);
                const bool stay_charge_lp =
                    still_in_charge &&
                    (final_wake_src == 1 || final_wake_src == 2 || final_wake_src == 3 ||
                     final_wake_src == 6 || final_wake_src == 8 || final_wake_src < 0);
                const bool waking_for_plug = (!still_in_charge && (final_wake_src == 2 || final_wake_src == 3));
                const bool stay_low_power = stay_charge_lp || waking_for_plug || (final_wake_src == 7);

                if (final_wake_src >= 0 && !stop_flag_ && !g_quit.load(std::memory_order_acquire)) {
                    hw_.restore_after_deep_sleep(/*keep_low_power=*/stay_low_power);
                    if (!stay_low_power) {
                        hw_.reinit_display_after_resume();
                        hw_.wake_mcu();
                        hw_.set_th1520_mode(true, kTh1520ThreshFullspeed);
                    }
                } else {
                    hw_.restore_after_deep_sleep(/*keep_low_power=*/stay_low_power);
                }
                if (!stay_low_power) {
                    hw_.reset_low_power_cache();
                }
                if (perc_suspended || (!stay_low_power && perc_camera_asleep)) {
                    notify_perception_suspend(false, /*keep_camera_sleep=*/stay_low_power);
                    perc_suspended = false;
                    perc_camera_asleep = stay_low_power;
                }
                restored_ms_.store(steady_ms());
                restoring_.store(false);

                // 3. Inject exact stock wake event into BehaviorEngine
                bool rearm_charge_sleep = false;
                if (!stop_flag_ && !g_quit.load(std::memory_order_acquire)) {
                    if (timeout_2h) {
                        LOONA_LOGI("hald.sleep", "2h deep-sleep limit reached -> POWEROFF(5)");
                        inject_ev_fn_(EventCode::INNER_LOW_BATT_OFF, true, {5});
                    } else if (final_wake_src == 7) {
                        // Charger unplugged while suspended in CHARGE_FG -> transition to SLEEP
                        inject_ev_fn_(EventCode::END_LINE, false, {});
                    } else if (final_wake_src == 8) {
                        // Periodic dock 100% / <2% check in CHARGE_FG: let sensor_poll_loop run briefly,
                        // and re-arm deep sleep if BehaviorEngine stays in CHARGE_FG (e.g. DND window).
                        rearm_charge_sleep = true;
                    } else if (final_wake_src == 1) {
                        const uint32_t m = get_mode_fn_();
                        if (m == ModeId::SLEEP) {
                            // The button's own event usually got here first; avoid double-toggle
                            inject_ev_fn_(EventCode::KEY_POWER_TRIGGER, false, {});
                        } else if (m == ModeId::CHARGE_FG) {
                            // In CHARGE_FG, wake charge battery screen if evdev press didn't already
                            if (hw_.sensor_state().lcd_brightness <= 0) {
                                inject_ev_fn_(EventCode::KEY_POWER_TRIGGER, false, {});
                            }
                            rearm_charge_sleep = true;
                        }
                    } else if (final_wake_src == 2 || final_wake_src == 3) {
                        if (woke_in_charge) {
                            // USB/Dock IRQ during CHARGE_FG could be unplug OR USB<->Dock swap
                            const auto snap = read_sysfs_snapshot();
                            if (snap.charge_type == 0) {
                                inject_ev_fn_(EventCode::END_LINE, false, {});
                            } else if (snap.charge_type == 1) {
                                inject_ev_fn_(EventCode::LINE_CHARGE, false, {});
                                rearm_charge_sleep = true;
                            } else if (snap.charge_type == 2) {
                                inject_ev_fn_(EventCode::BASE_CHARGE, false, {});
                                rearm_charge_sleep = true;
                            }
                        } else {
                            inject_ev_fn_(final_wake_src == 2 ? EventCode::LINE_CHARGE : EventCode::BASE_CHARGE,
                                          false, {});
                        }
                    } else if (final_wake_src == 4) {
                        inject_ev_fn_(EventCode::VC_AROUSAL, false, {});
                        if (woke_in_charge) rearm_charge_sleep = true;
                    } else if (final_wake_src == 6) {
                        if (!woke_in_charge) {
                            inject_ev_fn_(EventCode::TOUCH, false, {});
                        } else {
                            rearm_charge_sleep = true;
                        }
                    }
                }
                if (rearm_charge_sleep && !stop_flag_ && !g_quit.load(std::memory_order_acquire) &&
                    mode_allows_deep_sleep(get_mode_fn_())) {
                    last_activity_ms_.store(steady_ms(), std::memory_order_release);
                    std::lock_guard<std::mutex> lk(mtx_);
                    if (!cancel_cur_) want_sleep_ = true;
                }
            }
            } catch (...) {}
        }

        std::atomic<bool> restoring_{false};
        std::atomic<int64_t> restored_ms_{-1000000};
        std::atomic<int64_t> last_enter_ms_{0};
        std::atomic<int64_t> last_activity_ms_{0};
        IHardwareBackend& hw_;
        IpcServer& ipc_;
        std::string perc_sock_;
        std::atomic<bool>& enabled_flag_;
        std::atomic<bool>& charge_enabled_flag_;
        int64_t boot_ms_ = 0;
        int64_t charge_idle_ms_ = 35000;
        std::function<uint32_t()> get_mode_fn_;
        std::function<bool()> is_session_busy_fn_;
        std::function<bool(int)> should_wake_dock_full_fn_;
        std::function<bool(int, int)> should_wake_charge_voice_fn_;
        std::function<bool()> in_not_disturb_fn_;
        std::function<void(int32_t, bool, std::vector<uint8_t>)> inject_ev_fn_;
        std::mutex mtx_;
        std::condition_variable cv_;
        bool want_sleep_ = false;
        bool cancel_cur_ = false;
        std::atomic<bool> stop_flag_{false};
        std::thread thr_;
    };
    DeepSleepWorker deep_sleep_worker(
        *hw, ipc, perc_sock_path, deep_sleep_enabled, charge_deep_sleep_enabled,
        boot_ms, static_cast<int64_t>(charge_sleep_delay_sec) * 1000LL,
        [&]() -> uint32_t {
            std::lock_guard<std::mutex> lk(eng_mtx);
            return engine.snapshot().mode_id;
        },
        [&]() -> bool {
            if (hw->is_tts_playing() || mic_stream_worker.is_streaming()) return true;
            if (hw->is_mock()) return false;
            return has_active_remote_tcp_session(wake_guard_ports.data(), wake_guard_ports.size());
        },
        [&](int batt_pct) -> bool {
            std::lock_guard<std::mutex> lk(eng_mtx);
            return engine.should_wake_for_dock_full(batt_pct);
        },
        [&](int charge_type, int batt_pct) -> bool {
            std::lock_guard<std::mutex> lk(eng_mtx);
            return engine.should_wake_for_charge_voice(charge_type, batt_pct);
        },
        [&]() -> bool {
            std::lock_guard<std::mutex> lk(eng_mtx);
            return engine.in_not_disturb_time();
        },
        [&](int32_t code, bool is_inner, std::vector<uint8_t> param) {
            QueuedEvent qe;
            qe.kind = QueuedEvent::Kind::Hw;
            qe.hw_ev.is_inner = is_inner;
            qe.hw_ev.code = code;
            qe.hw_ev.param = std::move(param);
            push_queued(std::move(qe));
        });

    std::mutex pin_mtx;
    std::vector<AlgSpec> pinned_algs;
    std::vector<uint32_t> spatial_owned_pins;
    std::atomic<int16_t> lan_enter_waist_dev{400};
    auto is_alg_pinned = [&](uint32_t alg_id) -> bool {
        std::lock_guard<std::mutex> plk(pin_mtx);
        for (const auto& a : pinned_algs) {
            if (a.alg_id == alg_id) return true;
        }
        return false;
    };
    auto merge_pinned_algs = [&](std::vector<AlgSpec> algs) -> std::vector<AlgSpec> {
        std::lock_guard<std::mutex> plk(pin_mtx);
        for (const auto& p : pinned_algs) {
            bool found = false;
            for (const auto& e : algs) {
                if (e.alg_id == p.alg_id) { found = true; break; }
            }
            if (!found) algs.push_back(p);
        }
        return algs;
    };

    std::mutex tts_state_mtx;
    bool tts_was_playing = false;
    uint64_t tts_seq = 0;

    // Dedicated single-consumer FIFO hardware-action worker so eng_mtx is NEVER held across
    // blocking playback joins, OsScheduler joins, or 500 ms TH1520 UART RPCs!
    // Keeps mcu_read / mcu_write / vivideyes_shm / get_state latency <1 ms at all times.
    struct HwAction {
        enum class Kind {
            StopRsp, PlayRsp, Th1520Mode, StopAll,
            DisplayPower, SetVolume, ChargeUi, PoweroffUi, SleepState,
            PickFallDetect, ImuCalibHw, LanEnter, LanExit, ExecPoweroff, ExecRebootCharge
        };
        Kind kind = Kind::StopRsp;
        bool stop_wheels_only = false;
        ResolvedRsp rsp;
        std::string mp4_path;
        std::string txt_path;
        uint32_t mode_id = 0;
        std::vector<OsTimelineEvent> os_tl;
        bool th_fullspeed = true;
        float th_thresh = kTh1520ThreshFullspeed;
        bool flag = false;
        bool flag2 = false;
        int val1 = 0;
    };

    class HwActionWorker {
    public:
        HwActionWorker(IHardwareBackend& backend,
                       OsScheduler& sched,
                       std::function<void(uint64_t)> on_txt_eof,
                       std::function<void(uint64_t)> on_mp4_eof)
            : hw_(backend),
              sched_(sched),
              on_txt_eof_(std::move(on_txt_eof)),
              on_mp4_eof_(std::move(on_mp4_eof)) {
            thr_ = std::thread(&HwActionWorker::loop, this);
        }
        ~HwActionWorker() { stop(); }

        static bool is_barrier(HwAction::Kind k) {
            return k != HwAction::Kind::StopRsp &&
                   k != HwAction::Kind::PlayRsp &&
                   k != HwAction::Kind::Th1520Mode &&
                   k != HwAction::Kind::StopAll;
        }

        static bool is_droppable_on_overflow(HwAction::Kind k) {
            return k == HwAction::Kind::PlayRsp ||
                   k == HwAction::Kind::StopRsp ||
                   k == HwAction::Kind::Th1520Mode ||
                   k == HwAction::Kind::ChargeUi ||
                   k == HwAction::Kind::DisplayPower;
        }

        uint64_t enqueue(HwAction act) {
            uint64_t seq = 0;
            {
                std::lock_guard<std::mutex> lk(mtx_);
                if (stop_) return done_seq_;
                // StopAll / StopRsp supersede ALL queued PlayRsp actions across the entire queue
                // (no barrier depends on launching a dead animation only to immediately kill it!)
                if (act.kind == HwAction::Kind::StopAll || act.kind == HwAction::Kind::StopRsp) {
                    q_.erase(std::remove_if(q_.begin(), q_.end(), [](const auto& kv) {
                        return kv.second.kind == HwAction::Kind::PlayRsp;
                    }), q_.end());
                }
                // Coalesce remaining superseded actions strictly within the trailing suffix AFTER the
                // last state-barrier action so power/display/hardware sequencing is never reordered!
                auto suffix_begin = q_.begin();
                for (auto it = q_.begin(); it != q_.end(); ++it) {
                    if (is_barrier(it->second.kind)) {
                        suffix_begin = std::next(it);
                    }
                }
                if (act.kind == HwAction::Kind::StopAll) {
                    q_.erase(std::remove_if(suffix_begin, q_.end(), [](const auto& kv) {
                        return kv.second.kind == HwAction::Kind::StopRsp ||
                               kv.second.kind == HwAction::Kind::StopAll;
                    }), q_.end());
                } else if (act.kind == HwAction::Kind::StopRsp) {
                    q_.erase(std::remove_if(suffix_begin, q_.end(), [&](const auto& kv) {
                        if (kv.second.kind == HwAction::Kind::StopRsp) {
                            act.stop_wheels_only = act.stop_wheels_only || kv.second.stop_wheels_only;
                            return true;
                        }
                        return false;
                    }), q_.end());
                } else if (act.kind == HwAction::Kind::PlayRsp) {
                    q_.erase(std::remove_if(suffix_begin, q_.end(), [](const auto& kv) {
                        return kv.second.kind == HwAction::Kind::PlayRsp;
                    }), q_.end());
                } else if (act.kind == HwAction::Kind::Th1520Mode) {
                    q_.erase(std::remove_if(suffix_begin, q_.end(), [](const auto& kv) {
                        return kv.second.kind == HwAction::Kind::Th1520Mode;
                    }), q_.end());
                } else if ((act.kind == HwAction::Kind::ChargeUi ||
                            act.kind == HwAction::Kind::DisplayPower) &&
                           !q_.empty() && q_.back().second.kind == act.kind) {
                    // Coalesce back-to-back identical UI/backlight updates without crossing any barrier
                    q_.pop_back();
                }

                // Bound queue growth under rapid UI/IPC storms while preserving critical power/sleep actions
                constexpr size_t kMaxHwActions = 256;
                if (q_.size() >= kMaxHwActions) {
                    for (auto it = q_.begin(); it != q_.end(); ++it) {
                        if (is_droppable_on_overflow(it->second.kind)) {
                            q_.erase(it);
                            break;
                        }
                    }
                }
                seq = ++next_seq_;
                q_.push_back({seq, std::move(act)});
            }
            cv_.notify_one();
            return seq;
        }

        bool wait_for_seq(uint64_t seq, int timeout_ms) {
            std::unique_lock<std::mutex> lk(mtx_);
            return done_cv_.wait_for(lk, std::chrono::milliseconds(timeout_ms), [&]() {
                return stop_ || done_seq_ >= seq;
            });
        }

        bool wait_idle(int timeout_ms) {
            std::unique_lock<std::mutex> lk(mtx_);
            const uint64_t target = next_seq_;
            return done_cv_.wait_for(lk, std::chrono::milliseconds(timeout_ms), [&]() {
                return stop_ || done_seq_ >= target;
            });
        }

        void stop() {
            {
                std::lock_guard<std::mutex> lk(mtx_);
                stop_ = true;
                q_.clear();
            }
            cv_.notify_all();
            done_cv_.notify_all();
            if (thr_.joinable()) thr_.join();
        }

    private:
        void loop() {
            try {
            while (true) {
                std::pair<uint64_t, HwAction> item;
                {
                    std::unique_lock<std::mutex> lk(mtx_);
                    cv_.wait(lk, [&]() { return stop_ || !q_.empty(); });
                    if (stop_ && q_.empty()) break;
                    item = std::move(q_.front());
                    q_.pop_front();
                }
                try {
                const auto& a = item.second;
                if (a.kind == HwAction::Kind::StopRsp) {
                    sched_.stop_current();
                    hw_.stop_playback();
                    if (a.stop_wheels_only) {
                        hw_.stop_wheels();
                    }
                } else if (a.kind == HwAction::Kind::PlayRsp) {
                    if (!a.os_tl.empty()) {
                        sched_.start_timeline(a.os_tl);
                    }
                    if (a.rsp.info.is_mp4 || a.rsp.info.is_txt) {
                        const uint64_t rid = a.rsp.info.rsp_id;
                        std::function<void()> mp4_cb;
                        if (on_mp4_eof_) {
                            mp4_cb = [cb = on_mp4_eof_, rid]() { cb(rid); };
                        }
                        hw_.play_material_async(a.rsp, a.mp4_path, a.txt_path, a.mode_id,
                                                on_txt_eof_, std::move(mp4_cb));
                    }
                } else if (a.kind == HwAction::Kind::Th1520Mode) {
                    hw_.set_th1520_mode(a.th_fullspeed, a.th_thresh);
                } else if (a.kind == HwAction::Kind::StopAll) {
                    sched_.stop_current();
                    hw_.stop_playback();
                    hw_.stop_wheels();
                    hw_.send_script_stop_line();
                } else if (a.kind == HwAction::Kind::DisplayPower) {
                    hw_.set_lcd_brightness(static_cast<uint8_t>(a.flag ? std::max(10, std::min(100, a.val1)) : 0));
                } else if (a.kind == HwAction::Kind::SetVolume) {
                    hw_.set_volume(static_cast<uint8_t>(std::max(0, std::min(100, a.val1))));
                } else if (a.kind == HwAction::Kind::ChargeUi) {
                    // Save ear LED power while charging: completely OFF when screen is blanked,
                    // subtle glow (15%, or 35% when full) during the 3-second awake preview.
                    const uint8_t led = a.flag2 ? ((a.val1 >= 100) ? 35 : 15) : 0;
                    hw_.set_ear_leds(led, led);
                    if (a.flag2) { // screen_awake
                        if (status_nv12_.size() != kStatusUiBytes) status_nv12_.resize(kStatusUiBytes);
                        render_charge_screen_nv12(a.val1, a.flag, status_nv12_.data());
                        hw_.present_status_nv12_320x240(status_nv12_.data());
                    }
                } else if (a.kind == HwAction::Kind::PoweroffUi) {
                    if (status_nv12_.size() != kStatusUiBytes) status_nv12_.resize(kStatusUiBytes);
                    render_poweroff_screen_nv12(a.flag, status_nv12_.data());
                    hw_.present_status_nv12_320x240(status_nv12_.data());
                } else if (a.kind == HwAction::Kind::SleepState) {
                    if (a.flag) { // entering SLEEP or CHARGE_FG
                        sched_.stop_current();
                        hw_.stop_playback();
                        hw_.set_ear_leds(0, 0);
                        hw_.unlock_waist_motor();
                        hw_.sleep_mcu();
                    } else {      // leaving SLEEP / CHARGE_FG
                        hw_.wake_mcu();
                        hw_.set_ear_leds(100, 100);
                    }
                } else if (a.kind == HwAction::Kind::PickFallDetect) {
                    const bool ok = hw_.set_pick_fall_detection(a.flag);
                    LOONA_LOGI("hald.posture", "MCU pick/fall detection %s (ok=%d)",
                               a.flag ? "ENABLED" : "DISABLED", ok ? 1 : 0);
                } else if (a.kind == HwAction::Kind::ImuCalibHw) {
                    if (a.flag) {
                        hw_.set_waist_angles(300, 300);
                        hw_.lock_wheels(true, true);
                        hw_.set_ear_leds(100, 100);
                    } else {
                        hw_.unlock_waist_motor();
                        hw_.lock_wheels(false, false);
                    }
                } else if (a.kind == HwAction::Kind::LanEnter) {
                    const int16_t wd = static_cast<int16_t>(std::max(100, std::min(900, a.val1 > 0 ? a.val1 : 400)));
                    hw_.set_waist_angles(wd, wd);
                } else if (a.kind == HwAction::Kind::LanExit) {
                    hw_.stop_wheels();
                    hw_.unlock_waist_motor();
                } else if (a.kind == HwAction::Kind::ExecPoweroff) {
                    sched_.stop_current();
                    hw_.stop_playback();
                    hw_.stop_wheels();
                    hw_.send_script_stop_line();
                    hw_.set_ear_leds(0, 0);
                    if (a.flag && !hw_.is_mock()) {
                        // Exact controller_poweroff 1000 ms delay (0xcce390), interruptible on stop()
                        bool stopped_early = false;
                        {
                            std::unique_lock<std::mutex> lk(mtx_);
                            stopped_early = cv_.wait_for(
                                lk, std::chrono::milliseconds(1000), [this]() { return stop_; });
                        }
                        if (!stopped_early && !g_quit.load(std::memory_order_acquire)) {
                            // /usr/bin/PowerOFF has '# !/bin/sh' (space after #) & loops forever killing MII_app:
                            // run detached via /bin/sh + trigger clean hald shutdown!
                            char sh[] = "/bin/sh";
                            char script[] = "/usr/bin/PowerOFF";
                            char* argv_off[] = {sh, script, nullptr};
                            spawn_detached_exec("/bin/sh", argv_off);
                            g_quit.store(true, std::memory_order_release);
                        }
                    }
                } else if (a.kind == HwAction::Kind::ExecRebootCharge) {
                    sched_.stop_current();
                    hw_.stop_playback();
                    hw_.stop_wheels();
                    hw_.send_script_stop_line();
                    if (a.flag && !hw_.is_mock() && !g_quit.load(std::memory_order_acquire)) {
                        char rb[] = "/sbin/reboot";
                        char arg[] = "charge";
                        char* argv_rb[] = {rb, arg, nullptr};
                        spawn_detached_exec("/sbin/reboot", argv_rb);
                        g_quit.store(true, std::memory_order_release);
                    }
                }
                } catch (const std::exception& e) {
                    LOONA_LOGE("hald.worker", "HwActionWorker exception: %s", e.what());
                } catch (...) {
                    LOONA_LOGE("hald.worker", "HwActionWorker unknown exception");
                }
                {
                    std::lock_guard<std::mutex> lk(mtx_);
                    done_seq_ = item.first;
                }
                done_cv_.notify_all();
            }
            } catch (...) {}
        }

        IHardwareBackend& hw_;
        OsScheduler& sched_;
        std::function<void(uint64_t)> on_txt_eof_;
        std::function<void(uint64_t)> on_mp4_eof_;
        std::mutex mtx_;
        std::condition_variable cv_;
        std::condition_variable done_cv_;
        std::deque<std::pair<uint64_t, HwAction>> q_;
        uint64_t next_seq_ = 0;
        uint64_t done_seq_ = 0;
        bool stop_ = false;
        std::vector<uint8_t> status_nv12_;
        std::thread thr_;
    };

    HwActionWorker action_worker(
        *hw, os_sched,
        [&](uint64_t fin_rid) {
            if (g_quit.load(std::memory_order_acquire)) return;
            QueuedEvent qe;
            qe.kind = QueuedEvent::Kind::TxtEof;
            qe.finished_rsp_id = fin_rid;
            push_queued(std::move(qe));
        },
        [&](uint64_t fin_rid) {
            if (g_quit.load(std::memory_order_acquire)) return;
            QueuedEvent qe;
            qe.kind = QueuedEvent::Kind::Mp4Eof;
            qe.finished_rsp_id = fin_rid;
            push_queued(std::move(qe));
        });

    std::atomic<uint64_t> alg_seq{0};

    // Pin/unpin spatial perception algorithms (cliff=101, dock=5, VividEyes=7) without disturbing external pins
    auto set_spatial_pins = [&](bool enable, bool pin_cliff, bool pin_charge, bool pin_eyes,
                                const std::vector<AlgSpec>& keep_active = {}) {
        std::vector<AlgSpec> to_start;
        std::vector<AlgSpec> to_stop;
        auto is_kept = [&](uint32_t aid) {
            return std::any_of(keep_active.begin(), keep_active.end(),
                               [&](const AlgSpec& s) { return s.alg_id == aid; });
        };
        {
            std::lock_guard<std::mutex> plk(pin_mtx);
            if (enable) {
                std::vector<uint32_t> desired;
                if (pin_cliff) desired.push_back(101U);
                if (pin_charge) desired.push_back(5U);
                if (pin_eyes) desired.push_back(7U);
                // Remove any previously spatial-owned pin no longer desired
                for (auto it = spatial_owned_pins.begin(); it != spatial_owned_pins.end();) {
                    if (std::find(desired.begin(), desired.end(), *it) == desired.end()) {
                        const uint32_t aid = *it;
                        auto pit = std::find_if(pinned_algs.begin(), pinned_algs.end(),
                                                [&](const AlgSpec& s) { return s.alg_id == aid; });
                        if (pit != pinned_algs.end()) {
                            if (!is_kept(aid)) to_stop.push_back(*pit);
                            pinned_algs.erase(pit);
                        }
                        it = spatial_owned_pins.erase(it);
                    } else {
                        ++it;
                    }
                }
                for (uint32_t aid : desired) {
                    auto pit = std::find_if(pinned_algs.begin(), pinned_algs.end(),
                                            [&](const AlgSpec& s) { return s.alg_id == aid; });
                    if (pit == pinned_algs.end()) {
                        const AlgSpec sp{aid, 0U};
                        pinned_algs.push_back(sp);
                        spatial_owned_pins.push_back(aid);
                        to_start.push_back(sp);
                    }
                }
            } else {
                for (uint32_t aid : spatial_owned_pins) {
                    auto pit = std::find_if(pinned_algs.begin(), pinned_algs.end(),
                                            [&](const AlgSpec& s) { return s.alg_id == aid; });
                    if (pit != pinned_algs.end()) {
                        if (!is_kept(aid)) to_stop.push_back(*pit);
                        pinned_algs.erase(pit);
                    }
                }
                spatial_owned_pins.clear();
            }
        }
        if (!to_start.empty() || !to_stop.empty()) {
            const uint64_t seq = alg_seq.fetch_add(1, std::memory_order_acq_rel) + 1;
            ipc.broadcast("{\"event\":\"alg_diff\",\"alg_seq\":" + std::to_string(seq) +
                          ",\"stop\":" + algs_to_json(to_stop) +
                          ",\"start\":" + algs_to_json(to_start) + "}");
        }
    };

    SpatialMotionController spatial_ctrl(*hw, [&](const std::string& reason) {
        lan_enter_waist_dev.store(400, std::memory_order_release);
        set_spatial_pins(false, false, false, false);
        ipc.broadcast("{\"event\":\"spatial_preempt\",\"reason\":\"" + json_mini::escape(reason) + "\"}");
    });

    EngineCallbacks cb;
    cb.on_mode_changed = [&](uint32_t old_m, uint32_t new_m, const std::vector<uint8_t>& param) {
        if (old_m == ModeId::LAN_CONTROL && new_m != ModeId::LAN_CONTROL && spatial_ctrl.is_active()) {
            spatial_ctrl.preempt("mode_changed");
        }
        if (new_m == ModeId::SLEEP || new_m == ModeId::POWEROFF) stay_put.store(false);
        hw->set_current_mode(new_m);
        const std::string mname = db.get_mode_name(new_m);
        LOONA_LOGI("hald.mode", "mode %u -> %u (%s) param=%s",
                   old_m, new_m, mname.c_str(), json_mini::to_hex(param.data(), param.size()).c_str());
        std::ostringstream os;
        os << "{\"event\":\"mode_changed\",\"old_mode\":" << old_m
           << ",\"new_mode\":" << new_m
           << ",\"mode_name\":\"" << json_mini::escape(mname) << "\""
           << ",\"param_hex\":\"" << json_mini::to_hex(param.data(), param.size()) << "\"}";
        ipc.broadcast(os.str());
        const bool charge_is_base =
            (new_m == ModeId::CHARGE_FG) &&
            (param.empty() ? (engine.snapshot().charge_type == 2) : (param[0] != 1));
        if (charge_is_base) {
            last_dock_charged.store(true, std::memory_order_release);
            ipc.broadcast("{\"event\":\"charge_status\",\"ok\":true}");
        } else if (new_m != ModeId::CHARGE_FG) {
            last_dock_charged.store(false, std::memory_order_release);
        }
        const bool new_ds_mode =
            (new_m == ModeId::SLEEP && deep_sleep_enabled.load(std::memory_order_acquire)) ||
            (new_m == ModeId::CHARGE_FG && deep_sleep_enabled.load(std::memory_order_acquire) &&
             charge_deep_sleep_enabled.load(std::memory_order_acquire));
        const bool old_ds_mode = (old_m == ModeId::SLEEP || old_m == ModeId::CHARGE_FG);
        if (new_ds_mode) {
            deep_sleep_worker.request_enter();
        } else if (old_ds_mode && new_m != ModeId::SLEEP && new_m != ModeId::CHARGE_FG) {
            deep_sleep_worker.request_cancel();
        }
    };
    cb.on_stop_rsp = [&](const ResolvedRsp&, const ResolvedRsp* next_rsp) {
        HwAction a;
        a.kind = HwAction::Kind::StopRsp;
        a.stop_wheels_only = (!next_rsp || !next_rsp->info.is_txt);
        action_worker.enqueue(std::move(a));
    };
    cb.on_alg_diff = [&](const std::vector<AlgSpec>& to_stop, const std::vector<AlgSpec>& to_start) {
        std::vector<AlgSpec> filtered_stop;
        filtered_stop.reserve(to_stop.size());
        for (const auto& a : to_stop) {
            if (!is_alg_pinned(a.alg_id)) filtered_stop.push_back(a);
        }
        if (filtered_stop.empty() && to_start.empty()) return;
        const uint64_t seq = alg_seq.fetch_add(1, std::memory_order_acq_rel) + 1;
        std::ostringstream os;
        os << "{\"event\":\"alg_diff\",\"alg_seq\":" << seq
           << ",\"stop\":" << algs_to_json(filtered_stop)
           << ",\"start\":" << algs_to_json(to_start) << "}";
        ipc.broadcast(os.str());
    };
    cb.on_play_rsp = [&](const ResolvedRsp& cur, const ResolvedRsp*, const std::vector<OsTimelineEvent>& os_tl) {
        const std::string& root = db.is_extra_clip(cur.info.rsp_name) ? acts_dir : mat_root;
        const std::string base = root + "/" + cur.info.rsp_name + "/" + cur.info.rsp_name;
        const std::string mp4 = cur.info.is_mp4 ? (base + ".mp4") : "";
        const std::string txt = cur.info.is_txt ? (base + ".txt") : "";
        const auto snap = engine.snapshot();
        const uint32_t mid = snap.mode_id;

        std::ostringstream os;
        os << "{\"event\":\"play_rsp\",\"mode_id\":" << mid
           << ",\"state_id\":" << snap.state_id
           << ",\"rsp_id\":" << cur.info.rsp_id
           << ",\"rsp_name\":\"" << json_mini::escape(cur.info.rsp_name) << "\""
           << ",\"is_mp4\":" << (cur.info.is_mp4 ? "true" : "false")
           << ",\"is_txt\":" << (cur.info.is_txt ? "true" : "false")
           << ",\"is_adjust_waist\":" << cur.info.is_adjust_waist
           << ",\"wake_up_threshold\":" << cur.info.wake_up_threshold
           << ",\"os_events\":" << os_tl.size()
           << ",\"algs\":" << algs_to_json(cur.algs) << "}";
        ipc.broadcast(os.str());

        if (!os_tl.empty() || cur.info.is_mp4 || cur.info.is_txt) {
            HwAction a;
            a.kind = HwAction::Kind::PlayRsp;
            a.rsp = cur;
            a.mp4_path = mp4;
            a.txt_path = txt;
            a.mode_id = mid;
            a.os_tl = os_tl;
            action_worker.enqueue(std::move(a));
        }
    };
    cb.on_th1520_mode = [&](bool fullspeed, float thresh) {
        HwAction a;
        a.kind = HwAction::Kind::Th1520Mode;
        a.th_fullspeed = fullspeed;
        a.th_thresh = thresh;
        action_worker.enqueue(std::move(a));
    };
    cb.on_doa_turn = [&](int16_t body_deg) {
        hw->turn_to_angle(body_deg);
        std::ostringstream os;
        os << "{\"event\":\"doa_turn\",\"body_deg\":" << body_deg << "}";
        ipc.broadcast(os.str());
    };
    cb.on_comm = [&](uint64_t comm_id, int32_t ev) {
        std::ostringstream os;
        os << "{\"event\":\"comm\",\"comm_id\":" << comm_id << ",\"event_code\":" << ev << "}";
        ipc.broadcast(os.str());
        if (comm_id == 0x191) {
            ipc.broadcast("{\"event\":\"charge_status\",\"ok\":false}");
        }
    };
    cb.on_taskline = [&](int32_t ev, uint32_t sid, uint32_t mid, const std::vector<int32_t>& egroups) {
        std::ostringstream os;
        os << "{\"event\":\"taskline\",\"event_code\":" << ev << ",\"state_id\":" << sid
           << ",\"mode_id\":" << mid << ",\"egroups\":[";
        for (size_t i = 0; i < egroups.size(); ++i) {
            if (i > 0) os << ",";
            os << egroups[i];
        }
        os << "]}";
        ipc.broadcast(os.str());
    };
    cb.on_poweroff = [&](int reason) {
        std::ostringstream os;
        os << "{\"event\":\"poweroff\",\"reason\":" << reason << "}";
        ipc.broadcast(os.str());
        HwAction a;
        a.kind = HwAction::Kind::ExecPoweroff;
        a.val1 = reason;
        a.flag = enable_sys_power;
        action_worker.enqueue(std::move(a));
    };
    cb.on_reboot_charge = [&]() {
        ipc.broadcast("{\"event\":\"reboot_charge\"}");
        HwAction a;
        a.kind = HwAction::Kind::ExecRebootCharge;
        a.flag = enable_sys_power;
        action_worker.enqueue(std::move(a));
    };
    cb.on_display_power = [&](bool on) {
        int saved_br = 80;
        {
            std::lock_guard<std::mutex> clk(cfg_mtx);
            display_powered = on;
            saved_br = robot_settings.brightness;
        }
        HwAction a;
        a.kind = HwAction::Kind::DisplayPower;
        a.flag = on;
        a.val1 = saved_br;
        action_worker.enqueue(std::move(a));
    };
    cb.on_charge_ui = [&](int pct, bool is_base, bool screen_awake) {
        if (is_base && !last_dock_charged.exchange(true, std::memory_order_acq_rel)) {
            ipc.broadcast("{\"event\":\"charge_status\",\"ok\":true}");
        } else if (!is_base) {
            last_dock_charged.store(false, std::memory_order_release);
        }
        // Re-engage power-save when entering CHARGE_FG from DeepSleepWorker resume (wsrc=2/3),
        // where BehaviorEngine kept mcu_sleeping_=true so on_sleep_state(true) did not re-fire.
        if (!hw->is_low_power_mode()) {
            hw->set_low_power_mode(true);
            tof_sleeping.store(true, std::memory_order_release);
            camera_sleeping.store(true, std::memory_order_release);
            ipc.broadcast("{\"event\":\"tof_sleep\",\"sleeping\":true}");
            ipc.broadcast("{\"event\":\"camera_sleep\",\"sleeping\":true}");
        }
        HwAction a;
        a.kind = HwAction::Kind::ChargeUi;
        a.val1 = pct;
        a.flag = is_base;
        a.flag2 = screen_awake;
        action_worker.enqueue(std::move(a));
    };
    cb.on_poweroff_ui = [&](bool awaiting_release) {
        HwAction a;
        a.kind = HwAction::Kind::PoweroffUi;
        a.flag = awaiting_release;
        action_worker.enqueue(std::move(a));
    };
    cb.on_sleep_state = [&](bool sleeping) {
        if (!sleeping) {
            hw->set_low_power_mode(false);
        }
        tof_sleeping.store(sleeping, std::memory_order_release);
        camera_sleeping.store(sleeping, std::memory_order_release);
        if (sleeping) {
            hw->set_low_power_mode(true);
        }
        ipc.broadcast(std::string("{\"event\":\"tof_sleep\",\"sleeping\":") +
                      (sleeping ? "true}" : "false}"));
        ipc.broadcast(std::string("{\"event\":\"camera_sleep\",\"sleeping\":") +
                      (sleeping ? "true}" : "false}"));
        HwAction a;
        a.kind = HwAction::Kind::SleepState;
        a.flag = sleeping;
        action_worker.enqueue(std::move(a));
    };
    cb.on_pick_fall_detect = [&](bool enable) {
        HwAction a;
        a.kind = HwAction::Kind::PickFallDetect;
        a.flag = enable;
        action_worker.enqueue(std::move(a));
    };
    cb.on_imu_calib_hw = [&](bool enter) {
        HwAction a;
        a.kind = HwAction::Kind::ImuCalibHw;
        a.flag = enter;
        action_worker.enqueue(std::move(a));
    };
    cb.on_lan_enter = [&]() {
        HwAction a;
        a.kind = HwAction::Kind::LanEnter;
        a.val1 = static_cast<int>(lan_enter_waist_dev.load(std::memory_order_acquire));
        action_worker.enqueue(std::move(a));
    };
    cb.on_lan_exit = [&]() {
        HwAction a;
        a.kind = HwAction::Kind::LanExit;
        action_worker.enqueue(std::move(a));
    };
    cb.on_ear_hint = [&](int32_t code, const std::string& payload) {
        std::ostringstream os;
        os << "{\"event\":\"ear_hint\",\"inner_code\":" << code
           << ",\"payload\":\"" << json_mini::escape(payload) << "\"}";
        ipc.broadcast(os.str());
    };
    cb.on_voice_brightness = [&](int val_or_delta, bool is_abs) {
        int next_br = 80;
        bool is_on = false;
        {
            std::lock_guard<std::mutex> clk(cfg_mtx);
            const int target = is_abs ? val_or_delta : (robot_settings.brightness + val_or_delta);
            next_br = std::max(10, std::min(100, target));
            robot_settings.brightness = next_br;
            is_on = display_powered;
        }
        if (is_on) {
            HwAction a;
            a.kind = HwAction::Kind::DisplayPower;
            a.flag = true;
            a.val1 = next_br;
            action_worker.enqueue(std::move(a));
        }
    };
    cb.on_voice_volume = [&](int val_or_delta, bool is_abs) {
        int next_vol = 60;
        {
            std::lock_guard<std::mutex> clk(cfg_mtx);
            const int target = is_abs ? val_or_delta : (robot_settings.volume + val_or_delta);
            // Exact match to volume::down @ 0xfe0680: voice volume floor is 10, max is 100
            next_vol = std::max(10, std::min(100, target));
            robot_settings.volume = next_vol;
        }
        HwAction a;
        a.kind = HwAction::Kind::SetVolume;
        a.val1 = next_vol;
        action_worker.enqueue(std::move(a));
    };
    engine.set_callbacks(std::move(cb));
    if (!mock_hw) {
        LowBatteryConfig disk_lbc = engine.low_battery_config();
        if (load_low_battery_cfg(config_dir + "/" + kLowBatteryCfgFileName, disk_lbc)) {
            engine.set_low_battery_config(disk_lbc);
        }
    }
    hw->set_low_battery_config(engine.low_battery_config());

    // One hald per socket: a second one must find out before it touches the hardware
    const int lock_fd = ::open((sock_path + ".lock").c_str(), O_RDWR | O_CREAT | O_CLOEXEC, 0600);
    bool locked = lock_fd >= 0 && ::flock(lock_fd, LOCK_EX | LOCK_NB) == 0;
    for (int i = 0; i < 20 && lock_fd >= 0 && !locked; ++i) { // the previous one may still be closing
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
        locked = ::flock(lock_fd, LOCK_EX | LOCK_NB) == 0;
    }
    if (!locked) {
        std::fprintf(stderr, "[hald] FATAL: another loona-hald is running on %s\n", sock_path.c_str());
        spatial_ctrl.stop();
        deep_sleep_worker.stop();
        mic_stream_worker.stop();
        capture_worker.stop();
        action_worker.stop();
        os_sched.stop_current();
        return 1;
    }

    // Start hardware backend & route async hardware events to deadlock-free event queue
    hw->start([&](const HaldEvent& ev) {
        if (g_quit.load(std::memory_order_acquire)) return;
        QueuedEvent qe;
        qe.kind = QueuedEvent::Kind::Hw;
        qe.hw_ev = ev;
        push_queued(std::move(qe));
    });
    if (!mock_hw) {
        // Clamp boot brightness to [10, 100] so a corrupted 0 in settings.ini never boots to a black screen
        hw->set_lcd_brightness(static_cast<uint8_t>(std::max(10, std::min(100, robot_settings.brightness))));
        hw->set_volume(static_cast<uint8_t>(std::max(0, std::min(100, robot_settings.volume))));
    }

    // Who drives. If that program dies, nobody else will stop the wheels. Used only on the IPC thread.
    uint64_t wheel_client[2] = {0, 0};
    uint64_t spatial_client = 0;
    auto note_wheel = [&](int side, bool moves) { wheel_client[side] = moves ? ipc.current_client() : 0; };

    // 4. Start Unix Domain Socket IPC server
    // Driving by joystick: an animation writes its own wheel speeds 100 times a second, over the joystick's.
    // So animations stop while somebody drives (remote-control mode) and come back a little later.
    constexpr int64_t kManualDeadmanMs = 1500;
    constexpr int64_t kManualIdleMs = 3000;
    std::mutex manual_mtx;
    ManualDrive manual_drive(*hw);
    std::atomic<bool> manual_active{false};
    bool manual_moving = false;
    int64_t manual_last_ms = 0;
    bool stay_holding = false; // remote-control mode and its sensors are ours, because she was told to stay
    int64_t stay_trick_ms = 0; // since when a trick somebody asked for is playing
    uint64_t stay_trick_rsp = 0;
    std::atomic<bool> manual_edge{false}; // at an edge: no way forward until the joystick is let go
    auto manual_begin = [&]() {
        std::lock_guard<std::mutex> mlk(manual_mtx);
        manual_last_ms = steady_ms();
        manual_moving = true;
        if (manual_active) return;
        {
            std::lock_guard<std::mutex> lk(eng_mtx);
            const uint32_t m = engine.snapshot().mode_id;
            if ((m == ModeId::LAN_CONTROL && !stay_holding) || m == ModeId::SLEEP || m == ModeId::CHARGE_FG ||
                m == ModeId::POWEROFF ||
                m == ModeId::UPGRADE || m == ModeId::RESTORE || m == ModeId::IMU_CALIB ||
                hw->sensor_state().charge_type != 0) {
                return;
            }
        }
        manual_active = true;
        LOONA_LOGI("hald.manual", "Somebody drives by hand");
        manual_edge.store(false);
        set_spatial_pins(true, true, true, true); // edge sensor, charger and eyes keep running
        {
            std::lock_guard<std::mutex> lk(eng_mtx);
            engine.switch_mode(ModeId::LAN_CONTROL, {}, steady_ms());
        }
        (void)action_worker.wait_idle(300); // the animation's own stop comes before the first drive command
    };
    auto manual_tick = [&]() {
        std::lock_guard<std::mutex> mlk(manual_mtx);
        if (!manual_active) return;
        const int64_t idle = steady_ms() - manual_last_ms;
        BehaviorSnapshot b;
        {
            std::lock_guard<std::mutex> lk(eng_mtx);
            b = engine.snapshot();
        }
        if (b.mode_id != ModeId::LAN_CONTROL && manual_drive.moving()) manual_drive.stop();
        if (spatial_ctrl.is_active()) { // mapping took over, the mode and the sensors are its own now
            manual_active = false;
            return;
        }
        if (manual_moving && idle >= kManualDeadmanMs) {
            manual_moving = false;
            manual_drive.stop();
        }
        if (b.mode_id == ModeId::LAN_CONTROL && idle < kManualIdleMs) return;
        manual_active = false;
        manual_edge.store(false);
        if (b.mode_id == ModeId::LAN_CONTROL && stay_put) { // driven to a new place: she stays there
            hw->stop_wheels();
            stay_holding = true;
            return;
        }
        stay_holding = false;
        if (b.mode_id == ModeId::LAN_CONTROL) {
            hw->stop_wheels();
            std::lock_guard<std::mutex> lk(eng_mtx);
            engine.switch_mode(ModeId::GROUND, {}, steady_ms());
            b = engine.snapshot();
        }
        set_spatial_pins(false, false, false, false, b.active_algs);
    };
    // Told to stay: she stands in remote-control mode, where nothing moves by itself, and goes back to it whenever she
    // would start wandering again. Mapping, the joystick, talking and tricks somebody asks for still work in between.
    auto stay_hold = [&](bool now) { // manual_mtx held
        stay_trick_ms = 0;
        if (!stay_holding) set_spatial_pins(true, true, true, true); // the eyes and the safety sensors keep running
        stay_holding = true;
        std::lock_guard<std::mutex> lk(eng_mtx);
        const uint32_t m = engine.snapshot().mode_id;
        if (now || m == ModeId::GROUND || m == ModeId::FACE) engine.switch_mode(ModeId::LAN_CONTROL, {}, steady_ms());
    };
    // Remote-control mode is deaf to her name; standing still, or just let go by who drove, she should listen
    // (eng_mtx held)
    auto stays_here = [&]() {
        return (stay_put || manual_active) && !manual_drive.moving() && engine.snapshot().mode_id == ModeId::LAN_CONTROL;
    };
    auto stay_begin = [&](bool while_charging) -> bool {
        std::lock_guard<std::mutex> mlk(manual_mtx);
        BehaviorSnapshot b;
        {
            std::lock_guard<std::mutex> lk(eng_mtx);
            b = engine.snapshot();
        }
        const bool charging = b.mode_id == ModeId::CHARGE_FG || hw->sensor_state().charge_type != 0;
        if (b.mode_id == ModeId::SLEEP || b.mode_id == ModeId::POWEROFF || b.mode_id == ModeId::UPGRADE ||
            b.mode_id == ModeId::RESTORE || b.mode_id == ModeId::IMU_CALIB || (charging && !while_charging)) {
            return false;
        }
        stay_put = true;
        if (!charging && !manual_active && !spatial_ctrl.is_active()) stay_hold(true);
        return true;
    };
    auto stay_tick = [&]() {
        std::lock_guard<std::mutex> mlk(manual_mtx);
        if (manual_active || (!stay_put && !stay_holding)) return;
        if (spatial_ctrl.is_active()) {
            stay_holding = false; // the mode and the sensors are mapping's own now
            return;
        }
        BehaviorSnapshot b;
        int low_pct = 20;
        {
            std::lock_guard<std::mutex> lk(eng_mtx);
            b = engine.snapshot();
            low_pct = engine.low_battery_config().recharge_battery;
        }
        const HardwareSensorState hs = hw->sensor_state();
        if (stay_put && hs.charge_type == 0 && hs.battery_calibrated_pct >= 0 && hs.battery_calibrated_pct <= low_pct) {
            LOONA_LOGI("hald.stay", "Battery at %d%%: free to look for the charger", hs.battery_calibrated_pct);
            stay_put = false;
        }
        if (!stay_put || b.mode_id != ModeId::LAN_CONTROL) {
            if (stay_holding) {
                stay_holding = false;
                {
                    std::lock_guard<std::mutex> lk(eng_mtx);
                    if (b.mode_id == ModeId::LAN_CONTROL) engine.switch_mode(ModeId::GROUND, {}, steady_ms());
                    b = engine.snapshot();
                }
                set_spatial_pins(false, false, false, false, b.active_algs);
            }
            if (!stay_put || (b.mode_id != ModeId::GROUND && b.mode_id != ModeId::FACE)) {
                stay_trick_ms = 0;
                return;
            }
            if (b.state_type == 0 && b.rsp_id != 0) { // a trick somebody asked for, or getting up after a fall
                const int64_t t = steady_ms();
                if (stay_trick_ms == 0) {
                    stay_trick_ms = t;
                    stay_trick_rsp = b.rsp_id;
                }
                if (t - stay_trick_ms < (b.rsp_id == stay_trick_rsp ? 60000 : 15000)) return;
            }
        }
        static int64_t pins_ms = 0; // mapping that was just stopped may still be switching the eyes and sensors off
        if (stay_holding && steady_ms() - pins_ms >= 1000) {
            pins_ms = steady_ms();
            set_spatial_pins(true, true, true, true);
        }
        if (!stay_holding) stay_hold(false);
    };
    auto manual_safety_event = [&](int32_t code) {
        // Called with eng_mtx held, so it must not take manual_mtx
        if (!manual_active.load()) return;
        if (code != EventCode::PICK_UP && code != EventCode::FALL && code != EventCode::EDGE_CLIFF) return;
        if (code == EventCode::EDGE_CLIFF) manual_edge.store(true);
        manual_drive.stop();
    };

    auto handle_req = [&](const std::string& line, uint8_t& sub_mask_out) -> std::string {
        int64_t req_id = 0;
        json_mini::get_int64(line, "id", req_id);
        std::string cmd;
        if (!json_mini::get_string(line, "cmd", cmd)) {
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing cmd\"}";
        }

        if (cmd != "ping" && cmd != "get_state" && cmd != "subscribe" &&
            cmd.rfind("get_", 0) != 0 && cmd.rfind("list_", 0) != 0 &&
            cmd != "spatial_odom" && cmd != "nav_read" && cmd != "face_theme_status") {
            deep_sleep_worker.notify_activity();
        }

        if (cmd == "ping" || cmd == "get_state") {
            BehaviorSnapshot b;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                b = engine.snapshot();
            }
            return snapshot_to_json(b, hw->sensor_state(), steady_ms() - boot_ms, req_id,
                                    hw->face_theme().status_to_json(), spatial_ctrl.is_active(), stay_put,
                                    hw->is_low_power_mode());
        }

        if (cmd == "subscribe") {
            sub_mask_out |= IpcServer::kSubEvents;
            BehaviorSnapshot b;
            uint64_t seq = 0;
            bool asleep = false;
            bool cam_asleep = false;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                b = engine.snapshot();
                seq = alg_seq.load(std::memory_order_acquire);
                asleep = tof_sleeping.load(std::memory_order_acquire);
                cam_asleep = camera_sleeping.load(std::memory_order_acquire);
            }
            const auto merged = merge_pinned_algs(b.active_algs);
            const auto ordered_algs = compute_alg_start_order(merged, {});
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"subscribed\":true,\"alg_seq\":" +
                   std::to_string(seq) + ",\"sleeping\":" + (asleep ? "true" : "false") +
                   ",\"camera_sleeping\":" + (cam_asleep ? "true" : "false") +
                   ",\"active_algs\":" + algs_to_json(ordered_algs) + "}";
        }

        if (cmd == "pin_alg") {
            int64_t aid = 0;
            int64_t attr = 0;
            bool en = true;
            if (!json_mini::get_int64(line, "alg_id", aid) || aid <= 0 || aid > 1000) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"invalid alg_id\"}";
            }
            json_mini::get_int64(line, "attr", attr);
            json_mini::get_bool(line, "enable", en);
            const AlgSpec spec{static_cast<uint32_t>(aid), static_cast<uint32_t>(std::max<int64_t>(0, attr))};
            bool changed = false;
            {
                std::lock_guard<std::mutex> plk(pin_mtx);
                auto it = std::find_if(pinned_algs.begin(), pinned_algs.end(),
                                       [&](const AlgSpec& s) { return s.alg_id == spec.alg_id; });
                if (en) {
                    if (it == pinned_algs.end()) {
                        pinned_algs.push_back(spec);
                        changed = true;
                    } else if (it->attr_id != spec.attr_id) {
                        it->attr_id = spec.attr_id;
                        changed = true;
                    }
                } else if (it != pinned_algs.end()) {
                    pinned_algs.erase(it);
                    changed = true;
                }
            }
            if (changed) {
                bool engine_needs = false;
                {
                    std::lock_guard<std::mutex> lk(eng_mtx);
                    const auto b = engine.snapshot();
                    for (const auto& a : b.active_algs) {
                        if (a.alg_id == spec.alg_id) { engine_needs = true; break; }
                    }
                }
                if (en && !engine_needs) {
                    const uint64_t seq = alg_seq.fetch_add(1, std::memory_order_acq_rel) + 1;
                    ipc.broadcast("{\"event\":\"alg_diff\",\"alg_seq\":" + std::to_string(seq) +
                                  ",\"stop\":[],\"start\":" + algs_to_json({spec}) + "}");
                } else if (!en && !engine_needs) {
                    const uint64_t seq = alg_seq.fetch_add(1, std::memory_order_acq_rel) + 1;
                    ipc.broadcast("{\"event\":\"alg_diff\",\"alg_seq\":" + std::to_string(seq) +
                                  ",\"stop\":" + algs_to_json({spec}) + ",\"start\":[]}");
                }
            }
            std::vector<AlgSpec> pin_copy;
            {
                std::lock_guard<std::mutex> plk(pin_mtx);
                pin_copy = pinned_algs;
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"pinned_algs\":" +
                   algs_to_json(pin_copy) + "}";
        }

        if (cmd == "get_deep_sleep") {
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"enabled\":" +
                   (deep_sleep_enabled.load(std::memory_order_acquire) ? "true" : "false") +
                   ",\"charge_deep_sleep\":" +
                   (charge_deep_sleep_enabled.load(std::memory_order_acquire) ? "true" : "false") + "}";
        }

        if (cmd == "set_deep_sleep") {
            bool en = false;
            const bool has_en = json_mini::get_bool(line, "enable", en);
            bool chg_en = charge_deep_sleep_enabled.load(std::memory_order_acquire);
            const bool has_chg = json_mini::get_bool(line, "charge_deep_sleep", chg_en);
            if (!has_en && !has_chg) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing enable\"}";
            }
            if (has_en) deep_sleep_enabled.store(en, std::memory_order_release);
            if (has_chg) charge_deep_sleep_enabled.store(chg_en, std::memory_order_release);
            const bool eff_en = deep_sleep_enabled.load(std::memory_order_acquire);
            const bool eff_chg = charge_deep_sleep_enabled.load(std::memory_order_acquire);
            uint32_t cur_m = 0;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                cur_m = engine.snapshot().mode_id;
            }
            const bool allow_now =
                (cur_m == ModeId::SLEEP && eff_en) ||
                (cur_m == ModeId::CHARGE_FG && eff_en && eff_chg);
            if (allow_now) {
                deep_sleep_worker.request_enter();
            } else {
                deep_sleep_worker.request_cancel();
            }
            LOONA_LOGI("hald.sleep", "deep_sleep_enabled=%d charge_deep_sleep=%d",
                       eff_en ? 1 : 0, eff_chg ? 1 : 0);
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"enabled\":" +
                   (eff_en ? "true" : "false") + ",\"charge_deep_sleep\":" +
                   (eff_chg ? "true" : "false") + "}";
        }

        if (cmd == "get_kws_threshold") {
            double cap = 0.0, eff = 0.9;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                cap = engine.kws_threshold_cap();
                eff = engine.effective_kws_threshold();
            }
            const auto hs = hw->sensor_state();
            const std::string ver_esc = json_mini::escape(hs.th1520_version);
            char buf[320];
            std::snprintf(buf, sizeof(buf),
                          "{\"id\":%lld,\"ok\":true,\"cap\":%.3f,\"effective\":%.3f,\"phrases\":%zu,\"th1520_version\":\"%.64s\"}",
                          static_cast<long long>(req_id), cap, eff, hs.th1520_kws_phrases,
                          ver_esc.c_str());
            return std::string(buf);
        }

        if (cmd == "set_kws_threshold") {
            double cap = 0.0;
            if (!json_mini::get_double(line, "threshold", cap) &&
                !json_mini::get_double(line, "cap", cap)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing threshold\"}";
            }
            double applied = 0.0, eff = 0.9;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                engine.set_kws_threshold_cap(cap);
                applied = engine.kws_threshold_cap();
                eff = engine.effective_kws_threshold();
            }
            if (!mock_hw || cli_config_dir) {
                std::lock_guard<std::mutex> dlk(disk_save_mtx);
                const std::string tmp = kws_threshold_path + ".tmp";
                std::ofstream ofs(tmp, std::ios::trunc);
                if (ofs.is_open()) {
                    char jb[96];
                    std::snprintf(jb, sizeof(jb), "{\"kws_threshold\":%.3f}\n", applied);
                    ofs << jb;
                    ofs.close();
                    if (ofs) (void)std::rename(tmp.c_str(), kws_threshold_path.c_str());
                }
            }
            LOONA_LOGI("hald.kws", "kws_threshold_cap=%.2f (effective=%.2f)", applied, eff);
            char buf[160];
            std::snprintf(buf, sizeof(buf),
                          "{\"id\":%lld,\"ok\":true,\"cap\":%.3f,\"effective\":%.3f}",
                          static_cast<long long>(req_id), applied, eff);
            return std::string(buf);
        }

        if (cmd == "set_wake_phrases") {
            std::string arr_json;
            if (!extract_nested_json_array(line, "phrases", arr_json)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"applied\":0,\"err\":\"missing phrases\"}";
            }
            std::vector<std::string> raw_objs;
            if (!extract_json_array_objects(arr_json, raw_objs) || raw_objs.empty()) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"applied\":0,\"err\":\"empty phrases\"}";
            }
            if (raw_objs.size() > 16U) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"applied\":0,\"err\":\"too many phrases\"}";
            }
            std::vector<Th1520WakePhrase> phrases;
            phrases.reserve(raw_objs.size());
            for (const auto& obj : raw_objs) {
                std::string raw_ph;
                if (!json_mini::get_string(obj, "phonemes", raw_ph)) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"applied\":0,\"err\":\"missing phonemes\"}";
                }
                std::string norm_ph;
                if (!sanitize_wake_phonemes(raw_ph, norm_ph)) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"applied\":0,\"err\":\"invalid phonemes\"}";
                }
                double off_d = 0.0;
                (void)json_mini::get_double(obj, "thresh_offset", off_d);
                if (!std::isfinite(off_d)) off_d = 0.0;
                off_d = std::max(-0.35, std::min(0.35, off_d));
                int64_t maj_i = 1;
                (void)json_mini::get_int64(obj, "major", maj_i);
                Th1520WakePhrase wp;
                wp.phonemes = std::move(norm_ph);
                wp.thresh_offset = static_cast<float>(off_d);
                wp.major = (maj_i == 0) ? 0 : 1;
                phrases.push_back(std::move(wp));
            }
            float thresh = -1.0f;
            double th_d = -1.0;
            if (json_mini::get_double(line, "thresh", th_d) && std::isfinite(th_d) && th_d > 0.0) {
                thresh = static_cast<float>(std::max(0.35, std::min(0.98, th_d)));
            }
            size_t applied = 0;
            const bool ok = hw->set_th1520_wake_phrases(phrases, thresh, &applied);
            if (!ok) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"applied\":" +
                       std::to_string(applied) + ",\"err\":\"th1520 set_wake_phrases failed\"}";
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"applied\":" +
                   std::to_string(applied) + "}";
        }

        if (cmd == "mic_stream") {
            sub_mask_out |= IpcServer::kSubMic;
            capture_worker.cancel();
            mic_stream_worker.enable(true);
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"streaming\":true,\"sample_rate\":" +
                   std::to_string(hw->audio_sample_rate()) + ",\"has_mic\":" +
                   (hw->has_mic_capture() ? "true" : "false") + "}";
        }

        if (cmd == "stop_mic_stream") {
            sub_mask_out &= static_cast<uint8_t>(~IpcServer::kSubMic);
            if (ipc.mic_subscriber_count() <= 1U) {
                mic_stream_worker.enable(false);
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"streaming\":false}";
        }

        if (cmd == "inject_event") {
            int64_t code = 0;
            if (!json_mini::get_int64(line, "event_code", code)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing event_code\"}";
            }
            std::string hex;
            json_mini::get_string(line, "param_hex", hex);
            auto param = json_mini::from_hex(hex);
            if (spatial_ctrl.is_active()) {
                bool is_cliff = false;
                if (const char* pre_reason = spatial_preempt_reason_for_event(static_cast<int32_t>(code), is_cliff)) {
                    if (!is_cliff || spatial_ctrl.should_preempt_on_cliff()) {
                        spatial_ctrl.preempt(pre_reason, is_cliff);
                    }
                }
            }
            manual_safety_event(static_cast<int32_t>(code));
            bool handled = false;
            BehaviorSnapshot b;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                handled = engine.handle_response_event(static_cast<int32_t>(code), param, steady_ms());
                b = engine.snapshot();
            }
            if (is_observable_sensor_event(static_cast<int32_t>(code))) {
                ipc.broadcast("{\"event\":\"sensor_event\",\"code\":" + std::to_string(code) +
                              ",\"is_inner\":false,\"handled\":" + (handled ? "true" : "false") +
                              ",\"param_hex\":\"" + json_mini::escape(hex) +
                              "\",\"mode_id\":" + std::to_string(b.mode_id) +
                              ",\"state_id\":" + std::to_string(b.state_id) + "}");
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"handled\":" +
                   (handled ? "true" : "false") + ",\"mode_id\":" + std::to_string(b.mode_id) +
                   ",\"state_id\":" + std::to_string(b.state_id) +
                   ",\"rsp_id\":" + std::to_string(b.rsp_id) + "}";
        }

        if (cmd == "inject_inner") {
            int64_t code = 0;
            if (!json_mini::get_int64(line, "inner_code", code)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing inner_code\"}";
            }
            std::vector<uint8_t> param;
            double score = 0.0;
            std::string phex;
            if (json_mini::get_double(line, "score", score)) {
                float f = static_cast<float>(score);
                param.resize(4);
                std::memcpy(param.data(), &f, 4);
            } else if (json_mini::get_string(line, "param_hex", phex) && !phex.empty()) {
                param = json_mini::from_hex(phex);
            }
            int64_t doa_raw = -1;
            bool has_doa = json_mini::get_int64(line, "doa_raw", doa_raw) && doa_raw >= 0;
            int16_t doa_deg = has_doa ? th1520_doa_raw_to_body_deg(static_cast<uint16_t>(doa_raw)) : 0;
            const int64_t ev_now_ms = steady_ms();
            bool handled = false;
            BehaviorSnapshot b;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                const double rsp_t = engine.current_rsp_wake_up_threshold();
                const double own_audio_floor = (static_cast<int32_t>(code) == EventCode::INNER_WAKEUP_CON)
                                                   ? compute_own_audio_kws_floor(ev_now_ms, rsp_t, engine.kws_threshold_cap()).floor
                                                   : 0.0;
                if (static_cast<int32_t>(code) == EventCode::INNER_WAKEUP_CON && (spatial_ctrl.is_active() || stays_here())) {
                    float sc_pre = 0.0f;
                    if (param.size() >= 4) std::memcpy(&sc_pre, param.data(), 4);
                    if (th1520_kws_passes_threshold(sc_pre, engine.effective_kws_threshold(own_audio_floor))) {
                        if (spatial_ctrl.is_active()) spatial_ctrl.preempt("kws_wakeup");
                        engine.switch_mode(ModeId::GROUND, {}, ev_now_ms);
                    }
                }
                handled = engine.handle_inner_event(static_cast<int32_t>(code), param,
                                                    ev_now_ms, has_doa, doa_deg, own_audio_floor);
                b = engine.snapshot();
            }
            if (static_cast<int32_t>(code) == EventCode::INNER_WAKEUP_CON) {
                float sc = 0.0f;
                if (param.size() >= 4) std::memcpy(&sc, param.data(), 4);
                std::ostringstream kos;
                kos << "{\"event\":\"kws_wakeup\",\"score\":" << sc
                    << ",\"passed\":" << (handled ? "true" : "false")
                    << ",\"has_doa\":" << (has_doa ? "true" : "false")
                    << ",\"doa_deg\":" << doa_deg
                    << ",\"mode_id\":" << b.mode_id
                    << ",\"state_id\":" << b.state_id << "}";
                ipc.broadcast(kos.str());
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"handled\":" +
                   (handled ? "true" : "false") + ",\"mode_id\":" + std::to_string(b.mode_id) +
                   ",\"state_id\":" + std::to_string(b.state_id) +
                   ",\"rsp_id\":" + std::to_string(b.rsp_id) + "}";
        }

        if (cmd == "switch_mode") {
            int64_t mid = 0;
            if (!json_mini::get_int64(line, "mode_id", mid) || mid < 0 || mid > 0xFFFFFFFFLL) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"invalid mode_id\"}";
            }
            std::string phex;
            json_mini::get_string(line, "param_hex", phex);
            auto mparam = json_mini::from_hex(phex);
            int64_t face_cd_ms = 0;
            (void)json_mini::get_int64(line, "face_cooldown_ms", face_cd_ms);
            if (face_cd_ms < 0) face_cd_ms = 0;
            if (face_cd_ms > 300000LL) face_cd_ms = 300000LL;
            bool ok = false;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                const int64_t now = steady_ms();
                ok = engine.switch_mode(static_cast<uint32_t>(mid), mparam, now);
                if (ok && face_cd_ms > 0 && static_cast<uint32_t>(mid) == ModeId::GROUND) {
                    engine.set_face_reentry_cooldown(face_cd_ms, now);
                }
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") + "}";
        }

        if (cmd == "switch_state") {
            int64_t sid = 0;
            if (!json_mini::get_int64(line, "state_id", sid) || sid < 0 || sid > 0xFFFFFFFFLL) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"invalid state_id\"}";
            }
            bool ok = false;
            BehaviorSnapshot b;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                ok = engine.switch_state_direct(static_cast<uint32_t>(sid), steady_ms());
                b = engine.snapshot();
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") +
                   ",\"mode_id\":" + std::to_string(b.mode_id) +
                   ",\"state_id\":" + std::to_string(b.state_id) +
                   ",\"rsp_id\":" + std::to_string(b.rsp_id) + "}";
        }

        if (cmd == "play_rsp") {
            int64_t rid = 0;
            if (!json_mini::get_int64(line, "rsp_id", rid) || rid < 0) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"invalid rsp_id\"}";
            }
            bool ok = false;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                ok = engine.force_play_rsp(static_cast<uint64_t>(rid), steady_ms());
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") + "}";
        }

        if (cmd == "set_personality") {
            int64_t b = 0, vf = 0;
            const bool has_b = json_mini::get_int64(line, "behavior", b);
            const bool has_vf = json_mini::get_int64(line, "version_flag", vf);
            int now_b = 0, now_vf = 0;
            if (!has_b && !has_vf) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing behavior/version_flag\"}";
            }
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                const int cur_tb = engine.target_behavior();
                const int cur_vf = (cur_tb >= 10) ? 1 : 0;
                const int cur_b = cur_tb - cur_vf * 10;
                const int nb = has_b ? static_cast<int>(std::max<int64_t>(0, std::min<int64_t>(2, b))) : cur_b;
                const int nvf = has_vf ? ((vf == 1) ? 1 : 0) : cur_vf;
                engine.set_personality(nb, nvf);
                now_b = nb;
                now_vf = nvf;
            }
            if (!mock_hw || cli_config_dir) { // or the next restart brings the old one back
                std::lock_guard<std::mutex> dlk(disk_save_mtx);
                if (!save_personality_cfg(config_dir, now_b, now_vf)) {
                    std::fprintf(stderr, "[hald] Warning: failed to persist the personality in %s\n", config_dir.c_str());
                }
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
        }

        // Fast NavigationRead bridge (used by loona-perceptiond)
        if (cmd == "mcu_read") {
            int64_t rcmd = 0;
            json_mini::get_int64(line, "read_cmd", rcmd);
            std::vector<uint8_t> data;
            bool ok = false;
            if (rcmd == 1) {
                MotorTelemetry m{};
                if (hw->query_motors(m, 50)) {
                    data.resize(8);
                    write_le16(data.data() + 0, m.wheel_left_speed);
                    write_le16(data.data() + 2, m.wheel_right_speed);
                    write_le16(data.data() + 4, m.waist_left_angle);
                    write_le16(data.data() + 6, m.waist_right_angle);
                    ok = true;
                }
            } else if (rcmd == 4) {
                int16_t yaw = 0;
                if (hw->query_imu_yaw(yaw, 50)) {
                    data.resize(2);
                    write_le16(data.data(), yaw);
                    ok = true;
                }
            } else if (rcmd == 5) {
                // READ_COMMAND 5: teleop click coordinates (12 zero bytes when idle)
                data.assign(12, 0);
                ok = true;
            } else if (rcmd == 6) {
                std::array<uint8_t, 6> odom{};
                if (hw->query_odometry(odom, 50)) {
                    data.assign(odom.begin(), odom.end());
                    ok = true;
                }
            } else if (rcmd == 0x1036) {
                // libIMUCorrection.so callback_read(0x36) -> SPI 0x0036 (100 ms, >=4B 2xint16)
                ok = hw->send_mcu_query_raw(McuCmd::QueryImuCorr, nullptr, 0, data, 100);
            }
            const std::string dhex = json_mini::to_hex(data.data(), data.size());
            std::ostringstream os;
            os << "{\"id\":" << req_id << ",\"ok\":" << (ok ? "true" : "false")
               << ",\"data_hex\":\"" << dhex << "\"}";
            return os.str();
        }

        // Fast NavigationWrite synchronous actuator bridge (used by loona-perceptiond)
        if (cmd == "mcu_write") {
            int64_t wcmd = 0;
            json_mini::get_int64(line, "write_cmd", wcmd);
            std::string hex;
            json_mini::get_string(line, "data_hex", hex);
            auto d = json_mini::from_hex(hex);
            bool ok = false;
            const bool moves = std::any_of(d.begin(), d.end(), [](uint8_t x) { return x != 0; });
            if (wcmd == 1 || wcmd == 2) note_wheel(static_cast<int>(wcmd - 1), moves);
            if (wcmd == 18 || wcmd == 38 || wcmd == 0x1009) note_wheel(0, moves);
            if (wcmd == 1 && d.size() >= 2) {
                ok = hw->set_wheel_left_speed(read_le16(d.data()));
            } else if (wcmd == 2 && d.size() >= 2) {
                ok = hw->set_wheel_right_speed(read_le16(d.data()));
            } else if (wcmd == 3 && d.size() >= 2) {
                // Exact match to NavigationWrite::write @ 0xfa54e0: pass raw 2B LE waist angle
                ok = hw->is_mock() ? hw->set_waist_left_angle(read_le16(d.data()))
                                   : hw->send_mcu_raw(McuCmd::WaistLeftSetAngle, d.data(), 2);
            } else if (wcmd == 4 && d.size() >= 2) {
                ok = hw->is_mock() ? hw->set_waist_right_angle(read_le16(d.data()))
                                   : hw->send_mcu_raw(McuCmd::WaistRightSetAngle, d.data(), 2);
            } else if (wcmd == 13 && !d.empty()) {
                ok = hw->lock_wheel_left(d[0] != 0);
            } else if (wcmd == 14 && !d.empty()) {
                ok = hw->lock_wheel_right(d[0] != 0);
            } else if (wcmd == 18 && !d.empty() && d.size() <= 64U) {
                ok = hw->send_mcu_raw(McuCmd::WheelTurn, d.data(), d.size());
            } else if (wcmd == 29 || wcmd == 30) {
                // Exact match to NavigationWrite::write_entry @ 0xfa6898 / 0xfa7904 (.rodata 0x126c428/440):
                // SPI cmd_id = 0x01 22-byte payload: int16[11]{0..0, 500, (wcmd==29 ? 1 : 0), 0,0,0}
                uint8_t p22[22]{};
                write_le16(p22 + 12, 500);
                write_le16(p22 + 14, (wcmd == 29) ? 1 : 0);
                ok = hw->send_mcu_raw(McuCmd::ScriptLine, p22, sizeof(p22));
            } else if (wcmd == 38 && !d.empty() && d.size() <= 64U) {
                ok = hw->send_mcu_raw(McuCmd::WheelDirect, d.data(), d.size());
            } else if (wcmd == 45 && !d.empty() && d.size() <= 64U) {
                // Exact match to NavigationWrite::write @ 0xfa54e0: raw ear bytes to cmd 0x11
                ok = hw->is_mock() ? (d.size() >= 2 && hw->set_ear_left_angle(read_le16(d.data())))
                                   : hw->send_mcu_raw(McuCmd::EarLeftSetAngle, d.data(), d.size());
            } else if (wcmd == 46 && !d.empty() && d.size() <= 64U) {
                ok = hw->is_mock() ? (d.size() >= 2 && hw->set_ear_right_angle(read_le16(d.data())))
                                   : hw->send_mcu_raw(McuCmd::EarRightSetAngle, d.data(), d.size());
            } else if (wcmd == 0x1001 && d.size() == 22U) {
                // libloona_game.so LaserTrack state 2: exact 22B SPI cmd_id 0x0001
                ok = hw->send_mcu_raw(McuCmd::ScriptLine, d.data(), d.size());
            } else if (wcmd == 0x1009 && d.size() == 4U) {
                // libloona_game.so Hacking/LaserTrack state 2: exact 4B SPI cmd_id 0x0009 (int32_le angle)
                ok = hw->send_mcu_raw(McuCmd::WheelTurn, d.data(), d.size());
            } else if (wcmd == 0x1015 && d.size() == 2U) {
                // libIMUCorrection.so callback_write(0x15): exact 2B SPI cmd_id 0x0015 ({0,0})
                ok = hw->send_mcu_raw(McuCmd::WheelDirect, d.data(), d.size());
            } else if (wcmd == 0x1019 && d.size() == 4U) {
                // libIMUCorrection.so callback_write(0x19): exact 4B SPI cmd_id 0x0019 (2xint16)
                ok = hw->send_mcu_raw(McuCmd::ImuCorrCmd19, d.data(), d.size());
            } else if (wcmd == 0x102a && d.size() == 4U) {
                // libIMUCorrection.so waist_motor_smooth_rotation(0x2a): exact 4B 2xint16 -> clamped waist angles
                ok = hw->set_waist_angles(read_le16(d.data()), read_le16(d.data() + 2));
            } else if (wcmd == 0x1047 && !d.empty()) {
                ok = hw->set_follow_mode(d[0] != 0);
            } else if (wcmd == 0x1048 && !d.empty()) {
                ok = hw->set_odom_mode(d[0] != 0);
            }
            char buf[64];
            std::snprintf(buf, sizeof(buf), "{\"id\":%lld,\"ok\":%s}",
                          static_cast<long long>(req_id), ok ? "true" : "false");
            return std::string(buf);
        }

        if (cmd == "manual_drive") { // joystick or keys: +v_mps forward, +w_radps to the left
            double v = 0.0, w = 0.0;
            int64_t ttl = 500;
            json_mini::get_double(line, "v_mps", v);
            json_mini::get_double(line, "w_radps", w);
            json_mini::get_int64(line, "ttl_ms", ttl);
            const auto refuse = [&](const char* why) {
                manual_drive.stop();
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"" + why + "\"}";
            };
            const bool go = std::fabs(v) > 1e-3 || std::fabs(w) > 1e-3;
            note_wheel(0, go);
            note_wheel(1, go);
            if (go) {
                if (hw->sensor_state().posture_raw != 0) return refuse("lifted");
                if (spatial_ctrl.is_active()) spatial_ctrl.preempt("manual_drive");
                manual_begin();
                if (manual_edge.load() && v > 0.0) return refuse("edge");
                manual_drive.drive(v, w, static_cast<int>(std::max<int64_t>(100, std::min<int64_t>(1500, ttl))));
            } else {
                std::lock_guard<std::mutex> mlk(manual_mtx);
                manual_moving = false;
                manual_last_ms = steady_ms();
                manual_edge.store(false);
                manual_drive.stop();
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
        }

        if (cmd == "set_motors") {
            auto clamp_i16 = [](int64_t v, int16_t lo, int16_t hi) -> int16_t {
                if (v < static_cast<int64_t>(lo)) return lo;
                if (v > static_cast<int64_t>(hi)) return hi;
                return static_cast<int16_t>(v);
            };
            int64_t wl = 0, wr = 0, wst_l = -1, wst_r = -1, ear_l = -1, ear_r = -1;
            const bool has_wl = json_mini::get_int64(line, "wheel_l", wl);
            const bool has_wr = json_mini::get_int64(line, "wheel_r", wr);
            // Dancing to music is only decoration: it never moves anything while somebody else drives or she must stay
            bool background = false;
            json_mini::get_bool(line, "background", background);
            if (background && (spatial_ctrl.is_active() || manual_active || stay_put)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"busy\"}";
            }
            if (has_wl) note_wheel(0, wl != 0);
            if (has_wr) note_wheel(1, wr != 0);
            // Somebody took the joystick: mapping must let go, or two controllers would fight over the wheels
            if (((has_wl && wl != 0) || (has_wr && wr != 0)) && spatial_ctrl.is_active()) {
                spatial_ctrl.preempt("manual_drive");
            }
            bool manual = false;
            json_mini::get_bool(line, "manual", manual);
            if (manual && has_wl && has_wr) {
                if (wl != 0 || wr != 0) {
                    manual_begin();
                    if (manual_edge.load() && wl + wr > 0) {
                        hw->stop_wheels();
                        return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"edge\"}";
                    }
                } else {
                    std::lock_guard<std::mutex> mlk(manual_mtx);
                    manual_moving = false;
                    manual_last_ms = steady_ms();
                    manual_edge.store(false);
                }
            }
            if ((has_wl || has_wr) && manual_drive.moving()) manual_drive.stop();
            if (has_wl && has_wr) {
                hw->set_wheel_speeds_full(clamp_i16(wl, kWheelDevMin, kWheelDevMax),
                                          clamp_i16(wr, kWheelDevMin, kWheelDevMax));
            } else if (has_wl) {
                hw->set_wheel_left_speed(clamp_i16(wl, kWheelDevMin, kWheelDevMax));
            } else if (has_wr) {
                hw->set_wheel_right_speed(clamp_i16(wr, kWheelDevMin, kWheelDevMax));
            }
            const bool has_wst_l = json_mini::get_int64(line, "waist_l", wst_l);
            const bool has_wst_r = json_mini::get_int64(line, "waist_r", wst_r);
            if (has_wst_l && has_wst_r) {
                hw->set_waist_angles(clamp_i16(wst_l, kWaistAngleMin, kWaistAngleMax),
                                     clamp_i16(wst_r, kWaistAngleMin, kWaistAngleMax));
            } else if (has_wst_l) {
                hw->set_waist_left_angle(clamp_i16(wst_l, kWaistAngleMin, kWaistAngleMax));
            } else if (has_wst_r) {
                hw->set_waist_right_angle(clamp_i16(wst_r, kWaistAngleMin, kWaistAngleMax));
            }
            const bool has_ear_l = json_mini::get_int64(line, "ear_l", ear_l);
            const bool has_ear_r = json_mini::get_int64(line, "ear_r", ear_r);
            if (has_ear_l && has_ear_r) {
                hw->set_ear_angles(clamp_i16(ear_l, kEarAngleMin, kEarAngleMax),
                                   clamp_i16(ear_r, kEarAngleMin, kEarAngleMax));
            } else if (has_ear_l) {
                hw->set_ear_left_angle(clamp_i16(ear_l, kEarAngleMin, kEarAngleMax));
            } else if (has_ear_r) {
                hw->set_ear_right_angle(clamp_i16(ear_r, kEarAngleMin, kEarAngleMax));
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
        }

        if (cmd == "set_leds") {
            int64_t l = 0, r = 0;
            json_mini::get_int64(line, "left", l);
            json_mini::get_int64(line, "right", r);
            bool ok = hw->set_ear_leds(static_cast<uint8_t>(std::max<int64_t>(0, std::min<int64_t>(100, l))),
                                       static_cast<uint8_t>(std::max<int64_t>(0, std::min<int64_t>(100, r))));
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") + "}";
        }

        if (cmd == "set_brightness") {
            int64_t val = 80;
            if (!json_mini::get_int64(line, "brightness", val)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing brightness\"}";
            }
            const uint8_t clamped = static_cast<uint8_t>(std::max<int64_t>(10, std::min<int64_t>(100, val)));
            // Non-blocking enqueue so IpcServer never stalls on HwActionWorker while saving settings.ini
            RobotSettings snap_s;
            bool is_on = false;
            {
                std::lock_guard<std::mutex> clk(cfg_mtx);
                robot_settings.brightness = clamped;
                snap_s = robot_settings;
                is_on = display_powered;
                if (is_on) {
                    HwAction a;
                    a.kind = HwAction::Kind::DisplayPower;
                    a.flag = true;
                    a.val1 = clamped;
                    action_worker.enqueue(std::move(a));
                }
            }
            if (!mock_hw) {
                std::lock_guard<std::mutex> dlk(disk_save_mtx);
                if (!save_settings_ini(settings_ini_path, snap_s)) {
                    LOONA_LOGW("hald.cfg", "Failed to persist %s", settings_ini_path.c_str());
                }
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"brightness\":" + std::to_string(clamped) + "}";
        }

        if (cmd == "get_brightness") {
            int saved_br = 80;
            bool is_on = true;
            {
                std::lock_guard<std::mutex> clk(cfg_mtx);
                saved_br = robot_settings.brightness;
                is_on = display_powered;
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"brightness\":" +
                   std::to_string(saved_br) + ",\"display_powered\":" + (is_on ? "true" : "false") + "}";
        }

        if (cmd == "set_volume") {
            int64_t val = 60;
            if (!json_mini::get_int64(line, "volume", val)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing volume\"}";
            }
            const uint8_t clamped = static_cast<uint8_t>(std::max<int64_t>(0, std::min<int64_t>(100, val)));
            const bool ok = hw->set_volume(clamped);
            if (ok) {
                RobotSettings snap_s;
                {
                    std::lock_guard<std::mutex> clk(cfg_mtx);
                    robot_settings.volume = clamped;
                    snap_s = robot_settings;
                }
                if (!mock_hw) {
                    std::lock_guard<std::mutex> dlk(disk_save_mtx);
                    if (!save_settings_ini(settings_ini_path, snap_s)) {
                        std::fprintf(stderr, "[hald] Warning: failed to persist %s\n", settings_ini_path.c_str());
                    }
                }
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") +
                   ",\"volume\":" + std::to_string(clamped) + "}";
        }

        if (cmd == "get_volume") {
            uint8_t vol = 60;
            const bool ok = hw->get_volume(vol);
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") +
                   ",\"volume\":" + std::to_string(vol) + "}";
        }

        if (cmd == "get_audio_boost") {
            char buf[128];
            std::snprintf(buf, sizeof(buf), "{\"id\":%lld,\"ok\":true,\"audio_boost\":%.2f}",
                          static_cast<long long>(req_id), static_cast<double>(hw->get_audio_boost()));
            return std::string(buf);
        }

        if (cmd == "set_audio_boost") {
            double bval = 1.6;
            if (!json_mini::get_double(line, "audio_boost", bval) &&
                !json_mini::get_double(line, "boost", bval)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing audio_boost\"}";
            }
            hw->set_audio_boost(static_cast<float>(bval));
            const float applied = hw->get_audio_boost();
            if (!mock_hw) {
                std::lock_guard<std::mutex> dlk(disk_save_mtx);
                const std::string tmp = audio_boost_path + ".tmp";
                std::ofstream ofs(tmp, std::ios::trunc);
                if (ofs.is_open()) {
                    char jb[96];
                    std::snprintf(jb, sizeof(jb), "{\"audio_boost\":%.2f}\n", static_cast<double>(applied));
                    ofs << jb;
                    ofs.close();
                    if (ofs) (void)std::rename(tmp.c_str(), audio_boost_path.c_str());
                }
            }
            LOONA_LOGI("hald.audio", "audio_boost=%.2fx (tts=%.2fx)",
                       static_cast<double>(applied), static_cast<double>(applied * 1.65f));
            char buf[128];
            std::snprintf(buf, sizeof(buf), "{\"id\":%lld,\"ok\":true,\"audio_boost\":%.2f}",
                          static_cast<long long>(req_id), static_cast<double>(applied));
            return std::string(buf);
        }

        if (cmd == "get_low_battery_config") {
            LowBatteryConfig cur_lbc;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                cur_lbc = engine.low_battery_config();
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"config\":" +
                   low_battery_cfg_to_json(cur_lbc) + "}";
        }

        if (cmd == "set_low_battery_config") {
            // Support both flat keys and nested {"config": {...}} payload
            std::string cfg_json;
            const std::string& src_json =
                extract_nested_json_object(line, "config", cfg_json) ? cfg_json : line;
            LowBatteryConfig cur_lbc;
            bool changed = false;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                cur_lbc = engine.low_battery_config();
                changed = update_low_battery_cfg_from_json(src_json, cur_lbc);
                if (changed) {
                    engine.set_low_battery_config(cur_lbc, steady_ms());
                }
            }
            if (changed) {
                hw->set_low_battery_config(cur_lbc);
                if (!mock_hw) {
                    const std::string lbc_path = config_dir + "/" + kLowBatteryCfgFileName;
                    std::lock_guard<std::mutex> dlk(disk_save_mtx);
                    if (!save_low_battery_cfg(lbc_path, cur_lbc)) {
                        std::fprintf(stderr, "[hald] Warning: failed to persist %s\n", lbc_path.c_str());
                    }
                }
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (changed ? "true" : "false") +
                   ",\"config\":" + low_battery_cfg_to_json(cur_lbc) + "}";
        }

        if (cmd == "vivideyes_shm") {
            // Validated 2-slot ping-pong persistent zero-syscall mmap handoff (320x240 NV12)
            std::string shm_path;
            if (!json_mini::get_string(line, "path", shm_path)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing path\"}";
            }
            int64_t slot = 0;
            int64_t gen = 0;
            json_mini::get_int64(line, "slot", slot);
            json_mini::get_int64(line, "gen", gen);
            const bool ok = vivid_shm_cache.present(shm_path, static_cast<int>(slot), gen, *hw);
            char buf[64];
            std::snprintf(buf, sizeof(buf), "{\"id\":%lld,\"ok\":%s}",
                          static_cast<long long>(req_id), ok ? "true" : "false");
            return std::string(buf);
        }

        if (cmd == "show_screen_nv12") {
            // Present a 320x240 NV12 frame (115,200 B) from safe /tmp file directly onto MIPI LCD (Web Screen Studio)
            std::string spath;
            if (!json_mini::get_string(line, "path", spath) || !is_safe_tmp_output_path(spath)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unsafe path\"}";
            }
            char resolved[PATH_MAX];
            if (!::realpath(spath.c_str(), resolved) || !is_safe_tmp_output_path(resolved)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unresolvable path\"}";
            }
            constexpr size_t kFrameBytes = 320U * 240U * 3U / 2U;
            int fd = ::open(resolved, O_RDONLY | O_CLOEXEC);
            if (fd < 0) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"open failed\"}";
            }
            std::vector<uint8_t> nv12(kFrameBytes);
            size_t got = 0;
            while (got < kFrameBytes) {
                ssize_t n = ::read(fd, nv12.data() + got, kFrameBytes - got);
                if (n <= 0) {
                    if (n < 0 && errno == EINTR) continue;
                    break;
                }
                got += static_cast<size_t>(n);
            }
            ::close(fd);
            bool ok = (got == kFrameBytes) && hw->present_status_nv12_320x240(nv12.data());
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") + "}";
        }

        if (cmd == "get_face_theme") {
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"theme\":" +
                   hw->face_theme().status_to_json() + "}";
        }

        if (cmd == "set_face_theme") {
            FaceThemeConfig cfg = hw->face_theme().get_config();
            std::string sv;
            bool bv = false;
            int64_t iv = 0;
            double dv = 0.0;
            bool persist_cfg = false;

            if (json_mini::get_string(line, "pack", sv)) {
                FacePack pk;
                if (face_pack_from_str(sv, pk)) { cfg.pack = pk; persist_cfg = true; }
            }
            if (json_mini::get_string(line, "palette", sv)) {
                FacePalette pl;
                if (face_palette_from_str(sv, pl)) { cfg.palette = pl; persist_cfg = true; }
            }
            if (json_mini::get_string(line, "mode", sv)) {
                FaceThemeMode md;
                if (face_mode_from_str(sv, md)) { cfg.mode = md; persist_cfg = true; }
            }
            if (json_mini::get_bool(line, "lock_pack", bv))          { cfg.lock_pack = bv; persist_cfg = true; }
            if (json_mini::get_bool(line, "lock_palette", bv))       { cfg.lock_palette = bv; persist_cfg = true; }
            if (json_mini::get_int64(line, "shuffle_interval_s", iv)) {
                cfg.shuffle_interval_s = static_cast<int>(iv); persist_cfg = true;
            }
            if (json_mini::get_double(line, "intensity", dv)) {
                cfg.intensity = static_cast<float>(dv); persist_cfg = true;
            }
            if (json_mini::get_int64(line, "fx_scanlines", iv)) { cfg.fx.scanlines = static_cast<int8_t>(iv); persist_cfg = true; }
            if (json_mini::get_int64(line, "fx_sparkles", iv))  { cfg.fx.sparkles  = static_cast<int8_t>(iv); persist_cfg = true; }
            if (json_mini::get_int64(line, "fx_blush", iv))     { cfg.fx.blush     = static_cast<int8_t>(iv); persist_cfg = true; }
            if (json_mini::get_int64(line, "fx_aura", iv))      { cfg.fx.aura      = static_cast<int8_t>(iv); persist_cfg = true; }

            if (persist_cfg) {
                hw->face_theme().set_config(cfg);
                std::lock_guard<std::mutex> dlk(disk_save_mtx);
                (void)hw->face_theme().save_json_file(face_theme_path);
            }
            if (json_mini::get_bool(line, "music_playing", bv)) {
                theme_music_playing.store(bv, std::memory_order_release);
                hw->face_theme().notify_music_state(bv);
                hw->set_background_gain(bv ? 0.5f : 1.0f); // her own sounds at half, the music as loud as it was set
            }
            if (json_mini::get_bool(line, "live_active", bv)) {
                theme_live_active.store(bv, std::memory_order_release);
            }
            if (json_mini::get_bool(line, "trigger_pet", bv) && bv)   hw->face_theme().notify_petting();
            if (json_mini::get_bool(line, "trigger_tap", bv) && bv)   hw->face_theme().notify_tap();
            if (json_mini::get_bool(line, "trigger_voice", bv) && bv) hw->face_theme().notify_voice_wake();

            const std::string tj = hw->face_theme().status_to_json();
            if (persist_cfg) {
                ipc.broadcast("{\"event\":\"face_theme_changed\",\"theme\":" + tj + "}");
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"theme\":" + tj + "}";
        }

        if (cmd == "randomize_face_theme") {
            bool keep_locked = true;
            json_mini::get_bool(line, "keep_locked", keep_locked);
            (void)hw->face_theme().randomize_now(keep_locked);
            {
                std::lock_guard<std::mutex> dlk(disk_save_mtx);
                (void)hw->face_theme().save_json_file(face_theme_path);
            }
            const std::string tj = hw->face_theme().status_to_json();
            ipc.broadcast("{\"event\":\"face_theme_changed\",\"theme\":" + tj + "}");
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"theme\":" + tj + "}";
        }

        if (cmd == "get_face_preview") {
            std::string out_path = "/tmp/loona_face_preview.bmp";
            std::string req_path;
            if (json_mini::get_string(line, "path", req_path) && !req_path.empty()) {
                if (!is_safe_tmp_output_path(req_path)) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unsafe path\"}";
                }
                out_path = req_path;
            }
            std::string req_pack, req_pal;
            const bool got_pack = json_mini::get_string(line, "pack", req_pack);
            const bool got_pal  = json_mini::get_string(line, "palette", req_pal);
            const bool has_synth_req = (got_pack && !req_pack.empty()) || (got_pal && !req_pal.empty());
            std::vector<uint8_t> bmp;
            bool is_live = false;
            if (has_synth_req) {
                const auto cur = hw->face_theme().get_status();
                FacePack pk = cur.effective_pack;
                FacePalette pl = cur.effective_palette;
                if (!req_pack.empty()) face_pack_from_str(req_pack, pk);
                if (!req_pal.empty())  face_palette_from_str(req_pal, pl);
                const double t_now = static_cast<double>(steady_ms() - boot_ms) * 0.001;
                FaceThemeEngine::render_synthetic_preview_bmp(pk, pl, t_now, bmp);
            } else {
                is_live = hw->face_theme().get_preview_bmp(bmp);
                if (!is_live) {
                    const auto cur = hw->face_theme().get_status();
                    const double t_now = static_cast<double>(steady_ms() - boot_ms) * 0.001;
                    FaceThemeEngine::render_synthetic_preview_bmp(cur.effective_pack, cur.effective_palette, t_now, bmp);
                }
            }
            const std::string tmp_p = out_path + ".tmp." + std::to_string(getpid());
            int fd = ::open(tmp_p.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
            bool wrote = false;
            if (fd >= 0) {
                size_t off = 0;
                while (off < bmp.size()) {
                    ssize_t n = ::write(fd, bmp.data() + off, bmp.size() - off);
                    if (n <= 0) { if (n < 0 && errno == EINTR) continue; break; }
                    off += static_cast<size_t>(n);
                }
                ::close(fd);
                if (off == bmp.size() && std::rename(tmp_p.c_str(), out_path.c_str()) == 0) {
                    wrote = true;
                } else {
                    ::unlink(tmp_p.c_str());
                }
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (wrote ? "true" : "false") +
                   ",\"path\":\"" + json_mini::escape(out_path) + "\",\"bytes\":" + std::to_string(bmp.size()) +
                   ",\"live\":" + (is_live ? "true" : "false") + "}";
        }

        if (cmd == "play_audio") {
            bool clear_prior = true;
            json_mini::get_bool(line, "clear", clear_prior);
            std::string apath;
            std::string pcm_b64;
            std::vector<int16_t> decoded_s16;
            int64_t sr = 16000;
            bool is_file = false;
            bool parse_ok = false;
            if (json_mini::get_string(line, "path", apath) && !apath.empty()) {
                is_file = true;
                parse_ok = true;
            } else if (json_mini::get_string(line, "pcm_b64", pcm_b64) && !pcm_b64.empty()) {
                json_mini::get_int64(line, "sample_rate", sr);
                std::vector<uint8_t> raw;
                if (sr >= 8000 && sr <= 96000 && decode_base64(pcm_b64, raw) &&
                    raw.size() >= 2 && (raw.size() & 1U) == 0) {
                    decoded_s16.resize(raw.size() / 2U);
                    std::memcpy(decoded_s16.data(), raw.data(), raw.size());
                    parse_ok = true;
                }
            }

            bool ok = false;
            uint64_t cur_seq = 0;
            uint64_t superseded_seq = 0;
            int buf_ms = 0;
            if (parse_ok) {
                std::lock_guard<std::mutex> tlk(tts_state_mtx);
                if (clear_prior && tts_was_playing) {
                    superseded_seq = tts_seq;
                }
                ok = is_file ? hw->play_tts_file(apath, clear_prior)
                             : hw->play_tts_pcm_s16(decoded_s16.data(), decoded_s16.size(),
                                                    static_cast<int>(sr), clear_prior);
                if (ok) {
                    if (clear_prior || !tts_was_playing) {
                        cur_seq = ++tts_seq;
                    } else {
                        cur_seq = tts_seq;
                    }
                    tts_was_playing = true;
                    buf_ms = hw->tts_buffered_ms();
                } else {
                    LOONA_LOGW("hald.audio", "play_audio failed (is_file=%d path=%s samples=%zu sr=%lld)",
                               is_file ? 1 : 0, apath.c_str(), decoded_s16.size(), static_cast<long long>(sr));
                }
            }
            if (superseded_seq > 0) {
                ipc.broadcast("{\"event\":\"audio_done\",\"seq\":" + std::to_string(superseded_seq) +
                              ",\"reason\":\"stopped\"}");
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") +
                   ",\"seq\":" + std::to_string(cur_seq) +
                   ",\"tts_buffered_ms\":" + std::to_string(buf_ms) + "}";
        }

        if (cmd == "stop_audio") {
            uint64_t stopped_seq = 0;
            bool was = false;
            {
                std::lock_guard<std::mutex> tlk(tts_state_mtx);
                was = tts_was_playing || hw->is_tts_playing();
                stopped_seq = tts_seq;
                tts_was_playing = false;
                hw->stop_tts_audio();
            }
            if (was) {
                ipc.broadcast("{\"event\":\"audio_done\",\"seq\":" + std::to_string(stopped_seq) +
                              ",\"reason\":\"stopped\"}");
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
        }

        if (cmd == "audio_status") {
            char boost_s[32];
            std::snprintf(boost_s, sizeof(boost_s), "%.2f", static_cast<double>(hw->get_audio_boost()));
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"tts_playing\":" +
                   (hw->is_tts_playing() ? "true" : "false") +
                   ",\"tts_buffered_ms\":" + std::to_string(hw->tts_buffered_ms()) +
                   ",\"capturing\":" + (capture_worker.is_capturing() ? "true" : "false") +
                   ",\"has_mic\":" + (hw->has_mic_capture() ? "true" : "false") +
                   ",\"sample_rate\":" + std::to_string(hw->audio_sample_rate()) +
                   ",\"audio_boost\":" + std::string(boost_s) + "}";
        }

        if (cmd == "start_capture") {
            mic_stream_worker.enable(false);
            CaptureReq creq;
            std::string path;
            if (json_mini::get_string(line, "path", path) && !path.empty()) {
                if (!is_safe_tmp_output_path(path)) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unsafe path\"}";
                }
                creq.path = path;
            }
            int64_t v = 0;
            if (json_mini::get_int64(line, "max_ms", v))
                creq.max_ms = static_cast<int>(std::max<int64_t>(400, std::min<int64_t>(20000, v)));
            if (json_mini::get_int64(line, "silence_ms", v))
                creq.silence_ms = static_cast<int>(std::max<int64_t>(150, std::min<int64_t>(5000, v)));
            if (json_mini::get_int64(line, "start_timeout_ms", v))
                creq.start_timeout_ms = static_cast<int>(std::max<int64_t>(300, std::min<int64_t>(15000, v)));
            if (json_mini::get_int64(line, "min_speech_ms", v))
                creq.min_speech_ms = static_cast<int>(std::max<int64_t>(60, std::min<int64_t>(5000, v)));
            if (json_mini::get_int64(line, "rms_thresh", v))
                creq.rms_thresh = static_cast<int>(std::max<int64_t>(50, std::min<int64_t>(20000, v)));
            if (json_mini::get_int64(line, "echo_tail_ms", v))
                creq.echo_tail_ms = static_cast<int>(std::max<int64_t>(0, std::min<int64_t>(1500, v)));
            const uint64_t seq = capture_worker.start(std::move(creq));
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"seq\":" + std::to_string(seq) + "}";
        }

        if (cmd == "stop_capture") {
            capture_worker.cancel();
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
        }

        if (cmd == "mock_mic_speech" && hw->is_mock()) {
            // Synthesize clean speech tone + trailing silence into mock mic for offline VAD/WAV tests
            int64_t speech_ms = 500;
            int64_t silence_ms = 800;
            int64_t amp = 6000;
            json_mini::get_int64(line, "speech_ms", speech_ms);
            json_mini::get_int64(line, "silence_ms", silence_ms);
            json_mini::get_int64(line, "amp", amp);
            speech_ms = std::max<int64_t>(40, std::min<int64_t>(5000, speech_ms));
            silence_ms = std::max<int64_t>(100, std::min<int64_t>(3000, silence_ms));
            amp = std::max<int64_t>(0, std::min<int64_t>(30000, amp));
            const size_t n_sp = static_cast<size_t>(speech_ms * 16);
            const size_t n_si = static_cast<size_t>(silence_ms * 16);
            std::vector<int16_t> buf(n_sp + n_si, 0);
            for (size_t i = 0; i < n_sp; ++i) {
                buf[i] = static_cast<int16_t>(std::sin(2.0 * 3.14159265 * 440.0 * static_cast<double>(i) / 16000.0) *
                                              static_cast<double>(amp));
            }
            hw->mock_push_mic_s16(buf.data(), buf.size());
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"samples\":" + std::to_string(buf.size()) + "}";
        }

        if (cmd == "spatial_acquire") {
            // Hardware safety interlock BEFORE changing mode, pinning algs, or moving waist!
            const HardwareSensorState hs_chk = hw->sensor_state();
            if (hs_chk.charge_type != 0) {
                return "{\"id\":" + std::to_string(req_id) +
                       ",\"ok\":false,\"err\":\"charging_interlock\",\"charge_type\":" +
                       std::to_string(hs_chk.charge_type) + "}";
            }
            if (hs_chk.posture_raw != 0) {
                return "{\"id\":" + std::to_string(req_id) +
                       ",\"ok\":false,\"err\":\"posture_interlock\",\"posture\":" +
                       std::to_string(hs_chk.posture_raw) + "}";
            }
            int64_t waist_deg = 30;
            bool pin_cliff = true;
            bool pin_charge = true;
            bool pin_eyes = true;
            json_mini::get_int64(line, "waist_deg", waist_deg);
            json_mini::get_bool(line, "pin_cliff", pin_cliff);
            json_mini::get_bool(line, "pin_charge", pin_charge);
            json_mini::get_bool(line, "pin_eyes", pin_eyes);
            const int clamped_waist = static_cast<int>(std::max<int64_t>(10, std::min<int64_t>(90, waist_deg)));
            lan_enter_waist_dev.store(static_cast<int16_t>(clamped_waist * 10), std::memory_order_release);
            // Pin BEFORE switching to LAN_CONTROL so already-running alg 101 (cliff/ToF) & alg 7 (VividEyes)
            // never get stopped and restarted across the mode transition!
            manual_active.store(false);
            manual_drive.stop();
            set_spatial_pins(true, pin_cliff, pin_charge, pin_eyes);
            uint32_t prev_mode = ModeId::GROUND;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                prev_mode = engine.snapshot().mode_id;
                if (prev_mode != ModeId::LAN_CONTROL) {
                    engine.switch_mode(ModeId::LAN_CONTROL, {}, steady_ms());
                }
            }
            (void)action_worker.wait_idle(300);
            const bool ok = spatial_ctrl.acquire(clamped_waist);
            if (!ok) {
                lan_enter_waist_dev.store(400, std::memory_order_release);
                {
                    // Do not leave the robot frozen in remote-control mode with nobody controlling it
                    std::lock_guard<std::mutex> lk(eng_mtx);
                    if (prev_mode != ModeId::LAN_CONTROL && engine.snapshot().mode_id == ModeId::LAN_CONTROL) {
                        engine.switch_mode(prev_mode, {}, steady_ms());
                    }
                }
                set_spatial_pins(false, false, false, false);
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"spatial_acquire failed\"}";
            }
            spatial_client = ipc.current_client();
            return SpatialMotionController::snapshot_to_json(spatial_ctrl.take_odom(), req_id);
        }

        if (cmd == "spatial_release") {
            int64_t return_mode = 0;
            json_mini::get_int64(line, "return_mode", return_mode);
            spatial_ctrl.release();
            lan_enter_waist_dev.store(400, std::memory_order_release);
            BehaviorSnapshot b;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                if (return_mode > 0 && return_mode <= 0xFFFFFFFFLL) {
                    engine.switch_mode(static_cast<uint32_t>(return_mode), {}, steady_ms());
                }
                b = engine.snapshot();
            }
            // Unpin AFTER switching mode and keep any alg active in the destination mode (e.g. 101 & 7 in GROUND)
            set_spatial_pins(false, false, false, false, b.active_algs);
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"mode_id\":" +
                   std::to_string(b.mode_id) + ",\"state_id\":" + std::to_string(b.state_id) + "}";
        }

        if (cmd == "spatial_drive") {
            double v_mps = 0.0;
            double w_radps = 0.0;
            int64_t ttl_ms = 650;
            int64_t waist_deg = -1;
            json_mini::get_double(line, "v_mps", v_mps);
            json_mini::get_double(line, "w_radps", w_radps);
            json_mini::get_int64(line, "ttl_ms", ttl_ms);
            json_mini::get_int64(line, "waist_deg", waist_deg);
            const bool ok = spatial_ctrl.drive(v_mps, w_radps, static_cast<int>(ttl_ms), static_cast<int>(waist_deg));
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") + "}";
        }

        if (cmd == "spatial_turn") {
            double angle_deg = 0.0;
            if (!json_mini::get_double(line, "angle_deg", angle_deg)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing angle_deg\"}";
            }
            const uint64_t seq = spatial_ctrl.start_turn(angle_deg);
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (seq > 0 ? "true" : "false") +
                   ",\"turn_seq\":" + std::to_string(seq) + "}";
        }

        if (cmd == "spatial_odom") {
            return SpatialMotionController::snapshot_to_json(spatial_ctrl.take_odom(), req_id);
        }

        if (cmd == "stay") { // stand still until told otherwise
            bool enable = true;
            json_mini::get_bool(line, "enable", enable);
            bool ok = true;
            if (enable && spatial_ctrl.is_active()) spatial_ctrl.preempt("stop_cmd");
            if (enable) ok = stay_begin(true);
            else stay_put = false;
            if (enable && ok) manual_drive.stop();
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") + ",\"stay\":" +
                   (stay_put ? "true" : "false") + "}";
        }

        if (cmd == "stop") {
            bool stay = false; // and do not start again by herself
            json_mini::get_bool(line, "stay", stay);
            if (spatial_ctrl.is_active()) {
                spatial_ctrl.preempt("stop_cmd");
            }
            // The live microphone stays on for whoever still listens: a conversation may go on after "stop"
            capture_worker.cancel();
            {
                std::lock_guard<std::mutex> tlk(tts_state_mtx);
                tts_was_playing = false;
                hw->stop_tts_audio();
            }
            uint64_t stop_seq = 0;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                engine.stop_active_rsp();
                HwAction a;
                a.kind = HwAction::Kind::StopAll;
                stop_seq = action_worker.enqueue(std::move(a));
            }
            manual_drive.stop(); // immediate zero-latency wheel stop
            const bool drained = action_worker.wait_for_seq(stop_seq, 1000);
            if (stay) stay = stay_begin(false);
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (drained ? "true" : "false") + ",\"stay\":" +
                   (stay ? "true" : "false") + "}";
        }

        if (cmd == "mock_sensor" && hw->is_mock()) {
            int64_t raw_b = -1, ct = -1, tg = -1, pos = -1, wl = -1, wr = -1;
            const bool has_rb = json_mini::get_int64(line, "battery_raw", raw_b);
            const bool has_ct = json_mini::get_int64(line, "charge_type", ct);
            if (has_rb || has_ct) {
                const int rb_c = has_rb ? static_cast<int>(std::max<int64_t>(0, std::min<int64_t>(100, raw_b))) : -1;
                const int ct_c = has_ct ? static_cast<int>(std::max<int64_t>(0, std::min<int64_t>(2, ct))) : -1;
                hw->mock_set_battery(rb_c, ct_c);
            }
            if (json_mini::get_int64(line, "touch_gpio", tg)) {
                hw->mock_set_touch_gpio(static_cast<int>(std::max<int64_t>(0, std::min<int64_t>(1, tg))));
            }
            if (json_mini::get_int64(line, "posture", pos)) {
                hw->mock_set_posture(static_cast<uint8_t>(std::max<int64_t>(0, std::min<int64_t>(255, pos))));
            }
            const bool has_wl = json_mini::get_int64(line, "waist_l", wl);
            const bool has_wr = json_mini::get_int64(line, "waist_r", wr);
            if (has_wl && has_wr) {
                hw->mock_set_waist(
                    static_cast<int16_t>(std::max<int64_t>(kWaistAngleMin, std::min<int64_t>(kWaistAngleMax, wl))),
                    static_cast<int16_t>(std::max<int64_t>(kWaistAngleMin, std::min<int64_t>(kWaistAngleMax, wr))));
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
        }

        return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unknown cmd\"}";
    };

    ipc.set_client_closed_handler([&](uint64_t client) {
        if (client == wheel_client[0] || client == wheel_client[1]) {
            LOONA_LOGW("hald.ipc", "The program that was driving is gone: stopping the wheels");
            wheel_client[0] = wheel_client[1] = 0;
            manual_drive.stop();
        }
        if (client == spatial_client) {
            spatial_client = 0;
            if (!spatial_ctrl.is_active()) return;
            spatial_ctrl.preempt("client_gone");
            lan_enter_waist_dev.store(400, std::memory_order_release);
            BehaviorSnapshot b;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                if (engine.snapshot().mode_id == ModeId::LAN_CONTROL) {
                    engine.switch_mode(ModeId::GROUND, {}, steady_ms());
                }
                b = engine.snapshot();
            }
            set_spatial_pins(false, false, false, false, b.active_algs);
        }
    });

    // 4. Boot BehaviorEngine BEFORE opening IPC socket so early clients never see mode_id == 0!
    const double init_kws_cap = (kws_threshold_cap >= 0.0) ? kws_threshold_cap : (mock_hw ? 0.0 : 0.76);
    BehaviorSnapshot snap0;
    {
        const auto hs0 = hw->sensor_state();
        std::lock_guard<std::mutex> lk(eng_mtx);
        engine.set_kws_threshold_cap(init_kws_cap);
        engine.set_battery_state(hs0.battery_calibrated_pct, hs0.charge_type);
        engine.start(start_mode, steady_ms());
        snap0 = engine.snapshot();
    }

    // 5. Start Unix Domain Socket IPC server
    if (!ipc.start_ex(sock_path, handle_req)) {
        std::fprintf(stderr, "[hald] FATAL: failed to bind Unix socket %s\n", sock_path.c_str());
        spatial_ctrl.stop();
        deep_sleep_worker.stop();
        mic_stream_worker.stop();
        capture_worker.stop();
        action_worker.stop();
        os_sched.stop_current();
        hw->stop();
        return 1;
    }
    std::printf("[hald] Running (%s) on %s | mode=%u state=%u rsp=%llu (%s)\n",
                mock_hw ? "MOCK-HW" : "REAL-HW",
                sock_path.c_str(), snap0.mode_id, snap0.state_id,
                static_cast<unsigned long long>(snap0.rsp_id), snap0.rsp_name.c_str());
    std::fflush(stdout);
    LOONA_LOGI("hald.boot", "Running (%s) on %s mode=%u state=%u rsp=%llu (%s)",
               mock_hw ? "MOCK-HW" : "REAL-HW",
               sock_path.c_str(), snap0.mode_id, snap0.state_id,
               static_cast<unsigned long long>(snap0.rsp_id), snap0.rsp_name.c_str());

    // 6. Main supervision & async event dispatch loop (wakes instantly on event, ticks every 25 ms)
    std::deque<QueuedEvent> batch;
    while (!g_quit.load(std::memory_order_acquire)) {
        {
            std::unique_lock<std::mutex> qlk(q_mtx);
            q_cv.wait_for(qlk, std::chrono::milliseconds(25), [&]() {
                return g_quit.load(std::memory_order_acquire) || !ev_queue.empty();
            });
            batch.swap(ev_queue);
        }
        if (g_quit.load(std::memory_order_acquire)) break;

        if (!batch.empty()) {
            std::vector<std::string> pending_bcasts;
            {
                std::lock_guard<std::mutex> lk(eng_mtx);
                for (const auto& qe : batch) {
                    if (g_quit.load(std::memory_order_acquire)) break;
                    if (qe.kind == QueuedEvent::Kind::Hw) {
                        if (qe.hw_ev.is_inner) {
                            const int64_t ev_now_ms = steady_ms();
                            const double rsp_t = engine.current_rsp_wake_up_threshold();
                            const OwnAudioKws own_audio = (qe.hw_ev.code == EventCode::INNER_WAKEUP_CON)
                                                               ? compute_own_audio_kws_floor(ev_now_ms, rsp_t, engine.kws_threshold_cap())
                                                               : OwnAudioKws{};
                            const double own_audio_floor = own_audio.floor;
                            if (qe.hw_ev.code == EventCode::INNER_WAKEUP_CON && (spatial_ctrl.is_active() || stays_here())) {
                                float sc_pre = 0.0f;
                                if (qe.hw_ev.param.size() >= 4) std::memcpy(&sc_pre, qe.hw_ev.param.data(), 4);
                                if (th1520_kws_passes_threshold(sc_pre, engine.effective_kws_threshold(own_audio_floor))) {
                                    if (spatial_ctrl.is_active()) spatial_ctrl.preempt("kws_wakeup");
                                    engine.switch_mode(ModeId::GROUND, {}, ev_now_ms);
                                }
                            }
                            const double kws_thr_before = (qe.hw_ev.code == EventCode::INNER_WAKEUP_CON)
                                                              ? engine.effective_kws_threshold(own_audio_floor)
                                                              : 0.0;
                            const bool ok = engine.handle_inner_event(
                                qe.hw_ev.code, qe.hw_ev.param, ev_now_ms,
                                qe.hw_ev.has_doa, qe.hw_ev.doa_body_deg, own_audio_floor);
                            if (qe.hw_ev.code == EventCode::INNER_WAKEUP_CON) {
                                if (ok) hw->face_theme().notify_voice_wake();
                                float sc = 0.0f;
                                if (qe.hw_ev.param.size() >= 4) std::memcpy(&sc, qe.hw_ev.param.data(), 4);
                                const auto snap = engine.snapshot();
                                LOONA_LOGI("hald.kws", "wakeup score=%.3f thresh=%.3f rsp_t=%.2f own_audio=%d passed=%d has_doa=%d doa=%d mode=%u state=%u",
                                           static_cast<double>(sc), kws_thr_before, rsp_t, own_audio.level,
                                           ok ? 1 : 0, qe.hw_ev.has_doa ? 1 : 0,
                                           static_cast<int>(qe.hw_ev.doa_body_deg), snap.mode_id, snap.state_id);
                                std::ostringstream kos;
                                kos << "{\"event\":\"kws_wakeup\",\"score\":" << sc
                                    << ",\"threshold\":" << kws_thr_before
                                    << ",\"own_audio\":" << ((own_audio.level > 0) ? "true" : "false")
                                    << ",\"own_audio_level\":" << own_audio.level
                                    << ",\"passed\":" << (ok ? "true" : "false")
                                    << ",\"has_doa\":" << (qe.hw_ev.has_doa ? "true" : "false")
                                    << ",\"doa_deg\":" << qe.hw_ev.doa_body_deg
                                    << ",\"mode_id\":" << snap.mode_id
                                    << ",\"state_id\":" << snap.state_id << "}";
                                pending_bcasts.push_back(kos.str());
                            } else if (qe.hw_ev.code == EventCode::INNER_DELAYED_DOA && ok) {
                                LOONA_LOGI("hald.kws", "delayed DOA turn doa=%d", static_cast<int>(qe.hw_ev.doa_body_deg));
                            }
                        } else {
                            if (spatial_ctrl.is_active()) {
                                bool is_cliff = false;
                                if (const char* pre_reason = spatial_preempt_reason_for_event(qe.hw_ev.code, is_cliff)) {
                                    if (!is_cliff || spatial_ctrl.should_preempt_on_cliff()) {
                                        spatial_ctrl.preempt(pre_reason, is_cliff);
                                    }
                                }
                            }
                            if (qe.hw_ev.code == EventCode::KEY_POWER_TRIGGER) {
                                deep_sleep_worker.notify_activity();
                            }
                            if (qe.hw_ev.code == EventCode::KEY_POWER_TRIGGER && deep_sleep_worker.waking_up() &&
                                engine.snapshot().mode_id == ModeId::GROUND) {
                                // Waking takes some 5 s with a dark screen; pressing again meanwhile means "wake up" too
                                LOONA_LOGI("hald.sleep", "Power key ignored: still waking up");
                                continue;
                            }
                            manual_safety_event(qe.hw_ev.code);
                            const bool ok = engine.handle_response_event(qe.hw_ev.code, qe.hw_ev.param, steady_ms());
                            if (qe.hw_ev.code == EventCode::TOUCH) {
                                hw->face_theme().notify_petting();
                            } else if (qe.hw_ev.code == EventCode::VC_AROUSAL) {
                                hw->face_theme().notify_voice_wake();
                            }
                            if (is_observable_sensor_event(qe.hw_ev.code)) {
                                const auto snap = engine.snapshot();
                                if (qe.hw_ev.code == EventCode::FALL ||
                                    qe.hw_ev.code == EventCode::PICK_UP ||
                                    qe.hw_ev.code == EventCode::RIGHT_POSE) {
                                    const char* pname = (qe.hw_ev.code == EventCode::FALL) ? "FALL"
                                                        : (qe.hw_ev.code == EventCode::PICK_UP) ? "PICK_UP"
                                                        : "RIGHT_POSE";
                                    LOONA_LOGI("hald.posture", "event=%s (%d) handled=%d mode=%u state=%u rsp=%s",
                                               pname, qe.hw_ev.code, ok ? 1 : 0,
                                               snap.mode_id, snap.state_id, snap.rsp_name.c_str());
                                }
                                pending_bcasts.push_back(
                                    "{\"event\":\"sensor_event\",\"code\":" + std::to_string(qe.hw_ev.code) +
                                    ",\"is_inner\":false,\"handled\":" + (ok ? "true" : "false") +
                                    ",\"param_hex\":\"" + json_mini::to_hex(qe.hw_ev.param.data(), qe.hw_ev.param.size()) +
                                    "\",\"mode_id\":" + std::to_string(snap.mode_id) +
                                    ",\"state_id\":" + std::to_string(snap.state_id) + "}");
                            }
                        }
                    } else if (qe.kind == QueuedEvent::Kind::TxtEof) {
                        engine.notify_txt_finished(qe.finished_rsp_id, steady_ms());
                    } else if (qe.kind == QueuedEvent::Kind::Mp4Eof) {
                        engine.notify_mp4_finished(steady_ms(), qe.finished_rsp_id);
                    }
                }
            }
            for (const auto& msg : pending_bcasts) {
                ipc.broadcast(msg);
            }
            batch.clear();
        }

        {
            uint64_t done_seq = 0;
            bool emit_eof = false;
            {
                std::lock_guard<std::mutex> tlk(tts_state_mtx);
                if (tts_was_playing && !hw->is_tts_playing()) {
                    tts_was_playing = false;
                    done_seq = tts_seq;
                    emit_eof = true;
                }
            }
            if (emit_eof) {
                ipc.broadcast("{\"event\":\"audio_done\",\"seq\":" + std::to_string(done_seq) +
                              ",\"reason\":\"eof\"}");
            }
        }

        manual_tick();
        stay_tick();
        {
            std::lock_guard<std::mutex> lk(eng_mtx);
            engine.tick(steady_ms());
            static uint32_t theme_ctx_ticks = 0;
            if ((++theme_ctx_ticks % 8U) == 0U) {
                const auto bsnap = engine.snapshot();
                const auto hsnap = hw->sensor_state();
                FaceRuntimeContext fctx;
                fctx.mode_id       = static_cast<int>(bsnap.mode_id);
                fctx.state_id      = static_cast<int>(bsnap.state_id);
                fctx.battery_pct   = hsnap.battery_calibrated_pct;
                fctx.charge_type   = hsnap.charge_type;
                fctx.tts_playing   = hw->is_tts_playing();
                fctx.mic_capturing = mic_stream_worker.is_streaming();
                fctx.music_playing = theme_music_playing.load(std::memory_order_acquire);
                fctx.live_active   = theme_live_active.load(std::memory_order_acquire);
                fctx.clip_name     = bsnap.rsp_name;
                hw->face_theme().update_runtime_context(fctx);
            }
        }
    }

    LOONA_LOGI("hald.boot", "Shutting down cleanly (dropped_queue_events=%llu)",
               static_cast<unsigned long long>(dropped_queue_events.load(std::memory_order_relaxed)));
    std::printf("[hald] Shutting down safely (stopping IPC, actions, playback & motors)...\n");
    ipc.stop();
    manual_drive.stop();
    spatial_ctrl.stop();
    deep_sleep_worker.stop();
    mic_stream_worker.stop();
    capture_worker.stop();
    action_worker.stop();
    os_sched.stop_current();
    hw->stop();
    RotatingLogger::instance().shutdown();
    return 0;
}
