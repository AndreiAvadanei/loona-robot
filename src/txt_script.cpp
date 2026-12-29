#include "loona_hal/txt_script.hpp"
#include "loona_hal/spi_protocol.hpp"

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace loona_hal {

namespace {

inline bool is_hspace(char c) {
    return c == ' ' || c == '\t' || c == '\r';
}

inline const char* parse_int_fast(const char* p, const char* end, int& out, bool& ok) {
    while (p < end && is_hspace(*p)) ++p;
    if (p >= end || *p == '\n') {
        ok = false;
        return p;
    }
    bool neg = false;
    if (*p == '-') {
        neg = true;
        ++p;
    } else if (*p == '+') {
        ++p;
    }
    if (p >= end || *p < '0' || *p > '9') {
        ok = false;
        return p;
    }
    int64_t val = 0;
    while (p < end && *p >= '0' && *p <= '9') {
        if (val < 100000000LL) {
            val = val * 10 + (*p - '0');
        }
        ++p;
    }
    // Require a clean token boundary after digits (reject "100abc" on last column)
    if (p < end && !is_hspace(*p) && *p != '\n') {
        ok = false;
        return p;
    }
    int64_t signed_val = neg ? -val : val;
    if (signed_val < -32768 || signed_val > 32767) {
        ok = false;
        return p;
    }
    out = static_cast<int>(signed_val);
    ok = true;
    return p;
}

} // namespace

bool load_txt_script(const std::string& path, TxtScript& out, std::string& err) {
    out.frames.clear();
    int fd = ::open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) {
        err = "Cannot open .txt script: " + path;
        return false;
    }

    constexpr size_t kMaxScriptBytes = 32U * 1024U * 1024U; // 32 MiB cap
    struct stat st {};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0) {
        ::close(fd);
        err = "Empty or non-regular .txt script: " + path;
        return false;
    }
    if (static_cast<uint64_t>(st.st_size) > kMaxScriptBytes) {
        ::close(fd);
        err = ".txt script exceeds 32 MiB limit: " + path;
        return false;
    }

    const size_t file_size = static_cast<size_t>(st.st_size);
    std::string raw(file_size, '\0');
    size_t got = 0;
    while (got < file_size) {
        ssize_t r = ::read(fd, &raw[got], file_size - got);
        if (r < 0) {
            if (errno == EINTR) continue;
            ::close(fd);
            err = "Read error on .txt script: " + path;
            return false;
        }
        if (r == 0) break;
        got += static_cast<size_t>(r);
    }
    ::close(fd);
    raw.resize(got);

    out.path = path;
    out.frames.clear();
    // Typical .txt line is ~45-55 bytes; pre-reserve to avoid vector reallocations
    out.frames.reserve(got / 40 + 16);

    const char* p = raw.data();
    const char* const end = p + raw.size();
    // Skip optional UTF-8 BOM
    if (raw.size() >= 3 &&
        static_cast<uint8_t>(p[0]) == 0xEF &&
        static_cast<uint8_t>(p[1]) == 0xBB &&
        static_cast<uint8_t>(p[2]) == 0xBF) {
        p += 3;
    }
    size_t lineno = 0;

    while (p < end) {
        ++lineno;
        // Skip blank / whitespace-only lines
        while (p < end && is_hspace(*p)) ++p;
        if (p >= end) break;
        if (*p == '\n') {
            ++p;
            continue;
        }

        int vals[13];
        int count = 0;
        for (; count < 13; ++count) {
            bool ok = false;
            p = parse_int_fast(p, end, vals[count], ok);
            if (!ok) break;
        }
        if (count < 13) {
            out.frames.clear();
            err = "Malformed .txt line " + std::to_string(lineno) + " (expected 13 ints, got " +
                  std::to_string(count) + ")";
            return false;
        }

        // Require only horizontal whitespace between column 13 and newline/EOF
        while (p < end && is_hspace(*p)) ++p;
        if (p < end && *p != '\n') {
            out.frames.clear();
            err = "Unexpected trailing tokens on .txt line " + std::to_string(lineno);
            return false;
        }
        if (p < end && *p == '\n') ++p;

        TxtScriptFrame f;
        f.left_led = static_cast<uint8_t>(std::max(0, std::min(100, vals[0])));
        f.right_led = static_cast<uint8_t>(std::max(0, std::min(100, vals[1])));
        for (int i = 0; i < 11; ++i) {
            const int16_t w = static_cast<int16_t>(vals[i + 2]);
            f.motor_words[static_cast<size_t>(i)] = w;
            write_le16(f.spi_payload.data() + static_cast<size_t>(i) * 2, w);
        }
        out.frames.push_back(f);
    }

    if (out.frames.empty()) {
        err = "Empty .txt script: " + path;
        return false;
    }
    return true;
}

bool apply_waist_adjust_offset(TxtScript& script, int16_t cur_waist_l) {
    if (script.frames.size() < 2) return false;
    // Validate MCU reading & script initial waist against physical [0..1300] mechanical bounds
    if (cur_waist_l < kWaistAngleMin || cur_waist_l > kWaistTransitionMax) return false;
    const int16_t init_l = script.frames[0].motor_words[2];
    if (init_l < kWaistAngleMin || init_l > kWaistTransitionMax) return false;
    // Exact match to SendScriptTool::send_script_by_line @ 0xf0a490 (is_adjust_waist == 1):
    // delta = cur_waist_l - line1.col[4]; added to BOTH col[4] and col[5] on all frames except last.
    const int delta = static_cast<int>(cur_waist_l) - static_cast<int>(init_l);
    if (delta == 0) return true;
    for (size_t i = 0; i + 1 < script.frames.size(); ++i) {
        auto& f = script.frames[i];
        int wl = static_cast<int>(f.motor_words[2]) + delta;
        int wr = static_cast<int>(f.motor_words[3]) + delta;
        wl = std::max<int>(kWaistAngleMin, std::min<int>(kWaistTransitionMax, wl));
        wr = std::max<int>(kWaistAngleMin, std::min<int>(kWaistTransitionMax, wr));
        f.motor_words[2] = static_cast<int16_t>(wl);
        f.motor_words[3] = static_cast<int16_t>(wr);
        write_le16(f.spi_payload.data() + 2 * 2, f.motor_words[2]);
        write_le16(f.spi_payload.data() + 3 * 2, f.motor_words[3]);
    }
    return true;
}

