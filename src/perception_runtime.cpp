#include "loona_hal/perception_runtime.hpp"
#include "loona_hal/robot_config.hpp"
#include "loona_hal/rotating_logger.hpp"
#include "loona_hal/ipc_server.hpp"
#include "loona_hal/spi_protocol.hpp"
#include "loona_hal/sysfs_hw.hpp"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <climits>
#include <cmath>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <fcntl.h>
#include <fstream>
#include <poll.h>
#include <pthread.h>
#include <random>
#include <sstream>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#ifdef __linux__
#include <net/if.h>
#include <sched.h>
#include <sys/ioctl.h>
#endif

namespace loona_hal {

namespace {

// Exact llvm-nm verified mangled C++ ABI symbols (GCC 8.3 cxx11 ABI)
struct SymSpec {
    const char* lib_name;
    std::vector<const char*> required_syms;
};

// CRITICAL VERIFIED LOAD ORDER (tested directly under robot ld-linux-aarch64.so.1):
//   1. libvision_control.so MUST be loaded BEFORE libvivideyes.so (libvivideyes.so + libsmartplugin.so
//      constructor ordering crashes with SIGSEGV if libvivideyes.so initializes first).
//   2. RTLD_LAZY | RTLD_LOCAL matches 1.2.82.MII_app's ELF lazy binding (libNavigation_algorithm.so
//      has an uncalled Json::Value::operator=(const&) relocation while libsmartplugin.so bundles
//      an older ABI Json::Value internally — preloading libjsoncpp.so.25 globally breaks libsmartplugin).
const std::vector<SymSpec> kCleanVendorSpecs = {
    {"libvision_control.so", {
        "_ZN13VisionControl12get_instanceERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE",
        "_ZN13VisionControl8CameraONEv",
        "_ZN13VisionControl9CameraOFFEv",
        "_ZN13VisionControl4initERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEESt8functionIFiPKvEE",
        "_ZN13VisionControl5startERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE",
        "_ZN13VisionControl4stopERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE",
        "_ZN13VisionControl6deinitERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE",
        "_ZN13VisionControl9set_paramERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE",
        "_ZN13VisionControl4exitEv",
    }},
    {"libNavigation_algorithm.so", {
        "_ZN9navi_algo17navi_algo_managerC1Ev",
        "_ZN9navi_algo17navi_algo_managerD1Ev",
        "_ZN9navi_algo17navi_algo_manager4initEv",
        "_ZN9navi_algo17navi_algo_manager6deinitEv",
        "_ZN9navi_algo17navi_algo_manager16start_perceptionE14DETECTION_TYPE",
        "_ZN9navi_algo17navi_algo_manager15stop_perceptionE14DETECTION_TYPE",
        "_ZN9navi_algo17navi_algo_manager15start_detectionE14DETECTION_TYPE",
        "_ZN9navi_algo17navi_algo_manager14stop_detectionE14DETECTION_TYPE",
        "_ZN9navi_algo17navi_algo_manager13start_patternE16EXPLORATION_TYPE20EXPLORATION_VEL_TYPE",
        "_ZN9navi_algo17navi_algo_manager12stop_patternE16EXPLORATION_TYPE",
        "_ZN9navi_algo17navi_algo_manager17start_explorationE16EXPLORATION_TYPE20EXPLORATION_VEL_TYPERNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEERKSt6vectorIhSaIhEE",
        "_ZN9navi_algo17navi_algo_manager16stop_explorationE16EXPLORATION_TYPE",
        "_ZN9navi_algo17navi_algo_manager12run_functionE13FUNCTION_TYPERSt6vectorIhSaIhEE",
        "_ZN9navi_algo17navi_algo_manager16sleep_tof_sensorEv",
        "_ZN9navi_algo17navi_algo_manager17wakeUp_tof_sensorEv",
        "_ZN9navi_algo17navi_algo_manager22get_frame_feature_dataEPKv",
    }},
    {"libvivideyes.so", {
        "_ZN18Algorithm_research13Algorithm_lib5Loona9VividEyesC1Ev",
        "_ZN18Algorithm_research13Algorithm_lib5Loona9VividEyes4initESt8functionIFvSt10shared_ptrISt6vectorIhSaIhEEEEE",
        "_ZN18Algorithm_research13Algorithm_lib5Loona9VividEyes4stopEv",
        "_ZN18Algorithm_research13Algorithm_lib5Loona9VividEyes4exitEv",
    }},
    {"libalgorithm_fastdds.so", {
        "_ZN18algorithm_research5loona7fastdds11KYDomainSHM12get_instanceEv",
        "_ZN18algorithm_research5loona7fastdds11KYDomainSHM4initEv",
        "_ZN18algorithm_research5loona7fastdds12KYSubscriberC1Ev",
        "_ZN18algorithm_research5loona7fastdds12KYSubscriber4initERSt6vectorINSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEESaIS9_EE",
        "_ZN18algorithm_research5loona7fastdds12KYSubscriber9getresultERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEEb",
        "_ZN18algorithm_research5loona7fastdds12KYSubscriber7destroyEv",
    }},
    {"libtransition_generator.so", {
        "_ZN19TransitionGenerator13calculateDataERSt6vectorIS0_IsSaIsEESaIS2_EE",
        "_ZN19TransitionGenerator10initRetvecERSt6vectorIS0_IsSaIsEESaIS2_EES4_",
        "_ZN19TransitionGenerator19getTransitionScriptESt10shared_ptrISt6vectorIS1_IsSaIsEESaIS3_EEERtttt",
    }},
    {"libloona_game.so", {
        "_ZN18algorithm_research13loona_control4game8FightMerC1Ev",
        "_ZN18algorithm_research13loona_control4game8FightMer4initESt8functionIFiPKvEE",
        "_ZN18algorithm_research13loona_control4game8FightMer5startE10game_state",
        "_ZN18algorithm_research13loona_control4game8FightMer4stopEv",
        "_ZN18algorithm_research13loona_control4game8FightMer6deinitEv",
        "_ZN18algorithm_research13loona_control4game7HackingC1Ev",
        "_ZN18algorithm_research13loona_control4game7Hacking4initESt8functionIFiPKvEE",
        "_ZN18algorithm_research13loona_control4game7Hacking5startE10game_state",
        "_ZN18algorithm_research13loona_control4game7Hacking4stopEv",
        "_ZN18algorithm_research13loona_control4game7Hacking6deinitEv",
        "_ZN18algorithm_research13loona_control4game10LaserTrackC1Ev",
        "_ZN18algorithm_research13loona_control4game10LaserTrack4initESt8functionIFiPKvEE",
        "_ZN18algorithm_research13loona_control4game10LaserTrack5startE10game_state",
        "_ZN18algorithm_research13loona_control4game10LaserTrack4stopEv",
        "_ZN18algorithm_research13loona_control4game10LaserTrack6deinitEv",
    }},
    {"libIMUCorrection.so", {
        "_ZN6imucrt22IMUCorrectionFromImageC1ER13VisionControl",
        "_ZN6imucrt22IMUCorrectionFromImageD1Ev",
        "_ZN6imucrt22IMUCorrectionFromImage5StartEv",
        "_ZN6imucrt22IMUCorrectionFromImage4StopEv",
        "_ZN6imucrt17set_charge_statusEb",
    }},
};

bool check_workflow_display_disabled(const std::string& path, std::string& detail) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) {
        detail = "Cannot read workflow.json: " + path;
        return false;
    }
    std::ostringstream ss;
    ss << ifs.rdbuf();
    const std::string content = ss.str();
    size_t dpos = content.find("\"display\"");
    if (dpos == std::string::npos) {
        detail = "workflow.json has no display block (safe)";
        return true;
    }
    size_t brace_open = content.find('{', dpos);
    if (brace_open == std::string::npos) {
        detail = "SECURITY: malformed display block in workflow.json";
        return false;
    }
    // Track balanced braces (skipping strings) so nested objects inside "display" don't truncate early
    size_t brace_close = std::string::npos;
    int depth = 0;
    bool in_str = false;
    for (size_t i = brace_open; i < content.size(); ++i) {
        char c = content[i];
        if (in_str) {
            if (c == '\\') { ++i; continue; }
            if (c == '"') in_str = false;
            continue;
        }
        if (c == '"') { in_str = true; continue; }
        if (c == '{') ++depth;
        else if (c == '}') {
            if (--depth == 0) {
                brace_close = i;
                break;
            }
        }
    }
    if (brace_close == std::string::npos) {
        detail = "SECURITY: malformed display block in workflow.json";
        return false;
    }
    const std::string display_obj = content.substr(brace_open, brace_close - brace_open + 1);
    bool on_val = true;
    if (json_mini::get_bool(display_obj, "on", on_val) && !on_val) {
        detail = "workflow.json display.on == false (WebsocketPlugin disabled)";
        return true;
    }
    detail = "SECURITY: workflow.json has display.on != false! Refusing to enable WebsocketPlugin.";
    return false;
}

} // namespace

VendorLibCheckResult check_clean_vendor_libs(const std::string& lib_dir,
                                             const std::string& workflow_json_path) {
    VendorLibCheckResult res;
    res.all_ok = true;

    if (!workflow_json_path.empty()) {
        std::string wdetail;
        if (check_workflow_display_disabled(workflow_json_path, wdetail)) {
            res.passed.push_back(wdetail);
        } else {
            res.failed.push_back(wdetail);
            res.all_ok = false;
        }
    }

    for (const auto& spec : kCleanVendorSpecs) {
        // Verified on live Loona X3M silicon (eliminates jsoncpp 1.8.x vs 1.9.5 ABI collision!):
        //   1. libvision_control.so loads FIRST with RTLD_NOW | RTLD_GLOBAL | RTLD_DEEPBIND so
        //      libsmartplugin.so (jsoncpp 1.8.x _ZN4Json5ValueaSES0_) + libzmq.so.5 + VisionControl::*
        //      remain self-consistent AND satisfy libIMUCorrection.so (omits those DT_NEEDED).
        //   2. Immediately after libvision_control.so, preload libjsoncpp.so.25 with RTLD_NOW | RTLD_GLOBAL
        //      so _ZN4Json5ValueaSERKS0_ satisfies libNavigation_algorithm.so (omits libjsoncpp DT_NEEDED).
        //   3. Standalone jsoncpp 1.9.5 libs (libvivideyes.so, libloona_game.so, libalgorithm_graphical.so)
        //      load with RTLD_DEEPBIND so their own DT_NEEDED libjsoncpp.so.25 is NEVER shadowed by
        //      libsmartplugin.so's jsoncpp 1.8.x (proven live: VividEyes 0 fps -> 20.0 fps clean NV12!).
        int deepbind = 0;
#ifdef RTLD_DEEPBIND
        deepbind = RTLD_DEEPBIND;
#endif
        int dl_flags = RTLD_NOW | RTLD_LOCAL;
        if (std::strcmp(spec.lib_name, "libvision_control.so") == 0) {
            dl_flags = RTLD_NOW | RTLD_GLOBAL | deepbind;
        } else if (std::strcmp(spec.lib_name, "libvivideyes.so") == 0 ||
                   std::strcmp(spec.lib_name, "libloona_game.so") == 0 ||
                   std::strcmp(spec.lib_name, "libalgorithm_graphical.so") == 0) {
            dl_flags = RTLD_NOW | RTLD_LOCAL | deepbind;
        }
        std::string full = lib_dir + "/" + spec.lib_name;
        void* h = dlopen(full.c_str(), dl_flags);
        if (!h) {
            const char* e = dlerror();
            res.failed.push_back(std::string(spec.lib_name) + ": dlopen failed (" + (e ? e : "?") + ")");
            res.all_ok = false;
            continue;
        }
        if (std::strcmp(spec.lib_name, "libvision_control.so") == 0) {
            std::string jpath = lib_dir + "/libjsoncpp.so.25";
            if (!dlopen(jpath.c_str(), RTLD_NOW | RTLD_GLOBAL)) {
                const char* e = dlerror();
                res.failed.push_back("libjsoncpp.so.25: dlopen failed (" + std::string(e ? e : "?") + ")");
                res.all_ok = false;
            }
        }
        size_t ok_syms = 0;
        bool lib_ok = true;
        for (const char* sym : spec.required_syms) {
            void* p = dlsym(h, sym);
            if (!p) {
                res.failed.push_back(std::string(spec.lib_name) + ": missing symbol " + sym);
                res.all_ok = false;
                lib_ok = false;
            } else {
                ++ok_syms;
            }
        }
        if (lib_ok) {
            res.passed.push_back(std::string(spec.lib_name) + ": OK (" +
                                 std::to_string(ok_syms) + "/" +
                                 std::to_string(spec.required_syms.size()) + " ABI symbols)");
        }
        // Keep dlopen handles resident (avoid fastdds/spdlog static destructor ordering traps on dlclose)
    }
    return res;
}

bool isolate_network_namespace(std::string& err) {
#ifndef __linux__
    err = "CLONE_NEWNET network namespace isolation is Linux-only";
    return false;
#else
    if (::unshare(CLONE_NEWNET) != 0) {
        err = std::string("unshare(CLONE_NEWNET) failed: ") + std::strerror(errno);
        return false;
    }
    // Bring up loopback interface 'lo' inside the isolated netns so local ZMQ 127.0.0.1 works
    // while ZERO external Wi-Fi/Ethernet interfaces exist in this process!
    int sock = ::socket(AF_INET, SOCK_DGRAM, 0);
    if (sock < 0) {
        err = std::string("socket(AF_INET) failed: ") + std::strerror(errno);
        return false;
    }
    struct ifreq ifr {};
    std::strncpy(ifr.ifr_name, "lo", IFNAMSIZ - 1);
    if (::ioctl(sock, SIOCGIFFLAGS, &ifr) != 0) {
        err = std::string("ioctl(SIOCGIFFLAGS lo) failed: ") + std::strerror(errno);
        ::close(sock);
        return false;
    }
    ifr.ifr_flags |= (IFF_UP | IFF_RUNNING);
    if (::ioctl(sock, SIOCSIFFLAGS, &ifr) != 0) {
        err = std::string("ioctl(SIOCSIFFLAGS lo UP) failed: ") + std::strerror(errno);
        ::close(sock);
        return false;
    }
    ::close(sock);
    return true;
#endif
}

void IPerceptionBackend::apply_alg_diff(const std::vector<uint32_t>& to_stop,
                                        const std::vector<uint32_t>& to_start) {
    for (uint32_t id : to_stop) {
        stop_alg(id);
    }
    for (uint32_t id : to_start) {
        start_alg(id);
    }
}

// ============================================================================
// Lightweight CV-gated timer scheduler for AlgCategory::Timer (315,317,318,328..331)
// ============================================================================
namespace {

class AlgTimerScheduler {
public:
    ~AlgTimerScheduler() { stop(); }

    void start(std::function<void(const SensorEvent&)> on_fire) {
        stop();
        on_fire_ = std::move(on_fire);
        running_.store(true, std::memory_order_release);
        thr_ = std::thread(&AlgTimerScheduler::loop, this);
    }

    void stop() {
        {
            std::lock_guard<std::mutex> lk(mtx_);
            running_.store(false, std::memory_order_release);
            deadlines_.clear();
        }
        cv_.notify_all();
        if (thr_.joinable()) thr_.join();
    }

    void schedule(uint32_t alg_id, int32_t period_ms, int32_t event_code, bool is_inner, bool repeat) {
        if (period_ms <= 0) period_ms = 1000;
        {
            std::lock_guard<std::mutex> lk(mtx_);
            if (!running_.load(std::memory_order_acquire)) return;
            deadlines_[alg_id] = {
                std::chrono::steady_clock::now() + std::chrono::milliseconds(period_ms),
                period_ms,
                event_code,
                is_inner,
                repeat
            };
        }
        cv_.notify_one();
    }

    void cancel(uint32_t alg_id) {
        {
            std::lock_guard<std::mutex> lk(mtx_);
            deadlines_.erase(alg_id);
        }
        cv_.notify_one();
    }

private:
    struct Entry {
        std::chrono::steady_clock::time_point due;
        int32_t period_ms = 1000;
        int32_t event_code = 0;
        bool is_inner = false;
        bool repeat = false;
    };

    void loop() {
        try {
        while (true) {
            std::vector<std::pair<bool, int32_t>> fired;
            {
                std::unique_lock<std::mutex> lk(mtx_);
                while (running_.load(std::memory_order_acquire) && deadlines_.empty()) {
                    cv_.wait(lk);
                }
                if (!running_.load(std::memory_order_acquire)) break;

                auto earliest = std::chrono::steady_clock::time_point::max();
                for (const auto& kv : deadlines_) {
                    if (kv.second.due < earliest) earliest = kv.second.due;
                }
                const auto now = std::chrono::steady_clock::now();
                if (earliest > now) {
                    cv_.wait_until(lk, earliest);
                    if (!running_.load(std::memory_order_acquire)) break;
                }
                const auto now2 = std::chrono::steady_clock::now();
                for (auto it = deadlines_.begin(); it != deadlines_.end();) {
                    if (it->second.due <= now2) {
                        fired.push_back({it->second.is_inner, it->second.event_code});
                        if (it->second.repeat) {
                            it->second.due = now2 + std::chrono::milliseconds(it->second.period_ms);
                            ++it;
                        } else {
                            it = deadlines_.erase(it);
                        }
                    } else {
                        ++it;
                    }
                }
            }
            if (on_fire_) {
                for (const auto& item : fired) {
                    SensorEvent ev;
                    ev.is_inner = item.first;
                    ev.code = item.second;
                    try { on_fire_(ev); } catch (...) {}
                }
            }
        }
        } catch (...) {}
    }

