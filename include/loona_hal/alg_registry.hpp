#pragma once

#include "loona_hal/sensor_filters.hpp"

#include <cstdint>
#include <string>
#include <vector>

namespace loona_hal {

enum class AlgCategory : uint8_t {
    Vision,         // libvision_control.so solution (facerec/persondet/objdet/charge/laser/superfeat)
    VividEyes,      // libvivideyes.so procedural eyes (alg_id=7, requires is_mp4=0)
    NavDetection,   // navi_algo_manager::start_perception + start_detection (101..122)
    NavFunction,    // navi_algo_manager::run_function (201..202)
    NavExploration, // navi_algo_manager::start_pattern/start_exploration (319, 401..431)
    Game,           // libloona_game.so (FightMer 305..307, Hacking 308/311, LaserTrack 309/310)
    Timer,          // Timers (315/317/318 1s Medal, 328..330 Fishing rhythm gates in BehaviorEngine, 331->71008)
    VoiceLocal,     // Local-only VAD/voice hook (301..303, 304 YawAngle DOA in BehaviorEngine, 312..314, 316) - ZERO cloud!
    EarPrompt,      // Ear multi-turn fix prompts (320..327)
    VisualCalib,    // libIMUCorrection.so (422)
    CameraFps,      // /usr/sbin/set_camera_fps.sh 30/20 (501, attr=3)
    LegacyNoop,     // Unused/exhibition/stub IDs (10, 119, 203, 426, 901)
};

struct AlgDescriptor {
    uint32_t alg_id       = 0;
    const char* name      = "";
    uint32_t attr_id      = 0; // bit 0: continuous, bit 1: high-priority
    AlgCategory category  = AlgCategory::LegacyNoop;
    const char* param_str = ""; // VisionControl solution name (if Vision)
    int32_t sub_type      = 0;  // DETECTION_TYPE / EXPLORATION_TYPE / FUNCTION_TYPE
    bool needs_pattern      = false; // true = P+E (start_pattern + start_exploration)
    bool toggle_action      = false; // true = VisionReadPerson::start/stop_action (alg_id=3)
    bool toggle_foot        = false; // true = foot:true on start (unused in stock; 405 uses invert_foot_toggle)
    bool toggle_odom_0x48   = false; // true = MCU cmd 0x48 on start/stop (430, 431)
    bool toggle_follow_0x47 = false; // true = MCU cmd 0x47 on start/stop (405, 410, 413)
    bool invert_foot_toggle = false; // true = stop_foot() on start, start_foot() on stop (alg_id=405)
};

// Complete table of all 99 material.db algorithm rows + binary-only 316 (100 entries)
const std::vector<AlgDescriptor>& all_alg_descriptors();
const AlgDescriptor* find_alg_descriptor(uint32_t alg_id);
// Sort alg IDs into safe AlgCaller teardown order: superfeat (11) first, normal desc, high-priority desc.
void sort_algs_stop_order(std::vector<uint32_t>& ids);

// Exact mapping of NavigationWrite::write_entry (0xfa5f10, cmds 5..85) -> SensorEvents.
// Sets *action_toggle_out to +1 (start_action) or -1 (stop_action) on WRITE_CMD 10, else 0.
// Sets *cached_yaw_out if WRITE_CMD 37 updates target yaw.
void map_nav_write_to_events(int write_cmd,
                             const std::vector<uint8_t>& data,
                             std::vector<SensorEvent>& out,
                             int* action_toggle_out = nullptr,
                             bool* has_yaw_out = nullptr,
                             int16_t* yaw_deg_out = nullptr);

// Returns true if write_cmd is one of the 9 synchronous low-latency MCU actuator commands
// (1, 2, 3, 4, 13, 14, 38, 45, 46) or direct wheel turn (18).
bool is_nav_sync_motor_cmd(int write_cmd);

// Exact VisionRead* FastDDS JSON parsers matching VisionReadFace / VisionReadPerson / VisionReadGameBall
// Note (verified VisionReadFace::callback_sub @ vision_perception.clean.c:1221, 1523):
//   - face_disappear == 1 is ignored; face_disappear == 2 emits 31000 (FACE_DISAPPEAR).
//   - is_simlar == 0 means KNOWN face (30005 + 4B LE uid + role 32005..36005); != 0 means STRANGER (31005).
//   - Scans face_info[] array; largest-bbox known face takes priority over strangers.
void parse_facerec_json(const std::string& json,
                        int known_face_role, // -1=none, 0=PAPA..4=FRIEND
                        std::vector<SensorEvent>& out,
                        std::vector<int32_t>* extra_known_uids_out = nullptr);
void parse_persondet_json(const std::string& json, std::vector<SensorEvent>& out);
// Stateful overload edge-triggers STUCK (20012) ONLY on false -> true (VisionReadGameBall @ 12788).
void parse_objdet_json(const std::string& json, std::vector<SensorEvent>& out, bool* prev_stuck = nullptr);

// Exact FastDDS "charge" topic parser matching SmartPlugin::SendChargeStationResult
// (libsmartplugin.so @ 0xf06a0), Vision::parse_charge_data / update_charge_data
// (libself_charging.so @ 0xfdf88 / 0xfa5a8), Utils::rotate_vision (0xf4be8), and
// ObjectDetect::UpdateStationVisionFusion (0xca980).
// Decodes robot-frame dock position (x forward m, y left m). Returns true iff valid.
bool parse_charge_json(const std::string& json, double& out_rel_x, double& out_rel_y);

} // namespace loona_hal
