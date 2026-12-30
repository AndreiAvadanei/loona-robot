#include "loona_hal/alg_registry.hpp"
#include "loona_hal/ipc_server.hpp"
#include "loona_hal/perception_runtime.hpp"
#include "loona_hal/robot_config.hpp"
#include "loona_hal/rotating_logger.hpp"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <climits>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <memory>
#include <mutex>
#include <sstream>
#include <string>
#include <sys/mman.h>
#include <sys/stat.h>
#include <thread>
#include <unistd.h>
#include <vector>

using namespace loona_hal;

namespace {

std::atomic<bool> g_quit{false};

void on_sig(int) {
    g_quit.store(true, std::memory_order_release);
}

// String- and bracket-depth-aware extractor for all "alg_id":<N> objects inside a top-level JSON array field
std::vector<uint32_t> extract_alg_ids_in_field(const std::string& json, const char* field) {
    std::vector<uint32_t> out;
    if (!field) return out;
    const size_t flen = std::strlen(field);
    const size_t n = json.size();
    size_t i = 0;
    int depth = 0;
    size_t arr_start = std::string::npos;

    while (i < n) {
        const char ch = json[i];
        if (ch == '{' || ch == '[') { ++depth; ++i; continue; }
        if (ch == '}' || ch == ']') { if (depth > 0) --depth; ++i; continue; }
        if (ch != '"') { ++i; continue; }
        const size_t ks = i + 1;
        ++i;
        bool esc = false;
        while (i < n) {
            if (json[i] == '\\') { esc = true; i += 2; continue; }
            if (json[i] == '"') break;
            ++i;
        }
        if (i >= n) return out;
        const size_t ke = i++;
        size_t p = i;
        while (p < n && (json[p] == ' ' || json[p] == '\t' || json[p] == '\r' || json[p] == '\n')) ++p;
        if (p < n && json[p] == ':') {
            if (depth == 1 && !esc && (ke - ks) == flen && json.compare(ks, flen, field) == 0) {
                ++p;
                while (p < n && (json[p] == ' ' || json[p] == '\t' || json[p] == '\r' || json[p] == '\n')) ++p;
                if (p < n && json[p] == '[') {
                    arr_start = p;
                }
                break;
            }
            i = p + 1;
        }
    }
    if (arr_start == std::string::npos) return out;

    // Extract each top-level element object {...} inside the balanced array [...]
    size_t j = arr_start + 1;
    int arr_depth = 1;
    bool in_str = false;
    while (j < n && arr_depth > 0) {
        const char c = json[j];
        if (in_str) {
            if (c == '\\') { j = std::min(j + 2, n); continue; }
            if (c == '"') in_str = false;
            ++j;
            continue;
        }
        if (c == '"') { in_str = true; ++j; continue; }
        if (c == '[') { ++arr_depth; ++j; continue; }
        if (c == ']') { --arr_depth; ++j; continue; }
        if (c == '{' && arr_depth == 1) {
            const size_t os = j;
            int od = 1;
            ++j;
            while (j < n && od > 0) {
                const char oc = json[j];
                if (in_str) {
                    if (oc == '\\') { j = std::min(j + 2, n); continue; }
                    if (oc == '"') in_str = false;
                    ++j;
                    continue;
                }
                if (oc == '"') { in_str = true; ++j; continue; }
                if (oc == '{') ++od;
                else if (oc == '}') --od;
                ++j;
            }
            if (od == 0) {
                int64_t id = 0;
                if (json_mini::get_int64(json.substr(os, j - os), "alg_id", id) &&
                    id > 0 && id <= 0xFFFFFFFFLL) {
                    out.push_back(static_cast<uint32_t>(id));
                }
            }
            continue;
        }
        ++j;
    }
    return out;
}

std::string absolutize_path(const std::string& p) {
    if (p.empty() || p[0] == '/') return p;
    char resolved[PATH_MAX];
    if (::realpath(p.c_str(), resolved)) {
        return std::string(resolved);
    }
    char cwd[PATH_MAX];
    if (::getcwd(cwd, sizeof(cwd))) {
        std::string base(cwd);
        if (!base.empty() && base.back() != '/') base.push_back('/');
        return base + p;
    }
    return p;
}

void print_usage(const char* argv0) {
    std::printf(
        "loona-perceptiond - Isolated Zero-Cloud Loona Perception & Navigation Worker\n"
        "Usage: %s [options]\n"
        "  --check-vendor-libs <dir>  Verify dlopen + exact C++ ABI symbols for clean vendor .so libs\n"
        "  --workflow-json <path>     Path to solution_configs/workflow.json (verifies display.on==false)\n"
        "  --mock-perception          Run offline perception/navigation/VividEyes simulator\n"
        "  --isolate-net              Linux unshare(CLONE_NEWNET) + lo-only (DEFAULT ON in real mode!)\n"
        "  --no-isolate-net           Disable automatic CLONE_NEWNET isolation in real mode\n"
        "  --hald-socket <path>       loona-hald Unix socket (default /tmp/loona_hald.sock)\n"
        "  --ctl-socket <path>        Control Unix socket (default /tmp/loona_perceptiond.sock)\n"
        "  --shm-vivid <path>         Shared-memory NV12 frame path (default /tmp/loona_vivideyes_nv12.bin)\n"
        "  --vendor-lib-dir <dir>     Vendor .so dir (default: auto-detected /app/MII/<ver>.MII/lib)\n"
        "  --config-dir <dir>         MII config dir for face_call_cfg (default /userdata/MII/config)\n"
        "  --log-dir <dir>            Directory for 2-day rotating perceptiond.log (empty disables)\n"
        "  --help                     Show this help\n",
        argv0);
}

bool is_safe_tmp_file_path(const std::string& path) {
    if (path.size() < 6 || path.size() > 240) return false;
    if (path.rfind("/tmp/", 0) != 0) return false;
    if (path.find("..") != std::string::npos) return false;
    for (unsigned char c : path) {
        if (c < 0x20 || c == '\x7f') return false;
    }
    return true;
}

} // namespace