    std::function<void(const SensorEvent&)> on_fire_;
    std::atomic<bool> running_{false};
    std::mutex mtx_;
    std::condition_variable cv_;
    std::unordered_map<uint32_t, Entry> deadlines_;
    std::thread thr_;
};

struct AlgTimerSpec {
    bool emits_event = false;
    int32_t period_ms = 0;
    int32_t event_code = 0;
    bool is_inner = false;
    bool repeat = false;
};

// Exact timer specs (alg_nodes.clean.c:1352, 1828, 16618, 16229):
//   - 315: 1000 ms repeating -> InnerEvent(400130)
//   - 317: 1000 ms repeating -> InnerEvent(400137)
//   - 318: 1000 ms repeating -> InnerEvent(400139)
//   - 331: uniform random [4500, 10860] ms one-shot -> ResponseEvent(71008)
//   - 328/329/330: fishing rhythm-window gates (NEVER emit 71008!)
AlgTimerSpec timer_spec_for_alg(uint32_t alg_id, std::mt19937& rng) {
    if (alg_id == 315) return {true, 1000, EventCode::INNER_FOLLOW_TIMER, true, true};
    if (alg_id == 317) return {true, 1000, EventCode::INNER_TOUCH_TIMER, true, true};
    if (alg_id == 318) return {true, 1000, EventCode::INNER_WATCH_BALL_TIMER, true, true};
    if (alg_id == 331) {
        std::uniform_int_distribution<int32_t> dist(4500, 10860);
        return {true, dist(rng), 71008, false, false};
    }
    return {};
}

void ensure_dir_best_effort(const char* path) {
    if (!path || !path[0]) return;
    ::mkdir(path, 0755);
}

std::string make_abs_path(const std::string& p) {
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

void run_camera_fps_script(int fps) {
    if (::access("/usr/sbin/set_camera_fps.sh", X_OK) != 0) return;
    const std::string cmd =
        "PATH=/usr/sbin:/sbin:/usr/bin:/bin /usr/sbin/set_camera_fps.sh " +
        std::to_string(fps) + " >/dev/null 2>&1";
    const int rc = std::system(cmd.c_str());
    if (rc != 0) {
        std::fprintf(stderr, "[perceptiond] Warning: set_camera_fps.sh %d failed (rc=%d)\n", fps, rc);
    }
}

SensorEvent mk_resp_ev(int32_t code, std::vector<uint8_t> param = {}) {
    SensorEvent e;
    e.is_inner = false;
    e.code = code;
    e.param = std::move(param);
    return e;
}

SensorEvent mk_inner_ev(int32_t code, std::vector<uint8_t> param = {}) {
    SensorEvent e;
    e.is_inner = true;
    e.code = code;
    e.param = std::move(param);
    return e;
}

std::vector<uint8_t> pack_i16_le(int16_t v) {
    std::vector<uint8_t> b(2);
    write_le16(b.data(), v);
    return b;
}

std::vector<uint8_t> pack_i32_le(int32_t v) {
    const uint32_t u = static_cast<uint32_t>(v);
    return {
        static_cast<uint8_t>(u & 0xFFU),
        static_cast<uint8_t>((u >> 8) & 0xFFU),
        static_cast<uint8_t>((u >> 16) & 0xFFU),
        static_cast<uint8_t>((u >> 24) & 0xFFU),
    };
}

struct VioVideoFrame {
    uint32_t frame_id;   // +0x00
    uint32_t height;     // +0x04 (240)
    uint32_t width;      // +0x08 (320)
    uint32_t size;       // +0x0c (115200)
    const uint8_t* data; // +0x10 contiguous NV12
};

bool write_bytes_atomic(const std::string& dst_path, const uint8_t* data, size_t len) {
    if (dst_path.empty() || !data || len == 0) return false;
    static std::atomic<uint64_t> g_tmp_seq{0};
    const std::string tmp = dst_path + ".tmp." + std::to_string(static_cast<long>(::getpid())) + "." +
                            std::to_string(g_tmp_seq.fetch_add(1, std::memory_order_relaxed));
    int fd = ::open(tmp.c_str(), O_WRONLY | O_CREAT | O_EXCL | O_CLOEXEC, 0644);
    if (fd < 0) return false;
    size_t off = 0;
    bool ok = true;
    while (off < len) {
        const ssize_t w = ::write(fd, data + off, len - off);
        if (w <= 0) {
            if (w < 0 && errno == EINTR) continue;
            ok = false;
            break;
        }
        off += static_cast<size_t>(w);
    }
    if (::close(fd) != 0) ok = false;
    if (!ok) {
        ::unlink(tmp.c_str());
        return false;
    }
    if (::rename(tmp.c_str(), dst_path.c_str()) != 0) {
        ::unlink(tmp.c_str());
        return false;
    }
    return true;
}

// Valid minimal 1x1 baseline JPEG for --mock-perception offline tests (zero external deps)
static constexpr uint8_t kMockTinyJpeg[] = {
    0xFF, 0xD8, 0xFF, 0xE0, 0x00, 0x10, 0x4A, 0x46, 0x49, 0x46, 0x00, 0x01, 0x01, 0x00, 0x00, 0x01,
    0x00, 0x01, 0x00, 0x00, 0xFF, 0xDB, 0x00, 0x43, 0x00, 0x08, 0x06, 0x06, 0x07, 0x06, 0x05, 0x08,
    0x07, 0x07, 0x07, 0x09, 0x09, 0x08, 0x0A, 0x0C, 0x14, 0x0D, 0x0C, 0x0B, 0x0B, 0x0C, 0x19, 0x12,
    0x13, 0x0F, 0x14, 0x1D, 0x1A, 0x1F, 0x1E, 0x1D, 0x1A, 0x1C, 0x1C, 0x20, 0x24, 0x2E, 0x27, 0x20,
    0x22, 0x2C, 0x23, 0x1C, 0x1C, 0x28, 0x37, 0x29, 0x2C, 0x30, 0x31, 0x34, 0x34, 0x34, 0x1F, 0x27,
    0x39, 0x3D, 0x38, 0x32, 0x3C, 0x2E, 0x33, 0x34, 0x32, 0xFF, 0xC0, 0x00, 0x0B, 0x08, 0x00, 0x01,
    0x00, 0x01, 0x01, 0x01, 0x11, 0x00, 0xFF, 0xC4, 0x00, 0x14, 0x00, 0x01, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x09, 0xFF, 0xC4, 0x00, 0x14,
    0x10, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x00, 0xFF, 0xDA, 0x00, 0x08, 0x01, 0x01, 0x00, 0x00, 0x3F, 0x00, 0x37, 0xFF, 0xD9
};

} // namespace

// ============================================================================
// Exact Callback Dispatchers: libloona_game.so, libIMUCorrection.so, EarPrompt
// ============================================================================
void dispatch_bullfight_cb(int32_t state,
                           int32_t dist,
                           int32_t l_wheel,
                           int32_t r_wheel,
                           const PerceptionBridgeCallbacks& cb,
                           bool sleep_between_wheels) {
    // Exact match to vision_bullfight::callback_bullfight @ 0xf42210, with safe device clamp
    const int16_t lw = static_cast<int16_t>(
        std::max<int32_t>(kWheelDevMin, std::min<int32_t>(kWheelDevMax, l_wheel)));
    const int16_t rw = static_cast<int16_t>(
        std::max<int32_t>(kWheelDevMin, std::min<int32_t>(kWheelDevMax, r_wheel)));
    if (state == 1) {
        const int32_t ev = (dist <= 29) ? 30020 : ((dist <= 60) ? 30021 : 30022);
        if (cb.on_event) {
            cb.on_event(mk_resp_ev(ev));
            cb.on_event(mk_inner_ev(EventCode::INNER_BULLFIGHT_DETECT));
        }
    } else if (state == 2) {
        if (cb.on_mcu_write) {
            cb.on_mcu_write(1, pack_i16_le(lw));
            cb.on_mcu_write(2, pack_i16_le(rw));
        }
    } else if (state == 3 || state == 4) {
        if (cb.on_mcu_write) {
            cb.on_mcu_write(1, pack_i16_le(lw));
            if (sleep_between_wheels) std::this_thread::sleep_for(std::chrono::milliseconds(10));
            cb.on_mcu_write(2, pack_i16_le(rw));
        }
        if (cb.on_event) {
            cb.on_event(mk_resp_ev(state == 3 ? 31020 : 32020));
        }
    }
}

void dispatch_hacking_cb(int32_t state,
                         int32_t angle,
                         const PerceptionBridgeCallbacks& cb) {
    // Exact match to ControllerHitHandGame::callBack @ 0xd1b500
    if (state == 1) {
        if (cb.on_event) cb.on_event(mk_resp_ev(30030));
    } else if (state == 2) {
        if (cb.on_mcu_write) cb.on_mcu_write(0x1009, pack_i32_le(angle));
    } else if (state == 3) {
        if (cb.on_event) cb.on_event(mk_resp_ev(31030));
    }
}

void dispatch_laser_cb(int32_t state,
                       int32_t angle,
                       int32_t dist,
                       bool& close_armed,
                       const PerceptionBridgeCallbacks& cb,
                       bool sleep_between_cmds) {
    // Exact match to ControllerLaserGame::callBack @ 0xcbcaa0
    if (state == 1) {
        close_armed = true;
        const int32_t ev = (dist <= 10) ? 30041 : ((dist <= 30) ? 30042 : 30043);
        if (cb.on_event) {
            cb.on_event(mk_resp_ev(ev));
            cb.on_event(mk_inner_ev(EventCode::INNER_LASER_DETECT));
        }
    } else if (state == 2) {
        if (cb.on_mcu_write) {
            std::vector<uint8_t> p22(22, 0);
            write_le16(p22.data() + 12, 100); // exact col 6 = 0x0064
            cb.on_mcu_write(0x1001, p22);
            if (sleep_between_cmds) std::this_thread::sleep_for(std::chrono::milliseconds(10));
            cb.on_mcu_write(0x1009, pack_i32_le(angle));
        }
        if (close_armed && dist <= 10) {
            close_armed = false;
            if (cb.on_event) cb.on_event(mk_resp_ev(30041));
        }
    } else if (state == 3) {
        if (cb.on_event) cb.on_event(mk_resp_ev(31040));
    } else if (state == 4) {
        const int32_t ev = (dist <= 10) ? 30044 : ((dist <= 30) ? 30045 : 30046);
        if (cb.on_event) cb.on_event(mk_resp_ev(ev));
    }
}

void dispatch_imu_corr_read(int mcu_cmd,
                            float& out_first,
                            float& out_second,
                            const PerceptionBridgeCallbacks& cb) {
    // Exact match to VisionCalibration::callback_read @ 0xf4a410
    if (mcu_cmd == 0x36 && cb.on_mcu_read) {
        std::vector<uint8_t> rsp;
        if (cb.on_mcu_read(0x1036, rsp) && rsp.size() >= 4) {
            out_first  = static_cast<float>(read_le16(rsp.data() + 0));
            out_second = static_cast<float>(read_le16(rsp.data() + 2));
        }
    }
}

void dispatch_imu_corr_write(int mcu_cmd,
                             float first,
                             float second,
                             const PerceptionBridgeCallbacks& cb) {
    // Exact match to VisionCalibration::callback_write @ 0xf4a5e0 (with NaN/Inf/overflow guards)
    if (!std::isfinite(first) || !std::isfinite(second)) return;
    auto near = [](float a, float b, float eps) -> bool {
        const float d = a - b;
        return (d >= -eps && d <= eps);
    };
    auto clamp_f_i16 = [](float v) -> int16_t {
        if (v < -32768.0f) return -32768;
        if (v > 32767.0f) return 32767;
        return static_cast<int16_t>(static_cast<int32_t>(v));
    };
    if (mcu_cmd == 0x15) {
        if (cb.on_mcu_write) cb.on_mcu_write(0x1015, {0x00, 0x00});
    } else if (mcu_cmd == 0x19 || mcu_cmd == 0x2a) {
        if (cb.on_mcu_write) {
            std::vector<uint8_t> p4(4);
            write_le16(p4.data() + 0, clamp_f_i16(first));
            write_le16(p4.data() + 2, clamp_f_i16(second));
            cb.on_mcu_write(mcu_cmd == 0x19 ? 0x1019 : 0x102a, p4);
        }
    } else if (mcu_cmd == 0x37) {
        if (near(first, 1.0f, 1e-7f) && near(second, 1.0f, 1e-7f)) {
            if (cb.on_event) cb.on_event(mk_resp_ev(EventCode::VISUAL_CALIB_OK));
        }
    } else if (mcu_cmd == 0x40) {
        if (near(first, 540.0f, 1e-7f)) {
            if (cb.on_event) cb.on_event(mk_inner_ev(EventCode::INNER_IMU_CORR_540));
        } else if (near(first, 180.0f, 1e-7f)) {
            const float clamped = std::max(-2147483520.0f, std::min(2147483520.0f, second));
            const int32_t scaled = static_cast<int32_t>(clamped) / 10;
            if (cb.on_event) cb.on_event(mk_inner_ev(EventCode::INNER_IMU_CORR_180, pack_i32_le(scaled)));
        }
    } else if (mcu_cmd == 0x44) {
        if (near(first, 1.0f, 1e-6f)) {
            if (cb.on_event) cb.on_event(mk_inner_ev(EventCode::INNER_IMU_CORR_NO_DATA));
        }
    }
}

bool build_ear_prompt_event(uint32_t alg_id,
                            const std::string& lang_code,
                            SensorEvent& out_ev) {
    // Exact match to alg::AlgRotateEar::inner_start @ 0xf2ad60 (algs 320..327)
    struct EarPromptMeta {
        uint32_t id;
        const char* name;
        bool is_left;
        int cycles;
        const char* hint;
    };
    static constexpr EarPromptMeta kMeta[] = {
        {320, "ROTATE_L_CW_2",  true,  +2, "Rotate left ear clockwise two turns"},
        {321, "ROTATE_L_CW_1",  true,  +1, "Rotate left ear clockwise one turn"},
        {322, "ROTATE_L_CCW_2", true,  -2, "Rotate left ear counter-clockwise two turns"},
        {323, "ROTATE_L_CCW_1", true,  -1, "Rotate left ear counter-clockwise one turn"},
        {324, "ROTATE_R_CW_2",  false, +2, "Rotate right ear clockwise two turns"},
        {325, "ROTATE_R_CW_1",  false, +1, "Rotate right ear clockwise one turn"},
        {326, "ROTATE_R_CCW_2", false, -2, "Rotate right ear counter-clockwise two turns"},
        {327, "ROTATE_R_CCW_1", false, -1, "Rotate right ear counter-clockwise one turn"},
    };
    const EarPromptMeta* m = nullptr;
    for (const auto& e : kMeta) {
        if (e.id == alg_id) { m = &e; break; }
    }
    if (!m) return false;

    // Strictly validate lang_code against [A-Za-z0-9_-]{1,16} (prevents path traversal!)
    bool lang_ok = (!lang_code.empty() && lang_code.size() <= 16U);
    for (size_t i = 0; lang_ok && i < lang_code.size(); ++i) {
        const unsigned char c = static_cast<unsigned char>(lang_code[i]);
        if (!std::isalnum(c) && c != '_' && c != '-') lang_ok = false;
    }
    const std::string lang = lang_ok ? lang_code : std::string("en");
    const std::string audio_path = "/tmp/ear_hint_audio/" + lang + "_" + m->name;
    if (::access(audio_path.c_str(), R_OK) == 0) {
        out_ev = mk_inner_ev(EventCode::INNER_EAR_HINT_PLAY,
                             std::vector<uint8_t>(audio_path.begin(), audio_path.end()));
    } else {
        const std::string j = "{\"ssml_text\":\"" + std::string(m->hint) +
                              "\",\"audio_path\":\"" + json_mini::escape(audio_path) +
                              "\",\"is_left\":" + (m->is_left ? "true" : "false") +
                              ",\"cycles\":" + std::to_string(m->cycles) + "}";
        out_ev = mk_inner_ev(EventCode::INNER_EAR_HINT_TTS,
                             std::vector<uint8_t>(j.begin(), j.end()));
    }
    return true;
}

// ============================================================================
// Non-blocking AF_UNIX H.264 Annex-B Broadcaster (cross-netns VENC -> WebApp)
// ============================================================================
// Wire framing per access unit:
//   [0..3]  uint32_le payload_len
//   [4..11] uint64_le pts_us
//   [12]    uint8     flags (bit0 = IDR keyframe, bit1 = includes SPS/PPS)
//   [13..]  Annex-B H.264 bytes (00 00 00 01 ...)
class H264UnixBroadcaster {
public:
    ~H264UnixBroadcaster() { stop(); }

    bool start(const std::string& sock_path) {
        stop();
        if (sock_path.empty() || sock_path.size() >= sizeof(sockaddr_un::sun_path)) return false;

        int fd = ::socket(AF_UNIX, SOCK_STREAM, 0);
        if (fd < 0) return false;
        int fl = ::fcntl(fd, F_GETFL, 0);
        if (fl >= 0) ::fcntl(fd, F_SETFL, fl | O_NONBLOCK);
        ::fcntl(fd, F_SETFD, FD_CLOEXEC);

        ::unlink(sock_path.c_str());
        sockaddr_un addr{};
        addr.sun_family = AF_UNIX;
        std::strncpy(addr.sun_path, sock_path.c_str(), sizeof(addr.sun_path) - 1);
        if (::bind(fd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
            ::close(fd);
            return false;
        }
        ::chmod(sock_path.c_str(), 0660);
        if (::listen(fd, 8) != 0) {
            ::close(fd);
            ::unlink(sock_path.c_str());
            return false;
        }

        struct stat st {};
        bool have_stat = (::lstat(sock_path.c_str(), &st) == 0);
        {
            std::lock_guard<std::mutex> lk(mtx_);
            listen_fd_ = fd;
            sock_path_ = sock_path;
            have_stat_ = have_stat;
            bound_dev_ = have_stat ? st.st_dev : 0;
            bound_ino_ = have_stat ? st.st_ino : 0;
            cached_sps_.clear();
            cached_pps_.clear();
            frames_sent_.store(0, std::memory_order_release);
            running_.store(true, std::memory_order_release);
        }
        accept_thr_ = std::thread([this]() { accept_loop(); });
        return true;
    }

    void stop() {
        running_.store(false, std::memory_order_release);
        if (accept_thr_.joinable()) accept_thr_.join();
        std::string unlink_path;
        bool check_stat = false;
        dev_t bdev = 0;
        ino_t bino = 0;
        {
            std::lock_guard<std::mutex> lk(mtx_);
            if (listen_fd_ >= 0) {
                ::close(listen_fd_);
                listen_fd_ = -1;
            }
            for (auto& c : clients_) {
                if (c.fd >= 0) ::close(c.fd);
            }
            clients_.clear();
            unlink_path = std::move(sock_path_);
            check_stat = have_stat_;
            bdev = bound_dev_;
            bino = bound_ino_;
            have_stat_ = false;
        }
        if (!unlink_path.empty()) {
            struct stat cur {};
            if (!check_stat || (::lstat(unlink_path.c_str(), &cur) == 0 &&
                                cur.st_dev == bdev && cur.st_ino == bino)) {
                ::unlink(unlink_path.c_str());
            }
        }
    }

    bool is_running() const { return running_.load(std::memory_order_acquire); }

    uint64_t frames_sent() const { return frames_sent_.load(std::memory_order_acquire); }

    uint32_t client_count() const {
        std::lock_guard<std::mutex> lk(mtx_);
        return static_cast<uint32_t>(clients_.size());
    }

    void broadcast_annexb(const uint8_t* data, size_t len, uint64_t pts_us) {
        if (!data || len < 4 || !running_.load(std::memory_order_acquire)) return;

        // Parse Annex-B NALUs to track SPS(7), PPS(8), IDR(5), and non-IDR(1)
        bool has_sps = false;
        bool has_pps = false;
        bool has_idr = false;
        bool has_slice = false;
        std::vector<uint8_t> new_sps;
        std::vector<uint8_t> new_pps;

        auto find_sc = [&](size_t pos, size_t& sc_len) -> size_t {
            for (size_t i = pos; i + 3 <= len; ++i) {
                if (data[i] == 0x00 && data[i + 1] == 0x00) {
                    if (data[i + 2] == 0x01) { sc_len = 3; return i; }
                    if (i + 4 <= len && data[i + 2] == 0x00 && data[i + 3] == 0x01) { sc_len = 4; return i; }
                }
            }
            return len;
        };

        size_t pos = 0;
        while (pos < len) {
            size_t sc_len = 0;
            size_t sc = find_sc(pos, sc_len);
            if (sc >= len) break;
            size_t nal_start = sc + sc_len;
            size_t next_sc_len = 0;
            size_t nal_end = find_sc(nal_start, next_sc_len);
            if (nal_start < nal_end) {
                const uint8_t nt = static_cast<uint8_t>(data[nal_start] & 0x1F);
                if (nt == 7) {
                    has_sps = true;
                    new_sps.assign({0x00, 0x00, 0x00, 0x01});
                    new_sps.insert(new_sps.end(), data + nal_start, data + nal_end);
                } else if (nt == 8) {
                    has_pps = true;
                    new_pps.assign({0x00, 0x00, 0x00, 0x01});
                    new_pps.insert(new_pps.end(), data + nal_start, data + nal_end);
                } else if (nt == 5) {
                    has_idr = true;
                    has_slice = true;
                } else if (nt == 1) {
                    has_slice = true;
                }
            }
            pos = nal_end;
        }

        std::lock_guard<std::mutex> lk(mtx_);
        if (!new_sps.empty()) cached_sps_ = std::move(new_sps);
        if (!new_pps.empty()) cached_pps_ = std::move(new_pps);
        if (!has_slice) return; // SPS/PPS-only callback cached; wait for slice

        const bool prepend_params = has_idr && (!has_sps || !has_pps) &&
                                    !cached_sps_.empty() && !cached_pps_.empty();
        const size_t payload_len = len + (prepend_params ? (cached_sps_.size() + cached_pps_.size()) : 0U);
        if (payload_len == 0 || payload_len > (8U * 1024U * 1024U)) return;

        frames_sent_.fetch_add(1, std::memory_order_relaxed);
        if (clients_.empty()) return;

        uint8_t hdr[13];
        const uint32_t plen32 = static_cast<uint32_t>(payload_len);
        hdr[0] = static_cast<uint8_t>(plen32 & 0xFFU);
        hdr[1] = static_cast<uint8_t>((plen32 >> 8) & 0xFFU);
        hdr[2] = static_cast<uint8_t>((plen32 >> 16) & 0xFFU);
        hdr[3] = static_cast<uint8_t>((plen32 >> 24) & 0xFFU);
        for (int b = 0; b < 8; ++b) {
            hdr[4 + b] = static_cast<uint8_t>((pts_us >> (b * 8)) & 0xFFU);
        }
        hdr[12] = static_cast<uint8_t>((has_idr ? 1U : 0U) | ((has_sps || prepend_params) ? 2U : 0U));

        std::vector<uint8_t> wire;
        wire.reserve(sizeof(hdr) + payload_len);
        wire.insert(wire.end(), hdr, hdr + sizeof(hdr));
        if (prepend_params) {
            wire.insert(wire.end(), cached_sps_.begin(), cached_sps_.end());
            wire.insert(wire.end(), cached_pps_.begin(), cached_pps_.end());
        }
        wire.insert(wire.end(), data, data + len);

        for (auto it = clients_.begin(); it != clients_.end(); ) {
            if (!it->sent_idr) {
                if (!has_idr) {
                    ++it;
                    continue;
                }
                it->sent_idr = true;
            }
            if (!send_all_bounded(it->fd, wire.data(), wire.size(), 25)) {
                ::close(it->fd);
                it = clients_.erase(it);
            } else {
                ++it;
            }
        }
    }

private:
    struct Client {
        int fd = -1;
        bool sent_idr = false;
    };

    static bool send_all_bounded(int fd, const uint8_t* buf, size_t n, int timeout_ms) {
        size_t sent = 0;
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
        while (sent < n) {
#ifdef MSG_NOSIGNAL
            const int flags = MSG_NOSIGNAL;
#else
            const int flags = 0;
#endif
            ssize_t w = ::send(fd, buf + sent, n - sent, flags);
            if (w > 0) {
                sent += static_cast<size_t>(w);
                continue;
            }
            if (w < 0 && errno == EINTR) continue;
            if (w < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) {
                auto rem = std::chrono::duration_cast<std::chrono::milliseconds>(
                    deadline - std::chrono::steady_clock::now()).count();
                if (rem <= 0) return false;
                pollfd pfd{};
                pfd.fd = fd;
                pfd.events = POLLOUT;
                int pr = ::poll(&pfd, 1, static_cast<int>(rem));
                if (pr <= 0 || (pfd.revents & (POLLERR | POLLHUP | POLLNVAL))) return false;
                continue;
            }
            return false;
        }
        return true;
    }

    void accept_loop() {
        while (running_.load(std::memory_order_acquire)) {
            int lfd = -1;
            {
                std::lock_guard<std::mutex> lk(mtx_);
                lfd = listen_fd_;
            }
            if (lfd < 0) break;
            pollfd pfd{};
            pfd.fd = lfd;
            pfd.events = POLLIN;
            int pr = ::poll(&pfd, 1, 100);
            if (pr <= 0) continue;
            if (pfd.revents & POLLIN) {
                while (running_.load(std::memory_order_acquire)) {
                    int cfd = ::accept(lfd, nullptr, nullptr);
                    if (cfd < 0) break;
                    int fl = ::fcntl(cfd, F_GETFL, 0);
                    if (fl >= 0) ::fcntl(cfd, F_SETFL, fl | O_NONBLOCK);
                    ::fcntl(cfd, F_SETFD, FD_CLOEXEC);
#ifdef SO_NOSIGPIPE
                    int one = 1;
                    ::setsockopt(cfd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof(one));
#endif
                    int sndbuf = 262144;
                    ::setsockopt(cfd, SOL_SOCKET, SO_SNDBUF, &sndbuf, sizeof(sndbuf));
                    std::lock_guard<std::mutex> lk(mtx_);
                    if (clients_.size() >= 6) {
                        ::close(cfd);
                    } else {
                        clients_.push_back(Client{cfd, false});
                    }
                }
            }
        }
    }

    mutable std::mutex mtx_;
    int listen_fd_ = -1;
    std::string sock_path_;
    bool have_stat_ = false;
    dev_t bound_dev_ = 0;
    ino_t bound_ino_ = 0;
    std::vector<Client> clients_;
    std::vector<uint8_t> cached_sps_;
    std::vector<uint8_t> cached_pps_;
    std::atomic<bool> running_{false};
    std::atomic<uint64_t> frames_sent_{0};
    std::thread accept_thr_;
};

// Standards-compliant Constrained Baseline 800x600 H.264 Annex-B (SPS + PPS + IDR) for --mock-perception
std::vector<uint8_t> build_mock_h264_idr_800x600() {
    static const uint8_t kPrefix[52] = {
        0x00, 0x00, 0x00, 0x01, 0x67, 0x42, 0xc0, 0x1f, 0xd9, 0x00, 0xc8, 0x13, 0x7e, 0x5c, 0x04, 0x40,
        0x00, 0x00, 0x03, 0x00, 0x40, 0x00, 0x00, 0x0a, 0x03, 0xc6, 0x0c, 0x92, 0x00, 0x00, 0x00, 0x01,
        0x68, 0xcb, 0x80, 0x51, 0x2c, 0x80, 0x00, 0x00, 0x00, 0x01, 0x65, 0x88, 0x84, 0x3f, 0x11, 0x8a,
        0x00, 0x07, 0x63, 0xfc,
    };
    std::vector<uint8_t> out;
    out.reserve(1489);
    out.insert(out.end(), kPrefix, kPrefix + sizeof(kPrefix));
    out.insert(out.end(), 48, 0x9c);
    out.push_back(0x9d);
    for (int i = 0; i < 462; ++i) {
        out.push_back(0x75);
        out.push_back(0xd7);
        out.push_back(0x5d);
    }
    out.push_back(0x75);
    out.push_back(0xe0);
    return out;
}

// ============================================================================
// RealPerceptionBackend (clean vendor .so ABI bridge via dlopen + exact layout)
// ============================================================================
struct RealPerceptionBackend::Impl {
    PerceptionBridgeCallbacks cb;
    std::mutex alg_op_mtx; // serializes start()/stop()/start_alg()/stop_alg() lifecycle operations
    mutable std::mutex mtx;
    std::mutex vc_mtx; // strictly protects ALL VisionControl calls (incl. write_slot vc_set_param!)
    std::unordered_set<uint32_t> active;
    std::unordered_map<std::string, int> vision_refcount;
    std::unordered_set<std::string> initialized_solutions; // vc_init ONCE; vc_deinit ONLY in stop()!
    std::atomic<bool> running{false};
    std::atomic<bool> stopping{false};
    // Exact dual-yaw accumulation for algs 117 / 118 / 424 (alg_nodes.clean.c:314, 21552, 21998)
    std::atomic<bool> rec_yaw_117{false};
    std::atomic<bool> rec_yaw_118{false};
    std::atomic<int16_t> yaw_117{0};
    std::atomic<int16_t> yaw_118{0};
    std::mt19937 rng{std::random_device{}()};
    AlgTimerScheduler timer_sched;

