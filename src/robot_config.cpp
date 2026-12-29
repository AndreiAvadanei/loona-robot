#include "loona_hal/robot_config.hpp"
#include "loona_hal/ipc_server.hpp"

#include <algorithm>
#include <atomic>
#include <cctype>
#include <cerrno>
#include <climits>
#include <cstdio>
#include <cstdlib>
#include <fcntl.h>
#include <sstream>
#include <sys/stat.h>
#include <unistd.h>

namespace loona_hal {

namespace {

constexpr size_t kMaxConfigFileBytes = 1024U * 1024U; // 1 MiB safety cap

std::string trim(const std::string& s) {
    size_t a = 0;
    while (a < s.size() && std::isspace(static_cast<unsigned char>(s[a]))) ++a;
    size_t b = s.size();
    while (b > a && std::isspace(static_cast<unsigned char>(s[b - 1]))) --b;
    return s.substr(a, b - a);
}

void strip_utf8_bom(std::string& s) {
    if (s.size() >= 3 &&
        static_cast<unsigned char>(s[0]) == 0xEF &&
        static_cast<unsigned char>(s[1]) == 0xBB &&
        static_cast<unsigned char>(s[2]) == 0xBF) {
        s.erase(0, 3);
    }
}

bool read_entire_file(const std::string& path, std::string& out) {
    int flags = O_RDONLY | O_CLOEXEC;
#ifdef O_NOFOLLOW
    flags |= O_NOFOLLOW;
#endif
    int fd = ::open(path.c_str(), flags);
    if (fd < 0) return false;
    struct stat st {};
    if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
        st.st_size < 0 || static_cast<uint64_t>(st.st_size) > kMaxConfigFileBytes) {
        ::close(fd);
        return false;
    }
    out.clear();
    out.reserve(static_cast<size_t>(st.st_size));
    char buf[4096];
    while (out.size() <= kMaxConfigFileBytes) {
        const ssize_t n = ::read(fd, buf, sizeof(buf));
        if (n < 0) {
            if (errno == EINTR) continue;
            ::close(fd);
            out.clear();
            return false;
        }
        if (n == 0) break;
        if (out.size() + static_cast<size_t>(n) > kMaxConfigFileBytes) {
            ::close(fd);
            out.clear();
            return false;
        }
        out.append(buf, static_cast<size_t>(n));
    }
    ::close(fd);
    strip_utf8_bom(out);
    return true;
}

bool mkdir_p(const std::string& dir) {
    if (dir.empty()) return true;
    struct stat st {};
    if (::stat(dir.c_str(), &st) == 0) return S_ISDIR(st.st_mode);
    std::string cur;
    cur.reserve(dir.size());
    size_t i = 0;
    if (dir[0] == '/') {
        cur.push_back('/');
        i = 1;
    }
    while (i < dir.size()) {
        const size_t slash = dir.find('/', i);
        const std::string part = (slash == std::string::npos) ? dir.substr(i) : dir.substr(i, slash - i);
        if (!part.empty()) {
            if (!cur.empty() && cur.back() != '/') cur.push_back('/');
            cur += part;
            if (::mkdir(cur.c_str(), 0755) != 0) {
                if (errno != EEXIST) return false;
                struct stat cst {};
                if (::stat(cur.c_str(), &cst) != 0 || !S_ISDIR(cst.st_mode)) return false;
            }
        }
        if (slash == std::string::npos) break;
        i = slash + 1;
    }
    return true;
}

bool write_file_atomic(const std::string& path, const std::string& content) {
    if (path.empty()) return false;
    struct stat dst_st {};
    if (::lstat(path.c_str(), &dst_st) == 0 && S_ISLNK(dst_st.st_mode)) {
        return false; // never follow or overwrite symlink targets
    }
    std::string parent;
    const size_t slash = path.find_last_of('/');
    if (slash != std::string::npos) {
        parent = (slash == 0) ? std::string("/") : path.substr(0, slash);
        if (slash > 0 && !mkdir_p(parent)) return false;
    }

    static std::atomic<uint64_t> g_tmp_seq{0};
    int fd = -1;
    std::string tmp;
    int flags = O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC;
#ifdef O_NOFOLLOW
    flags |= O_NOFOLLOW;
#endif
    for (int tries = 0; tries < 16; ++tries) {
        const uint64_t seq = g_tmp_seq.fetch_add(1, std::memory_order_relaxed);
        tmp = path + ".tmp." + std::to_string(static_cast<long>(::getpid())) + "." + std::to_string(seq);
        fd = ::open(tmp.c_str(), flags, 0644);
        if (fd >= 0) break;
        if (errno != EEXIST) return false;
    }
    if (fd < 0) return false;

    size_t off = 0;
    while (off < content.size()) {
        const ssize_t n = ::write(fd, content.data() + off, content.size() - off);
        if (n < 0) {
            if (errno == EINTR) continue;
            ::close(fd);
            ::unlink(tmp.c_str());
            return false;
        }
        if (n == 0) {
            ::close(fd);
            ::unlink(tmp.c_str());
            return false;
        }
        off += static_cast<size_t>(n);
    }

    if (::fsync(fd) != 0) {
        ::close(fd);
        ::unlink(tmp.c_str());
        return false;
    }
    if (::close(fd) != 0) {
        ::unlink(tmp.c_str());
        return false;
    }
    if (::rename(tmp.c_str(), path.c_str()) != 0) {
        ::unlink(tmp.c_str());
        return false;
    }

    // Best-effort parent directory fsync for ext4/f2fs crash/power-loss durability
    const std::string sync_dir = parent.empty() ? std::string(".") : parent;
    int dfd = ::open(sync_dir.c_str(), O_RDONLY | O_CLOEXEC);
    if (dfd >= 0) {
        (void)::fsync(dfd);
        ::close(dfd);
    }
    return true;
}

bool parse_strict_int(const std::string& s, int& out) {
    const std::string t = trim(s);
    if (t.empty()) return false;
    errno = 0;
    char* end = nullptr;
    const long long v = std::strtoll(t.c_str(), &end, 10);
    if (errno == ERANGE || !end || end == t.c_str() || *end != '\0') return false;
    if (v < static_cast<long long>(INT_MIN) || v > static_cast<long long>(INT_MAX)) return false;
    out = static_cast<int>(v);
    return true;
}

bool read_json_bool_or_int(const std::string& json, const char* key, bool& out) {
    bool bv = false;
    if (json_mini::get_bool(json, key, bv)) {
        out = bv;
        return true;
    }
    int64_t iv = 0;
    if (json_mini::get_int64(json, key, iv)) {
        out = (iv != 0);
        return true;
    }
    return false;
}

} // namespace