int main(int argc, char** argv) {
    bool mock_mode = false;
    bool isolate_net_flag = false;
    bool no_isolate_net = false;
    std::string check_libs_dir;
    std::string hald_sock = "/tmp/loona_hald.sock";
    std::string ctl_sock = "/tmp/loona_perceptiond.sock";
    std::string shm_vivid = "/tmp/loona_vivideyes_nv12.bin";
    std::string config_dir = kDefaultMiiConfigDir;
    std::string log_dir;
    bool cli_log_dir = false;
    RealPerceptionConfig real_cfg;

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        if (a == "--mock-perception") mock_mode = true;
        else if (a == "--isolate-net") isolate_net_flag = true;
        else if (a == "--no-isolate-net") no_isolate_net = true;
        else if (a == "--check-vendor-libs" && i + 1 < argc) check_libs_dir = argv[++i];
        else if (a == "--hald-socket" && i + 1 < argc) hald_sock = argv[++i];
        else if (a == "--ctl-socket" && i + 1 < argc) ctl_sock = argv[++i];
        else if (a == "--shm-vivid" && i + 1 < argc) shm_vivid = argv[++i];
        else if (a == "--vendor-lib-dir" && i + 1 < argc) real_cfg.vendor_lib_dir = argv[++i];
        else if (a == "--workflow-json" && i + 1 < argc) real_cfg.workflow_json = argv[++i];
        else if (a == "--config-dir" && i + 1 < argc) config_dir = argv[++i];
        else if (a == "--log-dir" && i + 1 < argc) { log_dir = argv[++i]; cli_log_dir = true; }
        else if (a == "--help" || a == "-h") {
            print_usage(argv[0]);
            return 0;
        } else {
            std::fprintf(stderr, "[perceptiond] Unknown argument: %s\n", a.c_str());
            return 2;
        }
    }
    // Absolutize ALL path CLI options BEFORE RealPerceptionBackend::start() calls chdir(mii_root)!
    hald_sock               = absolutize_path(hald_sock);
    ctl_sock                = absolutize_path(ctl_sock);
    shm_vivid               = absolutize_path(shm_vivid);
    config_dir              = absolutize_path(config_dir);
    check_libs_dir          = absolutize_path(check_libs_dir);
    real_cfg.vendor_lib_dir = absolutize_path(real_cfg.vendor_lib_dir);
    real_cfg.workflow_json  = absolutize_path(real_cfg.workflow_json);
    if (cli_log_dir && !log_dir.empty()) log_dir = absolutize_path(log_dir);

    // Initialize unified 2-day rotating structured logger (BEFORE any chdir into MII root!)
    {
        RotatingLogConfig lcfg;
        lcfg.dir = cli_log_dir ? log_dir : (mock_mode ? std::string() : default_log_dir());
        lcfg.file_prefix = "perceptiond.log";
        lcfg.max_file_bytes = 2U * 1024U * 1024U;
        lcfg.max_backup_files = 6U;
        lcfg.max_age_seconds = 48LL * 3600LL;
        lcfg.min_level = LogLevel::Info;
        lcfg.mirror_stderr = mock_mode; // In real mode we capture fd 1/2 via spam filter pipe into RotatingLogger!
        RotatingLogger::instance().init(lcfg);
    }

    // In real mode, intercept raw vendor stdout/stderr (libNavigation_algorithm.so HUMAN_FOLLOW spam!)
    // via a pipe filter thread so disk/tmpfs NEVER floods while genuine vendor errors land in perceptiond.log!
    std::atomic<uint64_t> vendor_spam_suppressed{0};
    int vendor_pipe[2] = {-1, -1};
    std::thread vendor_log_thr;
    if (!mock_mode && check_libs_dir.empty()) {
        if (::pipe(vendor_pipe) == 0) {
            (void)::dup2(vendor_pipe[1], STDOUT_FILENO);
            (void)::dup2(vendor_pipe[1], STDERR_FILENO);
            ::close(vendor_pipe[1]);
            vendor_pipe[1] = -1;
            const int rfd = vendor_pipe[0];
            vendor_log_thr = std::thread([rfd, &vendor_spam_suppressed]() {
                char buf[2048];
                std::string acc;
                acc.reserve(1024);
                while (true) {
                    ssize_t n = ::read(rfd, buf, sizeof(buf));
                    if (n <= 0) {
                        if (n < 0 && errno == EINTR) continue;
                        break;
                    }
                    acc.append(buf, static_cast<size_t>(n));
                    size_t nl = 0;
                    while ((nl = acc.find('\n')) != std::string::npos) {
                        std::string ln = acc.substr(0, nl);
                        acc.erase(0, nl + 1);
                        if (!ln.empty() && ln.back() == '\r') ln.pop_back();
                        if (ln.empty()) continue;
                        // Strip raw ANSI color codes (\x1b[...m) emitted by KEYi vendor loggers
                        std::string clean;
                        clean.reserve(ln.size());
                        for (size_t ci = 0; ci < ln.size(); ++ci) {
                            if (ln[ci] == '\x1b' && ci + 1 < ln.size() && ln[ci + 1] == '[') {
                                ci += 2;
                                while (ci < ln.size() && !((ln[ci] >= 'A' && ln[ci] <= 'Z') || (ln[ci] >= 'a' && ln[ci] <= 'z'))) {
                                    ++ci;
                                }
                                continue;
                            }
                            if (ln[ci] != '\r') clean.push_back(ln[ci]);
                        }
                        if (clean.empty()) continue;
                        // Filter high-frequency 20-30 Hz KEYi navigation/tracking debug chatter
                        // (KEYi compiled routine navi_task telemetry using LOG_ERROR macros!)
                        if (clean.find("HUMAN_FOLLOW_") != std::string::npos ||
                            clean.find("cur_body_goal_cell") != std::string::npos ||
                            clean.find("pitch follow <") != std::string::npos ||
                            clean.find("yaw follow <") != std::string::npos ||
                            clean.find("follow pitch half") != std::string::npos ||
                            clean.find("Change is not consistent") != std::string::npos ||
                            clean.find("navi_task::interaction_tracking::plan()") != std::string::npos ||
                            clean.find("allNonNegative") != std::string::npos ||
                            clean.find("allNonPositive") != std::string::npos ||
                            clean.find("guess Moving away") != std::string::npos ||
                            clean.find("guess Approaching") != std::string::npos) {
                            vendor_spam_suppressed.fetch_add(1, std::memory_order_relaxed);
                            continue;
                        }
                        const bool is_err = (clean.find("ERROR") != std::string::npos ||
                                             clean.find("FATAL") != std::string::npos ||
                                             clean.find("fail") != std::string::npos);
                        if (is_err) LOONA_LOGW("perceptiond.vendor", "%s", clean.c_str());
                        else LOONA_LOGI("perceptiond.vendor", "%s", clean.c_str());
                    }
                    if (acc.size() > 8192U) acc.clear();
                }
                ::close(rfd);
            });
            vendor_log_thr.detach();
        }
    }

    if (!mock_mode) {
        load_face_call_cfg(config_dir + "/" + kFaceCallCfgFileName, real_cfg.face_roles);
    }

    // Fail-closed security default: libvision_control.so unconditionally binds wildcard ZMQ
    // tcp://*:13579 & tcp://*:24680 on 0.0.0.0, so real mode on Linux enables CLONE_NEWNET by default!