    void* dl_vision  = nullptr;
    void* dl_jsoncpp = nullptr;
    void* dl_nav     = nullptr;
    void* dl_vivid   = nullptr;
    void* dl_fastdds = nullptr;
    void* dl_game    = nullptr;
    void* dl_imucrt  = nullptr;
    void* dl_tj      = nullptr;

    // libturbojpeg.so.0 ABI (in-process ~1 ms NV12 -> RGB24 -> JPEG compression)
    // NOTE: libvision_control.so loads both libturbojpeg.so.0 & libjpeg.so.62 globally, which breaks
    // tjCompressFromYUV raw_data_in on X3M; pre-allocated tjAlloc(tjBufSize) + tjCompress2(TJPF_RGB,
    // TJFLAG_NOREALLOC) is verified 100% clean on live silicon!
    std::mutex tj_mtx;
    void* (*tj_init_compress)() = nullptr;
    int (*tj_compress2)(void*, const unsigned char*, int, int, int, int,
                        unsigned char**, unsigned long*, int, int, int) = nullptr;
    unsigned char* (*tj_alloc)(int) = nullptr;
    unsigned long (*tj_buf_size)(int, int, int) = nullptr;
    const char* (*tj_get_error_str)() = nullptr;
    void (*tj_free)(unsigned char*) = nullptr;
    int (*tj_destroy)(void*) = nullptr;

    // Native "video" solution (VioConsumerPlugin 320x240 NV12) frame mailbox & MJPEG stream worker
    std::mutex video_mtx;
    std::condition_variable video_cv;
    std::vector<uint8_t> video_nv12;
    uint32_t video_w = 0;
    uint32_t video_h = 0;
    uint32_t video_frame_id = 0;
    uint64_t video_seq = 0;

    std::mutex stream_mtx;
    std::condition_variable stream_cv;
    bool stream_active = false;
    bool stream_stop = false;
    std::string stream_dst_path;
    int stream_fps = 5;
    int stream_quality = 80;
    std::chrono::steady_clock::time_point stream_deadline;
    std::thread stream_thr;

    // Native Hardware H.264 VENC "streamer" solution (Horizon X3M -> AF_UNIX broadcaster)
    mutable std::mutex h264_mtx;
    std::condition_variable h264_cv;
    bool h264_active = false;
    bool h264_stop = false;
    std::string h264_sock_path = "/tmp/loona_cam_h264.sock";
    std::string h264_resolution = "800x600";
    int h264_fps = 20;
    std::chrono::steady_clock::time_point h264_deadline;
    std::thread h264_watchdog_thr;
    H264UnixBroadcaster h264_bcast;

    // Suspend-to-RAM & charge/sleep camera power-save state
    bool suspended = false;
    bool camera_hw_off = false;
    std::atomic<bool> camera_sleeping{false};
    std::vector<uint32_t> suspended_algs;

    // libloona_game.so ABI (FightMer, Hacking, LaserTrack — each PIMPL sizeof == 0x10)
    // Lazy once-per-process construction (vendor ctors register global spdlog rotating loggers without drop!)
    std::mutex game_mtx;
    alignas(16) uint8_t fight_storage[32]{};
    alignas(16) uint8_t hack_storage[32]{};
    alignas(16) uint8_t laser_storage[32]{};
    bool fight_constructed = false;
    bool hack_constructed  = false;
    bool laser_constructed = false;
    bool fight_ready       = false;
    bool hack_ready        = false;
    bool laser_ready       = false;
    uint32_t fight_active_alg = 0;
    uint32_t hack_active_alg  = 0;
    uint32_t laser_active_alg = 0;
    std::atomic<bool> laser_close_armed{false};
    void (*fight_ctor)(void*) = nullptr;
    void (*fight_init)(void*, std::function<int(const void*)>) = nullptr;
    void (*fight_start)(void*, int) = nullptr;
    void (*fight_stop)(void*) = nullptr;
    void (*fight_deinit)(void*) = nullptr;
    void (*hack_ctor)(void*) = nullptr;
    void (*hack_init)(void*, std::function<int(const void*)>) = nullptr;
    void (*hack_start)(void*, int) = nullptr;
    void (*hack_stop)(void*) = nullptr;
    void (*hack_deinit)(void*) = nullptr;
    void (*laser_ctor)(void*) = nullptr;
    void (*laser_init)(void*, std::function<int(const void*)>) = nullptr;
    void (*laser_start)(void*, int) = nullptr;
    void (*laser_stop)(void*) = nullptr;
    void (*laser_deinit)(void*) = nullptr;

    // libIMUCorrection.so ABI (IMUCorrectionFromImage sizeof == 0xe0 -> 256B aligned)
    // Lazy once-per-process construction: ~IMUCorrectionFromImage() permanently closes global ZMQ socket!
    // Stop() dereferences visual_plugin_ without NULL check -> ONLY call when imucrt_active == true!
    std::mutex imucrt_mtx;
    alignas(16) uint8_t imucrt_storage[256]{};
    bool imucrt_constructed = false;
    bool imucrt_destroyed   = false;
    bool imucrt_active      = false;
    void (*imucrt_ctor)(void*, void*) = nullptr;
    void (*imucrt_dtor)(void*) = nullptr;
    void (*imucrt_start)(void*) = nullptr;
    void (*imucrt_stop)(void*) = nullptr;
    void (*imucrt_set_charge_status)(bool) = nullptr;

    // VisionControl ABI pointers
    void* vc_instance = nullptr;
    void* (*vc_get_instance)(const std::string&) = nullptr;
    int   (*vc_camera_on)(void*) = nullptr;
    int   (*vc_camera_off)(void*) = nullptr;
    int   (*vc_init)(void*, const std::string&, std::function<int(const void*)>) = nullptr;
    int   (*vc_start)(void*, const std::string&) = nullptr;
    int   (*vc_stop)(void*, const std::string&) = nullptr;
    int   (*vc_deinit)(void*, const std::string&) = nullptr;
    int   (*vc_set_param)(void*, const std::string&) = nullptr;
    int   (*vc_exit)(void*) = nullptr;
    int   (*vc_register_face)(void*, const std::string&, int) = nullptr;
    int   (*vc_get_facedb_size)(void*) = nullptr;

    // navi_algo_manager ABI pointers + aligned raw storage (exact size 0x250 -> 1024B aligned)
    alignas(16) uint8_t nav_storage[1024]{};
    bool nav_constructed = false;
    bool nav_ready = false;
    void (*nav_ctor)(void*) = nullptr;
    void (*nav_dtor)(void*) = nullptr;
    int  (*nav_init)(void*) = nullptr;
    int  (*nav_deinit)(void*) = nullptr;
    bool (*nav_start_perc)(void*, int) = nullptr;
    bool (*nav_stop_perc)(void*, int) = nullptr;
    bool (*nav_start_det)(void*, int) = nullptr;
    bool (*nav_stop_det)(void*, int) = nullptr;
    bool (*nav_start_pat)(void*, int, int) = nullptr;
    bool (*nav_stop_pat)(void*, int) = nullptr;
    bool (*nav_start_exp)(void*, int, int, std::string&, const std::vector<uint8_t>&) = nullptr;
    bool (*nav_stop_exp)(void*, int) = nullptr;
    int  (*nav_run_fn)(void*, int, std::vector<uint8_t>&) = nullptr;
    void (*nav_feat)(void*, const void*) = nullptr;
    int  (*nav_sleep_tof)(void*) = nullptr;
    int  (*nav_wake_tof)(void*) = nullptr;
    bool (*tof_get_is_ready)(void*) = nullptr;
    std::atomic<bool> tof_sleeping{false};

    // Cached VL53L5CX streamcount & dock-vision detection (from FastDDS "charge" topic)
    std::mutex tof_cache_mtx;
    int last_tof_sc = -1;
    int64_t last_tof_change_ms = 0;
    TofFrameSnapshot last_good_tof;
    bool dock_visible = false;
    double dock_rel_x = 0.0;
    double dock_rel_y = 0.0;
    int64_t dock_ts_ms = 0;

    // VividEyes ABI pointers + aligned raw storage (exact size 16B -> 64B aligned)
    alignas(16) uint8_t vivid_storage[64]{};
    bool vivid_constructed = false;
    void (*vivid_ctor)(void*) = nullptr;
    void (*vivid_init)(void*, std::function<void(std::shared_ptr<std::vector<uint8_t>>)>) = nullptr;
    void (*vivid_stop)(void*) = nullptr;
    void (*vivid_exit)(void*) = nullptr;

    // FastDDS SHM subscriber for facerec/persondet/objdet
    // Disassembly-verified AArch64 ABI (libalgorithm_fastdds.so):
    //   - layout: [+0x00..+0x0f] KYDomainSHM base, [+0x10..+0x1f] std::shared_ptr<Sub_Impl> (32B total)
    //   - KYSubscriber::init returns void (NOT bool!)
    //   - KYSubscriber::getresult returns std::shared_ptr<std::vector<uint8_t>> via x8 (NOT std::vector!)
    alignas(16) uint8_t sub_storage[64]{};
    bool sub_constructed = false;
    bool sub_ready = false;
    void* (*domain_get_instance)() = nullptr;
    void  (*domain_init)(void*) = nullptr;
    void (*sub_ctor)(void*) = nullptr;
    void (*sub_init)(void*, std::vector<std::string>&) = nullptr;
    std::shared_ptr<std::vector<uint8_t>> (*sub_getresult)(void*, const std::string&, bool) = nullptr;
    void (*sub_destroy)(void*) = nullptr;
    void (*sub_base_dtor)(void*) = nullptr;

    std::atomic<bool> fastdds_poll_run{false};
    std::condition_variable fastdds_cv;
    std::thread fastdds_poll_thr;
    bool prev_ball_stuck = false;

    void set_vc_param_safe(const std::string& json) {
        std::lock_guard<std::mutex> vlk(vc_mtx);
        if (vc_instance && vc_set_param) {
            vc_set_param(vc_instance, json);
        }
    }

    // Call WITHOUT holding impl_->mtx: initializes solution ONCE (keeps BPU models & set_param intact!)
    // and only calls vc_stop() on refcount->0 (exact match to VisionRead::stop @ vision_perception.clean.c:207)
    void acquire_vision_solution(const std::string& sol) {
        if (sol.empty()) return;
        bool need_start = false;
        bool need_init = false;
        bool use_superfeat_cb = false;
        {
            std::lock_guard<std::mutex> lk(mtx);
            if (++vision_refcount[sol] == 1) {
                need_start = true;
                need_init = initialized_solutions.insert(sol).second;
                use_superfeat_cb = (sol == "superfeat" && nav_ready && nav_feat);
            }
        }
        if (need_start) {
            {
                std::lock_guard<std::mutex> vlk(vc_mtx);
                if (vc_instance && vc_init && vc_start) {
                    if (need_init) {
                        std::function<int(const void*)> vcb;
                        if (use_superfeat_cb) {
                            vcb = [this](const void* feat) -> int {
                                if (stopping.load(std::memory_order_acquire)) return 0;
                                if (nav_ready && nav_feat) nav_feat(nav_storage, feat);
                                return 0;
                            };
                        } else if (sol == "video") {
                            vcb = [this](const void* ptr) -> int {
                                if (stopping.load(std::memory_order_acquire) || !ptr) return 0;
                                const auto* vf = static_cast<const VioVideoFrame*>(ptr);
                                const size_t expect = static_cast<size_t>(vf->width) * static_cast<size_t>(vf->height) * 3U / 2U;
                                if (!vf->data || vf->width == 0 || vf->height == 0 || vf->width > 1920 ||
                                    vf->height > 1200 || vf->size < expect) {
                                    return 0;
                                }
                                {
                                    std::lock_guard<std::mutex> flk(video_mtx);
                                    video_nv12.assign(vf->data, vf->data + expect);
                                    video_w = vf->width;
                                    video_h = vf->height;
                                    video_frame_id = vf->frame_id;
                                    ++video_seq;
                                }
                                video_cv.notify_all();
                                return 0;
                            };
                        } else if (sol == "streamer") {
                            vcb = [this](const void* ptr) -> int {
                                if (stopping.load(std::memory_order_acquire) || !ptr) return 0;
                                const auto* buf = static_cast<const std::vector<uint8_t>*>(ptr);
                                if (buf->empty() || buf->size() > (8U * 1024U * 1024U)) return 0;
                                const uint64_t pts_us = static_cast<uint64_t>(
                                    std::chrono::duration_cast<std::chrono::microseconds>(
                                        std::chrono::steady_clock::now().time_since_epoch()).count());
                                h264_bcast.broadcast_annexb(buf->data(), buf->size(), pts_us);
                                return 0;
                            };
                        }
                        vc_init(vc_instance, sol, vcb);
                    }
                    // Horizon VENC VisionReadStream::set_param MUST be called while stopped, before vc_start!
                    if (sol == "streamer" && vc_set_param) {
                        std::string res;
                        {
                            std::lock_guard<std::mutex> hlk(h264_mtx);
                            res = h264_resolution;
                        }
                        if (res == "800x600" || res == "1600x1200") {
                            const std::string sp = "{\"streamer\":{\"resolution\":\"" + res +
                                                   "\",\"payload_type\":\"h264\"}}";
                            vc_set_param(vc_instance, sp);
                        }
                    }
                    vc_start(vc_instance, sol);
                }
            }
            fastdds_cv.notify_one();
        }
    }

    bool ensure_turbojpeg_locked() {
        if (tj_init_compress && tj_compress2 && tj_alloc && tj_buf_size && tj_free && tj_destroy) return true;
        if (!dl_tj) {
            dl_tj = dlopen("/lib/libturbojpeg.so.0", RTLD_NOW | RTLD_LOCAL);
            if (!dl_tj) dl_tj = dlopen("libturbojpeg.so.0", RTLD_NOW | RTLD_LOCAL);
            if (!dl_tj) dl_tj = dlopen("libturbojpeg.so", RTLD_NOW | RTLD_LOCAL);
            if (!dl_tj) {
                LOONA_LOGW("perc.cam", "dlopen(libturbojpeg.so.0) failed: %s", dlerror() ? dlerror() : "unknown");
                return false;
            }
        }
        tj_init_compress = reinterpret_cast<decltype(tj_init_compress)>(dlsym(dl_tj, "tjInitCompress"));
        tj_compress2     = reinterpret_cast<decltype(tj_compress2)>(dlsym(dl_tj, "tjCompress2"));
        tj_alloc         = reinterpret_cast<decltype(tj_alloc)>(dlsym(dl_tj, "tjAlloc"));
        tj_buf_size      = reinterpret_cast<decltype(tj_buf_size)>(dlsym(dl_tj, "tjBufSize"));
        tj_get_error_str = reinterpret_cast<decltype(tj_get_error_str)>(dlsym(dl_tj, "tjGetErrorStr"));
        tj_free          = reinterpret_cast<decltype(tj_free)>(dlsym(dl_tj, "tjFree"));
        tj_destroy       = reinterpret_cast<decltype(tj_destroy)>(dlsym(dl_tj, "tjDestroy"));
        return (tj_init_compress && tj_compress2 && tj_alloc && tj_buf_size && tj_free && tj_destroy);
    }

