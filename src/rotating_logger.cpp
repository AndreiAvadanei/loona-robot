#include "loona_hal/rotating_logger.hpp"

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <dirent.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <vector>

namespace loona_hal {

namespace {

bool mkdir_p(const std::string& path) {
    if (path.empty()) return false;
    std::string cur;
    if (path[0] == '/') cur = "/";
    size_t i = (path[0] == '/') ? 1 : 0;
    while (i <= path.size()) {
        size_t sl = path.find('/', i);
        if (sl == std::string::npos) sl = path.size();
        if (sl > i) {
            if (!cur.empty() && cur.back() != '/') cur.push_back('/');
            cur.append(path, i, sl - i);
            struct stat st {};
            if (::stat(cur.c_str(), &st) != 0) {
                if (::mkdir(cur.c_str(), 0755) != 0 && errno != EEXIST) {
                    return false;
                }
            } else if (!S_ISDIR(st.st_mode)) {
                return false;
            }
        }
        i = sl + 1;
    }
    return true;
}

const char* level_str(LogLevel lvl) {
    switch (lvl) {
        case LogLevel::Debug: return "DEBUG";
        case LogLevel::Info:  return "INFO ";
        case LogLevel::Warn:  return "WARN ";
        case LogLevel::Error: return "ERROR";
    }
    return "INFO ";
}

void write_all_fd(int fd, const char* data, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t w = ::write(fd, data + off, len - off);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            break;
        }
        off += static_cast<size_t>(w);
    }
}

} // namespace

std::string default_log_dir() {
    struct stat st {};
    if (::stat("/userdata", &st) == 0 && S_ISDIR(st.st_mode) && ::access("/userdata", W_OK) == 0) {
        return "/userdata/loona_hal/logs";
    }
    return "/tmp/loona_hal_logs";
}

RotatingLogger& RotatingLogger::instance() {
    static RotatingLogger inst;
    return inst;
}

RotatingLogger::~RotatingLogger() {
    shutdown();
}

bool RotatingLogger::init(const RotatingLogConfig& cfg) {
    std::lock_guard<std::mutex> lk(mtx_);
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    cfg_ = cfg;
    if (cfg_.max_file_bytes < 4096U) cfg_.max_file_bytes = 4096U;
    if (cfg_.max_age_seconds < 60LL) cfg_.max_age_seconds = 60LL;
    min_level_.store(static_cast<int>(cfg_.min_level), std::memory_order_release);
    active_path_.clear();
    cur_bytes_ = 0;
    open_yday_ = -1;

    // Ensure line-buffered stdout/stderr so redirected logs survive crashes
    std::setvbuf(stdout, nullptr, _IOLBF, 0);
    std::setvbuf(stderr, nullptr, _IOLBF, 0);

    if (cfg_.dir.empty() || cfg_.file_prefix.empty()) {
        return true;
    }
    if (!mkdir_p(cfg_.dir)) {
        return false;
    }

    const auto now = std::chrono::system_clock::now();
    const time_t now_t = std::chrono::system_clock::to_time_t(now);
    struct tm tmv {};
    ::localtime_r(&now_t, &tmv);

    prune_locked(static_cast<int64_t>(now_t));
    return ensure_open_locked(tmv.tm_yday);
}

void RotatingLogger::shutdown() {
    std::lock_guard<std::mutex> lk(mtx_);
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
}

std::string RotatingLogger::active_path() const {
    std::lock_guard<std::mutex> lk(mtx_);
    return active_path_;
}

