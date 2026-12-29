#pragma once

#include <atomic>
#include <cstdarg>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <string>

namespace loona_hal {

enum class LogLevel : int {
    Debug = 0,
    Info  = 1,
    Warn  = 2,
    Error = 3,
};

struct RotatingLogConfig {
    std::string dir;                          // Empty = stderr/stdout only (no disk file)
    std::string file_prefix = "hald.log";     // Active log file name inside dir
    size_t max_file_bytes   = 2U * 1024U * 1024U; // 2 MiB per rotated segment
    size_t max_backup_files = 6U;             // Max 6 archives -> <= ~14 MiB hard cap
    int64_t max_age_seconds = 48LL * 3600LL;  // Strict 2-day retention (48 hours)
    LogLevel min_level      = LogLevel::Info;
    bool mirror_stderr      = true;           // Mirror INFO/WARN/ERROR to stderr
};

class RotatingLogger {
public:
    static RotatingLogger& instance();

    // Configure/reconfigure logger (creates dir if needed, prunes archives > max_age_seconds)
    bool init(const RotatingLogConfig& cfg);
    void shutdown();

    void set_min_level(LogLevel lvl) { min_level_.store(static_cast<int>(lvl), std::memory_order_release); }
    LogLevel min_level() const { return static_cast<LogLevel>(min_level_.load(std::memory_order_acquire)); }

    // Trigger immediate pruning of files older than max_age_seconds or exceeding max_backup_files
    void prune_old_archives();

    void logf(LogLevel level, const char* tag, const char* fmt, ...)
#if defined(__GNUC__) || defined(__clang__)
        __attribute__((format(printf, 4, 5)))
#endif
        ;

    void vlogf(LogLevel level, const char* tag, const char* fmt, va_list ap);

    uint64_t total_lines() const { return total_lines_.load(std::memory_order_relaxed); }
    uint64_t error_lines() const { return error_lines_.load(std::memory_order_relaxed); }
    uint64_t warn_lines() const { return warn_lines_.load(std::memory_order_relaxed); }
    uint64_t rotations() const { return rotations_.load(std::memory_order_relaxed); }
    std::string active_path() const;

private:
    RotatingLogger() = default;
    ~RotatingLogger();

    bool ensure_open_locked(int cur_yday);
    void rotate_locked(int64_t now_epoch, int cur_yday);
    void prune_locked(int64_t now_epoch);

    mutable std::mutex mtx_;
    RotatingLogConfig cfg_;
    int fd_ = -1;
    size_t cur_bytes_ = 0;
    int open_yday_ = -1;
    int64_t last_prune_epoch_ = 0;
    std::string active_path_;
    std::atomic<int> min_level_{static_cast<int>(LogLevel::Info)};
    std::atomic<uint64_t> total_lines_{0};
    std::atomic<uint64_t> warn_lines_{0};
    std::atomic<uint64_t> error_lines_{0};
    std::atomic<uint64_t> rotations_{0};
};

// Choose persistent /userdata/loona_hal/logs when writable, else /tmp/loona_hal_logs
std::string default_log_dir();

} // namespace loona_hal

#define LOONA_LOGD(tag, fmt, ...) \
    ::loona_hal::RotatingLogger::instance().logf(::loona_hal::LogLevel::Debug, (tag), (fmt), ##__VA_ARGS__)
#define LOONA_LOGI(tag, fmt, ...) \
    ::loona_hal::RotatingLogger::instance().logf(::loona_hal::LogLevel::Info, (tag), (fmt), ##__VA_ARGS__)
#define LOONA_LOGW(tag, fmt, ...) \
    ::loona_hal::RotatingLogger::instance().logf(::loona_hal::LogLevel::Warn, (tag), (fmt), ##__VA_ARGS__)
#define LOONA_LOGE(tag, fmt, ...) \
    ::loona_hal::RotatingLogger::instance().logf(::loona_hal::LogLevel::Error, (tag), (fmt), ##__VA_ARGS__)