    bool encode_nv12_to_jpeg_file(const uint8_t* nv12,
                                  uint32_t w,
                                  uint32_t h,
                                  int quality,
                                  const std::string& dst_path,
                                  size_t& out_bytes,
                                  std::string& out_err) {
        out_bytes = 0;
        if (!nv12 || w == 0 || h == 0 || (w & 1U) || (h & 1U)) {
            out_err = "invalid_frame_dims";
            return false;
        }
        std::lock_guard<std::mutex> tlk(tj_mtx);
        if (!ensure_turbojpeg_locked()) {
            out_err = "turbojpeg_unavailable";
            return false;
        }
        // Fast BT.601 full-swing NV12 -> RGB24 (~0.15 ms for 320x240 on Cortex-A53)
        const size_t y_sz = static_cast<size_t>(w) * static_cast<size_t>(h);
        const uint8_t* src_uv = nv12 + y_sz;
        std::vector<uint8_t> rgb(y_sz * 3U);
        auto clamp8 = [](int v) -> uint8_t {
            return static_cast<uint8_t>(v < 0 ? 0 : (v > 255 ? 255 : v));
        };
        for (uint32_t y = 0; y < h; ++y) {
            const uint8_t* y_row = nv12 + static_cast<size_t>(y) * w;
            const uint8_t* uv_row = src_uv + static_cast<size_t>(y >> 1) * w;
            uint8_t* dst_row = rgb.data() + static_cast<size_t>(y) * w * 3U;
            for (uint32_t x = 0; x < w; ++x) {
                const int Y = static_cast<int>(y_row[x]);
                const uint32_t uv_off = x & ~1U;
                const int U = static_cast<int>(uv_row[uv_off]) - 128;
                const int V = static_cast<int>(uv_row[uv_off + 1U]) - 128;
                dst_row[x * 3U + 0U] = clamp8(Y + ((359 * V) >> 8));
                dst_row[x * 3U + 1U] = clamp8(Y - ((88 * U + 183 * V) >> 8));
                dst_row[x * 3U + 2U] = clamp8(Y + ((454 * U) >> 8));
            }
        }
        void* handle = tj_init_compress();
        if (!handle) {
            out_err = "tjInitCompress_failed";
            return false;
        }
        // TJSAMP_420 == 2, TJPF_RGB == 0, TJFLAG_NOREALLOC == 1024
        const unsigned long max_sz = tj_buf_size(static_cast<int>(w), static_cast<int>(h), 2);
        unsigned char* jpg_buf = (max_sz > 0) ? tj_alloc(static_cast<int>(max_sz)) : nullptr;
        if (!jpg_buf) {
            tj_destroy(handle);
            out_err = "tjAlloc_failed";
            return false;
        }
        unsigned long jpg_sz = max_sz;
        const int q = std::max(30, std::min(98, quality));
        const int rc = tj_compress2(handle, rgb.data(), static_cast<int>(w), 0, static_cast<int>(h),
                                    0, &jpg_buf, &jpg_sz, 2, q, 1024);
        const char* tj_err = (rc != 0 && tj_get_error_str) ? tj_get_error_str() : nullptr;
        tj_destroy(handle);
        if (rc != 0 || !jpg_buf || jpg_sz == 0) {
            if (jpg_buf) tj_free(jpg_buf);
            out_err = std::string("tjCompress2_failed") + (tj_err ? (std::string(":") + tj_err) : "");
            return false;
        }
        const bool wrote = write_bytes_atomic(dst_path, jpg_buf, static_cast<size_t>(jpg_sz));
        out_bytes = static_cast<size_t>(jpg_sz);
        tj_free(jpg_buf);
        if (!wrote) {
            out_err = "write_failed";
            return false;
        }
        return true;
    }

    void stop_camera_stream_locked() {
        std::thread to_join;
        bool was_active = false;
        {
            std::lock_guard<std::mutex> slk(stream_mtx);
            was_active = stream_active;
            stream_stop = true;
            stream_active = false;
            if (stream_thr.joinable()) to_join = std::move(stream_thr);
        }
        stream_cv.notify_all();
        if (to_join.joinable()) to_join.join();
        if (was_active) {
            release_vision_solution("video");
        }
    }

    void stop_h264_stream_locked() {
        std::thread to_join;
        bool was_active = false;
        {
            std::lock_guard<std::mutex> hlk(h264_mtx);
            was_active = h264_active;
            h264_stop = true;
            h264_active = false;
            if (h264_watchdog_thr.joinable()) to_join = std::move(h264_watchdog_thr);
        }
        h264_cv.notify_all();
        if (to_join.joinable()) to_join.join();
        if (was_active) {
            release_vision_solution("streamer");
        }
        h264_bcast.stop();
    }

    // Call WITHOUT holding impl_->mtx: stops solution on refcount->0 WITHOUT unloading BPU models (vc_deinit
    // runs ONLY during process teardown in RealPerceptionBackend::stop()!)
    void release_vision_solution(const std::string& sol) {
        if (sol.empty()) return;
        bool need_stop = false;
        {
            std::lock_guard<std::mutex> lk(mtx);
            auto it = vision_refcount.find(sol);
            if (it != vision_refcount.end() && --it->second <= 0) {
                vision_refcount.erase(it);
                need_stop = true;
                if (sol == "objdet") prev_ball_stuck = false;
            }
        }
        if (need_stop) {
            std::lock_guard<std::mutex> vlk(vc_mtx);
            if (vc_instance && vc_stop) {
                vc_stop(vc_instance, sol);
            }
        }
    }

    // Must be called under game_mtx
    bool ensure_game_lib_loaded_locked(const std::string& lib_dir) {
        if (dl_game) return true;
        const std::string p = lib_dir + "/libloona_game.so";
        int flags = RTLD_NOW | RTLD_LOCAL;
#ifdef RTLD_DEEPBIND
        flags |= RTLD_DEEPBIND;
#endif
        dl_game = dlopen(p.c_str(), flags);
        if (!dl_game) {
            std::fprintf(stderr, "[perceptiond] Warning: dlopen(%s) failed: %s\n",
                         p.c_str(), dlerror() ? dlerror() : "unknown");
            return false;
        }
        fight_ctor   = reinterpret_cast<decltype(fight_ctor)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game8FightMerC1Ev"));
        fight_init   = reinterpret_cast<decltype(fight_init)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game8FightMer4initESt8functionIFiPKvEE"));
        fight_start  = reinterpret_cast<decltype(fight_start)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game8FightMer5startE10game_state"));
        fight_stop   = reinterpret_cast<decltype(fight_stop)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game8FightMer4stopEv"));
        fight_deinit = reinterpret_cast<decltype(fight_deinit)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game8FightMer6deinitEv"));

        hack_ctor   = reinterpret_cast<decltype(hack_ctor)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game7HackingC1Ev"));
        hack_init   = reinterpret_cast<decltype(hack_init)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game7Hacking4initESt8functionIFiPKvEE"));
        hack_start  = reinterpret_cast<decltype(hack_start)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game7Hacking5startE10game_state"));
        hack_stop   = reinterpret_cast<decltype(hack_stop)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game7Hacking4stopEv"));
        hack_deinit = reinterpret_cast<decltype(hack_deinit)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game7Hacking6deinitEv"));

        laser_ctor   = reinterpret_cast<decltype(laser_ctor)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game10LaserTrackC1Ev"));
        laser_init   = reinterpret_cast<decltype(laser_init)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game10LaserTrack4initESt8functionIFiPKvEE"));
        laser_start  = reinterpret_cast<decltype(laser_start)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game10LaserTrack5startE10game_state"));
        laser_stop   = reinterpret_cast<decltype(laser_stop)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game10LaserTrack4stopEv"));
        laser_deinit = reinterpret_cast<decltype(laser_deinit)>(dlsym(dl_game, "_ZN18algorithm_research13loona_control4game10LaserTrack6deinitEv"));
        return true;
    }

    // Must be called under game_mtx
    bool ensure_fight_ready_locked(const std::string& lib_dir) {
        if (!ensure_game_lib_loaded_locked(lib_dir)) return false;
        if (!fight_ctor || !fight_init || !fight_start || !fight_stop) return false;
        try {
            if (!fight_constructed) {
                fight_ctor(fight_storage);
                fight_constructed = true;
            }
            if (!fight_ready) {
                fight_init(fight_storage, [this](const void* data) -> int {
                    if (stopping.load(std::memory_order_acquire) || !data) return 0;
                    const auto* b = static_cast<const uint8_t*>(data);
                    int32_t st = 0, dist = 0, lw = 0, rw = 0;
                    std::memcpy(&st,   b + 0x00, 4);
                    std::memcpy(&dist, b + 0x08, 4);
                    std::memcpy(&lw,   b + 0x0c, 4);
                    std::memcpy(&rw,   b + 0x10, 4);
                    dispatch_bullfight_cb(st, dist, lw, rw, cb);
                    return 0;
                });
                fight_ready = true;
            }
            return true;
        } catch (const std::exception& e) {
            std::fprintf(stderr, "[perceptiond] FightMer init failed: %s\n", e.what());
            return false;
        } catch (...) {
            std::fprintf(stderr, "[perceptiond] FightMer init failed (unknown exception)\n");
            return false;
        }
    }

    // Must be called under game_mtx
    bool ensure_hack_ready_locked(const std::string& lib_dir) {
        if (!ensure_game_lib_loaded_locked(lib_dir)) return false;
        if (!hack_ctor || !hack_init || !hack_start || !hack_stop) return false;
        try {
            if (!hack_constructed) {
                hack_ctor(hack_storage);
                hack_constructed = true;
            }
            if (!hack_ready) {
                hack_init(hack_storage, [this](const void* data) -> int {
                    if (stopping.load(std::memory_order_acquire) || !data) return 0;
                    const auto* b = static_cast<const uint8_t*>(data);
                    int32_t st = 0, ang = 0;
                    std::memcpy(&st,  b + 0x00, 4);
                    std::memcpy(&ang, b + 0x04, 4);
                    dispatch_hacking_cb(st, ang, cb);
                    return 0;
                });
                hack_ready = true;
            }
            return true;
        } catch (const std::exception& e) {
            std::fprintf(stderr, "[perceptiond] Hacking init failed: %s\n", e.what());
            return false;
        } catch (...) {
            std::fprintf(stderr, "[perceptiond] Hacking init failed (unknown exception)\n");
            return false;
        }
    }

    // Must be called under game_mtx
    bool ensure_laser_ready_locked(const std::string& lib_dir) {
        if (!ensure_game_lib_loaded_locked(lib_dir)) return false;
        if (!laser_ctor || !laser_init || !laser_start || !laser_stop) return false;
        try {
            if (!laser_constructed) {
                laser_ctor(laser_storage);
                laser_constructed = true;
            }
            if (!laser_ready) {
                laser_init(laser_storage, [this](const void* data) -> int {
                    if (stopping.load(std::memory_order_acquire) || !data) return 0;
                    const auto* b = static_cast<const uint8_t*>(data);
                    int32_t st = 0, ang = 0, dist = 0;
                    std::memcpy(&st,   b + 0x00, 4);
                    std::memcpy(&ang,  b + 0x04, 4);
                    std::memcpy(&dist, b + 0x08, 4);
                    bool armed = laser_close_armed.load(std::memory_order_acquire);
                    dispatch_laser_cb(st, ang, dist, armed, cb);
                    laser_close_armed.store(armed, std::memory_order_release);
                    return 0;
                });
                laser_ready = true;
            }
            return true;
        } catch (const std::exception& e) {
            std::fprintf(stderr, "[perceptiond] LaserTrack init failed: %s\n", e.what());
            return false;
        } catch (...) {
            std::fprintf(stderr, "[perceptiond] LaserTrack init failed (unknown exception)\n");
            return false;
        }
    }

    // Must be called under imucrt_mtx
    bool ensure_imucrt_lib_loaded_locked(const std::string& lib_dir) {
        if (dl_imucrt) return true;
        const std::string p = lib_dir + "/libIMUCorrection.so";
        dl_imucrt = dlopen(p.c_str(), RTLD_NOW | RTLD_LOCAL);
        if (!dl_imucrt) {
            std::fprintf(stderr, "[perceptiond] Warning: dlopen(%s) failed: %s\n",
                         p.c_str(), dlerror() ? dlerror() : "unknown");
            return false;
        }
        imucrt_ctor  = reinterpret_cast<decltype(imucrt_ctor)>(dlsym(dl_imucrt, "_ZN6imucrt22IMUCorrectionFromImageC1ER13VisionControl"));
        imucrt_dtor  = reinterpret_cast<decltype(imucrt_dtor)>(dlsym(dl_imucrt, "_ZN6imucrt22IMUCorrectionFromImageD1Ev"));
        imucrt_start = reinterpret_cast<decltype(imucrt_start)>(dlsym(dl_imucrt, "_ZN6imucrt22IMUCorrectionFromImage5StartEv"));
        imucrt_stop  = reinterpret_cast<decltype(imucrt_stop)>(dlsym(dl_imucrt, "_ZN6imucrt22IMUCorrectionFromImage4StopEv"));
        imucrt_set_charge_status = reinterpret_cast<decltype(imucrt_set_charge_status)>(
            dlsym(dl_imucrt, "_ZN6imucrt17set_charge_statusEb"));
        return true;
    }

