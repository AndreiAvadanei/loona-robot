#pragma once

#include "loona_hal/alg_registry.hpp"
#include "loona_hal/mii_paths.hpp"
#include "loona_hal/material_db.hpp"

#include <atomic>
#include <cstdint>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace loona_hal {

struct VendorLibCheckResult {
    bool all_ok = false;
    std::vector<std::string> passed;
    std::vector<std::string> failed;
};

// Audits workflow.json ("display.on" MUST be false) and verifies that all clean offline vendor
// shared libraries in lib_dir dlopen cleanly and resolve every exact C++ ABI symbol.
VendorLibCheckResult check_clean_vendor_libs(const std::string& lib_dir,
                                             const std::string& workflow_json_path = "");

// Linux-only network namespace isolation (unshare(CLONE_NEWNET) + bring up loopback 'lo'):
// Keeps libvision_control.so internal 127.0.0.1:13579 ZMQ proxy working while exposing ZERO
// external LAN/Wi-Fi ports!
bool isolate_network_namespace(std::string& err);

struct SnapshotResult {
    bool ok = false;
    uint32_t width = 0;
    uint32_t height = 0;
    uint32_t frame_id = 0;
    size_t bytes = 0;
    std::string err;
};

struct H264StreamStatus {
    bool active = false;
    std::string socket_path;
    std::string resolution = "800x600";
    int fps = 20;
    uint64_t frames_sent = 0;
    uint32_t clients = 0;
};

struct FaceRegResult {
    bool ok = false;
    int rc = -1;
    int facedb_size = 0;
    std::string status; // "ok" | "duplicate" | "timeout" | "error"
    std::string err;
};

struct TofFrameSnapshot {
    bool valid = false;
    uint8_t streamcount = 0;
    int64_t ts_ms = 0;
    int16_t distances_mm[64]{};
    uint8_t statuses[64]{};
    bool dock_visible = false;
    double dock_rel_x = 0.0;
    double dock_rel_y = 0.0;
    std::string source;
};

// Callbacks from perception worker -> loona-hald IPC bridge
struct PerceptionBridgeCallbacks {
    std::function<void(const SensorEvent&)> on_event;
    std::function<bool(int read_cmd, std::vector<uint8_t>& out)> on_mcu_read;
    std::function<bool(int write_cmd, const std::vector<uint8_t>& data)> on_mcu_write;
    std::function<bool(const uint8_t* nv12_320x240)> on_vivideyes_frame;
};

class IPerceptionBackend {
public:
    virtual ~IPerceptionBackend() = default;

    virtual bool start(PerceptionBridgeCallbacks cb) = 0;
    virtual void stop() = 0;
    virtual bool is_mock() const = 0;

    virtual bool start_alg(uint32_t alg_id) = 0;
    virtual bool stop_alg(uint32_t alg_id) = 0;
    virtual std::vector<uint32_t> active_algs() const = 0;

    // Apply ordered alg_diff from BehaviorEngine (stop list then start list)
    void apply_alg_diff(const std::vector<uint32_t>& to_stop,
                        const std::vector<uint32_t>& to_start);

    // Forward charging-dock success/failure to libIMUCorrection.so (imucrt::set_charge_status)
    virtual void set_charge_status(bool ok) { (void)ok; }
    // Forward SLEEP/CHARGE_FG ToF laser sleep/wake to navi_algo_manager::sleep_tof_sensor/wakeUp_tof_sensor
    virtual void set_tof_sleep(bool sleeping) { (void)sleeping; }
    virtual bool is_tof_sleeping() const { return false; }
    // Forward CHARGE_FG/SLEEP non-suspend camera/ISP power-off (CameraOFF + gpio51=1)
    virtual void set_camera_sleep(bool sleeping) { (void)sleeping; }
    virtual bool is_camera_sleeping() const { return false; }

    // Native zero-collision 30 Hz VL53L5CX 8x8 ToF + dock-vision snapshot (direct from navi_algo_manager)
    virtual TofFrameSnapshot get_tof_snapshot() { return TofFrameSnapshot{}; }
    virtual void inject_tof_snapshot(const TofFrameSnapshot& snap) { (void)snap; }

    // Native Camera Snapshot / MJPEG Stream via VisionControl "video" (VioConsumerPlugin + libturbojpeg)
    virtual SnapshotResult capture_snapshot(const std::string& dst_path, int quality = 85, int timeout_ms = 600) {
        (void)dst_path; (void)quality; (void)timeout_ms;
        return SnapshotResult{false, 0, 0, 0, 0, "unsupported"};
    }
    virtual bool set_camera_stream(bool enable, const std::string& dst_path, int fps = 5, int quality = 80) {
        (void)enable; (void)dst_path; (void)fps; (void)quality;
        return false;
    }

