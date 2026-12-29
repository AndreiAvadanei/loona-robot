// Native C++17 Supertonic-3 ONNX Runtime worker for Loona (aarch64 Linux glibc 2.28 & macOS).
// Zero external dependencies beyond onnxruntime_c_api.h + libonnxruntime.so.
//
// Modes:
//   1. Benchmark / CLI:
//      supertonic_worker --model-dir <dir> --voice F1 --lang ro --steps 5 --speed 1.05 \
//                        --threads 4 --text "Salut! Sunt Loona." [--out-wav out.wav]
//   2. Persistent NDJSON daemon (stdin -> stdout, 16kHz s16le mono PCM base64):
//      supertonic_worker --model-dir <dir> --threads 2 --serve

#include "onnxruntime_c_api.h"

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <random>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>

#ifdef __APPLE__
#include <mach/mach.h>
#endif

static const OrtApi* g_ort = nullptr;

static void check_ort(OrtStatus* status, const char* ctx) {
    if (status != nullptr) {
        std::string msg = g_ort->GetErrorMessage(status);
        g_ort->ReleaseStatus(status);
        throw std::runtime_error(std::string(ctx) + ": " + msg);
    }
}

static double now_ms() {
    using clk = std::chrono::steady_clock;
    return std::chrono::duration<double, std::milli>(clk::now().time_since_epoch()).count();
}

static double get_rss_mb() {
#ifdef __APPLE__
    mach_task_basic_info info;
    mach_msg_type_number_t count = MACH_TASK_BASIC_INFO_COUNT;
    if (task_info(mach_task_self(), MACH_TASK_BASIC_INFO, reinterpret_cast<task_info_t>(&info), &count) == KERN_SUCCESS) {
        return static_cast<double>(info.resident_size) / (1024.0 * 1024.0);
    }
    return 0.0;
#else
    std::ifstream f("/proc/self/status");
    std::string line;
    while (std::getline(f, line)) {
        if (line.rfind("VmRSS:", 0) == 0) {
            std::istringstream iss(line.substr(6));
            double kb = 0.0;
            iss >> kb;
            return kb / 1024.0;
        }
    }
    return 0.0;
#endif
}

static std::string read_file_str(const std::string& path) {
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) throw std::runtime_error("Cannot open file: " + path);
    std::ostringstream oss;
    oss << ifs.rdbuf();
    return oss.str();
}

// ============================================================================
// Minimal JSON helpers (fast, zero external deps)
// ============================================================================

static std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