    // Must be called under imucrt_mtx
    bool ensure_imucrt_constructed_locked(const std::string& lib_dir) {
        if (imucrt_constructed) return true;
        if (imucrt_destroyed || !vc_instance) return false;
        if (!ensure_imucrt_lib_loaded_locked(lib_dir)) return false;
        if (!imucrt_ctor || !imucrt_dtor || !imucrt_start || !imucrt_stop) return false;
        try {
            imucrt_ctor(imucrt_storage, vc_instance);
            imucrt_constructed = true;
            // Bind verified std::function callbacks at exact offsets +0x20 and +0x40 (0xf49d40)
            using ImuReadFn  = std::function<void(int, std::pair<float, float>&)>;
            using ImuWriteFn = std::function<void(int, const std::pair<float, float>&)>;
            auto* r_slot = reinterpret_cast<ImuReadFn*>(imucrt_storage + 0x20);
            auto* w_slot = reinterpret_cast<ImuWriteFn*>(imucrt_storage + 0x40);
            *r_slot = [this](int cmd, std::pair<float, float>& out) {
                if (stopping.load(std::memory_order_acquire)) return;
                dispatch_imu_corr_read(cmd, out.first, out.second, cb);
            };
            *w_slot = [this](int cmd, const std::pair<float, float>& val) {
                if (stopping.load(std::memory_order_acquire)) return;
                dispatch_imu_corr_write(cmd, val.first, val.second, cb);
            };
            return true;
        } catch (const std::exception& e) {
            std::fprintf(stderr, "[perceptiond] IMUCorrectionFromImage ctor failed: %s\n", e.what());
            return false;
        } catch (...) {
            std::fprintf(stderr, "[perceptiond] IMUCorrectionFromImage ctor failed (unknown exception)\n");
            return false;
        }
    }
};

RealPerceptionBackend::RealPerceptionBackend(RealPerceptionConfig cfg)
    : cfg_(std::move(cfg)), impl_(new Impl()) {}

RealPerceptionBackend::~RealPerceptionBackend() {
    stop();
}

bool RealPerceptionBackend::start(PerceptionBridgeCallbacks cb) {
    std::lock_guard<std::mutex> op_lk(impl_->alg_op_mtx);
    stop_locked();
    impl_->stopping.store(false, std::memory_order_release);
    impl_->cb = std::move(cb);
    impl_->rec_yaw_117.store(false, std::memory_order_release);
    impl_->rec_yaw_118.store(false, std::memory_order_release);
    impl_->yaw_117.store(0, std::memory_order_release);
    impl_->yaw_118.store(0, std::memory_order_release);
    impl_->laser_close_armed.store(false, std::memory_order_release);

    // Absolutize paths BEFORE chdir(mii_root) so relative CLI paths never break dlopen/vc_get_instance!
    cfg_.vendor_lib_dir = make_abs_path(cfg_.vendor_lib_dir);
    cfg_.workflow_json  = make_abs_path(cfg_.workflow_json);

    std::string wdetail;
    if (!check_workflow_display_disabled(cfg_.workflow_json, wdetail)) {
        std::fprintf(stderr, "[perceptiond] %s\n", wdetail.c_str());
        return false;
    }

    // CRITICAL ground-truth requirement (verified in libalgorithm_fastdds.so, libvivideyes.so,
    // libvision_control.so, and /usr/sbin/init.sh:77): ALL three vendor .so libs open relative paths
    // under "solution_configs/..."! Derive MII root from workflow_json and chdir() BEFORE init!
    {
        std::string mii_root = detect_mii_app_dir();
        const std::string suffix = "/solution_configs/workflow.json";
        if (cfg_.workflow_json.size() > suffix.size() &&
            cfg_.workflow_json.compare(cfg_.workflow_json.size() - suffix.size(), suffix.size(), suffix) == 0) {
            mii_root = cfg_.workflow_json.substr(0, cfg_.workflow_json.size() - suffix.size());
        }
        if (::chdir(mii_root.c_str()) != 0) {
            std::fprintf(stderr, "[perceptiond] FATAL: chdir(%s) failed (%s) — vendor relative paths require MII root\n",
                         mii_root.c_str(), std::strerror(errno));
            return false;
        }
        // Ensure vendor spdlog directories exist on fresh/wiped /userdata
        ensure_dir_best_effort("/userdata/MII");
        ensure_dir_best_effort("/userdata/MII/log");
        ensure_dir_best_effort("/userdata/MII/log/algorithm");
    }

    // 0. Ensure FastDDS SHM domain singleton is initialized before Vision/Nav/VividEyes (supports --no-nav)
    {
        std::string p = cfg_.vendor_lib_dir + "/libalgorithm_fastdds.so";
        if (!impl_->dl_fastdds) {
            impl_->dl_fastdds = dlopen(p.c_str(), RTLD_NOW | RTLD_LOCAL);
            if (!impl_->dl_fastdds) {
                std::fprintf(stderr, "[perceptiond] Warning: dlopen(%s) failed: %s\n",
                             p.c_str(), dlerror() ? dlerror() : "unknown");
            }
        }
        if (impl_->dl_fastdds) {
            impl_->domain_get_instance = reinterpret_cast<decltype(impl_->domain_get_instance)>(
                dlsym(impl_->dl_fastdds, "_ZN18algorithm_research5loona7fastdds11KYDomainSHM12get_instanceEv"));
            impl_->domain_init = reinterpret_cast<decltype(impl_->domain_init)>(
                dlsym(impl_->dl_fastdds, "_ZN18algorithm_research5loona7fastdds11KYDomainSHM4initEv"));
            if (impl_->domain_get_instance && impl_->domain_init) {
                if (void* dom = impl_->domain_get_instance()) {
                    impl_->domain_init(dom);
                }
            }
        }
    }

    // 1. Load libvision_control.so FIRST with RTLD_NOW | RTLD_GLOBAL (matches stock 1.2.82.MII_app
    //    DT_NEEDED order: libsmartplugin.so Json::Value(by-val) + libzmq.so.5 + VisionControl::*
    //    take precedence for VisionControl & libIMUCorrection.so before libjsoncpp.so.25 is exposed!)
    if (cfg_.enable_vision) {
        // Exact match to settings::poweron_camera @ 0xfd7f30: clear gpio51=0 & stop_check_instart=1
        // before VisionControl::get_instance/CameraON (vital if taking over from MII_app SLEEP!)
        impl_->camera_hw_off = false;
        impl_->camera_sleeping.store(false, std::memory_order_release);
        impl_->suspended = false;
        poweron_camera_sysfs();
        std::string p = cfg_.vendor_lib_dir + "/libvision_control.so";
        if (!impl_->dl_vision) {
            int vc_flags = RTLD_NOW | RTLD_GLOBAL;
#ifdef RTLD_DEEPBIND
            vc_flags |= RTLD_DEEPBIND;
#endif
            impl_->dl_vision = dlopen(p.c_str(), vc_flags);
            if (!impl_->dl_vision) {
                std::fprintf(stderr, "[perceptiond] Warning: dlopen(%s) failed: %s\n",
                             p.c_str(), dlerror() ? dlerror() : "unknown");
            }
        }
        if (impl_->dl_vision) {
            impl_->vc_get_instance = reinterpret_cast<decltype(impl_->vc_get_instance)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl12get_instanceERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE"));
            impl_->vc_camera_on = reinterpret_cast<decltype(impl_->vc_camera_on)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl8CameraONEv"));
            impl_->vc_camera_off = reinterpret_cast<decltype(impl_->vc_camera_off)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl9CameraOFFEv"));
            impl_->vc_init = reinterpret_cast<decltype(impl_->vc_init)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl4initERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEESt8functionIFiPKvEE"));
            impl_->vc_start = reinterpret_cast<decltype(impl_->vc_start)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl5startERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE"));
            impl_->vc_stop = reinterpret_cast<decltype(impl_->vc_stop)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl4stopERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE"));
            impl_->vc_deinit = reinterpret_cast<decltype(impl_->vc_deinit)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl6deinitERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE"));
            impl_->vc_set_param = reinterpret_cast<decltype(impl_->vc_set_param)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl9set_paramERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEE"));
            impl_->vc_exit = reinterpret_cast<decltype(impl_->vc_exit)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl4exitEv"));
            impl_->vc_register_face = reinterpret_cast<decltype(impl_->vc_register_face)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl13register_faceERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEEi"));
            impl_->vc_get_facedb_size = reinterpret_cast<decltype(impl_->vc_get_facedb_size)>(
                dlsym(impl_->dl_vision, "_ZN13VisionControl15get_facedb_sizeEv"));
            if (impl_->vc_get_instance) {
                std::lock_guard<std::mutex> vlk(impl_->vc_mtx);
                // VisionControl::get_instance() is a process-wide Meyer's singleton; call idempotent
                // CameraON() explicitly so a restart after CameraOFF() re-enables VioPlugin cleanly!
                impl_->vc_instance = impl_->vc_get_instance(cfg_.workflow_json);
                if (!impl_->vc_instance) {
                    LOONA_LOGE("perc.vision", "VisionControl::get_instance(%s) returned nullptr",
                               cfg_.workflow_json.c_str());
                } else if (impl_->vc_camera_on) {
                    const int cam_rc = impl_->vc_camera_on(impl_->vc_instance);
                    if (cam_rc != 0) {
                        LOONA_LOGW("perc.vision", "VisionControl::CameraON() returned rc=%d", cam_rc);
                    } else {
                        LOONA_LOGI("perc.vision", "VisionControl CameraON ready (%s)", cfg_.workflow_json.c_str());
                    }
                }
            }
        }
    }

    // 1b. Preload libjsoncpp.so.25 with RTLD_NOW | RTLD_GLOBAL AFTER libvision_control.so!
    //     Live silicon proved libNavigation_algorithm.so calls Json::Value::operator=(const Value&)
    //     (_ZN4Json5ValueaSERKS0_) without listing libjsoncpp.so.25 in its own DT_NEEDED!
    if (!impl_->dl_jsoncpp) {
        std::string jp = cfg_.vendor_lib_dir + "/libjsoncpp.so.25";
        impl_->dl_jsoncpp = dlopen(jp.c_str(), RTLD_NOW | RTLD_GLOBAL);
        if (!impl_->dl_jsoncpp) {
            std::fprintf(stderr, "[perceptiond] Warning: dlopen(%s) failed: %s\n",
                         jp.c_str(), dlerror() ? dlerror() : "unknown");
        }
    }

    // 2. Load libNavigation_algorithm.so and bind exact read_cb (+0x00) and write_cb (+0x20)
    if (cfg_.enable_navigation) {
        std::string p = cfg_.vendor_lib_dir + "/libNavigation_algorithm.so";
        if (!impl_->dl_nav) {
            impl_->dl_nav = dlopen(p.c_str(), RTLD_NOW | RTLD_LOCAL);
            if (!impl_->dl_nav) {
                std::fprintf(stderr, "[perceptiond] Warning: dlopen(%s) failed: %s\n",
                             p.c_str(), dlerror() ? dlerror() : "unknown");
            }
        }
        if (impl_->dl_nav) {
            impl_->nav_ctor = reinterpret_cast<decltype(impl_->nav_ctor)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_managerC1Ev"));
            impl_->nav_dtor = reinterpret_cast<decltype(impl_->nav_dtor)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_managerD1Ev"));
            impl_->nav_init = reinterpret_cast<decltype(impl_->nav_init)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager4initEv"));
            impl_->nav_deinit = reinterpret_cast<decltype(impl_->nav_deinit)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager6deinitEv"));
            impl_->nav_start_perc = reinterpret_cast<decltype(impl_->nav_start_perc)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager16start_perceptionE14DETECTION_TYPE"));
            impl_->nav_stop_perc = reinterpret_cast<decltype(impl_->nav_stop_perc)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager15stop_perceptionE14DETECTION_TYPE"));
            impl_->nav_start_det = reinterpret_cast<decltype(impl_->nav_start_det)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager15start_detectionE14DETECTION_TYPE"));
            impl_->nav_stop_det = reinterpret_cast<decltype(impl_->nav_stop_det)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager14stop_detectionE14DETECTION_TYPE"));
            impl_->nav_start_pat = reinterpret_cast<decltype(impl_->nav_start_pat)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager13start_patternE16EXPLORATION_TYPE20EXPLORATION_VEL_TYPE"));
            impl_->nav_stop_pat = reinterpret_cast<decltype(impl_->nav_stop_pat)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager12stop_patternE16EXPLORATION_TYPE"));
            impl_->nav_start_exp = reinterpret_cast<decltype(impl_->nav_start_exp)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager17start_explorationE16EXPLORATION_TYPE20EXPLORATION_VEL_TYPERNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEERKSt6vectorIhSaIhEE"));
            impl_->nav_stop_exp = reinterpret_cast<decltype(impl_->nav_stop_exp)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager16stop_explorationE16EXPLORATION_TYPE"));
            impl_->nav_run_fn = reinterpret_cast<decltype(impl_->nav_run_fn)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager12run_functionE13FUNCTION_TYPERSt6vectorIhSaIhEE"));
            impl_->nav_feat = reinterpret_cast<decltype(impl_->nav_feat)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager22get_frame_feature_dataEPKv"));
            impl_->nav_sleep_tof = reinterpret_cast<decltype(impl_->nav_sleep_tof)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager16sleep_tof_sensorEv"));
            impl_->nav_wake_tof = reinterpret_cast<decltype(impl_->nav_wake_tof)>(
                dlsym(impl_->dl_nav, "_ZN9navi_algo17navi_algo_manager17wakeUp_tof_sensorEv"));
            impl_->tof_get_is_ready = reinterpret_cast<decltype(impl_->tof_get_is_ready)>(
                dlsym(impl_->dl_nav, "_ZN3Tof10GetIsReadyEv"));
            impl_->tof_sleeping.store(false, std::memory_order_release);

            if (impl_->nav_ctor && impl_->nav_init) {
                impl_->nav_ctor(impl_->nav_storage);
                impl_->nav_constructed = true;
                // Bind verified std::function callbacks at exact base offsets +0x00 and +0x20!
                using ReadFn  = std::function<bool(int, std::vector<uint8_t>&)>;
                using WriteFn = std::function<bool(int, const std::vector<uint8_t>&)>;
                auto* read_slot  = reinterpret_cast<ReadFn*>(impl_->nav_storage + 0x00);
                auto* write_slot = reinterpret_cast<WriteFn*>(impl_->nav_storage + 0x20);
                *read_slot = [this](int rcmd, std::vector<uint8_t>& out) -> bool {
                    try {
                        if (impl_->stopping.load(std::memory_order_acquire)) return false;
                        return impl_->cb.on_mcu_read ? impl_->cb.on_mcu_read(rcmd, out) : false;
                    } catch (...) {
                        return false;
                    }
                };
                *write_slot = [this](int wcmd, const std::vector<uint8_t>& data) -> bool {
                    try {
                        if (impl_->stopping.load(std::memory_order_acquire)) return false;
                        if (is_nav_sync_motor_cmd(wcmd)) {
                            return impl_->cb.on_mcu_write ? impl_->cb.on_mcu_write(wcmd, data) : false;
                        }
                        std::vector<SensorEvent> evs;
                        int action_toggle = 0;
                        bool has_yaw = false;
                        int16_t yaw_deg = 0;
                        map_nav_write_to_events(wcmd, data, evs, &action_toggle, &has_yaw, &yaw_deg);
                        if (action_toggle != 0) {
                            const std::string j = (action_toggle > 0)
                                ? "{\"vision_ctrl\":{\"type\":\"action\",\"on\":true}}"
                                : "{\"vision_ctrl\":{\"type\":\"action\",\"on\":false}}";
                            impl_->set_vc_param_safe(j);
                        }
                        if (has_yaw) {
                            // Exact NavigationWrite::write_entry @ 0xfa7724: store into active recorder slot(s)
                            if (impl_->rec_yaw_117.load(std::memory_order_acquire)) {
                                impl_->yaw_117.store(yaw_deg, std::memory_order_release);
                            }
                            if (impl_->rec_yaw_118.load(std::memory_order_acquire)) {
                                impl_->yaw_118.store(yaw_deg, std::memory_order_release);
                            }
                        }
                        if (impl_->cb.on_event) {
                            for (const auto& e : evs) impl_->cb.on_event(e);
                        }
                        return true;
                    } catch (...) {
                        return false;
                    }
                };
                const int nav_rc = impl_->nav_init(impl_->nav_storage);
                if (nav_rc != 0) {
                    LOONA_LOGW("perc.nav", "navi_algo_manager::init returned %d (navigation disabled)", nav_rc);
                    impl_->nav_ready = false;
                } else {
                    LOONA_LOGI("perc.nav", "navi_algo_manager::init ready");
                    impl_->nav_ready = true;
                }
            }
        }
    }

    // 3. Load libvivideyes.so (zero-LVGL direct 320x240 NV12 -> hald HB_VOT!)
    //    MUST use RTLD_DEEPBIND so its DT_NEEDED libjsoncpp.so.25 (1.9.5) is NEVER shadowed by
    //    libsmartplugin.so's jsoncpp 1.8.x (verified live: 20.0 FPS 115,200 B NV12 frames!)
    if (cfg_.enable_vivideyes) {
        std::string p = cfg_.vendor_lib_dir + "/libvivideyes.so";
        if (!impl_->dl_vivid) {
            int v_flags = RTLD_NOW | RTLD_LOCAL;
#ifdef RTLD_DEEPBIND
            v_flags |= RTLD_DEEPBIND;
#endif
            impl_->dl_vivid = dlopen(p.c_str(), v_flags);
            if (!impl_->dl_vivid) {
                std::fprintf(stderr, "[perceptiond] Warning: dlopen(%s) failed: %s\n",
                             p.c_str(), dlerror() ? dlerror() : "unknown");
            }
        }
        if (impl_->dl_vivid) {
            impl_->vivid_ctor = reinterpret_cast<decltype(impl_->vivid_ctor)>(
                dlsym(impl_->dl_vivid, "_ZN18Algorithm_research13Algorithm_lib5Loona9VividEyesC1Ev"));
            impl_->vivid_init = reinterpret_cast<decltype(impl_->vivid_init)>(
                dlsym(impl_->dl_vivid, "_ZN18Algorithm_research13Algorithm_lib5Loona9VividEyes4initESt8functionIFvSt10shared_ptrISt6vectorIhSaIhEEEEE"));
            impl_->vivid_stop = reinterpret_cast<decltype(impl_->vivid_stop)>(
                dlsym(impl_->dl_vivid, "_ZN18Algorithm_research13Algorithm_lib5Loona9VividEyes4stopEv"));
            impl_->vivid_exit = reinterpret_cast<decltype(impl_->vivid_exit)>(
                dlsym(impl_->dl_vivid, "_ZN18Algorithm_research13Algorithm_lib5Loona9VividEyes4exitEv"));
            if (impl_->vivid_ctor) {
                impl_->vivid_ctor(impl_->vivid_storage);
                impl_->vivid_constructed = true;
            }
        }
    }

    // 3b & 3c. libloona_game.so (305..311) & libIMUCorrection.so (422) are loaded & constructed
    // lazily on first demand inside try/catch (avoids spdlog/ZMQ singleton hazards on unused runs).

    // 4. Initialize KYSubscriber (SHM-only domain 0 -> zero network sockets)
    if (impl_->dl_fastdds) {
        impl_->sub_ctor = reinterpret_cast<decltype(impl_->sub_ctor)>(
            dlsym(impl_->dl_fastdds, "_ZN18algorithm_research5loona7fastdds12KYSubscriberC1Ev"));
        impl_->sub_init = reinterpret_cast<decltype(impl_->sub_init)>(
            dlsym(impl_->dl_fastdds, "_ZN18algorithm_research5loona7fastdds12KYSubscriber4initERSt6vectorINSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEESaIS9_EE"));
        impl_->sub_getresult = reinterpret_cast<decltype(impl_->sub_getresult)>(
            dlsym(impl_->dl_fastdds, "_ZN18algorithm_research5loona7fastdds12KYSubscriber9getresultERKNSt7__cxx1112basic_stringIcSt11char_traitsIcESaIcEEEb"));
        impl_->sub_destroy = reinterpret_cast<decltype(impl_->sub_destroy)>(
            dlsym(impl_->dl_fastdds, "_ZN18algorithm_research5loona7fastdds12KYSubscriber7destroyEv"));
        impl_->sub_base_dtor = reinterpret_cast<decltype(impl_->sub_base_dtor)>(
            dlsym(impl_->dl_fastdds, "_ZN18algorithm_research5loona7fastdds11KYDomainSHMD2Ev"));
        if (impl_->sub_ctor && impl_->sub_init && impl_->sub_getresult) {
            impl_->sub_ctor(impl_->sub_storage);
            impl_->sub_constructed = true;
            std::vector<std::string> topics = {"facerec", "persondet", "objdet", "charge"};
            impl_->sub_init(impl_->sub_storage, topics);
            impl_->sub_ready = true;
            impl_->fastdds_poll_run.store(true, std::memory_order_release);
            impl_->fastdds_poll_thr = std::thread([this]() {
                try {
                std::vector<SensorEvent> evs;
                while (impl_->fastdds_poll_run.load(std::memory_order_acquire)) {
                    // Gate polling on active vision solutions (0% idle CPU when no vision alg runs!)
                    bool want_face = false;
                    bool want_person = false;
                    bool want_obj = false;
                    bool want_charge = false;
                    {
                        std::unique_lock<std::mutex> lk(impl_->mtx);
                        auto has_any = [&]() {
                            want_face   = impl_->vision_refcount.count("facerec") > 0;
                            want_person = impl_->vision_refcount.count("persondet") > 0;
                            want_obj    = impl_->vision_refcount.count("objdet") > 0;
                            want_charge = impl_->vision_refcount.count("charge") > 0;
                            return want_face || want_person || want_obj || want_charge;
                        };
                        impl_->fastdds_cv.wait(lk, [&]() {
                            return !impl_->fastdds_poll_run.load(std::memory_order_acquire) || has_any();
                        });
                        if (!impl_->fastdds_poll_run.load(std::memory_order_acquire)) break;
                    }

                    evs.clear();
                    if (want_face) {
                        auto f_bytes = impl_->sub_getresult(impl_->sub_storage, "facerec", false);
                        if (f_bytes && !f_bytes->empty()) {
                            std::string fjson(f_bytes->begin(), f_bytes->end());
                            std::vector<SensorEvent> fevs;
                            std::vector<int32_t> extra_uids;
                            // Pass -1 so per-UID cfg_.face_roles takes priority over default_face_role!
                            parse_facerec_json(fjson, -1, fevs, &extra_uids);
                            bool has_role = false;
                            int32_t matched_uid = -1;
                            for (const auto& fe : fevs) {
                                if (fe.code >= 32005 && fe.code <= 36005) has_role = true;
                                if (fe.code == 30005 && fe.param.size() == 4) {
                                    matched_uid = static_cast<int32_t>(read_le32(fe.param.data()));
                                }
                            }
                            if (!has_role && matched_uid >= 0) {
                                int role = -1;
                                std::lock_guard<std::mutex> rlk(impl_->mtx); // faces are edited from another thread
                                auto rit = cfg_.face_roles.find(matched_uid);
                                if (rit != cfg_.face_roles.end() && rit->second >= 0 && rit->second <= 4) {
                                    role = rit->second;
                                } else if (cfg_.default_face_role >= 0 && cfg_.default_face_role <= 4) {
                                    role = cfg_.default_face_role;
                                }
                                if (role >= 0) {
                                    SensorEvent re;
                                    re.is_inner = false;
                                    re.code = 32005 + role * 1000;
                                    fevs.push_back(std::move(re));
                                }
                            }
                            // Emit 30005 for every additional known person present in the same frame
                            // BEFORE the primary (closest/largest) person + role transition event.
                            for (int32_t euid : extra_uids) {
                                SensorEvent sev;
                                sev.is_inner = false;
                                sev.code = 30005;
                                const uint32_t u = static_cast<uint32_t>(euid);
                                sev.param = {
                                    static_cast<uint8_t>(u & 0xFF),
                                    static_cast<uint8_t>((u >> 8) & 0xFF),
                                    static_cast<uint8_t>((u >> 16) & 0xFF),
                                    static_cast<uint8_t>((u >> 24) & 0xFF),
                                };
                                evs.push_back(std::move(sev));
                            }
                            evs.insert(evs.end(), fevs.begin(), fevs.end());
                        }
                    }
                    if (want_person) {
                        auto p_bytes = impl_->sub_getresult(impl_->sub_storage, "persondet", false);
                        if (p_bytes && !p_bytes->empty()) {
                            parse_persondet_json(std::string(p_bytes->begin(), p_bytes->end()), evs);
                        }
                    }
                    if (want_obj) {
                        auto o_bytes = impl_->sub_getresult(impl_->sub_storage, "objdet", false);
                        if (o_bytes && !o_bytes->empty()) {
                            std::string ojson(o_bytes->begin(), o_bytes->end());
                            std::lock_guard<std::mutex> lk(impl_->mtx);
                            if (impl_->vision_refcount.count("objdet") > 0) {
                                parse_objdet_json(ojson, evs, &impl_->prev_ball_stuck);
                            }
                        }
                    }
                    if (want_charge) {
                        auto c_bytes = impl_->sub_getresult(impl_->sub_storage, "charge", false);
                        if (c_bytes && !c_bytes->empty()) {
                            std::string cjson(c_bytes->begin(), c_bytes->end());
                            double rel_x = 0.0;
                            double rel_y = 0.0;
                            const bool ok_dock = parse_charge_json(cjson, rel_x, rel_y);
                            const int64_t now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
                                std::chrono::system_clock::now().time_since_epoch()).count();
                            std::lock_guard<std::mutex> tlk(impl_->tof_cache_mtx);
                            if (ok_dock) {
                                impl_->dock_visible = true;
                                impl_->dock_rel_x = rel_x;
                                impl_->dock_rel_y = rel_y;
                                impl_->dock_ts_ms = now_ms;
                            } else {
                                impl_->dock_visible = false;
                            }
                        }
                    }
                    if (!evs.empty() && !impl_->stopping.load(std::memory_order_acquire) && impl_->cb.on_event) {
                        for (const auto& e : evs) {
                            try { impl_->cb.on_event(e); } catch (...) {}
                        }
                    }
                    std::unique_lock<std::mutex> lk(impl_->mtx);
                    impl_->fastdds_cv.wait_for(lk, std::chrono::milliseconds(15), [&]() {
                        return !impl_->fastdds_poll_run.load(std::memory_order_acquire);
                    });
                }
                } catch (const std::exception& e) {
                    LOONA_LOGE("perc.fastdds", "fastdds_poll_thr exception: %s", e.what());
                } catch (...) {
                    LOONA_LOGE("perc.fastdds", "fastdds_poll_thr unknown exception");
                }
            });
        }
    }