    // Native Hardware H.264 VENC Stream via VisionControl "streamer" (Horizon X3M VENC -> UDS broadcaster)
    virtual bool set_h264_stream(bool enable,
                                 const std::string& sock_path = "/tmp/loona_cam_h264.sock",
                                 const std::string& resolution = "800x600",
                                 int fps = 20) {
        (void)enable; (void)sock_path; (void)resolution; (void)fps;
        return false;
    }
    virtual H264StreamStatus get_h264_status() const { return H264StreamStatus{}; }

    // Native Face Enrollment & DB Management via VisionControl::register_face / set_param(delete)
    virtual FaceRegResult register_face(const std::string& uid, int timeout_ms = 5000, int role = -1) {
        (void)uid; (void)timeout_ms; (void)role;
        return FaceRegResult{false, -1, 0, "error", "unsupported"};
    }
    virtual bool delete_face(const std::string& uid, int& out_db_size) {
        (void)uid; out_db_size = 0;
        return false;
    }
    virtual int get_facedb_size() { return 0; }
    virtual void set_face_role(int32_t uid, int role) { (void)uid; (void)role; }
    virtual void reload_face_roles(const std::string& face_call_cfg_path) { (void)face_call_cfg_path; }

    // Kernel Suspend-to-RAM coordination: CameraOFF + ToF sleep before rtcwake; CameraON + ToF wake after
    // (or keep_camera_sleep=true to clear suspended without waking camera/ToF when staying in CHARGE_FG)
    virtual bool prepare_suspend(bool suspend, bool keep_camera_sleep = false) {
        (void)suspend; (void)keep_camera_sleep;
        return true;
    }

    // Offline injection hooks (used by --mock-perception tests & CLI)
    virtual void inject_vision_json(const std::string& topic, const std::string& json) {
        (void)topic; (void)json;
    }
    virtual void inject_nav_write(int write_cmd, const std::vector<uint8_t>& data) {
        (void)write_cmd; (void)data;
    }
};

struct RealPerceptionConfig {
    std::string vendor_lib_dir = detect_mii_app_dir() + "/lib";
    std::string workflow_json  = detect_mii_app_dir() + "/solution_configs/workflow.json";
    std::string lang_code      = "en"; // used by EarPrompt (320..327) /tmp/ear_hint_audio/<lang>_<name>
    bool enable_vision         = true;
    bool enable_navigation     = true;
    bool enable_vivideyes      = true;
    bool enable_games          = true;
    bool enable_visual_calib   = true;
    int default_face_role      = -1; // -1=none, 0=PAPA..4=FRIEND fallback for known faces without role
    std::unordered_map<int32_t, int> face_roles; // uid -> role (0..4)
};

// Exact callback dispatchers for libloona_game.so (305..311), libIMUCorrection.so (422),
// and EarPrompt (320..327) — shared by RealPerceptionBackend and unit tests.
void dispatch_bullfight_cb(int32_t state,
                           int32_t dist,
                           int32_t l_wheel,
                           int32_t r_wheel,
                           const PerceptionBridgeCallbacks& cb,
                           bool sleep_between_wheels = true);
void dispatch_hacking_cb(int32_t state,
                         int32_t angle,
                         const PerceptionBridgeCallbacks& cb);
void dispatch_laser_cb(int32_t state,
                       int32_t angle,
                       int32_t dist,
                       bool& close_armed,
                       const PerceptionBridgeCallbacks& cb,
                       bool sleep_between_cmds = true);
void dispatch_imu_corr_read(int mcu_cmd,
                            float& out_first,
                            float& out_second,
                            const PerceptionBridgeCallbacks& cb);
void dispatch_imu_corr_write(int mcu_cmd,
                             float first,
                             float second,
                             const PerceptionBridgeCallbacks& cb);
bool build_ear_prompt_event(uint32_t alg_id,
                            const std::string& lang_code,
                            SensorEvent& out_ev);

// Real AArch64 runtime loader & ABI bridge for clean vendor .so libraries
// (libvision_control.so, libNavigation_algorithm.so, libvivideyes.so, libalgorithm_fastdds.so).
class RealPerceptionBackend final : public IPerceptionBackend {
public:
    explicit RealPerceptionBackend(RealPerceptionConfig cfg = {});
    ~RealPerceptionBackend() override;

    bool start(PerceptionBridgeCallbacks cb) override;
    void stop() override;
    bool is_mock() const override { return false; }