bool load_settings_ini(const std::string& path, RobotSettings& out) {
    std::string raw;
    if (!read_entire_file(path, raw)) return false;

    std::istringstream iss(raw);
    bool in_setting = false;
    bool found_any = false;
    std::string line;
    while (std::getline(iss, line)) {
        const std::string t = trim(line);
        if (t.empty() || t[0] == '#' || t[0] == ';') continue;
        if (t.front() == '[' && t.back() == ']') {
            const std::string sec = trim(t.substr(1, t.size() - 2));
            in_setting = (sec == "SETTING" || sec == "setting");
            continue;
        }
        if (!in_setting) continue;
        const size_t eq = t.find('=');
        if (eq == std::string::npos) continue;
        const std::string key = trim(t.substr(0, eq));
        const std::string val = trim(t.substr(eq + 1));
        int iv = 0;
        if (key == "brightness" && parse_strict_int(val, iv)) {
            if (iv >= 0 && iv <= 100) {
                out.brightness = iv;
                found_any = true;
            }
        } else if (key == "volume" && parse_strict_int(val, iv)) {
            if (iv >= 0 && iv <= 100) {
                out.volume = iv;
                found_any = true;
            }
        }
    }
    return found_any;
}

bool save_settings_ini(const std::string& path, const RobotSettings& s) {
    const int br = std::max(0, std::min(100, s.brightness));
    const int vl = std::max(0, std::min(100, s.volume));
    std::ostringstream os;
    os << "[SETTING]\n"
       << "brightness = " << br << "\n"
       << "volume = " << vl << "\n";
    return write_file_atomic(path, os.str());
}