    impl_->timer_sched.start([this](const SensorEvent& ev) {
        if (!impl_->stopping.load(std::memory_order_acquire) && impl_->cb.on_event) {
            impl_->cb.on_event(ev);
        }
    });
    impl_->running.store(true, std::memory_order_release);
    return true;
}

void RealPerceptionBackend::stop() {
    std::lock_guard<std::mutex> op_lk(impl_->alg_op_mtx);
    stop_locked();
}

void RealPerceptionBackend::stop_locked() {
    // Strict reverse-dependency teardown (eliminates UAF between nav threads, VC, and FastDDS SHM!):
    //   1. Signal stopping so all vendor callbacks immediately become no-ops
    //   2. Join timer & FastDDS poll threads
    //   3. Stop active algorithms & stop "superfeat" BEFORE destroying navi_algo_manager
    //   4. Deinit & destroy navi_algo_manager (stops all vendor nav worker threads)
    //   5. Stop & destroy IMUCorrection, games, VividEyes
    //   6. Stop/deinit remaining VisionControl solutions -> exit -> CameraOFF (matches ~VisionControlImp!)
    //   7. Destroy KYSubscriber & KYDomainSHM LAST
    impl_->stopping.store(true, std::memory_order_release);
    impl_->running.store(false, std::memory_order_release);

    impl_->stop_camera_stream_locked();
    impl_->stop_h264_stream_locked();
    impl_->timer_sched.stop();
    {
        std::lock_guard<std::mutex> lk(impl_->mtx);
        impl_->fastdds_poll_run.store(false, std::memory_order_release);
    }
    impl_->fastdds_cv.notify_all();
    if (impl_->fastdds_poll_thr.joinable()) impl_->fastdds_poll_thr.join();

    auto cur = active_algs();
    sort_algs_stop_order(cur);
    for (uint32_t id : cur) {
        stop_alg_locked(id);
    }
    impl_->rec_yaw_117.store(false, std::memory_order_release);
    impl_->rec_yaw_118.store(false, std::memory_order_release);
    impl_->yaw_117.store(0, std::memory_order_release);
    impl_->yaw_118.store(0, std::memory_order_release);
    impl_->laser_close_armed.store(false, std::memory_order_release);

    // Ensure superfeat solution itself is stopped & deinited BEFORE nav_deinit/nav_dtor
    {
        bool had_sf_run = false;
        bool had_sf_init = false;
        {
            std::lock_guard<std::mutex> lk(impl_->mtx);
            had_sf_run = (impl_->vision_refcount.erase("superfeat") > 0);
            had_sf_init = (impl_->initialized_solutions.erase("superfeat") > 0);
        }
        if (had_sf_run || had_sf_init) {
            std::lock_guard<std::mutex> vlk(impl_->vc_mtx);
            if (impl_->vc_instance) {
                if (had_sf_run && impl_->vc_stop) impl_->vc_stop(impl_->vc_instance, "superfeat");
                if (had_sf_init && impl_->vc_deinit) impl_->vc_deinit(impl_->vc_instance, "superfeat");
            }
        }
    }

    // 4. Destroy navi_algo_manager BEFORE VisionControl / KYSubscriber!
    if (impl_->nav_ready && impl_->tof_sleeping.exchange(false, std::memory_order_acq_rel) &&
        impl_->nav_wake_tof) {
        try { impl_->nav_wake_tof(impl_->nav_storage); } catch (...) {}
    }
    if (impl_->nav_ready && impl_->nav_deinit) {
        impl_->nav_deinit(impl_->nav_storage);
    }
    impl_->nav_ready = false;
    if (impl_->nav_constructed) {
        if (impl_->nav_dtor) impl_->nav_dtor(impl_->nav_storage);
        impl_->nav_constructed = false;
    }

    // 5. Stop & deinit libIMUCorrection, libloona_game, & VividEyes BEFORE VisionControl / FastDDS
    {
        std::lock_guard<std::mutex> ilk(impl_->imucrt_mtx);
        if (impl_->imucrt_constructed) {
            if (impl_->imucrt_active && impl_->imucrt_stop) {
                impl_->imucrt_active = false;
                try { impl_->imucrt_stop(impl_->imucrt_storage); } catch (...) {}
            }
            using ImuReadFn  = std::function<void(int, std::pair<float, float>&)>;
            using ImuWriteFn = std::function<void(int, const std::pair<float, float>&)>;
            *reinterpret_cast<ImuReadFn*>(impl_->imucrt_storage + 0x20) = nullptr;
            *reinterpret_cast<ImuWriteFn*>(impl_->imucrt_storage + 0x40) = nullptr;
            if (impl_->imucrt_dtor) {
                try { impl_->imucrt_dtor(impl_->imucrt_storage); } catch (...) {}
            }
            impl_->imucrt_constructed = false;
            impl_->imucrt_destroyed = true; // never reconstruct after global ZMQ socket closed
        }
    }
    {
        std::lock_guard<std::mutex> glk(impl_->game_mtx);
        // Stop & deinit active games, keeping spdlog-owning PIMPL singletons constructed once per process
        if (impl_->fight_active_alg != 0 && impl_->fight_stop) {
            try { impl_->fight_stop(impl_->fight_storage); } catch (...) {}
            impl_->fight_active_alg = 0;
        }
        if (impl_->fight_ready && impl_->fight_deinit) {
            try { impl_->fight_deinit(impl_->fight_storage); } catch (...) {}
            impl_->fight_ready = false;
        }
        if (impl_->hack_active_alg != 0 && impl_->hack_stop) {
            try { impl_->hack_stop(impl_->hack_storage); } catch (...) {}
            impl_->hack_active_alg = 0;
        }
        if (impl_->hack_ready && impl_->hack_deinit) {
            try { impl_->hack_deinit(impl_->hack_storage); } catch (...) {}
            impl_->hack_ready = false;
        }
        if (impl_->laser_active_alg != 0 && impl_->laser_stop) {
            try { impl_->laser_stop(impl_->laser_storage); } catch (...) {}
            impl_->laser_active_alg = 0;
        }
        impl_->laser_close_armed.store(false, std::memory_order_release);
        if (impl_->laser_ready && impl_->laser_deinit) {
            try { impl_->laser_deinit(impl_->laser_storage); } catch (...) {}
            impl_->laser_ready = false;
        }
    }
    if (impl_->vivid_constructed) {
        if (impl_->vivid_stop) impl_->vivid_stop(impl_->vivid_storage);
        if (impl_->vivid_exit) impl_->vivid_exit(impl_->vivid_storage);
        auto* vivid_sp = reinterpret_cast<std::shared_ptr<void>*>(impl_->vivid_storage);
        vivid_sp->reset();
        impl_->vivid_constructed = false;
    }

    // 6. Stop any active solutions & deinit ALL initialized VisionControl solutions -> CameraOFF -> exit
    {
        std::vector<std::string> still_running;
        std::vector<std::string> all_inited;
        {
            std::lock_guard<std::mutex> lk(impl_->mtx);
            for (const auto& kv : impl_->vision_refcount) still_running.push_back(kv.first);
            for (const auto& s : impl_->initialized_solutions) all_inited.push_back(s);
            impl_->vision_refcount.clear();
            impl_->initialized_solutions.clear();
            impl_->prev_ball_stuck = false;
        }
        std::lock_guard<std::mutex> vlk(impl_->vc_mtx);
        if (impl_->vc_instance) {
            for (const auto& sol : still_running) {
                if (impl_->vc_stop) impl_->vc_stop(impl_->vc_instance, sol);
            }
            for (const auto& sol : all_inited) {
                if (impl_->vc_deinit) impl_->vc_deinit(impl_->vc_instance, sol);
            }
            // Exact ~VisionControlImp() order (0x104e48): exit_all() FIRST, camera_off() SECOND!
            if (impl_->vc_exit) impl_->vc_exit(impl_->vc_instance);
            if (!impl_->camera_hw_off && impl_->vc_camera_off) {
                impl_->vc_camera_off(impl_->vc_instance);
                impl_->camera_hw_off = true;
            }
            impl_->vc_instance = nullptr;
        }
    }

    // 7. Destroy FastDDS KYSubscriber & KYDomainSHM LAST
    if (impl_->sub_ready && impl_->sub_destroy) {
        impl_->sub_destroy(impl_->sub_storage);
        impl_->sub_ready = false;
    }
    if (impl_->sub_constructed) {
        auto* sub_sp = reinterpret_cast<std::shared_ptr<void>*>(impl_->sub_storage + 0x10);
        sub_sp->reset();
        if (impl_->sub_base_dtor) {
            impl_->sub_base_dtor(impl_->sub_storage);
        }
        impl_->sub_constructed = false;
    }
}

bool RealPerceptionBackend::start_alg(uint32_t alg_id) {
    std::lock_guard<std::mutex> op_lk(impl_->alg_op_mtx);
    if (!impl_->running.load(std::memory_order_acquire)) return false;
    const AlgDescriptor* d = find_alg_descriptor(alg_id);
    if (!d) return false;
    // Safety belt: if a camera-dependent algorithm is started while camera is in power-save,
    // automatically power the camera/ISP back on first so vendor solutions never see a dead pipeline.
    const bool needs_camera =
        (d->category == AlgCategory::Vision) ||
        (d->category == AlgCategory::Game) ||
        (d->category == AlgCategory::VisualCalib) ||
        (d->category == AlgCategory::CameraFps) ||
        (d->category == AlgCategory::NavExploration && d->param_str && d->param_str[0] != '\0');
    if (needs_camera && impl_->camera_hw_off && !impl_->suspended) {
        impl_->camera_sleeping.store(false, std::memory_order_release);
        power_up_camera_locked();
        LOONA_LOGI("perc.power", "Camera/ISP auto-woken for alg %u", alg_id);
    }
    {
        std::lock_guard<std::mutex> lk(impl_->mtx);
        if (!impl_->running.load(std::memory_order_acquire)) return false;
        if (!impl_->active.insert(alg_id).second) return true;
    }

    // Run vendor/IPC/system operations OUTSIDE impl_->mtx to prevent lock-order/join deadlocks!
    if (d->category == AlgCategory::Vision) {
        // Exact match to AlgGestureRecognition @ 16942: start_action BEFORE VisionReadPerson::start
        if (d->toggle_action) {
            impl_->set_vc_param_safe("{\"vision_ctrl\":{\"type\":\"action\",\"on\":true}}");
        }
        if (d->toggle_foot) {
            impl_->set_vc_param_safe("{\"vision_ctrl\":{\"type\":\"foot\",\"on\":true}}");
        }
        impl_->acquire_vision_solution(d->param_str ? std::string(d->param_str) : std::string());
    } else if (d->category == AlgCategory::VividEyes && impl_->vivid_constructed && impl_->vivid_init) {
        impl_->vivid_init(impl_->vivid_storage, [this](std::shared_ptr<std::vector<uint8_t>> nv12) {
            try {
                if (impl_->stopping.load(std::memory_order_acquire)) return;
                if (nv12 && nv12->size() >= 320U * 240U * 3U / 2U && impl_->cb.on_vivideyes_frame) {
                    impl_->cb.on_vivideyes_frame(nv12->data());
                }
            } catch (...) {}
        });
    } else if (d->category == AlgCategory::NavDetection && impl_->nav_ready) {
        // Exact match to AlgRecordBallYaw (117) / AlgRecordBallYawBig (118) @ alg_nodes.clean.c:314,21552
        if (alg_id == 117) {
            impl_->yaw_117.store(0, std::memory_order_release);
            impl_->yaw_118.store(0, std::memory_order_release);
            impl_->rec_yaw_117.store(true, std::memory_order_release);
        } else if (alg_id == 118) {
            impl_->rec_yaw_118.store(true, std::memory_order_release);
        }
        if (impl_->nav_start_perc) impl_->nav_start_perc(impl_->nav_storage, d->sub_type);
        if (impl_->nav_start_det)  impl_->nav_start_det(impl_->nav_storage, d->sub_type);
    } else if (d->category == AlgCategory::NavExploration && impl_->nav_ready) {
        if (d->param_str && d->param_str[0] != '\0') {
            impl_->acquire_vision_solution(d->param_str);
        }
        // Exact match to AlgInteraction (405) @ 1894: stop_foot() BEFORE MCU 0x47 & start_exploration!
        if (d->invert_foot_toggle) {
            impl_->set_vc_param_safe("{\"vision_ctrl\":{\"type\":\"foot\",\"on\":false}}");
        }
        if (d->toggle_follow_0x47 && impl_->cb.on_mcu_write) {
            impl_->cb.on_mcu_write(0x1047, {1});
        }
        if (d->toggle_odom_0x48 && impl_->cb.on_mcu_write) {
            impl_->cb.on_mcu_write(0x1048, {1});
        }
        if (d->needs_pattern && impl_->nav_start_pat) {
            impl_->nav_start_pat(impl_->nav_storage, d->sub_type, 2);
        }
        if (impl_->nav_start_exp) {
            std::string uuid;
            std::vector<uint8_t> exp_param;
            if (alg_id == 424) {
                // Exact AlgFollowYaw @ alg_nodes.clean.c:21998: sum yaw_117 + yaw_118, reset both to 0,
                // wrap into [-180, +180] and pass 2B LE int16_t
                const int a1 = impl_->yaw_117.exchange(0, std::memory_order_acq_rel);
                const int a2 = impl_->yaw_118.exchange(0, std::memory_order_acq_rel);
                int sum = (a1 + a2) % 360;
                if (sum > 180) sum -= 360;
                else if (sum < -180) sum += 360;
                exp_param.resize(2);
                write_le16(exp_param.data(), static_cast<int16_t>(sum));
            }
            const int vel = (alg_id == 319) ? 3 : 2;
            impl_->nav_start_exp(impl_->nav_storage, d->sub_type, vel, uuid, exp_param);
        }
    } else if (d->category == AlgCategory::NavFunction && impl_->nav_ready && impl_->nav_run_fn) {
        // Exact match to AlgFunctionCodeBallDetect (202) @ 21058: wrap run_function(3) with objdet!
        if (alg_id == 202) {
            impl_->acquire_vision_solution("objdet");
        }
        std::vector<uint8_t> buf;
        impl_->nav_run_fn(impl_->nav_storage, d->sub_type, buf);
        if (alg_id == 202) {
            impl_->release_vision_solution("objdet");
        }
    } else if (d->category == AlgCategory::Game) {
        if (cfg_.enable_games) {
            std::lock_guard<std::mutex> glk(impl_->game_mtx);
            if (alg_id == 305 || alg_id == 306 || alg_id == 307) {
                if (impl_->ensure_fight_ready_locked(cfg_.vendor_lib_dir)) {
                    if (impl_->fight_active_alg != 0 && impl_->fight_active_alg != alg_id) {
                        try { impl_->fight_stop(impl_->fight_storage); } catch (...) {}
                    }
                    try {
                        impl_->fight_start(impl_->fight_storage, (alg_id == 306) ? 1 : 0);
                        impl_->fight_active_alg = alg_id;
                    } catch (...) {}
                }
            } else if (alg_id == 308 || alg_id == 311) {
                if (impl_->ensure_hack_ready_locked(cfg_.vendor_lib_dir)) {
                    if (impl_->hack_active_alg != 0 && impl_->hack_active_alg != alg_id) {
                        try { impl_->hack_stop(impl_->hack_storage); } catch (...) {}
                    }
                    try {
                        impl_->hack_start(impl_->hack_storage, (alg_id == 311) ? 1 : 0);
                        impl_->hack_active_alg = alg_id;
                    } catch (...) {}
                }
            } else if (alg_id == 309 || alg_id == 310) {
                if (impl_->ensure_laser_ready_locked(cfg_.vendor_lib_dir)) {
                    if (impl_->laser_active_alg != 0 && impl_->laser_active_alg != alg_id) {
                        try { impl_->laser_stop(impl_->laser_storage); } catch (...) {}
                    }
                    impl_->laser_close_armed.store(false, std::memory_order_release);
                    try {
                        impl_->laser_start(impl_->laser_storage, (alg_id == 310) ? 1 : 0);
                        impl_->laser_active_alg = alg_id;
                    } catch (...) {}
                }
            }
        }
    } else if (d->category == AlgCategory::VisualCalib) {
        if (cfg_.enable_visual_calib) {
            std::lock_guard<std::mutex> ilk(impl_->imucrt_mtx);
            if (!impl_->imucrt_active && impl_->ensure_imucrt_constructed_locked(cfg_.vendor_lib_dir)) {
                try {
                    impl_->imucrt_start(impl_->imucrt_storage);
                    impl_->imucrt_active = true;
                } catch (...) {}
            }
        }
    } else if (d->category == AlgCategory::EarPrompt) {
        SensorEvent ev;
        if (build_ear_prompt_event(alg_id, cfg_.lang_code, ev) && impl_->cb.on_event) {
            impl_->cb.on_event(ev);
        }
    } else if (d->category == AlgCategory::Timer) {
        AlgTimerSpec spec;
        {
            std::lock_guard<std::mutex> lk(impl_->mtx);
            spec = timer_spec_for_alg(alg_id, impl_->rng);
        }
        if (spec.emits_event) {
            impl_->timer_sched.schedule(alg_id, spec.period_ms, spec.event_code, spec.is_inner, spec.repeat);
        }
    } else if (d->category == AlgCategory::CameraFps) {
        run_camera_fps_script(30);
    } else if (d->category == AlgCategory::VoiceLocal) {
        // Tracked cleanly in active_ (local offline ASR/VAD/DOA hooks; zero cloud traffic;
        // alg 304 YawAngle DOA turn executes with zero latency inside BehaviorEngine).
    }

    return true;
}

bool RealPerceptionBackend::stop_alg(uint32_t alg_id) {
    std::lock_guard<std::mutex> op_lk(impl_->alg_op_mtx);
    return stop_alg_locked(alg_id);
}

bool RealPerceptionBackend::stop_alg_locked(uint32_t alg_id) {
    const AlgDescriptor* d = find_alg_descriptor(alg_id);
    if (!d) return false;
    {
        std::lock_guard<std::mutex> lk(impl_->mtx);
        if (!impl_->active.erase(alg_id)) return true;
        if (impl_->active.empty()) {
            impl_->rec_yaw_117.store(false, std::memory_order_release);
            impl_->rec_yaw_118.store(false, std::memory_order_release);
            impl_->yaw_117.store(0, std::memory_order_release);
            impl_->yaw_118.store(0, std::memory_order_release);
        }
    }

    // Run blocking vendor stop/join, IPC, and system calls OUTSIDE impl_->mtx!
    if (d->category == AlgCategory::Vision) {
        // Exact match to AlgGestureRecognition @ 16985: stop VisionReadPerson BEFORE stop_action
        impl_->release_vision_solution(d->param_str ? std::string(d->param_str) : std::string());
        if (d->toggle_action) {
            impl_->set_vc_param_safe("{\"vision_ctrl\":{\"type\":\"action\",\"on\":false}}");
        }
        if (d->toggle_foot) {
            impl_->set_vc_param_safe("{\"vision_ctrl\":{\"type\":\"foot\",\"on\":false}}");
        }
    } else if (d->category == AlgCategory::VividEyes && impl_->vivid_constructed && impl_->vivid_stop) {
        impl_->vivid_stop(impl_->vivid_storage);
    } else if (d->category == AlgCategory::NavDetection && impl_->nav_ready) {
        if (alg_id == 117) impl_->rec_yaw_117.store(false, std::memory_order_release);
        else if (alg_id == 118) impl_->rec_yaw_118.store(false, std::memory_order_release);
        if (impl_->nav_stop_det)  impl_->nav_stop_det(impl_->nav_storage, d->sub_type);
        if (impl_->nav_stop_perc) impl_->nav_stop_perc(impl_->nav_storage, d->sub_type);
    } else if (d->category == AlgCategory::NavExploration && impl_->nav_ready) {
        if (impl_->nav_stop_exp) impl_->nav_stop_exp(impl_->nav_storage, d->sub_type);
        if (d->needs_pattern && impl_->nav_stop_pat) impl_->nav_stop_pat(impl_->nav_storage, d->sub_type);
        if (d->toggle_follow_0x47 && impl_->cb.on_mcu_write &&
            !impl_->stopping.load(std::memory_order_acquire)) {
            impl_->cb.on_mcu_write(0x1047, {0});
        }
        if (d->invert_foot_toggle) {
            impl_->set_vc_param_safe("{\"vision_ctrl\":{\"type\":\"foot\",\"on\":true}}");
        }
        if (d->toggle_odom_0x48 && impl_->cb.on_mcu_write &&
            !impl_->stopping.load(std::memory_order_acquire)) {
            impl_->cb.on_mcu_write(0x1048, {0});
        }
        if (d->param_str && d->param_str[0] != '\0') {
            impl_->release_vision_solution(d->param_str);
        }
    } else if (d->category == AlgCategory::Game) {
        bool zero_fight_wheels = false;
        {
            std::lock_guard<std::mutex> glk(impl_->game_mtx);
            if ((alg_id == 305 || alg_id == 306 || alg_id == 307) &&
                impl_->fight_active_alg == alg_id) {
                // Stop FightMer worker thread FIRST so it cannot overwrite zero wheel commands!
                if (impl_->fight_stop) {
                    try { impl_->fight_stop(impl_->fight_storage); } catch (...) {}
                }
                impl_->fight_active_alg = 0;
                zero_fight_wheels = true;
            } else if ((alg_id == 308 || alg_id == 311) &&
                       impl_->hack_active_alg == alg_id) {
                if (impl_->hack_stop) {
                    try { impl_->hack_stop(impl_->hack_storage); } catch (...) {}
                }
                impl_->hack_active_alg = 0;
            } else if ((alg_id == 309 || alg_id == 310) &&
                       impl_->laser_active_alg == alg_id) {
                if (impl_->laser_stop) {
                    try { impl_->laser_stop(impl_->laser_storage); } catch (...) {}
                }
                impl_->laser_active_alg = 0;
                // Clear close_armed AFTER laser_stop() joins its worker thread!
                impl_->laser_close_armed.store(false, std::memory_order_release);
            }
        }
        if (zero_fight_wheels && impl_->cb.on_mcu_write &&
            !impl_->stopping.load(std::memory_order_acquire)) {
            impl_->cb.on_mcu_write(1, pack_i16_le(0));
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
            impl_->cb.on_mcu_write(2, pack_i16_le(0));
        }
    } else if (d->category == AlgCategory::VisualCalib) {
        std::lock_guard<std::mutex> ilk(impl_->imucrt_mtx);
        if (impl_->imucrt_active && impl_->imucrt_stop) {
            impl_->imucrt_active = false;
            try { impl_->imucrt_stop(impl_->imucrt_storage); } catch (...) {}
        }
    } else if (d->category == AlgCategory::EarPrompt) {
        if (impl_->cb.on_event && !impl_->stopping.load(std::memory_order_acquire)) {
            impl_->cb.on_event(mk_inner_ev(EventCode::INNER_EAR_HINT_STOP));
        }
    } else if (d->category == AlgCategory::Timer) {
        impl_->timer_sched.cancel(alg_id);
    } else if (d->category == AlgCategory::CameraFps) {
        run_camera_fps_script(20);
    }

    return true;
}

std::vector<uint32_t> RealPerceptionBackend::active_algs() const {
    std::lock_guard<std::mutex> lk(impl_->mtx);
    std::vector<uint32_t> out(impl_->active.begin(), impl_->active.end());
    std::sort(out.begin(), out.end());
    return out;
}

void RealPerceptionBackend::set_charge_status(bool ok) {
    if (!cfg_.enable_visual_calib || !impl_->running.load(std::memory_order_acquire)) return;
    std::lock_guard<std::mutex> ilk(impl_->imucrt_mtx);
    if (!impl_->ensure_imucrt_lib_loaded_locked(cfg_.vendor_lib_dir)) return;
    if (impl_->imucrt_set_charge_status) {
        try { impl_->imucrt_set_charge_status(ok); } catch (...) {}
    }
}

void RealPerceptionBackend::set_tof_sleep(bool sleeping) {
    std::lock_guard<std::mutex> op_lk(impl_->alg_op_mtx);
    if (!impl_->nav_ready) {
        impl_->tof_sleeping.store(sleeping, std::memory_order_release);
        return;
    }
    const bool prev = impl_->tof_sleeping.exchange(sleeping, std::memory_order_acq_rel);
    if (prev == sleeping) return;
    if (sleeping && impl_->nav_sleep_tof) {
        try { impl_->nav_sleep_tof(impl_->nav_storage); } catch (...) {}
    } else if (!sleeping && impl_->nav_wake_tof) {
        try { impl_->nav_wake_tof(impl_->nav_storage); } catch (...) {}
    }
}

bool RealPerceptionBackend::is_tof_sleeping() const {
    return impl_->tof_sleeping.load(std::memory_order_acquire);
}

void RealPerceptionBackend::power_down_camera_locked() {
    if (impl_->camera_hw_off) return;
    impl_->stop_camera_stream_locked();
    impl_->stop_h264_stream_locked();
    {
        std::lock_guard<std::mutex> vlk(impl_->vc_mtx);
        if (impl_->vc_instance && impl_->vc_camera_off) {
            try { impl_->vc_camera_off(impl_->vc_instance); } catch (...) {}
        }
    }
    // Exact stock VisionMgr::CameraOFF() 100 ms settle before cutting camera rail (gpio51=1)
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    poweroff_camera_sysfs();
    impl_->camera_hw_off = true;
}

void RealPerceptionBackend::power_up_camera_locked() {
    if (!impl_->camera_hw_off) return;
    poweron_camera_sysfs();
    std::this_thread::sleep_for(std::chrono::milliseconds(50));
    {
        std::lock_guard<std::mutex> vlk(impl_->vc_mtx);
        if (impl_->vc_instance && impl_->vc_camera_on) {
            try { impl_->vc_camera_on(impl_->vc_instance); } catch (...) {}
        }
    }
    // Exact stock VisionMgr::CameraON() 100 ms settle
    std::this_thread::sleep_for(std::chrono::milliseconds(100));
    impl_->camera_hw_off = false;
}

void RealPerceptionBackend::set_camera_sleep(bool sleeping) {
    std::lock_guard<std::mutex> op_lk(impl_->alg_op_mtx);
    if (!impl_->running.load(std::memory_order_acquire)) {
        impl_->camera_sleeping.store(sleeping, std::memory_order_release);
        return;
    }
    if (sleeping) {
        impl_->camera_sleeping.store(true, std::memory_order_release);
        if (impl_->suspended) return;
        bool vision_busy = false;
        {
            std::lock_guard<std::mutex> lk(impl_->mtx);
            vision_busy = !impl_->vision_refcount.empty();
        }
        if (!vision_busy) {
            const bool was_off = impl_->camera_hw_off;
            power_down_camera_locked();
            if (!was_off) {
                LOONA_LOGI("perc.power", "Camera/ISP powered OFF (charge/sleep power-save, gpio51=1)");
            }
        }
        return;
    }
    impl_->camera_sleeping.store(false, std::memory_order_release);
    if (impl_->suspended) return;
    const bool was_off = impl_->camera_hw_off;
    power_up_camera_locked();
    if (was_off) {
        LOONA_LOGI("perc.power", "Camera/ISP powered ON (resumed from power-save)");
    }
}

bool RealPerceptionBackend::is_camera_sleeping() const {
    return impl_->camera_sleeping.load(std::memory_order_acquire);
}

TofFrameSnapshot RealPerceptionBackend::get_tof_snapshot() {
    TofFrameSnapshot snap;
    snap.source = "native_perceptiond_tof";
    if (!impl_ || !impl_->nav_ready || impl_->stopping.load(std::memory_order_acquire) ||
        impl_->tof_sleeping.load(std::memory_order_acquire)) {
        return snap;
    }

    // Exact disassembly-verified offsets in navi_algo_manager (0x3fc70..0x3fc98) & Tof (0xea6c8, 0xf1160):
    //   nav_storage + 0x48 -> Tof*
    //   nav_storage + 0x50 -> pthread_rwlock_t* (protects Tof_process / GetTofRawData)
    //   tof + 0x3cc        -> VL53L5CX_ResultsData.distance_mm[64] (int16_t[64])
    //   tof + 0x48c        -> VL53L5CX_ResultsData.target_status[64] (uint8_t[64])
    //   *(uint8_t**)(tof + 0x558) + 0x08 -> VL53L5CX_Configuration.streamcount (uint8_t)
    const uint8_t* nav_bytes = impl_->nav_storage;
    void* tof_ptr = nullptr;
    pthread_rwlock_t* rwlock = nullptr;
    std::memcpy(&tof_ptr, nav_bytes + 0x48, sizeof(tof_ptr));
    std::memcpy(&rwlock, nav_bytes + 0x50, sizeof(rwlock));
    if (!tof_ptr || !rwlock) {
        return snap;
    }

    int rc = EAGAIN;
    int tries = 0;
    while (tries < 20) {
        rc = ::pthread_rwlock_rdlock(rwlock);
        if (rc != EAGAIN) break;
        ++tries;
    }
    if (rc != 0) {
        return snap;
    }

    bool ready = true;
    if (impl_->tof_get_is_ready) {
        try { ready = impl_->tof_get_is_ready(tof_ptr); } catch (...) { ready = false; }
    }
    uint8_t sc = 0;
    int16_t dists[64]{};
    uint8_t stats[64]{};
    if (ready) {
        const auto* tb = static_cast<const uint8_t*>(tof_ptr);
        std::memcpy(dists, tb + 0x3cc, sizeof(dists));
        std::memcpy(stats, tb + 0x48c, sizeof(stats));
        const uint8_t* vl_dev = nullptr;
        std::memcpy(&vl_dev, tb + 0x558, sizeof(vl_dev));
        if (vl_dev) {
            sc = vl_dev[0x08];
        }
    }
    ::pthread_rwlock_unlock(rwlock);

    const int64_t now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();

    int valid_cnt = 0;
    for (int i = 0; i < 64; ++i) {
        int v = static_cast<int>(dists[i]);
        if (v < 0) v = 0;
        if (v > 4000) v = 4000;
        snap.distances_mm[i] = static_cast<int16_t>(v);
        snap.statuses[i] = stats[i];
        if ((stats[i] == 5 || stats[i] == 6 || stats[i] == 9 || stats[i] == 10) && v > 40) {
            ++valid_cnt;
        }
    }
    snap.streamcount = sc;
    snap.valid = ready && (valid_cnt >= 4);

    {
        std::lock_guard<std::mutex> tlk(impl_->tof_cache_mtx);
        if (snap.valid) {
            if (static_cast<int>(sc) != impl_->last_tof_sc || impl_->last_tof_change_ms == 0) {
                impl_->last_tof_sc = static_cast<int>(sc);
                impl_->last_tof_change_ms = now_ms;
            }
            snap.ts_ms = impl_->last_tof_change_ms;
            impl_->last_good_tof = snap;
        } else if (!ready && impl_->last_good_tof.valid && now_ms >= impl_->last_good_tof.ts_ms &&
                   now_ms - impl_->last_good_tof.ts_ms <= 300) {
            // The vendor library is busy for some 23 ms about twice a second: the frame before is still the newest
            snap = impl_->last_good_tof;
            snap.dock_visible = false;
        } else {
            snap.ts_ms = now_ms;
        }
        if (impl_->dock_visible && (now_ms - impl_->dock_ts_ms) <= 2500) {
            snap.dock_visible = true;
            snap.dock_rel_x = impl_->dock_rel_x;
            snap.dock_rel_y = impl_->dock_rel_y;
        }
    }
    return snap;
}

SnapshotResult RealPerceptionBackend::capture_snapshot(const std::string& dst_path, int quality, int timeout_ms) {
    SnapshotResult res;
    if (!impl_->running.load(std::memory_order_acquire) || !impl_->vc_instance) {
        res.err = "vision_not_ready";
        return res;
    }
    if (impl_->suspended || impl_->camera_sleeping.load(std::memory_order_acquire)) {
        res.err = "camera_suspended";
        return res;
    }
    const int wait_ms = std::max(100, std::min(3000, timeout_ms));
    uint64_t start_seq = 0;
    {
        std::lock_guard<std::mutex> flk(impl_->video_mtx);
        start_seq = impl_->video_seq;
    }
    impl_->acquire_vision_solution("video");
    std::vector<uint8_t> nv12_copy;
    uint32_t w = 0, h = 0, fid = 0;
    bool got = false;
    {
        std::unique_lock<std::mutex> flk(impl_->video_mtx);
        got = impl_->video_cv.wait_for(flk, std::chrono::milliseconds(wait_ms), [&]() {
            return impl_->stopping.load(std::memory_order_acquire) || impl_->video_seq > start_seq;
        });
        if (got && !impl_->stopping.load(std::memory_order_acquire) && !impl_->video_nv12.empty()) {
            nv12_copy = impl_->video_nv12;
            w = impl_->video_w;
            h = impl_->video_h;
            fid = impl_->video_frame_id;
        } else {
            got = false;
        }
    }
    impl_->release_vision_solution("video");
    if (!got) {
        res.err = "frame_timeout";
        return res;
    }
    size_t jpg_bytes = 0;
    std::string jerr;
    if (!impl_->encode_nv12_to_jpeg_file(nv12_copy.data(), w, h, quality, dst_path, jpg_bytes, jerr)) {
        res.err = jerr;
        return res;
    }
    res.ok = true;
    res.width = w;
    res.height = h;
    res.frame_id = fid;
    res.bytes = jpg_bytes;
    return res;
}

bool RealPerceptionBackend::set_camera_stream(bool enable, const std::string& dst_path, int fps, int quality) {
    if (!impl_->running.load(std::memory_order_acquire)) return false;
    if (!enable) {
        impl_->stop_camera_stream_locked();
        return true;
    }
    if (impl_->suspended || impl_->camera_sleeping.load(std::memory_order_acquire) || !impl_->vc_instance || dst_path.empty()) return false;
    const int eff_fps = std::max(1, std::min(15, fps));
    const int eff_q = std::max(35, std::min(95, quality));
    const auto now = std::chrono::steady_clock::now();
    {
        std::lock_guard<std::mutex> slk(impl_->stream_mtx);
        impl_->stream_dst_path = dst_path;
        impl_->stream_fps = eff_fps;
        impl_->stream_quality = eff_q;
        impl_->stream_deadline = now + std::chrono::seconds(15);
        if (impl_->stream_active && impl_->stream_thr.joinable()) {
            return true; // refresh idle deadline on already-running stream
        }
    }
    impl_->stop_camera_stream_locked();
    impl_->acquire_vision_solution("video");
    {
        std::lock_guard<std::mutex> slk(impl_->stream_mtx);
        impl_->stream_stop = false;
        impl_->stream_active = true;
        impl_->stream_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
        impl_->stream_thr = std::thread([this]() {
            try {
                uint64_t last_seq = 0;
                while (true) {
                    std::string out_path;
                    int q = 80;
                    int period_ms = 200;
                    {
                        std::unique_lock<std::mutex> slk(impl_->stream_mtx);
                        if (impl_->stream_stop || impl_->stopping.load(std::memory_order_acquire)) break;
                        if (std::chrono::steady_clock::now() >= impl_->stream_deadline) {
                            impl_->stream_active = false;
                            break;
                        }
                        out_path = impl_->stream_dst_path;
                        q = impl_->stream_quality;
                        period_ms = std::max(66, 1000 / std::max(1, impl_->stream_fps));
                    }
                    std::vector<uint8_t> nv12_copy;
                    uint32_t w = 0, h = 0;
                    {
                        std::unique_lock<std::mutex> flk(impl_->video_mtx);
                        impl_->video_cv.wait_for(flk, std::chrono::milliseconds(period_ms), [&]() {
                            return impl_->stopping.load(std::memory_order_acquire) || impl_->video_seq > last_seq;
                        });
                        if (impl_->video_seq > last_seq && !impl_->video_nv12.empty()) {
                            last_seq = impl_->video_seq;
                            nv12_copy = impl_->video_nv12;
                            w = impl_->video_w;
                            h = impl_->video_h;
                        }
                    }
                    if (!nv12_copy.empty()) {
                        size_t jb = 0;
                        std::string jerr;
                        (void)impl_->encode_nv12_to_jpeg_file(nv12_copy.data(), w, h, q, out_path, jb, jerr);
                    }
                    std::unique_lock<std::mutex> slk(impl_->stream_mtx);
                    impl_->stream_cv.wait_for(slk, std::chrono::milliseconds(period_ms), [&]() {
                        return impl_->stream_stop || impl_->stopping.load(std::memory_order_acquire);
                    });
                }
            } catch (...) {}
            bool release_now = false;
            {
                std::lock_guard<std::mutex> slk(impl_->stream_mtx);
                if (!impl_->stream_stop) {
                    impl_->stream_active = false;
                    release_now = true;
                }
            }
            if (release_now && !impl_->stopping.load(std::memory_order_acquire)) {
                impl_->release_vision_solution("video");
            }
        });
    }
    return true;
}

bool RealPerceptionBackend::set_h264_stream(bool enable,
                                            const std::string& sock_path,
                                            const std::string& resolution,
                                            int fps) {
    if (!impl_->running.load(std::memory_order_acquire)) return false;
    if (!enable) {
        impl_->stop_h264_stream_locked();
        return true;
    }
    if (impl_->suspended || impl_->camera_sleeping.load(std::memory_order_acquire) || !impl_->vc_instance || sock_path.empty()) return false;
    const std::string eff_res = (resolution == "1600x1200") ? "1600x1200" : "800x600";
    const int eff_fps = std::max(5, std::min(30, fps));
    {
        std::lock_guard<std::mutex> hlk(impl_->h264_mtx);
        if (impl_->h264_active && impl_->h264_bcast.is_running() &&
            impl_->h264_sock_path == sock_path && impl_->h264_resolution == eff_res) {
            impl_->h264_fps = eff_fps;
            impl_->h264_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(20);
            return true;
        }
    }
    impl_->stop_h264_stream_locked();
    if (!impl_->h264_bcast.start(sock_path)) {
        LOONA_LOGW("perc.h264", "Failed to bind H.264 Unix socket %s", sock_path.c_str());
        return false;
    }
    {
        std::lock_guard<std::mutex> hlk(impl_->h264_mtx);
        impl_->h264_sock_path = sock_path;
        impl_->h264_resolution = eff_res;
        impl_->h264_fps = eff_fps;
        impl_->h264_stop = false;
        impl_->h264_active = true;
        impl_->h264_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(20);
    }
    impl_->acquire_vision_solution("streamer");
    {
        std::lock_guard<std::mutex> hlk(impl_->h264_mtx);
        impl_->h264_watchdog_thr = std::thread([this]() {
            try {
                while (true) {
                    std::unique_lock<std::mutex> hlk(impl_->h264_mtx);
                    impl_->h264_cv.wait_for(hlk, std::chrono::milliseconds(500), [&]() {
                        return impl_->h264_stop || impl_->stopping.load(std::memory_order_acquire);
                    });
                    if (impl_->h264_stop || impl_->stopping.load(std::memory_order_acquire)) break;
                    if (impl_->h264_bcast.client_count() > 0) {
                        impl_->h264_deadline = std::chrono::steady_clock::now() + std::chrono::seconds(15);
                    } else if (std::chrono::steady_clock::now() >= impl_->h264_deadline) {
                        impl_->h264_active = false;
                        hlk.unlock();
                        if (!impl_->stopping.load(std::memory_order_acquire)) {
                            impl_->release_vision_solution("streamer");
                        }
                        impl_->h264_bcast.stop();
                        LOONA_LOGI("perc.h264", "Stopped idle H.264 VENC stream (no active viewers)");
                        break;
                    }
                }
            } catch (...) {}
        });
    }
    LOONA_LOGI("perc.h264", "Started hardware H.264 VENC stream (%s @ %d fps) -> %s",
               eff_res.c_str(), eff_fps, sock_path.c_str());
    return true;
}

H264StreamStatus RealPerceptionBackend::get_h264_status() const {
    H264StreamStatus st;
    std::lock_guard<std::mutex> hlk(impl_->h264_mtx);
    st.active = impl_->h264_active && impl_->h264_bcast.is_running();
    st.socket_path = impl_->h264_sock_path;
    st.resolution = impl_->h264_resolution;
    st.fps = impl_->h264_fps;
    st.frames_sent = impl_->h264_bcast.frames_sent();
    st.clients = impl_->h264_bcast.client_count();
    return st;
}

FaceRegResult RealPerceptionBackend::register_face(const std::string& uid, int timeout_ms, int role) {
    FaceRegResult res;
    if (!impl_->running.load(std::memory_order_acquire) || !impl_->vc_instance || !impl_->vc_register_face) {
        res.status = "error";
        res.err = "facerec_unavailable";
        return res;
    }
    if (impl_->suspended || impl_->camera_sleeping.load(std::memory_order_acquire)) {
        res.status = "suspended";
        res.err = "camera_suspended";
        return res;
    }
    if (uid.empty() || uid.size() > 32) {
        res.status = "error";
        res.err = "invalid_uid";
        return res;
    }
    const int eff_to = std::max(1000, std::min(20000, timeout_ms));
    impl_->acquire_vision_solution("facerec");
    int rc = -1;
    int dbsz = 0;
    {
        std::lock_guard<std::mutex> vlk(impl_->vc_mtx);
        if (impl_->vc_instance && impl_->vc_register_face) {
            try {
                rc = impl_->vc_register_face(impl_->vc_instance, uid, eff_to);
            } catch (...) {
                rc = -1;
            }
        }
        if (impl_->vc_instance && impl_->vc_get_facedb_size) {
            try { dbsz = impl_->vc_get_facedb_size(impl_->vc_instance); } catch (...) {}
        }
    }
    impl_->release_vision_solution("facerec");

    res.rc = rc;
    res.facedb_size = dbsz;
    if (rc == 0) {
        res.ok = true;
        res.status = "ok";
        char* endp = nullptr;
        long uid_num = std::strtol(uid.c_str(), &endp, 10);
        if (endp && *endp == '\0' && uid_num >= 0 && uid_num <= 2147483647L && role >= 0 && role <= 4) {
            std::lock_guard<std::mutex> lk(impl_->mtx);
            cfg_.face_roles[static_cast<int32_t>(uid_num)] = role;
        }
        LOONA_LOGI("perc.face", "Registered face uid=%s role=%d facedb_size=%d", uid.c_str(), role, dbsz);
    } else if (rc == -2) {
        res.status = "duplicate";
        res.err = "face_already_registered";
        LOONA_LOGI("perc.face", "Face registration duplicate for uid=%s", uid.c_str());
    } else if (rc == 1) {
        res.status = "timeout";
        res.err = "no_face_detected_timeout";
        LOONA_LOGI("perc.face", "Face registration timed out for uid=%s (%dms)", uid.c_str(), eff_to);
    } else {
        res.status = "error";
        res.err = "register_face_failed";
        LOONA_LOGW("perc.face", "Face registration error rc=%d for uid=%s", rc, uid.c_str());
    }
    return res;
}

bool RealPerceptionBackend::delete_face(const std::string& uid, int& out_db_size) {
    out_db_size = 0;
    if (!impl_->running.load(std::memory_order_acquire) || !impl_->vc_instance || !impl_->vc_set_param) {
        return false;
    }
    if (uid.empty() || uid.size() > 64) return false;
    impl_->acquire_vision_solution("facerec");
    const std::string payload = "{\"facerec\":{\"mode\":\"delete\",\"uid\":\"" + json_mini::escape(uid) + "\"}}";
    {
        std::lock_guard<std::mutex> vlk(impl_->vc_mtx);
        if (impl_->vc_instance && impl_->vc_set_param) {
            impl_->vc_set_param(impl_->vc_instance, payload);
        }
        if (impl_->vc_instance && impl_->vc_get_facedb_size) {
            try { out_db_size = impl_->vc_get_facedb_size(impl_->vc_instance); } catch (...) {}
        }
    }
    impl_->release_vision_solution("facerec");
    {
        std::lock_guard<std::mutex> lk(impl_->mtx);
        if (uid == "all") {
            cfg_.face_roles.clear();
        } else {
            char* endp = nullptr;
            long uid_num = std::strtol(uid.c_str(), &endp, 10);
            if (endp && *endp == '\0' && uid_num >= 0 && uid_num <= 2147483647L) {
                cfg_.face_roles.erase(static_cast<int32_t>(uid_num));
            }
        }
    }
    LOONA_LOGI("perc.face", "Deleted face uid=%s facedb_size=%d", uid.c_str(), out_db_size);
    return true;
}

int RealPerceptionBackend::get_facedb_size() {
    if (!impl_->running.load(std::memory_order_acquire) || !impl_->vc_instance || !impl_->vc_get_facedb_size) {
        return 0;
    }
    std::lock_guard<std::mutex> vlk(impl_->vc_mtx);
    try { return impl_->vc_get_facedb_size(impl_->vc_instance); } catch (...) { return 0; }
}

void RealPerceptionBackend::set_face_role(int32_t uid, int role) {
    std::lock_guard<std::mutex> lk(impl_->mtx);
    if (role < 0 || role > 4) cfg_.face_roles.erase(uid);
    else cfg_.face_roles[uid] = role;
}

void RealPerceptionBackend::reload_face_roles(const std::string& face_call_cfg_path) {
    std::unordered_map<int32_t, int> loaded;
    if (load_face_call_cfg(face_call_cfg_path, loaded)) {
        std::lock_guard<std::mutex> lk(impl_->mtx);
        cfg_.face_roles = std::move(loaded);
        LOONA_LOGI("perc.face", "Reloaded %zu face_roles from %s", cfg_.face_roles.size(), face_call_cfg_path.c_str());
    }
}

bool RealPerceptionBackend::prepare_suspend(bool suspend, bool keep_camera_sleep) {
    std::lock_guard<std::mutex> op_lk(impl_->alg_op_mtx);
    if (!impl_->running.load(std::memory_order_acquire)) return false;
    if (suspend == impl_->suspended) {
        if (!suspend && !keep_camera_sleep) {
            if (impl_->camera_hw_off || impl_->camera_sleeping.load(std::memory_order_acquire)) {
                impl_->camera_sleeping.store(false, std::memory_order_release);
                power_up_camera_locked();
            }
            if (impl_->nav_ready && impl_->tof_sleeping.exchange(false, std::memory_order_acq_rel) && impl_->nav_wake_tof) {
                try { impl_->nav_wake_tof(impl_->nav_storage); } catch (...) {}
            }
        }
        return true;
    }

    if (suspend) {
        impl_->stop_camera_stream_locked();
        impl_->stop_h264_stream_locked();
        impl_->suspended_algs = active_algs();
        sort_algs_stop_order(impl_->suspended_algs);
        for (uint32_t id : impl_->suspended_algs) {
            stop_alg_locked(id);
        }
        if (impl_->nav_ready && !impl_->tof_sleeping.exchange(true, std::memory_order_acq_rel) && impl_->nav_sleep_tof) {
            try { impl_->nav_sleep_tof(impl_->nav_storage); } catch (...) {}
        }
        power_down_camera_locked();
        impl_->suspended = true;
        LOONA_LOGI("perc.suspend", "Prepared for deep sleep (CameraOFF + gpio51=1 + ToF sleep, saved %zu algs)",
                   impl_->suspended_algs.size());
        return true;
    }

    // Resume from kernel suspend-to-RAM: optionally stay in charge/sleep camera power-save
    impl_->suspended = false;
    const auto to_resume = impl_->suspended_algs;
    impl_->suspended_algs.clear();
    if (keep_camera_sleep) {
        impl_->camera_sleeping.store(true, std::memory_order_release);
        LOONA_LOGI("perc.suspend", "Resumed from deep sleep (keeping CameraOFF + ToF sleep for CHARGE_FG/SLEEP)");
        return true;
    }
    impl_->camera_sleeping.store(false, std::memory_order_release);
    power_up_camera_locked();
    if (impl_->nav_ready && impl_->tof_sleeping.exchange(false, std::memory_order_acq_rel) && impl_->nav_wake_tof) {
        try { impl_->nav_wake_tof(impl_->nav_storage); } catch (...) {}
    }
    LOONA_LOGI("perc.suspend", "Resumed from deep sleep (CameraON + ToF wake, restoring %zu algs)", to_resume.size());
    // Release alg_op_mtx before calling start_alg? No, start_alg locks alg_op_mtx — restart directly!
    // We let hald's mode transition after wake push fresh alg_diff, so no double-start conflict!
    return true;
}

// ============================================================================
// MockPerceptionBackend (--mock-perception offline simulator)
// ============================================================================
struct MockPerceptionBackend::MockH264State {
    mutable std::mutex mtx;
    H264UnixBroadcaster bcast;
    std::atomic<bool> active{false};
    std::string sock_path = "/tmp/loona_cam_h264.sock";
    std::string resolution = "800x600";
    int fps = 20;
    std::thread thr;