    bool start_alg(uint32_t alg_id) override;
    bool stop_alg(uint32_t alg_id) override;
    std::vector<uint32_t> active_algs() const override;
    void set_charge_status(bool ok) override;
    void set_tof_sleep(bool sleeping) override;
    bool is_tof_sleeping() const override;
    void set_camera_sleep(bool sleeping) override;
    bool is_camera_sleeping() const override;
    TofFrameSnapshot get_tof_snapshot() override;
    SnapshotResult capture_snapshot(const std::string& dst_path, int quality = 85, int timeout_ms = 600) override;
    bool set_camera_stream(bool enable, const std::string& dst_path, int fps = 5, int quality = 80) override;
    bool set_h264_stream(bool enable,
                         const std::string& sock_path = "/tmp/loona_cam_h264.sock",
                         const std::string& resolution = "800x600",
                         int fps = 20) override;
    H264StreamStatus get_h264_status() const override;
    FaceRegResult register_face(const std::string& uid, int timeout_ms = 5000, int role = -1) override;
    bool delete_face(const std::string& uid, int& out_db_size) override;
    int get_facedb_size() override;
    void set_face_role(int32_t uid, int role) override;
    void reload_face_roles(const std::string& face_call_cfg_path) override;
    bool prepare_suspend(bool suspend, bool keep_camera_sleep = false) override;

private:
    void stop_locked();
    bool stop_alg_locked(uint32_t alg_id);
    void power_down_camera_locked();
    void power_up_camera_locked();

    struct Impl;
    RealPerceptionConfig cfg_;
    std::unique_ptr<Impl> impl_;
};

// Full offline simulator (--mock-perception) supporting all 99 alg_ids, VividEyes synthetic
// 320x240 NV12 frames, timer threads, vision JSON parsing, and NavigationRead/Write RPC tests.
class MockPerceptionBackend final : public IPerceptionBackend {
public:
    MockPerceptionBackend();
    ~MockPerceptionBackend() override;

    bool start(PerceptionBridgeCallbacks cb) override;
    void stop() override;
    bool is_mock() const override { return true; }

    bool start_alg(uint32_t alg_id) override;
    bool stop_alg(uint32_t alg_id) override;
    std::vector<uint32_t> active_algs() const override;
    void set_tof_sleep(bool sleeping) override;
    bool is_tof_sleeping() const override;
    void set_camera_sleep(bool sleeping) override;
    bool is_camera_sleeping() const override;
    TofFrameSnapshot get_tof_snapshot() override;
    void inject_tof_snapshot(const TofFrameSnapshot& snap) override;
    SnapshotResult capture_snapshot(const std::string& dst_path, int quality = 85, int timeout_ms = 600) override;
    bool set_camera_stream(bool enable, const std::string& dst_path, int fps = 5, int quality = 80) override;
    bool set_h264_stream(bool enable,
                         const std::string& sock_path = "/tmp/loona_cam_h264.sock",
                         const std::string& resolution = "800x600",
                         int fps = 20) override;
    H264StreamStatus get_h264_status() const override;
    FaceRegResult register_face(const std::string& uid, int timeout_ms = 5000, int role = -1) override;
    bool delete_face(const std::string& uid, int& out_db_size) override;
    int get_facedb_size() override;
    void set_face_role(int32_t uid, int role) override;
    void reload_face_roles(const std::string& face_call_cfg_path) override;
    bool prepare_suspend(bool suspend, bool keep_camera_sleep = false) override;

    void inject_vision_json(const std::string& topic, const std::string& json) override;
    void inject_nav_write(int write_cmd, const std::vector<uint8_t>& data) override;

private:
    void vivideyes_mock_loop();

    PerceptionBridgeCallbacks cb_;
    std::atomic<bool> running_{false};
    mutable std::mutex mtx_;
    std::unordered_set<uint32_t> active_;
    std::unordered_set<std::string> mock_faces_;
    std::unordered_map<int32_t, int> mock_roles_;
    bool mock_suspended_ = false;
    uint32_t mock_frame_id_ = 0;

    std::mutex vivid_lifecycle_mtx_; // serializes VividEyes mock thread start/stop
    std::atomic<bool> vivid_running_{false};
    std::thread vivid_thr_;
    bool prev_ball_stuck_ = false;
    std::atomic<bool> tof_sleeping_{false};
    std::atomic<bool> camera_sleeping_{false};
    bool mock_tof_injected_ = false;
    TofFrameSnapshot mock_tof_{};
    uint8_t mock_tof_sc_ = 0;

    struct MockH264State;
    std::unique_ptr<MockH264State> mock_h264_;
};

} // namespace loona_hal