static void append_utf8(std::string& out, uint32_t cp) {
    if (cp < 0x80) {
        out.push_back(static_cast<char>(cp));
    } else if (cp < 0x800) {
        out.push_back(static_cast<char>(0xC0 | (cp >> 6)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else if (cp < 0x10000) {
        out.push_back(static_cast<char>(0xE0 | (cp >> 12)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    } else {
        out.push_back(static_cast<char>(0xF0 | (cp >> 18)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 12) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | ((cp >> 6) & 0x3F)));
        out.push_back(static_cast<char>(0x80 | (cp & 0x3F)));
    }
}

static bool json_get_string(const std::string& j, const std::string& key, std::string& out) {
    std::string pat = "\"" + key + "\"";
    size_t pos = j.find(pat);
    if (pos == std::string::npos) return false;
    pos = j.find(':', pos + pat.size());
    if (pos == std::string::npos) return false;
    pos++;
    while (pos < j.size() && (j[pos] == ' ' || j[pos] == '\t')) pos++;
    if (pos >= j.size() || j[pos] != '"') return false;
    pos++;
    std::string res;
    while (pos < j.size()) {
        char c = j[pos++];
        if (c == '"') {
            out = res;
            return true;
        }
        if (c == '\\' && pos < j.size()) {
            char e = j[pos++];
            switch (e) {
                case '"': res.push_back('"'); break;
                case '\\': res.push_back('\\'); break;
                case '/': res.push_back('/'); break;
                case 'n': res.push_back('\n'); break;
                case 'r': res.push_back('\r'); break;
                case 't': res.push_back('\t'); break;
                case 'b': res.push_back('\b'); break;
                case 'f': res.push_back('\f'); break;
                case 'u':
                    if (pos + 4 <= j.size()) {
                        uint32_t cp = static_cast<uint32_t>(std::strtoul(j.substr(pos, 4).c_str(), nullptr, 16));
                        pos += 4;
                        if (cp >= 0xD800 && cp <= 0xDBFF && pos + 6 <= j.size() && j[pos] == '\\' && j[pos + 1] == 'u') {
                            uint32_t low = static_cast<uint32_t>(std::strtoul(j.substr(pos + 2, 4).c_str(), nullptr, 16));
                            pos += 6;
                            cp = 0x10000 + (((cp - 0xD800) << 10) | (low - 0xDC00));
                        }
                        append_utf8(res, cp);
                    }
                    break;
                default: res.push_back(e); break;
            }
        } else {
            res.push_back(c);
        }
    }
    return false;
}

static bool json_get_double(const std::string& j, const std::string& key, double& out) {
    std::string pat = "\"" + key + "\"";
    size_t pos = j.find(pat);
    if (pos == std::string::npos) return false;
    pos = j.find(':', pos + pat.size());
    if (pos == std::string::npos) return false;
    pos++;
    while (pos < j.size() && (j[pos] == ' ' || j[pos] == '\t')) pos++;
    if (pos >= j.size()) return false;
    char* endp = nullptr;
    double v = std::strtod(j.c_str() + pos, &endp);
    if (endp == j.c_str() + pos) return false;
    out = v;
    return true;
}

static std::vector<int64_t> parse_int_array_file(const std::string& path) {
    std::string s = read_file_str(path);
    std::vector<int64_t> vals;
    vals.reserve(65536);
    const char* p = s.c_str();
    const char* end = p + s.size();
    while (p < end) {
        if (*p == '-' || (*p >= '0' && *p <= '9')) {
            char* next = nullptr;
            long long v = std::strtoll(p, &next, 10);
            vals.push_back(static_cast<int64_t>(v));
            p = next;
        } else {
            p++;
        }
    }
    return vals;
}

// Parse numbers inside a JSON nested array starting at the matching '[' ... ']'
static std::vector<float> parse_float_array_after_key(const std::string& s, size_t start_pos, const std::string& key) {
    size_t pos = s.find("\"" + key + "\"", start_pos);
    if (pos == std::string::npos) throw std::runtime_error("Missing JSON key: " + key);
    pos = s.find('[', pos);
    if (pos == std::string::npos) throw std::runtime_error("Missing '[' for key: " + key);
    int depth = 0;
    size_t end_pos = pos;
    for (size_t i = pos; i < s.size(); i++) {
        if (s[i] == '[') depth++;
        else if (s[i] == ']') {
            depth--;
            if (depth == 0) { end_pos = i; break; }
        }
    }
    std::vector<float> vals;
    const char* p = s.c_str() + pos;
    const char* end = s.c_str() + end_pos;
    while (p < end) {
        if (*p == '-' || (*p >= '0' && *p <= '9')) {
            char* next = nullptr;
            float v = std::strtof(p, &next);
            vals.push_back(v);
            p = next;
        } else {
            p++;
        }
    }
    return vals;
}

static std::vector<int64_t> parse_dims_after_key(const std::string& s, size_t start_pos) {
    auto f = parse_float_array_after_key(s, start_pos, "dims");
    std::vector<int64_t> out;
    for (float x : f) out.push_back(static_cast<int64_t>(std::llround(x)));
    return out;
}

// ============================================================================
// Base64 encoder (for zero-disk-write PCM return in --serve mode)
// ============================================================================

static std::string base64_encode(const uint8_t* data, size_t len) {
    static const char* T = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    std::string out;
    out.reserve(((len + 2) / 3) * 4);
    size_t i = 0;
    while (i + 3 <= len) {
        uint32_t v = (static_cast<uint32_t>(data[i]) << 16) |
                     (static_cast<uint32_t>(data[i + 1]) << 8) |
                     static_cast<uint32_t>(data[i + 2]);
        out.push_back(T[(v >> 18) & 63]);
        out.push_back(T[(v >> 12) & 63]);
        out.push_back(T[(v >> 6) & 63]);
        out.push_back(T[v & 63]);
        i += 3;
    }
    if (i < len) {
        uint32_t v = static_cast<uint32_t>(data[i]) << 16;
        if (i + 1 < len) v |= static_cast<uint32_t>(data[i + 1]) << 8;
        out.push_back(T[(v >> 18) & 63]);
        out.push_back(T[(v >> 12) & 63]);
        out.push_back((i + 1 < len) ? T[(v >> 6) & 63] : '=');
        out.push_back('=');
    }
    return out;
}

// ============================================================================
// Unicode NFKD + Supertonic-3 Text Preprocessing (full Romanian + European)
// ============================================================================

static const std::unordered_map<uint32_t, std::vector<uint16_t>> LATIN_NFKD = {
    // Romanian diacritics (comma-below + breve + circumflex; cedilla ş/ţ folded to comma-below ș/ț!)
    {0x0102, {0x0041, 0x0306}}, // Ă -> A + combining breve
    {0x0103, {0x0061, 0x0306}}, // ă -> a + combining breve
    {0x0218, {0x0053, 0x0326}}, // Ș -> S + combining comma below
    {0x0219, {0x0073, 0x0326}}, // ș -> s + combining comma below
    {0x021A, {0x0054, 0x0326}}, // Ț -> T + combining comma below
    {0x021B, {0x0074, 0x0326}}, // ț -> t + combining comma below
    {0x015E, {0x0053, 0x0326}}, // Ş (legacy cedilla) -> S + comma below
    {0x015F, {0x0073, 0x0326}}, // ş (legacy cedilla) -> s + comma below
    {0x0162, {0x0054, 0x0326}}, // Ţ (legacy cedilla) -> T + comma below
    {0x0163, {0x0074, 0x0326}}, // ţ (legacy cedilla) -> t + comma below
    // Circumflex (Â, Î, Ê, Ô, Û)
    {0x00C2, {0x0041, 0x0302}}, {0x00E2, {0x0061, 0x0302}},
    {0x00CA, {0x0045, 0x0302}}, {0x00EA, {0x0065, 0x0302}},
    {0x00CE, {0x0049, 0x0302}}, {0x00EE, {0x0069, 0x0302}},
    {0x00D4, {0x004F, 0x0302}}, {0x00F4, {0x006F, 0x0302}},
    {0x00DB, {0x0055, 0x0302}}, {0x00FB, {0x0075, 0x0302}},
    // Acute
    {0x00C1, {0x0041, 0x0301}}, {0x00E1, {0x0061, 0x0301}},
    {0x00C9, {0x0045, 0x0301}}, {0x00E9, {0x0065, 0x0301}},
    {0x00CD, {0x0049, 0x0301}}, {0x00ED, {0x0069, 0x0301}},
    {0x00D3, {0x004F, 0x0301}}, {0x00F3, {0x006F, 0x0301}},
    {0x00DA, {0x0055, 0x0301}}, {0x00FA, {0x0075, 0x0301}},
    {0x00DD, {0x0059, 0x0301}}, {0x00FD, {0x0079, 0x0301}},
    // Grave
    {0x00C0, {0x0041, 0x0300}}, {0x00E0, {0x0061, 0x0300}},
    {0x00C8, {0x0045, 0x0300}}, {0x00E8, {0x0065, 0x0300}},
    {0x00CC, {0x0049, 0x0300}}, {0x00EC, {0x0069, 0x0300}},
    {0x00D2, {0x004F, 0x0300}}, {0x00F2, {0x006F, 0x0300}},
    {0x00D9, {0x0055, 0x0300}}, {0x00F9, {0x0075, 0x0300}},
    // Diaeresis / Umlaut
    {0x00C4, {0x0041, 0x0308}}, {0x00E4, {0x0061, 0x0308}},
    {0x00CB, {0x0045, 0x0308}}, {0x00EB, {0x0065, 0x0308}},
    {0x00CF, {0x0049, 0x0308}}, {0x00EF, {0x0069, 0x0308}},
    {0x00D6, {0x004F, 0x0308}}, {0x00F6, {0x006F, 0x0308}},
    {0x00DC, {0x0055, 0x0308}}, {0x00FC, {0x0075, 0x0308}},
    // Tilde / Cedilla / Caron (Polish/Czech/French/Spanish)
    {0x00C3, {0x0041, 0x0303}}, {0x00E3, {0x0061, 0x0303}},
    {0x00D1, {0x004E, 0x0303}}, {0x00F1, {0x006E, 0x0303}},
    {0x00D5, {0x004F, 0x0303}}, {0x00F5, {0x006F, 0x0303}},
    {0x00C7, {0x0043, 0x0327}}, {0x00E7, {0x0063, 0x0327}},
    {0x0160, {0x0053, 0x030C}}, {0x0161, {0x0073, 0x030C}},
    {0x017D, {0x005A, 0x030C}}, {0x017E, {0x007A, 0x030C}},
    {0x010C, {0x0043, 0x030C}}, {0x010D, {0x0063, 0x030C}},
    // Typography NFKD equivalents
    {0x2026, {0x002E, 0x002E, 0x002E}}, // … -> ...
    {0x00A0, {0x0020}},                 // NBSP -> space
};

static void replace_all(std::string& s, const char* from, const char* to) {
    size_t flen = std::strlen(from);
    size_t tlen = std::strlen(to);
    size_t pos = 0;
    while ((pos = s.find(from, pos)) != std::string::npos) {
        s.replace(pos, flen, to, tlen);
        pos += tlen;
    }
}

static std::string preprocess_text(const std::string& raw, const std::string& lang) {
    std::string s = raw;
    // Strip 4-byte emoji (U+1F000..U+1FFFF) and misc symbol dingbats
    std::string clean;
    clean.reserve(s.size());
    for (size_t i = 0; i < s.size();) {
        unsigned char c = static_cast<unsigned char>(s[i]);
        uint32_t cp = 0;
        size_t adv = 1;
        if ((c & 0x80) == 0) { cp = c; adv = 1; }
        else if ((c & 0xE0) == 0xC0 && i + 1 < s.size()) {
            cp = ((c & 0x1F) << 6) | (static_cast<unsigned char>(s[i + 1]) & 0x3F);
            adv = 2;
        } else if ((c & 0xF0) == 0xE0 && i + 2 < s.size()) {
            cp = ((c & 0x0F) << 12) | ((static_cast<unsigned char>(s[i + 1]) & 0x3F) << 6) |
                 (static_cast<unsigned char>(s[i + 2]) & 0x3F);
            adv = 3;
        } else if ((c & 0xF8) == 0xF0 && i + 3 < s.size()) {
            cp = ((c & 0x07) << 18) | ((static_cast<unsigned char>(s[i + 1]) & 0x3F) << 12) |
                 ((static_cast<unsigned char>(s[i + 2]) & 0x3F) << 6) |
                 (static_cast<unsigned char>(s[i + 3]) & 0x3F);
            adv = 4;
        }
        bool is_emoji = (cp >= 0x1F300 && cp <= 0x1FAFF) || (cp >= 0x2600 && cp <= 0x27BF) ||
                        (cp == 0xFE0F) || (cp == 0x200D) || (cp == 0x00A9);
        if (!is_emoji) {
            clean.append(s, i, adv);
        }
        i += adv;
    }
    s = std::move(clean);

    // Symbol normalizations matching supertonic/core.py
    static const std::pair<const char*, const char*> repls[] = {
        {"\xE2\x80\x93", "-"}, {"\xE2\x80\x91", "-"}, {"\xE2\x80\x94", "-"},
        {"\xC2\xAF", " "}, {"_", " "},
        {"\xE2\x80\x9C", "\""}, {"\xE2\x80\x9D", "\""}, {"\xE2\x80\x9E", "\""},
        {"\xE2\x80\x98", "'"}, {"\xE2\x80\x99", "'"}, {"\xC2\xB4", "'"}, {"`", "'"},
        {"[", " "}, {"]", " "}, {"|", " "}, {"/", " "}, {"#", " "},
        {"\xE2\x86\x92", " "}, {"\xE2\x86\x90", " "}, {"\\", ""},
        {"@", " at "}, {"e.g.,", "for example, "}, {"i.e.,", "that is, "},
    };
    for (const auto& kv : repls) replace_all(s, kv.first, kv.second);

    // Collapse whitespace
    std::string ws;
    ws.reserve(s.size());
    bool in_space = true;
    for (unsigned char c : s) {
        if (c == ' ' || c == '\t' || c == '\n' || c == '\r') {
            if (!in_space) { ws.push_back(' '); in_space = true; }
        } else {
            ws.push_back(static_cast<char>(c));
            in_space = false;
        }
    }
    if (!ws.empty() && ws.back() == ' ') ws.pop_back();
    s = std::move(ws);

    // Fix spacing before punctuation
    for (const char* p : {" ,", " .", " !", " ?", " ;", " :", " '"}) {
        char to[2] = {p[1], '\0'};
        replace_all(s, p, to);
    }

    if (s.empty()) return "";
    char last = s.back();
    if (last != '.' && last != '!' && last != '?' && last != ';' && last != ':' &&
        last != ',' && last != '\'' && last != '"' && last != ')') {
        s.push_back('.');
    }
    return "<" + lang + ">" + s + "</" + lang + ">";
}

static std::vector<int64_t> text_to_ids(const std::string& preprocessed, const std::vector<int64_t>& indexer) {
    std::vector<uint16_t> cps;
    cps.reserve(preprocessed.size() + 32);
    for (size_t i = 0; i < preprocessed.size();) {
        unsigned char c = static_cast<unsigned char>(preprocessed[i]);
        uint32_t cp = 0;
        if ((c & 0x80) == 0) { cp = c; i += 1; }
        else if ((c & 0xE0) == 0xC0 && i + 1 < preprocessed.size()) {
            cp = ((c & 0x1F) << 6) | (static_cast<unsigned char>(preprocessed[i + 1]) & 0x3F);
            i += 2;
        } else if ((c & 0xF0) == 0xE0 && i + 2 < preprocessed.size()) {
            cp = ((c & 0x0F) << 12) | ((static_cast<unsigned char>(preprocessed[i + 1]) & 0x3F) << 6) |
                 (static_cast<unsigned char>(preprocessed[i + 2]) & 0x3F);
            i += 3;
        } else if ((c & 0xF8) == 0xF0 && i + 3 < preprocessed.size()) {
            cp = ((c & 0x07) << 18) | ((static_cast<unsigned char>(preprocessed[i + 1]) & 0x3F) << 12) |
                 ((static_cast<unsigned char>(preprocessed[i + 2]) & 0x3F) << 6) |
                 (static_cast<unsigned char>(preprocessed[i + 3]) & 0x3F);
            i += 4;
        } else {
            i += 1;
            continue;
        }
        auto it = LATIN_NFKD.find(cp);
        if (it != LATIN_NFKD.end()) {
            for (uint16_t u : it->second) cps.push_back(u);
        } else if (cp < 0x10000) {
            cps.push_back(static_cast<uint16_t>(cp));
        }
    }

    std::vector<int64_t> ids;
    ids.reserve(cps.size());
    for (uint16_t u : cps) {
        if (u < indexer.size() && indexer[u] >= 0) {
            ids.push_back(indexer[u]);
        }
    }
    return ids;
}

static std::vector<std::string> chunk_text(const std::string& text, size_t max_chars = 260) {
    std::string trimmed = text;
    while (!trimmed.empty() && std::isspace(static_cast<unsigned char>(trimmed.front()))) trimmed.erase(trimmed.begin());
    while (!trimmed.empty() && std::isspace(static_cast<unsigned char>(trimmed.back()))) trimmed.pop_back();
    if (trimmed.size() <= max_chars) return trimmed.empty() ? std::vector<std::string>{} : std::vector<std::string>{trimmed};

    // Split into sentences on .!? followed by whitespace
    std::vector<std::string> sents;
    size_t start = 0;
    for (size_t i = 0; i < trimmed.size(); i++) {
        if ((trimmed[i] == '.' || trimmed[i] == '!' || trimmed[i] == '?') &&
            (i + 1 == trimmed.size() || std::isspace(static_cast<unsigned char>(trimmed[i + 1])))) {
            std::string piece = trimmed.substr(start, i - start + 1);
            while (!piece.empty() && std::isspace(static_cast<unsigned char>(piece.front()))) piece.erase(piece.begin());
            if (!piece.empty()) sents.push_back(piece);
            start = i + 1;
        }
    }
    if (start < trimmed.size()) {
        std::string tail = trimmed.substr(start);
        while (!tail.empty() && std::isspace(static_cast<unsigned char>(tail.front()))) tail.erase(tail.begin());
        if (!tail.empty()) sents.push_back(tail);
    }

    std::vector<std::string> chunks;
    std::string cur;
    for (const auto& s : sents) {
        if (!cur.empty() && cur.size() + 1 + s.size() > max_chars) {
            chunks.push_back(cur);
            cur = s;
        } else {
            if (!cur.empty()) cur.push_back(' ');
            cur += s;
        }
    }
    if (!cur.empty()) chunks.push_back(cur);
    return chunks;
}

// ============================================================================
// Audio helpers: 44.1kHz -> 16kHz anti-aliased Lanczos-3 resampler + WAV writer
// ============================================================================

static std::vector<int16_t> resample_to_16k_s16(const std::vector<float>& in, int src_sr, int dst_sr = 16000) {
    if (in.empty()) return {};
    if (src_sr == dst_sr) {
        std::vector<int16_t> out(in.size());
        for (size_t i = 0; i < in.size(); i++) {
            float v = std::max(-1.0f, std::min(1.0f, in[i]));
            out[i] = static_cast<int16_t>(std::lrintf(v * 32767.0f));
        }
        return out;
    }
    const double ratio = static_cast<double>(src_sr) / static_cast<double>(dst_sr); // 2.75625
    const size_t out_n = static_cast<size_t>(std::floor(static_cast<double>(in.size()) / ratio));
    const double cutoff = 1.0 / ratio; // anti-alias low-pass at dst Nyquist
    const int a = 3;
    const double radius = a * ratio;
    const double pi = 3.14159265358979323846;

    std::vector<int16_t> out(out_n);
    const int64_t in_n = static_cast<int64_t>(in.size());
    for (size_t o = 0; o < out_n; o++) {
        double center = o * ratio;
        int64_t lo = std::max<int64_t>(0, static_cast<int64_t>(std::ceil(center - radius)));
        int64_t hi = std::min<int64_t>(in_n - 1, static_cast<int64_t>(std::floor(center + radius)));
        double sum = 0.0;
        double wsum = 0.0;
        for (int64_t k = lo; k <= hi; k++) {
            double x = (center - static_cast<double>(k)) * cutoff;
            double w;
            if (std::fabs(x) < 1e-8) {
                w = 1.0;
            } else if (std::fabs(x) >= a) {
                w = 0.0;
            } else {
                double px = pi * x;
                w = (std::sin(px) / px) * (std::sin(px / a) / (px / a));
            }
            sum += in[static_cast<size_t>(k)] * w;
            wsum += w;
        }
        float val = (wsum > 1e-9) ? static_cast<float>(sum / wsum) : 0.0f;
        val = std::max(-1.0f, std::min(1.0f, val));
        out[o] = static_cast<int16_t>(std::lrintf(val * 32767.0f));
    }
    return out;
}

static void write_wav_s16(const std::string& path, const std::vector<int16_t>& pcm, int sr) {
    std::ofstream f(path, std::ios::binary);
    if (!f) throw std::runtime_error("Cannot write wav: " + path);
    uint32_t data_bytes = static_cast<uint32_t>(pcm.size() * 2);
    uint32_t riff_size = 36 + data_bytes;
    uint16_t fmt = 1, ch = 1, bps = 16, block_align = 2;
    uint32_t fmt_size = 16, sru = static_cast<uint32_t>(sr), byte_rate = sru * 2;
    f.write("RIFF", 4); f.write(reinterpret_cast<const char*>(&riff_size), 4);
    f.write("WAVEfmt ", 8); f.write(reinterpret_cast<const char*>(&fmt_size), 4);
    f.write(reinterpret_cast<const char*>(&fmt), 2); f.write(reinterpret_cast<const char*>(&ch), 2);
    f.write(reinterpret_cast<const char*>(&sru), 4); f.write(reinterpret_cast<const char*>(&byte_rate), 4);
    f.write(reinterpret_cast<const char*>(&block_align), 2); f.write(reinterpret_cast<const char*>(&bps), 2);
    f.write("data", 4); f.write(reinterpret_cast<const char*>(&data_bytes), 4);
    f.write(reinterpret_cast<const char*>(pcm.data()), data_bytes);
}

// ============================================================================
// Supertonic-3 ONNX Engine
// ============================================================================

struct VoiceStyle {
    std::vector<float> ttl;
    std::vector<int64_t> ttl_dims;
    std::vector<float> dp;
    std::vector<int64_t> dp_dims;
};

struct SynthMetrics {
    double dp_ms = 0.0;
    double enc_ms = 0.0;
    double flow_ms = 0.0;
    double voc_ms = 0.0;
    double total_ms = 0.0;
    double audio_s = 0.0;
};

class SupertonicEngine {
public:
    SupertonicEngine(const std::string& model_dir, int threads)
        : model_dir_(model_dir), threads_(threads) {
        g_ort = OrtGetApiBase()->GetApi(17);
        if (!g_ort) throw std::runtime_error("Failed to acquire ONNX Runtime C API v17");

        check_ort(g_ort->CreateEnv(ORT_LOGGING_LEVEL_ERROR, "supertonic", &env_), "CreateEnv");
        check_ort(g_ort->CreateCpuMemoryInfo(OrtArenaAllocator, OrtMemTypeDefault, &mem_info_), "CreateCpuMemoryInfo");

        check_ort(g_ort->CreateSessionOptions(&sess_opts_), "CreateSessionOptions");
        check_ort(g_ort->SetIntraOpNumThreads(sess_opts_, threads_), "SetIntraOpNumThreads");
        check_ort(g_ort->SetInterOpNumThreads(sess_opts_, 1), "SetInterOpNumThreads");
        check_ort(g_ort->SetSessionGraphOptimizationLevel(sess_opts_, ORT_ENABLE_ALL), "SetOptLevel");
        // Lower peak RAM on embedded 2GB devices
        check_ort(g_ort->DisableMemPattern(sess_opts_), "DisableMemPattern");

        std::string onnx_dir = model_dir_ + "/onnx";
        indexer_ = parse_int_array_file(onnx_dir + "/unicode_indexer.json");

        // Read sample_rate / base_chunk_size / chunk_compress_factor / latent_dim from tts.json
        std::string tts_json = read_file_str(onnx_dir + "/tts.json");
        double v = 0.0;
        if (json_get_double(tts_json, "sample_rate", v)) sample_rate_ = static_cast<int>(v);
        if (json_get_double(tts_json, "base_chunk_size", v)) base_chunk_size_ = static_cast<int>(v);
        if (json_get_double(tts_json, "chunk_compress_factor", v)) chunk_compress_factor_ = static_cast<int>(v);
        if (json_get_double(tts_json, "latent_dim", v)) ldim_ = static_cast<int>(v);

        check_ort(g_ort->CreateSession(env_, (onnx_dir + "/duration_predictor.onnx").c_str(), sess_opts_, &dp_sess_), "Load duration_predictor");
        check_ort(g_ort->CreateSession(env_, (onnx_dir + "/text_encoder.onnx").c_str(), sess_opts_, &enc_sess_), "Load text_encoder");
        check_ort(g_ort->CreateSession(env_, (onnx_dir + "/vector_estimator.onnx").c_str(), sess_opts_, &ve_sess_), "Load vector_estimator");
        check_ort(g_ort->CreateSession(env_, (onnx_dir + "/vocoder.onnx").c_str(), sess_opts_, &voc_sess_), "Load vocoder");
    }

    ~SupertonicEngine() {
        if (voc_sess_) g_ort->ReleaseSession(voc_sess_);
        if (ve_sess_) g_ort->ReleaseSession(ve_sess_);
        if (enc_sess_) g_ort->ReleaseSession(enc_sess_);
        if (dp_sess_) g_ort->ReleaseSession(dp_sess_);
        if (sess_opts_) g_ort->ReleaseSessionOptions(sess_opts_);
        if (mem_info_) g_ort->ReleaseMemoryInfo(mem_info_);
        if (env_) g_ort->ReleaseEnv(env_);
    }

    int sample_rate() const { return sample_rate_; }

    const VoiceStyle& get_style(const std::string& voice_name) {
        auto it = styles_.find(voice_name);
        if (it != styles_.end()) return it->second;
        std::string path = model_dir_ + "/voice_styles/" + voice_name + ".json";
        std::string s = read_file_str(path);
        size_t pos_ttl = s.find("\"style_ttl\"");
        size_t pos_dp = s.find("\"style_dp\"");
        if (pos_ttl == std::string::npos || pos_dp == std::string::npos) {
            throw std::runtime_error("Invalid voice style JSON: " + path);
        }
        VoiceStyle vs;
        vs.ttl = parse_float_array_after_key(s, pos_ttl, "data");
        vs.ttl_dims = parse_dims_after_key(s, pos_ttl);
        vs.dp = parse_float_array_after_key(s, pos_dp, "data");
        vs.dp_dims = parse_dims_after_key(s, pos_dp);
        auto res = styles_.emplace(voice_name, std::move(vs));
        return res.first->second;
    }

    std::vector<float> synthesize(
        const std::string& text,
        const std::string& voice,
        const std::string& lang,
        int total_steps,
        float speed,
        uint32_t seed,
        SynthMetrics& metrics
    ) {
        metrics = SynthMetrics{};
        double t_all0 = now_ms();
        const VoiceStyle& style = get_style(voice);
        auto chunks = chunk_text(text, 260);
        std::vector<float> full_wav;
        const size_t sil_n = static_cast<size_t>(0.25 * sample_rate_);

        for (size_t ci = 0; ci < chunks.size(); ci++) {
            auto wav_c = synthesize_chunk(chunks[ci], style, lang, total_steps, speed, seed ? (seed + static_cast<uint32_t>(ci)) : 0, metrics);
            if (ci > 0 && !full_wav.empty() && !wav_c.empty()) {
                full_wav.insert(full_wav.end(), sil_n, 0.0f);
            }
            full_wav.insert(full_wav.end(), wav_c.begin(), wav_c.end());
        }
        metrics.total_ms = now_ms() - t_all0;
        metrics.audio_s = static_cast<double>(full_wav.size()) / static_cast<double>(sample_rate_);
        return full_wav;
    }

private:
    OrtValue* make_f32_tensor(std::vector<float>& buf, const std::vector<int64_t>& shape) {
        OrtValue* val = nullptr;
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(
            mem_info_, buf.data(), buf.size() * sizeof(float),
            shape.data(), shape.size(), ONNX_TENSOR_ELEMENT_DATA_TYPE_FLOAT, &val), "CreateTensor f32");
        return val;
    }

    OrtValue* make_i64_tensor(std::vector<int64_t>& buf, const std::vector<int64_t>& shape) {
        OrtValue* val = nullptr;
        check_ort(g_ort->CreateTensorWithDataAsOrtValue(
            mem_info_, buf.data(), buf.size() * sizeof(int64_t),
            shape.data(), shape.size(), ONNX_TENSOR_ELEMENT_DATA_TYPE_INT64, &val), "CreateTensor i64");
        return val;
    }

    std::vector<float> synthesize_chunk(
        const std::string& chunk,
        const VoiceStyle& style,
        const std::string& lang,
        int total_steps,
        float speed,
        uint32_t seed,
        SynthMetrics& metrics
    ) {
        std::string pre = preprocess_text(chunk, lang);
        auto ids = text_to_ids(pre, indexer_);
        if (ids.empty()) return {};
        int64_t T = static_cast<int64_t>(ids.size());
        std::vector<float> text_mask(static_cast<size_t>(T), 1.0f);

        std::vector<float> style_dp = style.dp;
        std::vector<float> style_ttl = style.ttl;

        OrtValue* t_ids = make_i64_tensor(ids, {1, T});
        OrtValue* t_mask = make_f32_tensor(text_mask, {1, 1, T});
        OrtValue* t_sdp = make_f32_tensor(style_dp, style.dp_dims);
        OrtValue* t_sttl = make_f32_tensor(style_ttl, style.ttl_dims);

        // 1. Duration predictor
        double t0 = now_ms();
        const char* dp_in_names[] = {"text_ids", "style_dp", "text_mask"};
        const OrtValue* dp_in[] = {t_ids, t_sdp, t_mask};
        const char* dp_out_names[] = {"duration"};
        OrtValue* dp_out = nullptr;
        check_ort(g_ort->Run(dp_sess_, nullptr, dp_in_names, dp_in, 3, dp_out_names, 1, &dp_out), "Run dp");
        float* dur_ptr = nullptr;
        check_ort(g_ort->GetTensorMutableData(dp_out, reinterpret_cast<void**>(&dur_ptr)), "Get dur");
        float dur_s = std::max(0.1f, dur_ptr[0] / std::max(0.5f, speed));
        g_ort->ReleaseValue(dp_out);
        metrics.dp_ms += (now_ms() - t0);

        // 2. Text encoder
        t0 = now_ms();
        const char* enc_in_names[] = {"text_ids", "style_ttl", "text_mask"};
        const OrtValue* enc_in[] = {t_ids, t_sttl, t_mask};
        const char* enc_out_names[] = {"text_emb"};
        OrtValue* enc_out = nullptr;
        check_ort(g_ort->Run(enc_sess_, nullptr, enc_in_names, enc_in, 3, enc_out_names, 1, &enc_out), "Run enc");
        metrics.enc_ms += (now_ms() - t0);

        // 3. Flow matching denoising loop
        t0 = now_ms();
        const int64_t wav_len = static_cast<int64_t>(std::floor(dur_s * sample_rate_));
        const int64_t chunk_size = static_cast<int64_t>(base_chunk_size_) * chunk_compress_factor_;
        const int64_t L = std::max<int64_t>(1, (wav_len + chunk_size - 1) / chunk_size);
        const int64_t C = static_cast<int64_t>(ldim_) * chunk_compress_factor_;

        std::mt19937 rng(seed ? seed : std::random_device{}());
        std::normal_distribution<float> norm(0.0f, 1.0f);
        std::vector<float> xt(static_cast<size_t>(C * L));
        for (float& x : xt) x = norm(rng);
        std::vector<float> latent_mask(static_cast<size_t>(L), 1.0f);
        std::vector<float> total_step_v = {static_cast<float>(total_steps)};
        std::vector<float> cur_step_v = {0.0f};

        OrtValue* t_lmask = make_f32_tensor(latent_mask, {1, 1, L});
        OrtValue* t_tstep = make_f32_tensor(total_step_v, {1});

        const char* ve_in_names[] = {
            "noisy_latent", "text_emb", "style_ttl", "latent_mask", "text_mask", "current_step", "total_step"
        };
        const char* ve_out_names[] = {"denoised_latent"};

        for (int step = 0; step < total_steps; step++) {
            cur_step_v[0] = static_cast<float>(step);
            OrtValue* t_xt = make_f32_tensor(xt, {1, C, L});
            OrtValue* t_cstep = make_f32_tensor(cur_step_v, {1});
            const OrtValue* ve_in[] = {t_xt, enc_out, t_sttl, t_lmask, t_mask, t_cstep, t_tstep};
            OrtValue* ve_out = nullptr;
            check_ort(g_ort->Run(ve_sess_, nullptr, ve_in_names, ve_in, 7, ve_out_names, 1, &ve_out), "Run ve");
            float* out_ptr = nullptr;
            check_ort(g_ort->GetTensorMutableData(ve_out, reinterpret_cast<void**>(&out_ptr)), "Get ve");
            std::memcpy(xt.data(), out_ptr, xt.size() * sizeof(float));
            g_ort->ReleaseValue(ve_out);
            g_ort->ReleaseValue(t_xt);
            g_ort->ReleaseValue(t_cstep);
        }
        g_ort->ReleaseValue(t_lmask);
        g_ort->ReleaseValue(t_tstep);
        g_ort->ReleaseValue(enc_out);
        g_ort->ReleaseValue(t_ids);
        g_ort->ReleaseValue(t_mask);
        g_ort->ReleaseValue(t_sdp);
        g_ort->ReleaseValue(t_sttl);
        metrics.flow_ms += (now_ms() - t0);

        // 4. Vocoder
        t0 = now_ms();
        OrtValue* t_lat = make_f32_tensor(xt, {1, C, L});
        const char* voc_in_names[] = {"latent"};
        const OrtValue* voc_in[] = {t_lat};
        const char* voc_out_names[] = {"wav_tts"};
        OrtValue* voc_out = nullptr;
        check_ort(g_ort->Run(voc_sess_, nullptr, voc_in_names, voc_in, 1, voc_out_names, 1, &voc_out), "Run voc");
        OrtTensorTypeAndShapeInfo* info = nullptr;
        check_ort(g_ort->GetTensorTypeAndShape(voc_out, &info), "Voc shape");
        size_t elem_cnt = 0;
        check_ort(g_ort->GetTensorShapeElementCount(info, &elem_cnt), "Voc cnt");
        g_ort->ReleaseTensorTypeAndShapeInfo(info);
        float* wav_ptr = nullptr;
        check_ort(g_ort->GetTensorMutableData(voc_out, reinterpret_cast<void**>(&wav_ptr)), "Get wav");
        size_t keep = std::min<size_t>(elem_cnt, static_cast<size_t>(wav_len));
        std::vector<float> wav(wav_ptr, wav_ptr + keep);
        g_ort->ReleaseValue(voc_out);
        g_ort->ReleaseValue(t_lat);
        metrics.voc_ms += (now_ms() - t0);

        return wav;
    }

    std::string model_dir_;
    int threads_ = 2;
    int sample_rate_ = 44100;
    int base_chunk_size_ = 512;
    int chunk_compress_factor_ = 6;
    int ldim_ = 24;

    OrtEnv* env_ = nullptr;
    OrtMemoryInfo* mem_info_ = nullptr;
    OrtSessionOptions* sess_opts_ = nullptr;
    OrtSession* dp_sess_ = nullptr;
    OrtSession* enc_sess_ = nullptr;
    OrtSession* ve_sess_ = nullptr;
    OrtSession* voc_sess_ = nullptr;

    std::vector<int64_t> indexer_;
    std::map<std::string, VoiceStyle> styles_;
};

int main(int argc, char** argv) {
    std::string model_dir;
    std::string voice = "F1";
    std::string lang = "ro";
    std::string out_wav;
    int steps = 5;
    float speed = 1.05f;
    int threads = 2;
    uint32_t seed = 0;
    bool serve = false;
    bool wav_16k = false;
    std::vector<std::string> texts;

    for (int i = 1; i < argc; i++) {
        std::string a = argv[i];
        if (a == "--model-dir" && i + 1 < argc) model_dir = argv[++i];
        else if (a == "--voice" && i + 1 < argc) voice = argv[++i];
        else if (a == "--lang" && i + 1 < argc) lang = argv[++i];
        else if (a == "--steps" && i + 1 < argc) steps = std::stoi(argv[++i]);
        else if (a == "--speed" && i + 1 < argc) speed = std::stof(argv[++i]);
        else if (a == "--threads" && i + 1 < argc) threads = std::stoi(argv[++i]);
        else if (a == "--seed" && i + 1 < argc) seed = static_cast<uint32_t>(std::stoul(argv[++i]));
        else if (a == "--out-wav" && i + 1 < argc) out_wav = argv[++i];
        else if (a == "--wav-16k") wav_16k = true;
        else if (a == "--serve") serve = true;
        else if (a == "--text" && i + 1 < argc) texts.push_back(argv[++i]);
    }

    if (model_dir.empty()) {
        std::cerr << "Usage: supertonic_worker --model-dir <dir> [--serve | --text \"...\"]\n";
        return 2;
    }

    try {
        double t0 = now_ms();
        SupertonicEngine eng(model_dir, threads);
        double load_ms = now_ms() - t0;

        if (serve) {
            // Warm up default F1/F2 style JSONs (tiny, <1ms)
            try { eng.get_style("F1"); } catch (...) {}
            try { eng.get_style("F2"); } catch (...) {}
            std::cout << "{\"ready\":true,\"load_ms\":" << std::fixed << load_ms
                      << ",\"rss_mb\":" << get_rss_mb()
                      << ",\"threads\":" << threads
                      << ",\"sample_rate\":" << eng.sample_rate() << "}" << std::endl;
            std::string line;
            while (std::getline(std::cin, line)) {
                if (line.empty()) continue;
                std::string cmd;
                if (json_get_string(line, "cmd", cmd)) {
                    if (cmd == "quit") {
                        std::cout << "{\"ok\":true,\"bye\":true}" << std::endl;
                        break;
                    }
                    if (cmd == "ping") {
                        std::cout << "{\"ok\":true,\"rss_mb\":" << get_rss_mb() << "}" << std::endl;
                        continue;
                    }
                }
                try {
                    std::string req_text, req_voice = voice, req_lang = lang, req_out_wav;
                    double d_steps = steps, d_speed = speed, d_seed = 0.0;
                    if (!json_get_string(line, "text", req_text) || req_text.empty()) {
                        std::cout << "{\"ok\":false,\"error\":\"missing text\"}" << std::endl;
                        continue;
                    }
                    json_get_string(line, "voice", req_voice);
                    json_get_string(line, "lang", req_lang);
                    json_get_string(line, "out_wav", req_out_wav);
                    json_get_double(line, "steps", d_steps);
                    json_get_double(line, "speed", d_speed);
                    json_get_double(line, "seed", d_seed);

                    SynthMetrics m;
                    auto wav_f32 = eng.synthesize(
                        req_text, req_voice, req_lang,
                        std::max(1, std::min(16, static_cast<int>(d_steps))),
                        static_cast<float>(std::max(0.7, std::min(1.6, d_speed))),
                        static_cast<uint32_t>(d_seed),
                        m
                    );
                    auto pcm16 = resample_to_16k_s16(wav_f32, eng.sample_rate(), 16000);
                    if (!req_out_wav.empty()) {
                        write_wav_s16(req_out_wav, pcm16, 16000);
                    }
                    std::string b64 = base64_encode(reinterpret_cast<const uint8_t*>(pcm16.data()), pcm16.size() * 2);
                    double rtf = (m.audio_s > 1e-6) ? ((m.total_ms / 1000.0) / m.audio_s) : 0.0;
                    std::cout << "{\"ok\":true"
                              << ",\"voice\":\"" << json_escape(req_voice) << "\""
                              << ",\"lang\":\"" << json_escape(req_lang) << "\""
                              << ",\"steps\":" << static_cast<int>(d_steps)
                              << ",\"total_ms\":" << m.total_ms
                              << ",\"dp_ms\":" << m.dp_ms
                              << ",\"enc_ms\":" << m.enc_ms
                              << ",\"flow_ms\":" << m.flow_ms
                              << ",\"voc_ms\":" << m.voc_ms
                              << ",\"audio_s\":" << m.audio_s
                              << ",\"rtf\":" << rtf
                              << ",\"rss_mb\":" << get_rss_mb()
                              << ",\"pcm_bytes\":" << (pcm16.size() * 2)
                              << ",\"pcm16_b64\":\"" << b64 << "\"}" << std::endl;
                } catch (const std::exception& e) {
                    std::cout << "{\"ok\":false,\"error\":\"" << json_escape(e.what()) << "\"}" << std::endl;
                }
            }
            return 0;
        }

        // CLI / Benchmark mode
        if (texts.empty()) {
            texts = {
                "Bună! Eu sunt Loona, robotul tău.",
                "Salut! Sunt Loona și acum vorbesc complet offline, fără cloud.",
                "Astăzi afară sunt cinci grade și cerul este înnorat.",
            };
        }
        std::printf("loaded model_dir=%s threads=%d load_ms=%.1f rss_mb=%.1f\n",
                    model_dir.c_str(), threads, load_ms, get_rss_mb());
        double sum_ms = 0.0, sum_audio = 0.0;
        for (size_t i = 0; i < texts.size(); i++) {
            SynthMetrics m;
            auto wav_f32 = eng.synthesize(texts[i], voice, lang, steps, speed, seed, m);
            sum_ms += m.total_ms;
            sum_audio += m.audio_s;
            double rtf = (m.audio_s > 1e-6) ? ((m.total_ms / 1000.0) / m.audio_s) : 0.0;
            std::printf("  [%zu] voice=%s steps=%d total=%.0fms (dp=%.0f enc=%.0f flow=%.0f voc=%.0f) audio=%.2fs RTF=%.2f rss=%.1fMB\n",
                        i, voice.c_str(), steps, m.total_ms, m.dp_ms, m.enc_ms, m.flow_ms, m.voc_ms, m.audio_s, rtf, get_rss_mb());
            if (!out_wav.empty() && i == 0) {
                if (wav_16k) {
                    auto pcm16 = resample_to_16k_s16(wav_f32, eng.sample_rate(), 16000);
                    write_wav_s16(out_wav, pcm16, 16000);
                } else {
                    auto pcm44 = resample_to_16k_s16(wav_f32, eng.sample_rate(), eng.sample_rate());
                    write_wav_s16(out_wav, pcm44, eng.sample_rate());
                }
            }
        }
        std::printf("SUMMARY voice=%s steps=%d threads=%d total=%.2fs audio=%.2fs RTF=%.2f rss=%.1fMB\n",
                    voice.c_str(), steps, threads, sum_ms / 1000.0, sum_audio,
                    (sum_audio > 1e-6) ? ((sum_ms / 1000.0) / sum_audio) : 0.0, get_rss_mb());
        return 0;
    } catch (const std::exception& e) {
        std::cerr << "ERROR: " << e.what() << "\n";
        return 1;
    }
}