    void stop() {
        active.store(false, std::memory_order_release);
        if (thr.joinable()) thr.join();
        bcast.stop();
    }
};

MockPerceptionBackend::MockPerceptionBackend()
    : mock_h264_(std::make_unique<MockH264State>()) {}

MockPerceptionBackend::~MockPerceptionBackend() {
    stop();
}

bool MockPerceptionBackend::start(PerceptionBridgeCallbacks cb) {
    stop();
    cb_ = std::move(cb);
    running_.store(true, std::memory_order_release);
    return true;
}

void MockPerceptionBackend::stop() {
    running_.store(false, std::memory_order_release);
    tof_sleeping_.store(false, std::memory_order_release);
    camera_sleeping_.store(false, std::memory_order_release);
    if (mock_h264_) mock_h264_->stop();
    {
        std::lock_guard<std::mutex> vlk(vivid_lifecycle_mtx_);
        vivid_running_.store(false, std::memory_order_release);
        if (vivid_thr_.joinable()) vivid_thr_.join();
    }
    std::lock_guard<std::mutex> lk(mtx_);
    active_.clear();
    prev_ball_stuck_ = false;
}

void MockPerceptionBackend::vivideyes_mock_loop() {
    constexpr size_t kBytes = 320 * 240 * 3 / 2;
    std::vector<uint8_t> frame(kBytes, 128);
    uint8_t tick = 0;
    while (vivid_running_.load(std::memory_order_acquire) &&
           running_.load(std::memory_order_acquire)) {
        // Synthetic 320x240 NV12 eye frame @ 25 FPS (40 ms)
        std::memset(frame.data(), static_cast<int>(16 + (tick % 200)), 320 * 240);
        if (cb_.on_vivideyes_frame) {
            cb_.on_vivideyes_frame(frame.data());
        }
        ++tick;
        std::this_thread::sleep_for(std::chrono::milliseconds(40));
    }
}

bool MockPerceptionBackend::start_alg(uint32_t alg_id) {
    const AlgDescriptor* d = find_alg_descriptor(alg_id);
    if (!d) return false;
    bool start_vivid = false;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!active_.insert(alg_id).second) return true;
        if (d->category == AlgCategory::VividEyes) start_vivid = true;
    }
    if (start_vivid) {
        std::lock_guard<std::mutex> vlk(vivid_lifecycle_mtx_);
        if (running_.load(std::memory_order_acquire) &&
            !vivid_running_.exchange(true, std::memory_order_acq_rel)) {
            if (vivid_thr_.joinable()) vivid_thr_.join();
            vivid_thr_ = std::thread(&MockPerceptionBackend::vivideyes_mock_loop, this);
        }
    }
    // Exercise live NavigationRead bridge when a nav exploration starts
    if (d->category == AlgCategory::NavExploration && cb_.on_mcu_read) {
        std::vector<uint8_t> motors;
        cb_.on_mcu_read(1, motors);
    } else if (d->category == AlgCategory::EarPrompt) {
        SensorEvent ev;
        if (build_ear_prompt_event(alg_id, "en", ev) && cb_.on_event) {
            cb_.on_event(ev);
        }
    }
    return true;
}