bool update_low_battery_cfg_from_json(const std::string& json, LowBatteryConfig& inout) {
    bool any = false;
    bool bv = false;
    int64_t iv = 0;

    if (read_json_bool_or_int(json, "is_auto_recharge", bv)) {
        inout.is_auto_recharge = bv;
        any = true;
    }
    if (json_mini::get_int64(json, "recharge_priority", iv)) {
        inout.recharge_priority = static_cast<int>(std::max<int64_t>(0, std::min<int64_t>(1, iv)));
        any = true;
    }
    if (json_mini::get_int64(json, "recharge_battery", iv)) {
        inout.recharge_battery = static_cast<int>(std::max<int64_t>(1, std::min<int64_t>(99, iv)));
        any = true;
    }
    if (read_json_bool_or_int(json, "is_no_inter_auto_recharge", bv)) {
        inout.is_no_inter_auto_recharge = bv;
        any = true;
    }
    if (json_mini::get_int64(json, "recharge_minutes", iv)) {
        inout.recharge_minutes = static_cast<int>(std::max<int64_t>(1, std::min<int64_t>(1440, iv)));
        any = true;
    }
    if (read_json_bool_or_int(json, "is_auto_drive_out", bv)) {
        inout.is_auto_drive_out = bv;
        any = true;
    }
    if (json_mini::get_int64(json, "auto_exit_charge_max_battery", iv)) {
        inout.auto_exit_charge_max_battery = static_cast<int>(std::max<int64_t>(1, std::min<int64_t>(100, iv)));
        any = true;
    }
    if (read_json_bool_or_int(json, "is_hello_auto_drive_out", bv)) {
        inout.is_hello_auto_drive_out = bv;
        any = true;
    }
    if (json_mini::get_int64(json, "hello_exit_charge_max_battery", iv)) {
        inout.hello_exit_charge_max_battery = static_cast<int>(std::max<int64_t>(1, std::min<int64_t>(100, iv)));
        any = true;
    }
    if (json_mini::get_int64(json, "not_disturb_start_time", iv)) {
        inout.not_disturb_start_sec = static_cast<int>(std::max<int64_t>(0, std::min<int64_t>(86399, iv)));
        any = true;
    }
    if (json_mini::get_int64(json, "not_disturb_end_time", iv)) {
        inout.not_disturb_end_sec = static_cast<int>(std::max<int64_t>(0, std::min<int64_t>(86399, iv)));
        any = true;
    }
    return any;
}

bool load_low_battery_cfg(const std::string& path, LowBatteryConfig& out) {
    std::string raw;
    if (!read_entire_file(path, raw)) return false;
    return update_low_battery_cfg_from_json(raw, out);
}

std::string low_battery_cfg_to_json(const LowBatteryConfig& cfg) {
    std::ostringstream os;
    os << "{\"is_auto_recharge\":" << (cfg.is_auto_recharge ? 1 : 0)
       << ",\"recharge_priority\":" << cfg.recharge_priority
       << ",\"recharge_battery\":" << cfg.recharge_battery
       << ",\"is_no_inter_auto_recharge\":" << (cfg.is_no_inter_auto_recharge ? 1 : 0)
       << ",\"recharge_minutes\":" << cfg.recharge_minutes
       << ",\"is_auto_drive_out\":" << (cfg.is_auto_drive_out ? 1 : 0)
       << ",\"auto_exit_charge_max_battery\":" << cfg.auto_exit_charge_max_battery
       << ",\"is_hello_auto_drive_out\":" << (cfg.is_hello_auto_drive_out ? 1 : 0)
       << ",\"hello_exit_charge_max_battery\":" << cfg.hello_exit_charge_max_battery
       << ",\"not_disturb_start_time\":" << cfg.not_disturb_start_sec
       << ",\"not_disturb_end_time\":" << cfg.not_disturb_end_sec
       << "}";
    return os.str();
}

bool save_low_battery_cfg(const std::string& path, const LowBatteryConfig& cfg) {
    return write_file_atomic(path, low_battery_cfg_to_json(cfg) + "\n");
}