bool apply_waist_transition(TxtScript& script,
                            int16_t cur_waist_l,
                            int16_t cur_waist_r,
                            size_t transition_frames,
                            const TxtScript* prev_script,
                            bool exact_vendor_sdiv) {
    if (transition_frames < 3 || script.frames.size() < 3) {
        return false;
    }

    // Exact start pose resolution matching TransitionGenerator::getTransitionScript @ 0x2100
    int16_t start_l = 300;
    int16_t start_r = 300;
    if (cur_waist_l >= 0 && cur_waist_l <= kWaistTransitionMax &&
        cur_waist_r >= 0 && cur_waist_r <= kWaistTransitionMax) {
        start_l = cur_waist_l;
        start_r = cur_waist_r;
    } else if (prev_script && !prev_script->frames.empty()) {
        // Fallback: first frame of prev_script not all-zero on cols[2..7] (motor_words[0..5])
        bool found = false;
        for (const auto& pf : prev_script->frames) {
            if (pf.motor_words[0] == 0 && pf.motor_words[1] == 0 &&
                pf.motor_words[2] == 0 && pf.motor_words[3] == 0 &&
                pf.motor_words[4] == 0 && pf.motor_words[5] == 0) {
                continue;
            }
            if (pf.motor_words[2] == 300 || pf.motor_words[3] == 300) {
                return false; // exact match to 0x2174..0x2180 (skips calculateData)
            }
            start_l = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistTransitionMax, pf.motor_words[2]));
            start_r = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistTransitionMax, pf.motor_words[3]));
            found = true;
            break;
        }
        if (!found) return false;
    } else {
        // Invalid MCU waist reading (>1300 or <0) with no prev_script fallback
        return false;
    }

    const size_t n = std::min(transition_frames, script.frames.size());
    // motor_words[2] = cols[4] (waist L), motor_words[3] = cols[5] (waist R)
    // Match TransitionGenerator::initRetvec @ 0x1e6c: treat target 0 as neutral 300 (0x12c)
    int16_t end_l = script.frames[n - 1].motor_words[2];
    int16_t end_r = script.frames[n - 1].motor_words[3];
    if (end_l == 0) end_l = 300;
    if (end_r == 0) end_r = 300;
    end_l = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistTransitionMax, end_l));
    end_r = std::max<int16_t>(kWaistAngleMin, std::min<int16_t>(kWaistTransitionMax, end_r));

    if (exact_vendor_sdiv) {
        // Exact bit-for-bit match to TransitionGenerator::calculateData @ 0x1b70:
        // step = abs(start - end) / (n - 2); ret[k] = ret[k-1] +/- step for k = 1..n-2
        const int denom_i = static_cast<int>(n) - 2;
        const int step_l = std::abs(static_cast<int>(start_l) - static_cast<int>(end_l)) / denom_i;
        const int step_r = std::abs(static_cast<int>(start_r) - static_cast<int>(end_r)) / denom_i;
        int16_t cur_l = start_l;
        int16_t cur_r = start_r;
        script.frames[0].motor_words[2] = cur_l;
        script.frames[0].motor_words[3] = cur_r;
        write_le16(script.frames[0].spi_payload.data() + 2 * 2, cur_l);
        write_le16(script.frames[0].spi_payload.data() + 3 * 2, cur_r);
        for (size_t k = 1; k + 1 < n; ++k) {
            cur_l = static_cast<int16_t>(end_l < start_l ? (cur_l - step_l) : (cur_l + step_l));
            cur_r = static_cast<int16_t>(end_r < start_r ? (cur_r - step_r) : (cur_r + step_r));
            auto& f = script.frames[k];
            f.motor_words[2] = cur_l;
            f.motor_words[3] = cur_r;
            write_le16(f.spi_payload.data() + 2 * 2, cur_l);
            write_le16(f.spi_payload.data() + 3 * 2, cur_r);
        }
        script.frames[n - 1].motor_words[2] = end_l;
        script.frames[n - 1].motor_words[3] = end_r;
        write_le16(script.frames[n - 1].spi_payload.data() + 2 * 2, end_l);
        write_le16(script.frames[n - 1].spi_payload.data() + 3 * 2, end_r);
        return true;
    }

    // Smooth rounded linear interpolation (preserves exact start/end, eliminates final-frame snap)
    const double denom = static_cast<double>(n - 1);
    for (size_t k = 0; k < n; ++k) {
        const double t = static_cast<double>(k) / denom;
        const int16_t wl = static_cast<int16_t>(
            std::lround(static_cast<double>(start_l) + static_cast<double>(end_l - start_l) * t));
        const int16_t wr = static_cast<int16_t>(
            std::lround(static_cast<double>(start_r) + static_cast<double>(end_r - start_r) * t));
        auto& f = script.frames[k];
        f.motor_words[2] = wl;
        f.motor_words[3] = wr;
        write_le16(f.spi_payload.data() + 2 * 2, wl);
        write_le16(f.spi_payload.data() + 3 * 2, wr);
    }
    return true;
}

} // namespace loona_hal