bool RotatingLogger::ensure_open_locked(int cur_yday) {
    if (cfg_.dir.empty() || cfg_.file_prefix.empty()) return false;
    if (fd_ >= 0) return true;
    std::string p = cfg_.dir;
    if (!p.empty() && p.back() != '/') p.push_back('/');
    p += cfg_.file_prefix;
    int fd = ::open(p.c_str(), O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (fd < 0) return false;
    struct stat st {};
    if (::fstat(fd, &st) == 0 && st.st_size > 0) {
        cur_bytes_ = static_cast<size_t>(st.st_size);
    } else {
        cur_bytes_ = 0;
    }
    fd_ = fd;
    open_yday_ = cur_yday;
    active_path_ = std::move(p);
    return true;
}

void RotatingLogger::rotate_locked(int64_t now_epoch, int cur_yday) {
    if (fd_ >= 0) {
        ::close(fd_);
        fd_ = -1;
    }
    if (!active_path_.empty()) {
        const time_t t = static_cast<time_t>(now_epoch);
        struct tm tmv {};
        ::localtime_r(&t, &tmv);
        char ts[32];
        std::snprintf(ts, sizeof(ts), "%04d%02d%02d_%02d%02d%02d",
                      tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday,
                      tmv.tm_hour, tmv.tm_min, tmv.tm_sec);
        std::string dst = active_path_ + "." + ts;
        // Avoid colliding if rotating twice inside the same second
        struct stat st {};
        if (::stat(dst.c_str(), &st) == 0) {
            dst += "." + std::to_string(rotations_.load(std::memory_order_relaxed) + 1);
        }
        if (::rename(active_path_.c_str(), dst.c_str()) == 0) {
            // Lines written before the clock was set would look decades old and be pruned at once
            const struct timespec now[2] = {{t, 0}, {t, 0}};
            (void)::utimensat(AT_FDCWD, dst.c_str(), now, 0);
        }
        rotations_.fetch_add(1, std::memory_order_relaxed);
    }
    cur_bytes_ = 0;
    prune_locked(now_epoch);
    (void)ensure_open_locked(cur_yday);
}

void RotatingLogger::prune_locked(int64_t now_epoch) {
    last_prune_epoch_ = now_epoch;
    if (cfg_.dir.empty() || cfg_.file_prefix.empty()) return;
    DIR* d = ::opendir(cfg_.dir.c_str());
    if (!d) return;

    const std::string match_prefix = cfg_.file_prefix + ".";
    struct Entry {
        std::string path;
        int64_t mtime = 0;
    };
    std::vector<Entry> archives;

    while (struct dirent* ent = ::readdir(d)) {
        const std::string name(ent->d_name);
        if (name.size() <= match_prefix.size()) continue;
        if (name.compare(0, match_prefix.size(), match_prefix) != 0) continue;
        std::string full = cfg_.dir;
        if (!full.empty() && full.back() != '/') full.push_back('/');
        full += name;
        struct stat st {};
        if (::stat(full.c_str(), &st) != 0 || !S_ISREG(st.st_mode)) continue;
        const int64_t mt = static_cast<int64_t>(st.st_mtime);
        // 1. Delete strictly anything older than max_age_seconds (default 48h = 2 days)
        if (now_epoch > mt && (now_epoch - mt) > cfg_.max_age_seconds) {
            (void)::unlink(full.c_str());
            continue;
        }
        archives.push_back({std::move(full), mt});
    }
    ::closedir(d);

    // 2. Enforce max_backup_files hard disk cap (keep newest N)
    if (archives.size() > cfg_.max_backup_files) {
        std::sort(archives.begin(), archives.end(), [](const Entry& a, const Entry& b) {
            if (a.mtime != b.mtime) return a.mtime > b.mtime;
            return a.path > b.path;
        });
        for (size_t i = cfg_.max_backup_files; i < archives.size(); ++i) {
            (void)::unlink(archives[i].path.c_str());
        }
    }
}

void RotatingLogger::prune_old_archives() {
    const auto now = std::chrono::system_clock::now();
    const int64_t now_epoch = static_cast<int64_t>(std::chrono::system_clock::to_time_t(now));
    std::lock_guard<std::mutex> lk(mtx_);
    prune_locked(now_epoch);
}

void RotatingLogger::logf(LogLevel level, const char* tag, const char* fmt, ...) {
    if (static_cast<int>(level) < min_level_.load(std::memory_order_acquire)) return;
    va_list ap;
    va_start(ap, fmt);
    vlogf(level, tag, fmt, ap);
    va_end(ap);
}

void RotatingLogger::vlogf(LogLevel level, const char* tag, const char* fmt, va_list ap) {
    if (static_cast<int>(level) < min_level_.load(std::memory_order_acquire)) return;

    const auto now = std::chrono::system_clock::now();
    const auto ms_part = std::chrono::duration_cast<std::chrono::milliseconds>(
                             now.time_since_epoch()).count() % 1000;
    const time_t now_t = std::chrono::system_clock::to_time_t(now);
    const int64_t now_epoch = static_cast<int64_t>(now_t);
    struct tm tmv {};
    ::localtime_r(&now_t, &tmv);

    char msg_buf[1536];
    int n_msg = std::vsnprintf(msg_buf, sizeof(msg_buf), fmt ? fmt : "", ap);
    if (n_msg < 0) msg_buf[0] = '\0';
    // Strip trailing newlines so every log entry stays single-line ND-friendly
    size_t mlen = std::strlen(msg_buf);
    while (mlen > 0 && (msg_buf[mlen - 1] == '\n' || msg_buf[mlen - 1] == '\r')) {
        msg_buf[--mlen] = '\0';
    }

    char line_buf[1700];
    int n_line = std::snprintf(
        line_buf, sizeof(line_buf),
        "%04d-%02d-%02d %02d:%02d:%02d.%03lld [%s] [%s] %s\n",
        tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday,
        tmv.tm_hour, tmv.tm_min, tmv.tm_sec,
        static_cast<long long>(ms_part < 0 ? 0 : ms_part),
        level_str(level),
        tag ? tag : "loona",
        msg_buf);
    if (n_line <= 0) return;
    const size_t line_len = std::min<size_t>(static_cast<size_t>(n_line), sizeof(line_buf) - 1);

    total_lines_.fetch_add(1, std::memory_order_relaxed);
    if (level == LogLevel::Warn) warn_lines_.fetch_add(1, std::memory_order_relaxed);
    else if (level == LogLevel::Error) error_lines_.fetch_add(1, std::memory_order_relaxed);

    std::lock_guard<std::mutex> lk(mtx_);
    if (!cfg_.dir.empty()) {
        if (fd_ < 0) {
            (void)ensure_open_locked(tmv.tm_yday);
        } else if (open_yday_ != tmv.tm_yday || (cur_bytes_ + line_len) > cfg_.max_file_bytes) {
            rotate_locked(now_epoch, tmv.tm_yday);
        } else if ((now_epoch - last_prune_epoch_) >= 900) {
            prune_locked(now_epoch);
        }
        if (fd_ >= 0) {
            write_all_fd(fd_, line_buf, line_len);
            cur_bytes_ += line_len;
        }
    }
    if (cfg_.mirror_stderr) {
        (void)std::fwrite(line_buf, 1, line_len, stderr);
    }
}

} // namespace loona_hal