bool MockPerceptionBackend::stop_alg(uint32_t alg_id) {
    const AlgDescriptor* d = find_alg_descriptor(alg_id);
    if (!d) return false;
    bool stop_vivid = false;
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!active_.erase(alg_id)) return true;
        if (d->category == AlgCategory::VividEyes) stop_vivid = true;
    }
    if (stop_vivid) {
        std::lock_guard<std::mutex> vlk(vivid_lifecycle_mtx_);
        vivid_running_.store(false, std::memory_order_release);
        if (vivid_thr_.joinable()) vivid_thr_.join();
    } else if (d->category == AlgCategory::EarPrompt && cb_.on_event) {
        cb_.on_event(mk_inner_ev(EventCode::INNER_EAR_HINT_STOP));
    }
    return true;
}

std::vector<uint32_t> MockPerceptionBackend::active_algs() const {
    std::lock_guard<std::mutex> lk(mtx_);
    std::vector<uint32_t> out(active_.begin(), active_.end());
    std::sort(out.begin(), out.end());
    return out;
}

void MockPerceptionBackend::set_tof_sleep(bool sleeping) {
    tof_sleeping_.store(sleeping, std::memory_order_release);
}

bool MockPerceptionBackend::is_tof_sleeping() const {
    return tof_sleeping_.load(std::memory_order_acquire);
}

void MockPerceptionBackend::set_camera_sleep(bool sleeping) {
    if (sleeping && mock_h264_) mock_h264_->stop();
    camera_sleeping_.store(sleeping, std::memory_order_release);
}

bool MockPerceptionBackend::is_camera_sleeping() const {
    return camera_sleeping_.load(std::memory_order_acquire);
}

TofFrameSnapshot MockPerceptionBackend::get_tof_snapshot() {
    std::lock_guard<std::mutex> lk(mtx_);
    const int64_t now_ms = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
    if (tof_sleeping_.load(std::memory_order_acquire) || mock_suspended_) {
        TofFrameSnapshot s;
        s.valid = false;
        s.ts_ms = now_ms;
        s.source = "mock_tof_sleeping";
        return s;
    }
    if (mock_tof_injected_) {
        TofFrameSnapshot s = mock_tof_;
        if (s.ts_ms == 0) s.ts_ms = now_ms;
        if (s.source.empty()) s.source = "mock_tof_injected";
        return s;
    }
    // Realistic default indoor 8x8 VL53L5CX frame (rows 0..4 wall @ ~1.6 m, rows 5..7 flat floor)
    TofFrameSnapshot s;
    s.valid = true;
    s.streamcount = ++mock_tof_sc_;
    s.ts_ms = now_ms;
    s.source = "mock_tof";
    for (int r = 0; r < 8; ++r) {
        int16_t d = 1650;
        if (r == 5) d = 390;
        else if (r == 6) d = 305;
        else if (r == 7) d = 250;
        for (int c = 0; c < 8; ++c) {
            s.distances_mm[r * 8 + c] = d;
            s.statuses[r * 8 + c] = 5;
        }
    }
    return s;
}

void MockPerceptionBackend::inject_tof_snapshot(const TofFrameSnapshot& snap) {
    std::lock_guard<std::mutex> lk(mtx_);
    mock_tof_ = snap;
    mock_tof_injected_ = true;
}

SnapshotResult MockPerceptionBackend::capture_snapshot(const std::string& dst_path, int quality, int timeout_ms) {
    (void)quality; (void)timeout_ms;
    SnapshotResult res;
    if (mock_suspended_ || camera_sleeping_.load(std::memory_order_acquire)) {
        res.err = "camera_suspended";
        return res;
    }
    if (!write_bytes_atomic(dst_path, kMockTinyJpeg, sizeof(kMockTinyJpeg))) {
        res.err = "write_failed";
        return res;
    }
    res.ok = true;
    res.width = 320;
    res.height = 240;
    res.frame_id = ++mock_frame_id_;
    res.bytes = sizeof(kMockTinyJpeg);
    return res;
}

bool MockPerceptionBackend::set_camera_stream(bool enable, const std::string& dst_path, int fps, int quality) {
    (void)fps; (void)quality;
    if (!enable) return true;
    if (mock_suspended_ || camera_sleeping_.load(std::memory_order_acquire) || dst_path.empty()) return false;
    return write_bytes_atomic(dst_path, kMockTinyJpeg, sizeof(kMockTinyJpeg));
}

bool MockPerceptionBackend::set_h264_stream(bool enable,
                                            const std::string& sock_path,
                                            const std::string& resolution,
                                            int fps) {
    if (!mock_h264_) return false;
    if (!enable) {
        mock_h264_->stop();
        return true;
    }
    if (mock_suspended_ || camera_sleeping_.load(std::memory_order_acquire) || sock_path.empty()) return false;
    const std::string eff_res = (resolution == "1600x1200") ? "1600x1200" : "800x600";
    const int eff_fps = std::max(5, std::min(30, fps));
    {
        std::lock_guard<std::mutex> lk(mock_h264_->mtx);
        if (mock_h264_->active.load(std::memory_order_acquire) &&
            mock_h264_->bcast.is_running() &&
            mock_h264_->sock_path == sock_path &&
            mock_h264_->resolution == eff_res) {
            mock_h264_->fps = eff_fps;
            return true;
        }
    }
    mock_h264_->stop();
    if (!mock_h264_->bcast.start(sock_path)) return false;
    {
        std::lock_guard<std::mutex> lk(mock_h264_->mtx);
        mock_h264_->sock_path = sock_path;
        mock_h264_->resolution = eff_res;
        mock_h264_->fps = eff_fps;
        mock_h264_->active.store(true, std::memory_order_release);
    }
    mock_h264_->thr = std::thread([this, eff_fps]() {
        const auto sample = build_mock_h264_idr_800x600();
        const int period_ms = std::max(33, 1000 / std::max(1, eff_fps));
        while (mock_h264_->active.load(std::memory_order_acquire) &&
               running_.load(std::memory_order_acquire)) {
            const uint64_t pts_us = static_cast<uint64_t>(
                std::chrono::duration_cast<std::chrono::microseconds>(
                    std::chrono::steady_clock::now().time_since_epoch()).count());
            mock_h264_->bcast.broadcast_annexb(sample.data(), sample.size(), pts_us);
            std::this_thread::sleep_for(std::chrono::milliseconds(period_ms));
        }
    });
    return true;
}

H264StreamStatus MockPerceptionBackend::get_h264_status() const {
    H264StreamStatus st;
    if (!mock_h264_) return st;
    std::lock_guard<std::mutex> lk(mock_h264_->mtx);
    st.active = mock_h264_->active.load(std::memory_order_acquire) && mock_h264_->bcast.is_running();
    st.socket_path = mock_h264_->sock_path;
    st.resolution = mock_h264_->resolution;
    st.fps = mock_h264_->fps;
    st.frames_sent = mock_h264_->bcast.frames_sent();
    st.clients = mock_h264_->bcast.client_count();
    return st;
}

FaceRegResult MockPerceptionBackend::register_face(const std::string& uid, int timeout_ms, int role) {
    (void)timeout_ms;
    FaceRegResult res;
    if (uid.empty()) {
        res.status = "error";
        res.err = "invalid_uid";
        return res;
    }
    std::lock_guard<std::mutex> lk(mtx_);
    if (!mock_faces_.insert(uid).second) {
        res.rc = -2;
        res.status = "duplicate";
        res.err = "face_already_registered";
        res.facedb_size = static_cast<int>(mock_faces_.size());
        return res;
    }
    char* endp = nullptr;
    long n = std::strtol(uid.c_str(), &endp, 10);
    if (endp && *endp == '\0' && role >= 0 && role <= 4) {
        mock_roles_[static_cast<int32_t>(n)] = role;
    }
    res.ok = true;
    res.rc = 0;
    res.status = "ok";
    res.facedb_size = static_cast<int>(mock_faces_.size());
    return res;
}

bool MockPerceptionBackend::delete_face(const std::string& uid, int& out_db_size) {
    std::lock_guard<std::mutex> lk(mtx_);
    if (uid == "all") {
        mock_faces_.clear();
        mock_roles_.clear();
    } else if (uid == "stranger-all") {
        for (auto it = mock_faces_.begin(); it != mock_faces_.end(); ) {
            if (it->rfind("stranger-", 0) == 0) it = mock_faces_.erase(it);
            else ++it;
        }
    } else {
        mock_faces_.erase(uid);
        char* endp = nullptr;
        long n = std::strtol(uid.c_str(), &endp, 10);
        if (endp && *endp == '\0') mock_roles_.erase(static_cast<int32_t>(n));
    }
    out_db_size = static_cast<int>(mock_faces_.size());
    return true;
}

int MockPerceptionBackend::get_facedb_size() {
    std::lock_guard<std::mutex> lk(mtx_);
    return static_cast<int>(mock_faces_.size());
}

void MockPerceptionBackend::set_face_role(int32_t uid, int role) {
    std::lock_guard<std::mutex> lk(mtx_);
    if (role < 0 || role > 4) mock_roles_.erase(uid);
    else mock_roles_[uid] = role;
}

void MockPerceptionBackend::reload_face_roles(const std::string& face_call_cfg_path) {
    std::unordered_map<int32_t, int> loaded;
    if (load_face_call_cfg(face_call_cfg_path, loaded)) {
        std::lock_guard<std::mutex> lk(mtx_);
        mock_roles_ = std::move(loaded);
    }
}

bool MockPerceptionBackend::prepare_suspend(bool suspend, bool keep_camera_sleep) {
    if (suspend && mock_h264_) mock_h264_->stop();
    std::lock_guard<std::mutex> lk(mtx_);
    mock_suspended_ = suspend;
    if (suspend) {
        tof_sleeping_.store(true, std::memory_order_release);
        camera_sleeping_.store(true, std::memory_order_release);
    } else if (!keep_camera_sleep) {
        tof_sleeping_.store(false, std::memory_order_release);
        camera_sleeping_.store(false, std::memory_order_release);
    } else {
        camera_sleeping_.store(true, std::memory_order_release);
    }
    return true;
}

void MockPerceptionBackend::inject_vision_json(const std::string& topic, const std::string& json) {
    std::vector<SensorEvent> evs;
    if (topic == "facerec") {
        std::vector<SensorEvent> fevs;
        std::vector<int32_t> extra_uids;
        parse_facerec_json(json, -1, fevs, &extra_uids);
        bool has_role = false;
        int32_t matched_uid = -1;
        for (const auto& fe : fevs) {
            if (fe.code >= 32005 && fe.code <= 36005) has_role = true;
            if (fe.code == 30005 && fe.param.size() == 4) {
                matched_uid = static_cast<int32_t>(read_le32(fe.param.data()));
            }
        }
        if (!has_role && matched_uid >= 0) {
            int role = 0;
            {
                std::lock_guard<std::mutex> lk(mtx_);
                auto rit = mock_roles_.find(matched_uid);
                if (rit != mock_roles_.end() && rit->second >= 0 && rit->second <= 4) {
                    role = rit->second;
                }
            }
            SensorEvent re;
            re.is_inner = false;
            re.code = 32005 + role * 1000;
            fevs.push_back(std::move(re));
        }
        for (int32_t euid : extra_uids) {
            SensorEvent sev;
            sev.is_inner = false;
            sev.code = 30005;
            const uint32_t u = static_cast<uint32_t>(euid);
            sev.param = {
                static_cast<uint8_t>(u & 0xFF),
                static_cast<uint8_t>((u >> 8) & 0xFF),
                static_cast<uint8_t>((u >> 16) & 0xFF),
                static_cast<uint8_t>((u >> 24) & 0xFF),
            };
            evs.push_back(std::move(sev));
        }
        evs.insert(evs.end(), fevs.begin(), fevs.end());
    }
    else if (topic == "persondet") parse_persondet_json(json, evs);
    else if (topic == "objdet") {
        std::lock_guard<std::mutex> lk(mtx_);
        parse_objdet_json(json, evs, &prev_ball_stuck_);
    } else if (topic == "charge") {
        double rel_x = 0.0, rel_y = 0.0;
        const bool ok_dock = parse_charge_json(json, rel_x, rel_y);
        std::lock_guard<std::mutex> lk(mtx_);
        mock_tof_.dock_visible = ok_dock;
        if (ok_dock) {
            mock_tof_.dock_rel_x = rel_x;
            mock_tof_.dock_rel_y = rel_y;
        }
    }
    if (cb_.on_event) {
        for (const auto& e : evs) cb_.on_event(e);
    }
}

void MockPerceptionBackend::inject_nav_write(int write_cmd, const std::vector<uint8_t>& data) {
    if (is_nav_sync_motor_cmd(write_cmd)) {
        if (cb_.on_mcu_write) cb_.on_mcu_write(write_cmd, data);
        return;
    }
    std::vector<SensorEvent> evs;
    map_nav_write_to_events(write_cmd, data, evs);
    if (cb_.on_event) {
        for (const auto& e : evs) cb_.on_event(e);
    }
}

} // namespace loona_hal