#ifdef __linux__
    const bool isolate_net = isolate_net_flag || (!mock_mode && !no_isolate_net);
#else
    const bool isolate_net = isolate_net_flag;
    (void)no_isolate_net;
#endif

    // Standalone ABI & zero-cloud verification mode (runs directly under robot ld-linux-aarch64.so.1!)
    if (!check_libs_dir.empty()) {
        auto res = check_clean_vendor_libs(check_libs_dir, real_cfg.workflow_json);
        for (const auto& ok : res.passed) {
            std::printf("[PASS] %s\n", ok.c_str());
        }
        for (const auto& fail : res.failed) {
            std::fprintf(stderr, "[FAIL] %s\n", fail.c_str());
        }
        std::printf("[perceptiond] Registered %zu algorithm descriptors (1..901). Vendor check: %s\n",
                    all_alg_descriptors().size(), res.all_ok ? "ALL PASS" : "FAILED");
        return res.all_ok ? 0 : 1;
    }

    std::signal(SIGINT, on_sig);
    std::signal(SIGTERM, on_sig);
#ifdef SIGPIPE
    std::signal(SIGPIPE, SIG_IGN);
#endif

    if (isolate_net) {
        std::string nerr;
        if (!isolate_network_namespace(nerr)) {
            std::fprintf(stderr, "[perceptiond] FATAL (--isolate-net fail-closed): %s\n", nerr.c_str());
            return 1;
        }
        std::printf("[perceptiond] Isolated into lo-only Linux network namespace (zero external ports)\n");
    }

    // 1. Connect RPC + Subscriber sockets to loona-hald (interruptible on SIGINT/SIGTERM!)
    auto connect_interruptible = [](IpcClient& cli, const std::string& path, int total_ms) -> bool {
        const auto dl = std::chrono::steady_clock::now() + std::chrono::milliseconds(total_ms);
        while (!g_quit.load(std::memory_order_acquire)) {
            const auto rem = std::chrono::duration_cast<std::chrono::milliseconds>(
                                 dl - std::chrono::steady_clock::now())
                                 .count();
            if (rem <= 0) return false;
            if (cli.connect(path, static_cast<int>(std::min<int64_t>(100, rem)))) return true;
        }
        return false;
    };
    IpcClient rpc_client;
    IpcClient sub_client;
    if (!connect_interruptible(rpc_client, hald_sock, 5000) ||
        !connect_interruptible(sub_client, hald_sock, 5000)) {
        if (!g_quit.load(std::memory_order_acquire)) {
            std::fprintf(stderr, "[perceptiond] FATAL: failed to connect to loona-hald at %s\n",
                         hald_sock.c_str());
        }
        return 1;
    }
    std::mutex rpc_mtx;
    std::atomic<bool> hald_reconnecting{false};
    std::atomic<uint64_t> rpc_seq{1};
    std::atomic<uint64_t> events_sent{0};
    std::atomic<uint64_t> vivid_frames_sent{0};
    std::atomic<uint64_t> reconnect_count{0};

    // Helper: execute an RPC under rpc_mtx with automatic reconnect on drop/timeout!
    auto rpc_call_locked = [&](const std::string& req, std::string& reply, int timeout_ms) -> bool {
        if (hald_reconnecting.load(std::memory_order_acquire) ||
            g_quit.load(std::memory_order_acquire)) {
            return false;
        }
        if (!rpc_client.is_connected()) {
            if (!rpc_client.connect(hald_sock, 200)) {
                return false;
            }
        }
        return rpc_client.request(req, reply, timeout_ms);
    };

    // Prepare 2-slot ping-pong shared file for 320x240 NV12 VividEyes frames (2 * 115,200 B).
    // Open WITHOUT O_TRUNC, verify regular file owned by current UID, restrict mode to 0660,
    // and record (st_dev, st_ino) so cleanup_shm() never unlinks a newer overlapping instance's file!
    constexpr size_t kVividBytes = 320 * 240 * 3 / 2;
    constexpr size_t kVividMapBytes = 2 * kVividBytes;
    int shm_flags = O_RDWR | O_CREAT | O_CLOEXEC;