bool load_personality_cfg(const std::string& config_dir, int& behavior_out, int& version_flag_out) {
    bool any = false;
    std::string raw;
    if (read_entire_file(config_dir + "/" + kBehaviorSettingsFileName, raw)) {
        int64_t b = 0;
        if (json_mini::get_int64(raw, "behavior_settings", b) && b >= 0 && b <= 2) {
            behavior_out = static_cast<int>(b);
            any = true;
        }
    }
    raw.clear();
    if (read_entire_file(config_dir + "/" + kVersionFlagFileName, raw)) {
        int vf = 0;
        if (parse_strict_int(raw, vf) && (vf == 0 || vf == 1)) {
            version_flag_out = vf;
            any = true;
        }
    }
    return any;
}

bool save_personality_cfg(const std::string& config_dir, int behavior, int version_flag) {
    const bool a = write_file_atomic(config_dir + "/" + kBehaviorSettingsFileName,
                                     "{\n  \"behavior_settings\": " + std::to_string(behavior) + "\n}\n");
    const bool b = write_file_atomic(config_dir + "/" + kVersionFlagFileName, std::to_string(version_flag));
    return a && b;
}

bool load_face_call_cfg(const std::string& path, std::unordered_map<int32_t, int>& out_roles) {
    std::string raw;
    if (!read_entire_file(path, raw)) return false;

    const std::string s = trim(raw);
    if (s.empty()) return false;

    // Modern format: top-level JSON array of {"index": <int uid>, "callingNameIndex": <0..4>, ...}
    if (s.front() == '[') {
        std::unordered_map<int32_t, int> parsed;
        const size_t n = s.size();
        size_t i = 1;
        bool in_str = false;
        int arr_depth = 1;
        while (i < n && arr_depth > 0) {
            const char c = s[i];
            if (in_str) {
                if (c == '\\') { i = std::min(i + 2, n); continue; }
                if (c == '"') in_str = false;
                ++i;
                continue;
            }
            if (c == '"') { in_str = true; ++i; continue; }
            if (c == '[') { ++arr_depth; ++i; continue; }
            if (c == ']') { --arr_depth; ++i; continue; }
            if (c == '{' && arr_depth == 1) {
                const size_t start = i;
                int obj_depth = 1;
                ++i;
                while (i < n && obj_depth > 0) {
                    const char oc = s[i];
                    if (in_str) {
                        if (oc == '\\') { i = std::min(i + 2, n); continue; }
                        if (oc == '"') in_str = false;
                        ++i;
                        continue;
                    }
                    if (oc == '"') { in_str = true; ++i; continue; }
                    if (oc == '{') ++obj_depth;
                    else if (oc == '}') --obj_depth;
                    ++i;
                }
                if (obj_depth == 0) {
                    const std::string obj = s.substr(start, i - start);
                    int64_t uid = -1;
                    int64_t role_idx = -1;
                    if (json_mini::get_int64(obj, "index", uid) &&
                        json_mini::get_int64(obj, "callingNameIndex", role_idx) &&
                        uid >= 0 && uid <= static_cast<int64_t>(INT32_MAX) &&
                        role_idx >= 0 && role_idx <= 4) {
                        parsed[static_cast<int32_t>(uid)] = static_cast<int>(role_idx);
                    }
                }
                continue;
            }
            ++i;
        }
        // Only reject unclosed/malformed arrays; a valid empty "[]" MUST clear stale roles!
        if (arr_depth != 0) return false;
        out_roles = std::move(parsed);
        return true;
    }

    // Exact legacy format from FaceCallCfg::get_all_cfg @ 0x1025720:
    // {"face_call": <int>} -> 1=Mommy(1), 2=Boss(2), any other int (incl. 0,3,4)=Papa(0)
    int64_t legacy_role = -1;
    if (json_mini::get_int64(s, "face_call", legacy_role)) {
        out_roles.clear();
        out_roles[0] = (legacy_role == 1 || legacy_role == 2) ? static_cast<int>(legacy_role) : 0;
        return true;
    }
    return false;
}

} // namespace loona_hal