#ifdef O_NOFOLLOW
    shm_flags |= O_NOFOLLOW;
#endif
    int vivid_fd = ::open(shm_vivid.c_str(), shm_flags, 0660);
    uint8_t* vivid_map = nullptr;
    bool vivid_owned = false;
    dev_t vivid_dev = 0;
    ino_t vivid_ino = 0;
    int vivid_slot = 0;
    const uint64_t steady_ns = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(
            std::chrono::steady_clock::now().time_since_epoch())
            .count());
    const uint64_t gen_raw =
        ((static_cast<uint64_t>(static_cast<uint32_t>(::getpid())) << 32) ^ (steady_ns & 0xFFFFFFFFULL)) &
        0x7FFFFFFFFFFFFFFFULL;
    const int64_t shm_gen = (gen_raw > 0) ? static_cast<int64_t>(gen_raw) : 1;
    if (vivid_fd >= 0) {
        struct stat vst {};
        bool size_ok = (::fstat(vivid_fd, &vst) == 0 && S_ISREG(vst.st_mode) &&
                        vst.st_uid == ::geteuid());
        if (size_ok) {
            (void)::fchmod(vivid_fd, 0660);
            if (static_cast<size_t>(vst.st_size) < kVividMapBytes) {
                size_ok = (::ftruncate(vivid_fd, static_cast<off_t>(kVividMapBytes)) == 0);
            }
        }
        if (size_ok) {
            void* p = ::mmap(nullptr, kVividMapBytes, PROT_READ | PROT_WRITE, MAP_SHARED, vivid_fd, 0);
            if (p != MAP_FAILED) {
                vivid_map = static_cast<uint8_t*>(p);
                vivid_owned = true;
                vivid_dev = vst.st_dev;
                vivid_ino = vst.st_ino;
            }
        }
        if (!vivid_map) {
            ::close(vivid_fd);
            vivid_fd = -1;
        }
    }

    // 2. Construct Backend (Mock or Real Vendor .so Bridge)
    std::unique_ptr<IPerceptionBackend> backend;
    if (mock_mode) {
        backend.reset(new MockPerceptionBackend());
    } else {
        backend.reset(new RealPerceptionBackend(real_cfg));
    }

    PerceptionBridgeCallbacks cb;
    cb.on_event = [&](const SensorEvent& ev) {
        std::lock_guard<std::mutex> lk(rpc_mtx);
        const uint64_t id = rpc_seq.fetch_add(1, std::memory_order_relaxed);
        const std::string phex = json_mini::to_hex(ev.param.data(), ev.param.size());
        char req_buf[256];
        std::string req;
        if (ev.is_inner) {
            if (phex.size() < 128) {
                std::snprintf(req_buf, sizeof(req_buf),
                              "{\"id\":%llu,\"cmd\":\"inject_inner\",\"inner_code\":%d,\"param_hex\":\"%s\"}",
                              static_cast<unsigned long long>(id), ev.code, phex.c_str());
                req = req_buf;
            } else {
                req = "{\"id\":" + std::to_string(id) + ",\"cmd\":\"inject_inner\",\"inner_code\":" +
                      std::to_string(ev.code) + ",\"param_hex\":\"" + phex + "\"}";
            }
        } else {
            if (phex.size() < 128) {
                std::snprintf(req_buf, sizeof(req_buf),
                              "{\"id\":%llu,\"cmd\":\"inject_event\",\"event_code\":%d,\"param_hex\":\"%s\"}",
                              static_cast<unsigned long long>(id), ev.code, phex.c_str());
                req = req_buf;
            } else {
                req = "{\"id\":" + std::to_string(id) + ",\"cmd\":\"inject_event\",\"event_code\":" +
                      std::to_string(ev.code) + ",\"param_hex\":\"" + phex + "\"}";
            }
        }
        std::string reply;
        if (rpc_call_locked(req, reply, 500)) {
            events_sent.fetch_add(1, std::memory_order_relaxed);
        }
    };
    cb.on_mcu_read = [&](int read_cmd, std::vector<uint8_t>& out) -> bool {
        std::lock_guard<std::mutex> lk(rpc_mtx);
        const uint64_t id = rpc_seq.fetch_add(1, std::memory_order_relaxed);
        char req_buf[96];
        std::snprintf(req_buf, sizeof(req_buf),
                      "{\"id\":%llu,\"cmd\":\"mcu_read\",\"read_cmd\":%d}",
                      static_cast<unsigned long long>(id), read_cmd);
        std::string reply;
        if (!rpc_call_locked(req_buf, reply, 200)) return false;
        bool ok = false;
        if (!json_mini::get_bool(reply, "ok", ok) || !ok) return false;
        std::string hex;
        json_mini::get_string(reply, "data_hex", hex);
        out = json_mini::from_hex(hex);
        return true;
    };
    cb.on_mcu_write = [&](int write_cmd, const std::vector<uint8_t>& data) -> bool {
        std::lock_guard<std::mutex> lk(rpc_mtx);
        const uint64_t id = rpc_seq.fetch_add(1, std::memory_order_relaxed);
        const std::string hex = json_mini::to_hex(data.data(), data.size());
        char req_buf[192];
        std::string req;
        if (hex.size() < 96) {
            std::snprintf(req_buf, sizeof(req_buf),
                          "{\"id\":%llu,\"cmd\":\"mcu_write\",\"write_cmd\":%d,\"data_hex\":\"%s\"}",
                          static_cast<unsigned long long>(id), write_cmd, hex.c_str());
            req = req_buf;
        } else {
            req = "{\"id\":" + std::to_string(id) + ",\"cmd\":\"mcu_write\",\"write_cmd\":" +
                  std::to_string(write_cmd) + ",\"data_hex\":\"" + hex + "\"}";
        }
        std::string reply;
        bool ok = false;
        return rpc_call_locked(req, reply, 200) && json_mini::get_bool(reply, "ok", ok) && ok;
    };
    const std::string shm_vivid_esc = json_mini::escape(shm_vivid);
    cb.on_vivideyes_frame = [&](const uint8_t* nv12_320x240) -> bool {
        if (!vivid_map || !nv12_320x240) return false;
        std::lock_guard<std::mutex> lk(rpc_mtx);
        const int slot = vivid_slot;
        vivid_slot ^= 1;
        std::memcpy(vivid_map + static_cast<size_t>(slot) * kVividBytes, nv12_320x240, kVividBytes);
        std::atomic_thread_fence(std::memory_order_release);
        const uint64_t id = rpc_seq.fetch_add(1, std::memory_order_relaxed);
        char req_buf[320];
        std::string req;
        if (shm_vivid_esc.size() < 160) {
            std::snprintf(req_buf, sizeof(req_buf),
                          "{\"id\":%llu,\"cmd\":\"vivideyes_shm\",\"path\":\"%s\",\"slot\":%d,\"gen\":%lld}",
                          static_cast<unsigned long long>(id), shm_vivid_esc.c_str(), slot,
                          static_cast<long long>(shm_gen));
            req = req_buf;
        } else {
            req = "{\"id\":" + std::to_string(id) +
                  ",\"cmd\":\"vivideyes_shm\",\"path\":\"" + shm_vivid_esc +
                  "\",\"slot\":" + std::to_string(slot) + ",\"gen\":" + std::to_string(shm_gen) + "}";
        }
        std::string reply;
        bool ok = false;
        if (rpc_call_locked(req, reply, 200) && json_mini::get_bool(reply, "ok", ok) && ok) {
            vivid_frames_sent.fetch_add(1, std::memory_order_relaxed);
            return true;
        }
        return false;
    };

    auto cleanup_shm = [&]() {
        if (vivid_map) {
            ::munmap(vivid_map, kVividMapBytes);
            vivid_map = nullptr;
        }
        if (vivid_fd >= 0) {
            ::close(vivid_fd);
            vivid_fd = -1;
        }
        if (vivid_owned) {
            // Only unlink if path still refers to our exact inode (prevents deleting a newer instance's SHM!)
            struct stat cur_st {};
            if (::lstat(shm_vivid.c_str(), &cur_st) == 0 &&
                cur_st.st_dev == vivid_dev && cur_st.st_ino == vivid_ino) {
                ::unlink(shm_vivid.c_str());
            }
            vivid_owned = false;
        }
    };

    if (!backend->start(std::move(cb))) {
        std::fprintf(stderr, "[perceptiond] FATAL: backend start failed\n");
        cleanup_shm();
        return 1;
    }

    // 3. Subscribe to loona-hald alg_diff broadcasts & sync initial active_algs
    int64_t last_alg_seq = -1;
    auto do_subscribe_sync = [&]() -> bool {
        std::string sub_reply;
        if (!sub_client.request("{\"id\":1,\"cmd\":\"subscribe\"}", sub_reply, 1000)) {
            return false;
        }
        int64_t sseq = -1;
        if (json_mini::get_int64(sub_reply, "alg_seq", sseq)) {
            last_alg_seq = sseq;
        } else {
            last_alg_seq = -1;
        }
        bool sleeping = false; // a restarted hald is awake even if the old one went to sleep
        (void)json_mini::get_bool(sub_reply, "sleeping", sleeping);
        backend->set_tof_sleep(sleeping);
        bool cam_sleeping = false;
        (void)json_mini::get_bool(sub_reply, "camera_sleeping", cam_sleeping);
        backend->set_camera_sleep(cam_sleeping);
        auto init_algs = extract_alg_ids_in_field(sub_reply, "active_algs");
        backend->apply_alg_diff({}, init_algs);
        return true;
    };
    if (!do_subscribe_sync()) {
        std::fprintf(stderr, "[perceptiond] FATAL: failed to subscribe to loona-hald\n");
        backend->stop();
        cleanup_shm();
        return 1;
    }

    // 4. Optional control socket for inspection & offline mock perception injection
    IpcServer ctl_srv;
    if (!ctl_sock.empty()) {
        if (!ctl_srv.start(ctl_sock, [&](const std::string& line, bool&) -> std::string {
            int64_t req_id = 0;
            json_mini::get_int64(line, "id", req_id);
            std::string cmd;
            if (!json_mini::get_string(line, "cmd", cmd)) {
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false}";
            }
            if (cmd == "ping" || cmd == "status") {
                auto act = backend->active_algs();
                const auto hst = backend->get_h264_status();
                std::ostringstream os;
                os << "{\"id\":" << req_id << ",\"ok\":true,\"mock\":" << (mock_mode ? "true" : "false")
                   << ",\"events_sent\":" << events_sent.load()
                   << ",\"vivid_frames_sent\":" << vivid_frames_sent.load()
                   << ",\"reconnects\":" << reconnect_count.load()
                   << ",\"netns_isolated\":" << (isolate_net ? "true" : "false")
                   << ",\"vendor_spam_suppressed\":" << vendor_spam_suppressed.load()
                   << ",\"tof_sleeping\":" << (backend->is_tof_sleeping() ? "true" : "false")
                   << ",\"camera_sleeping\":" << (backend->is_camera_sleeping() ? "true" : "false")
                   << ",\"h264_active\":" << (hst.active ? "true" : "false")
                   << ",\"h264_resolution\":\"" << json_mini::escape(hst.resolution) << "\""
                   << ",\"h264_frames\":" << hst.frames_sent
                   << ",\"h264_clients\":" << hst.clients
                   << ",\"active_algs\":[";
                for (size_t i = 0; i < act.size(); ++i) {
                    if (i > 0) os << ",";
                    os << act[i];
                }
                os << "]}";
                return os.str();
            }
            if (cmd == "inject_vision") {
                std::string topic;
                json_mini::get_string(line, "topic", topic);
                backend->inject_vision_json(topic, line);
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
            }
            if (cmd == "inject_nav_write") {
                int64_t wcmd = 0;
                json_mini::get_int64(line, "write_cmd", wcmd);
                std::string hex;
                json_mini::get_string(line, "data_hex", hex);
                backend->inject_nav_write(static_cast<int>(wcmd), json_mini::from_hex(hex));
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
            }
            if (cmd == "capture_snapshot") {
                std::string out_path = "/tmp/loona_cam_snap.jpg";
                json_mini::get_string(line, "path", out_path);
                if (!is_safe_tmp_file_path(out_path)) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unsafe_path\"}";
                }
                int64_t q = 85, to_ms = 600;
                json_mini::get_int64(line, "quality", q);
                json_mini::get_int64(line, "timeout_ms", to_ms);
                const auto r = backend->capture_snapshot(out_path, static_cast<int>(q), static_cast<int>(to_ms));
                std::ostringstream os;
                os << "{\"id\":" << req_id << ",\"ok\":" << (r.ok ? "true" : "false")
                   << ",\"width\":" << r.width << ",\"height\":" << r.height
                   << ",\"frame_id\":" << r.frame_id << ",\"bytes\":" << r.bytes
                   << ",\"path\":\"" << json_mini::escape(out_path) << "\""
                   << ",\"err\":\"" << json_mini::escape(r.err) << "\"}";
                return os.str();
            }
            if (cmd == "camera_stream") {
                bool enable = false;
                json_mini::get_bool(line, "enable", enable);
                std::string out_path = "/tmp/loona_cam_live.jpg";
                json_mini::get_string(line, "path", out_path);
                if (enable && !is_safe_tmp_file_path(out_path)) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unsafe_path\"}";
                }
                int64_t fps = 5, q = 80;
                json_mini::get_int64(line, "fps", fps);
                json_mini::get_int64(line, "quality", q);
                const bool ok = backend->set_camera_stream(enable, out_path, static_cast<int>(fps), static_cast<int>(q));
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") +
                       ",\"path\":\"" + json_mini::escape(out_path) + "\"}";
            }
            if (cmd == "h264_stream") {
                bool enable = false;
                json_mini::get_bool(line, "enable", enable);
                std::string sock_path = "/tmp/loona_cam_h264.sock";
                json_mini::get_string(line, "socket", sock_path);
                if (enable && !is_safe_tmp_file_path(sock_path)) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unsafe_path\"}";
                }
                std::string resolution = "800x600";
                json_mini::get_string(line, "resolution", resolution);
                if (resolution != "800x600" && resolution != "1600x1200") {
                    resolution = "800x600";
                }
                int64_t fps = 20;
                json_mini::get_int64(line, "fps", fps);
                const bool ok = backend->set_h264_stream(enable, sock_path, resolution, static_cast<int>(fps));
                const auto hst = backend->get_h264_status();
                std::ostringstream os;
                os << "{\"id\":" << req_id << ",\"ok\":" << (ok ? "true" : "false")
                   << ",\"active\":" << (hst.active ? "true" : "false")
                   << ",\"codec\":\"h264\""
                   << ",\"socket\":\"" << json_mini::escape(sock_path) << "\""
                   << ",\"resolution\":\"" << json_mini::escape(hst.resolution) << "\""
                   << ",\"fps\":" << hst.fps
                   << ",\"frames_sent\":" << hst.frames_sent
                   << ",\"clients\":" << hst.clients << "}";
                return os.str();
            }
            if (cmd == "face_register") {
                std::string uid;
                if (!json_mini::get_string(line, "uid", uid) || uid.empty()) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing_uid\"}";
                }
                int64_t to_ms = 5000, role = -1;
                json_mini::get_int64(line, "timeout_ms", to_ms);
                json_mini::get_int64(line, "role", role);
                const auto fr = backend->register_face(uid, static_cast<int>(to_ms), static_cast<int>(role));
                std::ostringstream os;
                os << "{\"id\":" << req_id << ",\"ok\":" << (fr.ok ? "true" : "false")
                   << ",\"rc\":" << fr.rc << ",\"code\":" << fr.rc << ",\"facedb_size\":" << fr.facedb_size
                   << ",\"status\":\"" << json_mini::escape(fr.status) << "\""
                   << ",\"err\":\"" << json_mini::escape(fr.err) << "\"}";
                return os.str();
            }
            if (cmd == "face_delete") {
                std::string uid;
                if (!json_mini::get_string(line, "uid", uid) || uid.empty()) {
                    return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"missing_uid\"}";
                }
                int dbsz = 0;
                const bool ok = backend->delete_face(uid, dbsz);
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") +
                       ",\"facedb_size\":" + std::to_string(dbsz) + "}";
            }
            if (cmd == "face_status") {
                const int dbsz = backend->get_facedb_size();
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true,\"facedb_size\":" + std::to_string(dbsz) + "}";
            }
            if (cmd == "reload_face_roles") {
                std::string cfgp = config_dir + "/" + kFaceCallCfgFileName;
                json_mini::get_string(line, "path", cfgp);
                backend->reload_face_roles(cfgp);
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
            }
            if (cmd == "prepare_suspend") {
                bool susp = false;
                bool keep_cam_sl = false;
                json_mini::get_bool(line, "suspend", susp);
                json_mini::get_bool(line, "keep_camera_sleep", keep_cam_sl);
                const bool ok = backend->prepare_suspend(susp, keep_cam_sl);
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":" + (ok ? "true" : "false") +
                       ",\"suspended\":" + (susp ? "true" : "false") +
                       ",\"camera_sleeping\":" + (backend->is_camera_sleeping() ? "true" : "false") + "}";
            }
            if (cmd == "get_tof") {
                const auto tof = backend->get_tof_snapshot();
                std::ostringstream os;
                os << "{\"id\":" << req_id << ",\"ok\":true"
                   << ",\"valid\":" << (tof.valid ? "true" : "false")
                   << ",\"sc\":" << static_cast<int>(tof.streamcount)
                   << ",\"ts_ms\":" << tof.ts_ms
                   << ",\"source\":\"" << json_mini::escape(tof.source) << "\""
                   << ",\"dock_visible\":" << (tof.dock_visible ? "true" : "false")
                   << ",\"dock_x\":" << tof.dock_rel_x
                   << ",\"dock_y\":" << tof.dock_rel_y
                   << ",\"d\":[";
                for (int i = 0; i < 64; ++i) {
                    if (i > 0) os << ",";
                    os << static_cast<int>(tof.distances_mm[i]);
                }
                os << "],\"s\":[";
                for (int i = 0; i < 64; ++i) {
                    if (i > 0) os << ",";
                    os << static_cast<int>(tof.statuses[i]);
                }
                os << "]}";
                return os.str();
            }
            if (cmd == "inject_tof" && mock_mode) {
                TofFrameSnapshot snap;
                snap.valid = true;
                bool v = true;
                if (json_mini::get_bool(line, "valid", v)) snap.valid = v;
                int64_t sc = 1;
                if (json_mini::get_int64(line, "sc", sc)) snap.streamcount = static_cast<uint8_t>(sc & 0xFF);
                int64_t ts_ms = 0;
                if (json_mini::get_int64(line, "ts_ms", ts_ms)) snap.ts_ms = ts_ms;
                bool dv = false;
                if (json_mini::get_bool(line, "dock_visible", dv)) snap.dock_visible = dv;
                (void)json_mini::get_double(line, "dock_x", snap.dock_rel_x);
                (void)json_mini::get_double(line, "dock_y", snap.dock_rel_y);
                int64_t fill_d = 1600;
                int64_t fill_s = 5;
                (void)json_mini::get_int64(line, "fill_d", fill_d);
                (void)json_mini::get_int64(line, "fill_s", fill_s);
                for (int i = 0; i < 64; ++i) {
                    snap.distances_mm[i] = static_cast<int16_t>(std::max<int64_t>(0, std::min<int64_t>(4000, fill_d)));
                    snap.statuses[i] = static_cast<uint8_t>(std::max<int64_t>(0, std::min<int64_t>(255, fill_s)));
                }
                // Optional exact arrays "d":[...] and "s":[...]
                auto parse_arr = [&](const char* key, auto setter) {
                    const std::string pat = std::string("\"") + key + "\"";
                    size_t kp = line.find(pat);
                    if (kp == std::string::npos) return;
                    size_t lb = line.find('[', kp + pat.size());
                    size_t rb = (lb != std::string::npos) ? line.find(']', lb + 1) : std::string::npos;
                    if (lb == std::string::npos || rb == std::string::npos) return;
                    int idx = 0;
                    const char* p = line.c_str() + lb + 1;
                    const char* end = line.c_str() + rb;
                    while (p < end && idx < 64) {
                        while (p < end && (*p == ' ' || *p == ',' || *p == '\t')) ++p;
                        if (p >= end) break;
                        char* np = nullptr;
                        long val = std::strtol(p, &np, 10);
                        if (np == p) break;
                        setter(idx++, val);
                        p = np;
                    }
                };
                parse_arr("d", [&](int i, long val) {
                    snap.distances_mm[i] = static_cast<int16_t>(std::max<long>(0, std::min<long>(4000, val)));
                });
                parse_arr("s", [&](int i, long val) {
                    snap.statuses[i] = static_cast<uint8_t>(std::max<long>(0, std::min<long>(255, val)));
                });
                snap.source = "mock_tof_injected";
                backend->inject_tof_snapshot(snap);
                return "{\"id\":" + std::to_string(req_id) + ",\"ok\":true}";
            }
            return "{\"id\":" + std::to_string(req_id) + ",\"ok\":false,\"err\":\"unknown cmd\"}";
        })) {
            LOONA_LOGW("perceptiond.ipc", "Failed to bind control socket %s", ctl_sock.c_str());
        }
    }

    LOONA_LOGI("perceptiond.boot", "Running (%s) hald=%s ctl=%s netns=%d algs=%zu",
               mock_mode ? "MOCK" : "REAL", hald_sock.c_str(), ctl_sock.c_str(),
               isolate_net ? 1 : 0, all_alg_descriptors().size());
    std::printf("[perceptiond] Running (%s) -> hald=%s ctl=%s | registered=%zu algs\n",
                mock_mode ? "MOCK-PERCEPTION" : "REAL-VENDOR-SO",
                hald_sock.c_str(), ctl_sock.c_str(), all_alg_descriptors().size());
    std::fflush(stdout);

    // 5. Event + Reconnect Supervisor Loop: reacts to alg_diff & auto-resyncs on hald restart!
    std::string msg;
    while (!g_quit.load(std::memory_order_acquire)) {
        if (!sub_client.recv_line(msg, 50)) {
            if (!sub_client.is_connected()) {
                // Suppress rpc_call_locked() BEFORE closing sockets so teardown callbacks never
                // stall 200 ms or prematurely reconnect mid-teardown!
                hald_reconnecting.store(true, std::memory_order_release);
                sub_client.close();
                {
                    std::lock_guard<std::mutex> lk(rpc_mtx);
                    rpc_client.close();
                }
                auto to_stop = backend->active_algs();
                sort_algs_stop_order(to_stop);
                backend->apply_alg_diff(to_stop, {});
                int backoff_ms = 50;
                while (!g_quit.load(std::memory_order_acquire)) {
                    std::this_thread::sleep_for(std::chrono::milliseconds(backoff_ms));
                    if (g_quit.load(std::memory_order_acquire)) break;
                    if (sub_client.connect(hald_sock, 300)) {
                        bool rpc_ok = false;
                        {
                            std::lock_guard<std::mutex> lk(rpc_mtx);
                            rpc_ok = rpc_client.connect(hald_sock, 300);
                        }
                        if (rpc_ok) {
                            // Clear hald_reconnecting BEFORE do_subscribe_sync() so initial alg start MCU writes succeed!
                            hald_reconnecting.store(false, std::memory_order_release);
                            if (do_subscribe_sync()) {
                                reconnect_count.fetch_add(1, std::memory_order_relaxed);
                                LOONA_LOGI("perceptiond.ipc", "Reconnected & resynced with loona-hald (count=%llu)",
                                           static_cast<unsigned long long>(reconnect_count.load()));
                                std::printf("[perceptiond] Reconnected & resynced with loona-hald\n");
                                std::fflush(stdout);
                                break;
                            }
                            hald_reconnecting.store(true, std::memory_order_release);
                        }
                        sub_client.close();
                        {
                            std::lock_guard<std::mutex> lk(rpc_mtx);
                            rpc_client.close();
                        }
                    }
                    backoff_ms = std::min(500, backoff_ms * 2);
                }
            }
            continue;
        }
        std::string ev_name;
        if (json_mini::get_string(msg, "event", ev_name)) {
            if (ev_name == "alg_diff") {
                int64_t dseq = -1;
                if (json_mini::get_int64(msg, "alg_seq", dseq) && last_alg_seq >= 0 && dseq <= last_alg_seq) {
                    continue; // skip already-applied diff from pre-subscribe snapshot
                }
                if (dseq >= 0) last_alg_seq = dseq;
                auto to_stop  = extract_alg_ids_in_field(msg, "stop");
                auto to_start = extract_alg_ids_in_field(msg, "start");
                backend->apply_alg_diff(to_stop, to_start);
            } else if (ev_name == "charge_status") {
                bool chg_ok = false;
                if (json_mini::get_bool(msg, "ok", chg_ok)) {
                    backend->set_charge_status(chg_ok);
                }
            } else if (ev_name == "tof_sleep") {
                bool sl = false;
                if (json_mini::get_bool(msg, "sleeping", sl)) {
                    backend->set_tof_sleep(sl);
                }
            } else if (ev_name == "camera_sleep") {
                bool sl = false;
                if (json_mini::get_bool(msg, "sleeping", sl)) {
                    backend->set_camera_sleep(sl);
                }
            }
        }
    }

    std::printf("[perceptiond] Shutting down cleanly...\n");
    ctl_srv.stop();
    backend->stop();
    sub_client.close();
    rpc_client.close();
    cleanup_shm();
    std::fflush(nullptr);
    if (!mock_mode) {
        // Hardware (VL53L5CX ToF, MIPI camera, BPU, SmartPlugins, VividEyes, FastDDS) and all
        // IPC/SHM resources are already cleanly stopped & unlinked above. Bypass Horizon's
        // buggy __cxa_atexit ~VisionControl()/libzmq static destructors that double-close
        // VioPlugin (SIGSEGV 139) after main() returns.
        ::_exit(0);
    }
    return 0;
}
