#include "loona_hal/alg_registry.hpp"
#include "loona_hal/ipc_server.hpp"
#include "loona_hal/spi_protocol.hpp"

#include <algorithm>
#include <cerrno>
#include <climits>
#include <cmath>
#include <cstdlib>
#include <unordered_map>

namespace loona_hal {

namespace {

SensorEvent mk_resp(int32_t code) {
    SensorEvent e;
    e.is_inner = false;
    e.code = code;
    return e;
}

SensorEvent mk_inner(int32_t code) {
    SensorEvent e;
    e.is_inner = true;
    e.code = code;
    return e;
}

const std::vector<AlgDescriptor> kAllAlgs = {
    // Group 1: Vision & Perception (1..11)
    {  1, "ALG_CALLER_TYPE_FACE_RECOGNITION",       0, AlgCategory::Vision,      "facerec",   0, false, false, false, false},
    {  2, "ALG_CALLER_TYPE_BODY_RECOGNITION",       0, AlgCategory::Vision,      "persondet", 0, false, false, false, false},
    {  3, "ALG_CALLER_TYPE_GESTURE_RECOGNITION",    0, AlgCategory::Vision,      "persondet", 0, false, true,  false, false},
    {  4, "ALG_CALLER_TYPE_GAMEBALL_RECOGNITION",   0, AlgCategory::Vision,      "objdet",    0, false, false, false, false},
    {  5, "ALG_CALLER_TYPE_CHARGE_RECOGNITION",     0, AlgCategory::Vision,      "charge",    0, false, false, false, false, false, false},
    {  6, "ALG_CALLER_TYPE_FOOT_RECOGNITION",       0, AlgCategory::Vision,      "persondet", 0, false, false, false, false, false, false},
    {  7, "ALG_CALLER_TYPE_CHASE_BALL_RECOGNITION", 0, AlgCategory::VividEyes,   "",          0, false, false, false, false, false, false},
    {  8, "ALG_CALLER_TYPE_FIGHT_BULL_RECOGNITION", 0, AlgCategory::Vision,      "objdet",    0, false, false, false, false},
    {  9, "ALG_CALLER_TYPE_LASER_RECOGNITION",      0, AlgCategory::Vision,      "laser",     0, false, false, false, false},
    { 10, "ALG_CALLER_TYPE_ICON_RECOGNITION",       0, AlgCategory::LegacyNoop,  "icon",      0, false, false, false, false},
    { 11, "ALG_CALLER_TYPE_SUPERFEAT_RECOGNITION",  0, AlgCategory::Vision,      "superfeat", 0, false, false, false, false},

    // Group 2: Navigation Perceptions & Detections (101..122)
    {101, "ALG_CALLER_TYPE_DETECTION_CLIFF",                     0, AlgCategory::NavDetection, "",  1, false, false, false, false},
    {102, "ALG_CALLER_TYPE_DETECTION_OBS",                       0, AlgCategory::NavDetection, "",  3, false, false, false, false},
    {103, "ALG_CALLER_TYPE_DETECTION_VISION_FACE",               0, AlgCategory::NavDetection, "",  4, false, false, false, false},
    {104, "ALG_CALLER_TYPE_DETECTION_TINY_OBS",                  0, AlgCategory::NavDetection, "",  5, false, false, false, false},
    {105, "ALG_CALLER_TYPE_DETECTION_VISION_BODY",               0, AlgCategory::NavDetection, "",  6, false, false, false, false},
    {106, "ALG_CALLER_TYPE_DETECTION_VISION_CODE_BALL",          0, AlgCategory::NavDetection, "",  7, false, false, false, false},
    {107, "ALG_CALLER_TYPE_DETECTION_SUDDEN_OBS",                0, AlgCategory::NavDetection, "",  8, false, false, false, false},
    {108, "ALG_CALLER_TYPE_DETECTION_HOLD_CODE_BALL",            0, AlgCategory::NavDetection, "",  9, false, false, false, false},
    {109, "ALG_CALLER_TYPE_DETECTION_HAND",                      0, AlgCategory::NavDetection, "", 10, false, false, false, false},
    {110, "ALG_CALLER_TYPE_DETECTION_VISION_BODY_ONLY",          0, AlgCategory::NavDetection, "", 11, false, false, false, false},
    {111, "ALG_CALLER_TYPE_DETECTION_VISION_STATION",            0, AlgCategory::NavDetection, "", 12, false, false, false, false},
    {112, "ALG_CALLER_TYPE_DETECTION_FOOT",                      0, AlgCategory::NavDetection, "", 13, false, false, false, false},
    {113, "ALG_CALLER_TYPE_DETECTION_VISION_FOOT",               0, AlgCategory::NavDetection, "", 14, false, false, false, false},
    {114, "ALG_CALLER_TYPE_DETECTION_VISION_BODY_AND_FACE",      0, AlgCategory::NavDetection, "", 15, false, false, false, false},
    {115, "ALG_CALLER_TYPE_DETECTION_VISION_BODY_AND_FACE_V1",   0, AlgCategory::NavDetection, "", 16, false, false, false, false},
    {116, "ALG_CALLER_TYPE_DETECTION_VISION_CODE_BALL_CORNER",   0, AlgCategory::NavDetection, "", 17, false, false, false, false},
    {117, "ALG_CALLER_TYPE_DETECTION_SCRIPT_YAW",                0, AlgCategory::NavDetection, "", 18, false, false, false, false},
    {118, "ALG_CALLER_TYPE_DETECTION_SCRIPT_YAW_BIG",            0, AlgCategory::NavDetection, "", 18, false, false, false, false},
    {119, "ALG_CALLER_TYPE_DETECTION_CHARGING_CODE",             0, AlgCategory::LegacyNoop,   "",  0, false, false, false, false},
    {120, "ALG_CALLER_TYPE_DETECTION_VISION_LOONA",              0, AlgCategory::NavDetection, "", 21, false, false, false, false},
    {121, "ALG_CALLER_TYPE_DETECTION_VISION_PET",                0, AlgCategory::NavDetection, "", 22, false, false, false, false},
    {122, "ALG_CALLER_TYPE_DETECTION_VISION_RELOCALIZATION",     0, AlgCategory::NavDetection, "", 23, false, false, false, false},

    // Group 3: Navigation Sync Functions (201..203)
    {201, "ALG_CALLER_TYPE_FUNCTION_TINY_OBS_DETECT",  0, AlgCategory::NavFunction, "", 1, false, false, false, false},
    {202, "ALG_CALLER_TYPE_FUNCTION_CODE_BALL_DETECT", 0, AlgCategory::NavFunction, "", 3, false, false, false, false},
    {203, "ALG_CALLER_TYPE_FUNCTION_CLOSE_TOF",        1, AlgCategory::LegacyNoop,  "", 0, false, false, false, false},

    // Group 4: Local Voice Hooks, Games, Timers & Ear Prompts (301..331 incl. binary-only 316)
    {301, "ALG_CALLER_TYPE_VOICE_1",                 0, AlgCategory::VoiceLocal, "", 1, false, false, false, false},
    {302, "ALG_CALLER_TYPE_VOICE_2",                 0, AlgCategory::VoiceLocal, "", 2, false, false, false, false},
    {303, "ALG_CALLER_TYPE_VOICE_3",                 0, AlgCategory::VoiceLocal, "", 3, false, false, false, false},
    {304, "ALG_CALLER_TYPE_YAW_ANGLE",               0, AlgCategory::VoiceLocal, "", 4, false, false, false, false},
    {305, "ALG_CALLER_TYPE_BULLFIGHT_START_DETECT",  0, AlgCategory::Game,       "fightmer", 0, false, false, false, false},
    {306, "ALG_CALLER_TYPE_BULLFIGHT_ADJUST_ANGLE",  0, AlgCategory::Game,       "fightmer", 1, false, false, false, false},
    {307, "ALG_CALLER_TYPE_BULLFIGHT_DOUBLE_CHECK",  0, AlgCategory::Game,       "fightmer", 0, false, false, false, false},
    {308, "ALG_CALLER_TYPE_HITHAND_START_DETECT",    0, AlgCategory::Game,       "hithand",  0, false, false, false, false},
    {309, "ALG_CALLER_TYPE_LASER_START_DETECT",      0, AlgCategory::Game,       "laser",    0, false, false, false, false},
    {310, "ALG_CALLER_TYPE_LASER_START_FOLLOW",      0, AlgCategory::Game,       "laser",    1, false, false, false, false},
    {311, "ALG_CALLER_TYPE_HITHAND_START_FOLLOW",    0, AlgCategory::Game,       "hithand",  1, false, false, false, false},
    {312, "ALG_CALLER_TYPE_LISTEN_ACTIVELY_EFFECT",  1, AlgCategory::VoiceLocal, "", 12, false, false, false, false},
    {313, "ALG_CALLER_TYPE_LISTEN_ACTIVELY_START",   1, AlgCategory::VoiceLocal, "", 13, false, false, false, false},
    {314, "ALG_CALLER_TYPE_LISTEN_ACTIVELY_STOP",    0, AlgCategory::VoiceLocal, "", 14, false, false, false, false},
    {315, "ALG_CALLER_FOLLOW_TIMER",                 1, AlgCategory::Timer,      "follow", 1000, false, false, false, false, false, false},
    {316, "ALG_CALLER_TYPE_VOICE_START_WHEN_END",    0, AlgCategory::VoiceLocal, "",         16, false, false, false, false, false, false},
    {317, "ALG_CALLER_TOUCH_TIMER",                  1, AlgCategory::Timer,      "touch",  1000, false, false, false, false, false, false},
    {318, "ALG_CALLER_WATCHING_BALL_TIMER",          1, AlgCategory::Timer,      "ball1s", 1000, false, false, false, false, false, false},
    {319, "ALG_CALLER_FACING_PERSON",                0, AlgCategory::NavExploration, "persondet", 12, false, false, false, false},
    {320, "ALG_CALLER_TYPE_ROTATE_L_CW_2",           1, AlgCategory::EarPrompt,  "", 320, false, false, false, false},
    {321, "ALG_CALLER_TYPE_ROTATE_L_CW_1",           1, AlgCategory::EarPrompt,  "", 321, false, false, false, false},
    {322, "ALG_CALLER_TYPE_ROTATE_L_CCW_2",          1, AlgCategory::EarPrompt,  "", 322, false, false, false, false},
    {323, "ALG_CALLER_TYPE_ROTATE_L_CCW_1",          1, AlgCategory::EarPrompt,  "", 323, false, false, false, false},
    {324, "ALG_CALLER_TYPE_ROTATE_R_CW_2",           1, AlgCategory::EarPrompt,  "", 324, false, false, false, false},
    {325, "ALG_CALLER_TYPE_ROTATE_R_CW_1",           1, AlgCategory::EarPrompt,  "", 325, false, false, false, false},
    {326, "ALG_CALLER_TYPE_ROTATE_R_CCW_2",          1, AlgCategory::EarPrompt,  "", 326, false, false, false, false},
    {327, "ALG_CALLER_TYPE_ROTATE_R_CCW_1",          1, AlgCategory::EarPrompt,  "", 327, false, false, false, false},
    {328, "ALG_CALLER_TYPE_FISH_EASY_TIMING",        0, AlgCategory::Timer,      "fish_easy", 10860, false, false, false, false},
    {329, "ALG_CALLER_TYPE_FISH_MEDIUM_TIMING",      0, AlgCategory::Timer,      "fish_med",   7500, false, false, false, false},
    {330, "ALG_CALLER_TYPE_FISH_HARD_TIMING",        0, AlgCategory::Timer,      "fish_hard",  5000, false, false, false, false},
    {331, "ALG_CALLER_TYPE_FISH_RANDOM_TO_READY",    0, AlgCategory::Timer,      "fish_ready", 4500, false, false, false, false},

    // Group 5: Navigation Motion, Exploration, Follow, Self-Charging & Teleop (401..431)
    {401, "ALG_CALLER_TYPE_EXPLORATION",                      0, AlgCategory::NavExploration, "",  1, true,  false, false, false},
    {402, "ALG_CALLER_TYPE_APPROACH_TINY_OBS",                0, AlgCategory::NavExploration, "",  8, false, false, false, false},
    {403, "ALG_CALLER_TYPE_APPROACH_COMMON_OBS",              0, AlgCategory::NavExploration, "",  9, false, false, false, false},
    {404, "ALG_CALLER_TYPE_APPROACH_CLIFF_OBS",               0, AlgCategory::NavExploration, "", 11, false, false, false, false},
    {405, "ALG_CALLER_TYPE_INTERACTION",                      0, AlgCategory::NavExploration, "", 16, true,  false, false, false, true,  true },
    {406, "ALG_CALLER_TYPE_FOLLOW_FACE_BEGINNER_GUIDE",       0, AlgCategory::NavExploration, "", 18, false, false, false, false, false, false},
    {407, "ALG_CALLER_TYPE_INTERACTION_FACE",                 0, AlgCategory::NavExploration, "", 19, true,  false, false, false, false, false},
    {408, "ALG_CALLER_TYPE_FOLLOW_FACE_GROUND",               0, AlgCategory::NavExploration, "", 20, false, false, false, false, false, false},
    {409, "ALG_CALLER_TYPE_APPROACH_CODE_BALL",               0, AlgCategory::NavExploration, "", 21, false, false, false, false, false, false},
    {410, "ALG_CALLER_TYPE_INTERACTION_CODE_BALL_TRACKING",   0, AlgCategory::NavExploration, "", 22, true,  false, false, false, true,  false},
    {411, "ALG_CALLER_TYPE_APPROACH_BODY",                    0, AlgCategory::NavExploration, "", 23, false, false, false, false, false, false},
    {412, "ALG_CALLER_TYPE_APPROACH_CODE_BALL_AIR",           0, AlgCategory::NavExploration, "", 24, false, false, false, false, false, false},
    {413, "ALG_CALLER_TYPE_EXPLORATION_EDGE_LEFT",            0, AlgCategory::NavExploration, "", 25, true,  false, false, false, true,  false},
    {414, "ALG_CALLER_TYPE_EXPLORATION_EDGE_RIGHT",           0, AlgCategory::NavExploration, "", 26, true,  false, false, false},
    {415, "ALG_CALLER_TYPE_SELF_CHARGING",                    0, AlgCategory::NavExploration, "", 27, false, false, false, false},
    {416, "ALG_CALLER_TYPE_APPROACH_STATION",                 0, AlgCategory::NavExploration, "", 28, false, false, false, false},
    {417, "ALG_CALLER_TYPE_APPROACH_FOOT",                    0, AlgCategory::NavExploration, "", 29, false, false, false, false},
    {418, "ALG_CALLER_TYPE_INTERACTION_FACE_SHOW",            0, AlgCategory::NavExploration, "", 30, true,  false, false, false},
    {419, "ALG_CALLER_TYPE_APPROACH_KEEP_BODY",               0, AlgCategory::NavExploration, "", 31, false, false, false, false},
    {420, "ALG_CALLER_TYPE_INTERACTION_FACE_KEEP",            0, AlgCategory::NavExploration, "", 32, true,  false, false, false},
    {421, "ALG_CALLER_TYPE_FOLLOW_CODE_BALL",                 0, AlgCategory::NavExploration, "", 33, true,  false, false, false},
    {422, "ALG_CALLER_TYPE_VISUAL_CALIBRATION",               0, AlgCategory::VisualCalib,    "",  0, false, false, false, false},
    {423, "ALG_CALLER_TYPE_FOLLOW_SMALL_OBS",                 0, AlgCategory::NavExploration, "", 34, true,  false, false, false},
    {424, "ALG_CALLER_TYPE_FOLLOW_YAW",                       0, AlgCategory::NavExploration, "", 35, true,  false, false, false},
    {425, "ALG_CALLER_TYPE_FOLLOW_STATION",                   0, AlgCategory::NavExploration, "", 36, false, false, false, false},
    {426, "ALG_CALLER_TYPE_FOLLOW_CHARGING_CODE",             0, AlgCategory::LegacyNoop,     "",  0, false, false, false, false},
    {427, "ALG_CALLER_TYPE_FOLLOW_LOONA",                     0, AlgCategory::NavExploration, "", 38, true,  false, false, false},
    {428, "ALG_CALLER_TYPE_APPROACH_LOONA",                   0, AlgCategory::NavExploration, "", 39, true,  false, false, false},
    {429, "ALG_CALLER_TYPE_INTERACTION_LOONA_TRACKING",       0, AlgCategory::NavExploration, "", 40, true,  false, false, false},
    {430, "ALG_CALLER_TYPE_TELEOPERATION",                    0, AlgCategory::NavExploration, "", 41, false, false, false, true },
    {431, "ALG_CALLER_TYPE_EXPLORATION_DIRECTION",            0, AlgCategory::NavExploration, "", 42, false, false, false, true },

    // Group 6: Camera Frame Rate & Exhibition (501, 901)
    {501, "ALG_CALLER_TYPE_HIGH_FRAME_RATE",      3, AlgCategory::CameraFps,  "", 30, false, false, false, false},
    {901, "ALG_CALLER_TYPE_BODY_DETECTION_TIMER", 1, AlgCategory::LegacyNoop, "",  0, false, false, false, false},
};

} // namespace

const std::vector<AlgDescriptor>& all_alg_descriptors() {
    return kAllAlgs;
}

const AlgDescriptor* find_alg_descriptor(uint32_t alg_id) {
    static const std::unordered_map<uint32_t, const AlgDescriptor*> kById = []() {
        std::unordered_map<uint32_t, const AlgDescriptor*> m;
        for (const auto& d : kAllAlgs) m[d.alg_id] = &d;
        return m;
    }();
    auto it = kById.find(alg_id);
    return (it == kById.end()) ? nullptr : it->second;
}

void sort_algs_stop_order(std::vector<uint32_t>& ids) {
    auto rank = [](uint32_t id) -> int {
        if (id == 11U) return 0; // superfeat first so nav_feat stops before nav teardown
        const AlgDescriptor* d = find_alg_descriptor(id);
        return (d && (d->attr_id & 2U) != 0) ? 2 : 1; // normal desc (1) before high-priority desc (2)
    };
    std::sort(ids.begin(), ids.end(), [&](uint32_t a, uint32_t b) {
        const int ra = rank(a);
        const int rb = rank(b);
        if (ra != rb) return ra < rb;
        return a > b;
    });
}

bool is_nav_sync_motor_cmd(int write_cmd) {
    // Verified NavigationWrite::write (0xfa54e0) + write_entry direct SPI cmds:
    //   1..4, 13, 14, 18 (0x09), 29/30 (0x01 22B), 38 (0x15), 45/46 (0x11/0x12)
    switch (write_cmd) {
        case 1: case 2: case 3: case 4:
        case 13: case 14: case 18:
        case 29: case 30:
        case 38: case 45: case 46:
            return true;
        default:
            return false;
    }
}

void map_nav_write_to_events(int write_cmd,
                             const std::vector<uint8_t>& data,
                             std::vector<SensorEvent>& out,
                             int* action_toggle_out,
                             bool* has_yaw_out,
                             int16_t* yaw_deg_out) {
    if (action_toggle_out) *action_toggle_out = 0;
    if (has_yaw_out) *has_yaw_out = false;
    const int16_t param = (data.size() >= 2) ? read_le16(data.data())
                                             : (data.size() == 1 ? static_cast<int16_t>(data[0]) : 0);

    switch (write_cmd) {
        case 5:  if (param > 0) out.push_back(mk_resp(20000)); break; // MINI_OBSTACLE
        case 7:  if (param > 0) out.push_back(mk_resp(20001)); break; // SUDDEN_OBSTACLE
        case 8:  if (param == 1) out.push_back(mk_resp(20008)); break; // EDGE (cliff)
        case 10: if (action_toggle_out) *action_toggle_out = (param == 1) ? 1 : -1; break;
        case 11: if (param == 1) out.push_back(mk_resp(20011)); break; // APPROACH_SUCCESS
        case 21: if (param == 1) out.push_back(mk_resp(31000)); break; // FACE_DISAPPEAR
        case 22: if (param == 1) out.push_back(mk_resp(31006)); break; // face away
        case 23: if (param == 1) out.push_back(mk_resp(31002)); break; // HUMANOID_DISAPPEAR
        case 24: if (param == 1) out.push_back(mk_resp(30025)); break; // ROAD_BLOCK
        case 27: if (param == 1) out.push_back(mk_resp(30006)); break; // face near
        // Note: WRITE_CMD 29 & 30 are handled synchronously via SPI cmd_id=0x01 22B payloads (is_nav_sync_motor_cmd)
        case 31: if (param == 1) out.push_back(mk_resp(32002)); break; // body stay
        case 32: if (param == 1) out.push_back(mk_resp(32000)); break; // face stay
        case 33: if (param == 1) out.push_back(mk_resp(30024)); break; // TURN_RIGHT
        case 34: if (param == 1) out.push_back(mk_resp(30023)); break; // TURN_LEFT
        case 35: if (param == 1) out.push_back(mk_resp(21000)); break; // OBSTACLES_DISAPPEAR
        case 37:
            if (has_yaw_out) *has_yaw_out = true;
            if (yaw_deg_out) *yaw_deg_out = param;
            break;
        case 39:
            if (param == 1) out.push_back(mk_resp(30026));      // GAME_BALL_DETECTED (land)
            else if (param == 2) out.push_back(mk_resp(32026)); // GAME_BALL_IN_HAND (air)
            break;
        case 40: if (param == 1) out.push_back(mk_resp(31026)); break; // GAME_BALL_DISAPPEAR
        case 41: if (param == 1) out.push_back(mk_resp(33026)); break; // GAME_BALL_IN_BODY
        case 42: if (param == 1) out.push_back(mk_resp(35026)); break; // GAME_BALL_STILL
        case 43: if (param == 1) out.push_back(mk_resp(20011)); break; // APPROACH_SUCCESS
        case 44: out.push_back(mk_resp(param == 1 ? 32030 : 33030)); break; // HAND_CLOSE / HAND_FAR
        case 47: if (param == 1) out.push_back(mk_resp(20011)); break;
        case 48: if (param == 1) out.push_back(mk_resp(34026)); break; // GAME_BALL_FARAWAY
        case 49: out.push_back(mk_resp(param == 1 ? 30050 : 31050)); break; // CHARGE_BASE / DISAPPEAR
        case 50: if (param > 0) out.push_back(mk_resp(31050)); break; // CHARGE_BASE_DISAPPEAR (0xfa7334: param > 0)
        case 51: if (param == 1) out.push_back(mk_resp(30051)); break; // CHARGE_BASE_LOCK
        case 52: if (param == 1) out.push_back(mk_resp(20011)); break;
        case 53: if (param == 1) out.push_back(mk_resp(30052)); break; // FIND_FOOT
        case 54: if (param == 1) out.push_back(mk_resp(31052)); break; // FOOT_DISAPPEAR
        case 55: if (param == 1) out.push_back(mk_resp(20011)); break;
        case 56: if (param == 1) out.push_back(mk_resp(21000)); break;
        case 57: if (param == 1) out.push_back(mk_resp(20011)); break;
        case 58:
            // Exact NavigationWrite::write_entry @ 0xfa880c..0xfaa150:
            // param != 0 emits 30000 PLUS: 1 -> 31001, 2 -> 32001, 3 -> 30001!
            if (param != 0) {
                out.push_back(mk_resp(30000)); // FACE_DETECTED
                if (param == 1) out.push_back(mk_resp(31001));
                else if (param == 2) out.push_back(mk_resp(32001));
                else if (param == 3) out.push_back(mk_resp(30001));
            }
            break;
        case 60:
            if (param != 0) {
                out.push_back(mk_resp(30002)); // HUMANOID_DETECTED
                if (param == 1) out.push_back(mk_resp(31003));      // CLOSE_HUMANOID
                else if (param == 3) out.push_back(mk_resp(30003));
            }
            break;
        case 61: if (param == 1) out.push_back(mk_resp(10032)); break; // SUCCESS_DISPLACEMENT
        case 62: if (param == 1) out.push_back(mk_resp(20010)); break; // HAMMERING_5_20S
        case 63: if (param == 1) out.push_back(mk_resp(36026)); break; // GAME_BALL_BEHIND
        case 64: if (param == 1) out.push_back(mk_resp(37026)); break; // GAME_BALL_ACCURATE_SEARCH
        case 65: if (param == 1) out.push_back(mk_resp(32031)); break; // HAND_CLOSE_BALL
        case 66: out.push_back(mk_resp(param == 1 ? 30200 : 30100)); break; // FACE_PERSON / NO_PERSON
        case 68: out.push_back(mk_inner(param == 1 ? 125 : 126)); break;
        case 69: if (param == 1) out.push_back(mk_resp(30060)); break; // CHARGE_BASE_FOLLOW
        case 70: out.push_back(mk_inner(param == 1 ? 411009 : 411010)); break;
        case 73: if (param == 1) out.push_back(mk_resp(22001)); break; // LOONA_DETECTED
        case 74: if (param == 1) out.push_back(mk_resp(22002)); break; // LOONA_DISAPPEAR
        case 75: if (param == 1) out.push_back(mk_resp(22003)); break; // LOONA_FACE_SUCCESS
        case 76: if (param == 1) out.push_back(mk_resp(20011)); break;
        case 77:
            if (param == 1) { out.push_back(mk_resp(23010)); out.push_back(mk_resp(23030)); }
            else            { out.push_back(mk_resp(23011)); out.push_back(mk_resp(23031)); }
            break;
        case 78:
            if (param == 1) { out.push_back(mk_resp(23010)); out.push_back(mk_resp(23020)); }
            else            { out.push_back(mk_resp(23011)); out.push_back(mk_resp(23021)); }
            break;
        case 79: if (param == 1) out.push_back(mk_resp(23032)); break; // DOG_NOT_MOVE_3
        case 80: if (param == 1) out.push_back(mk_resp(23022)); break; // CAT_NOT_MOVE_3
        case 82: {
            // Exact NavigationWrite::write_entry @ 0xfa8434: attach {"path_id":<u16>} when param==1 & len>=4
            SensorEvent ev = mk_resp(param == 1 ? 20011 : 20015);
            if (param == 1 && data.size() >= 4) {
                const uint16_t pid = static_cast<uint16_t>(
                    static_cast<uint32_t>(data[2]) | (static_cast<uint32_t>(data[3]) << 8));
                const std::string j = "{\"path_id\":" + std::to_string(pid) + "}";
                ev.param.assign(j.begin(), j.end());
            }
            out.push_back(std::move(ev));
            break;
        }
        case 83:
            if (param == 1) {
                // Exact NavigationWrite::write_entry @ 0xfa8cec: attach {"path_id":<u16>} when len>=4
                SensorEvent ev = mk_resp(20014); // RELOCALIZATION_SUCCESS
                if (data.size() >= 4) {
                    const uint16_t pid = static_cast<uint16_t>(
                        static_cast<uint32_t>(data[2]) | (static_cast<uint32_t>(data[3]) << 8));
                    const std::string j = "{\"path_id\":" + std::to_string(pid) + "}";
                    ev.param.assign(j.begin(), j.end());
                }
                out.push_back(std::move(ev));
            }
            break;
        case 84:
            // Exact NavigationWrite::write_entry @ 0xfa782c: 1 -> Inner(120), 0 -> Inner(124)
            if (param == 1) out.push_back(mk_inner(EventCode::INNER_TELEOP_OK));
            else if (param == 0) out.push_back(mk_inner(EventCode::INNER_TELEOP_FAIL));
            break;
        case 85:
            // Exact NavigationWrite::write_entry @ 0xfa7704: param > 0 -> Inner(121) + 2B LE int16_t
            if (param > 0) {
                SensorEvent ev = mk_inner(EventCode::INNER_TELEOP_DIST);
                ev.param.resize(2);
                write_le16(ev.param.data(), param);
                out.push_back(std::move(ev));
            }
            break;
        default: break;
    }
}

void parse_facerec_json(const std::string& json,
                        int known_face_role,
                        std::vector<SensorEvent>& out,
                        std::vector<int32_t>* extra_known_uids_out) {
    if (extra_known_uids_out) extra_known_uids_out->clear();
    // Exact match to VisionReadFace::callback_sub @ vision_perception.clean.c:1037-1557:
    //   - face_disappear == 1: ignored; face_disappear == 2: 31000 (FACE_DISAPPEAR).
    //   - face_info[]: scan all objects, compute bbox area = |(x1-x2)*(y1-y2)|.
    //   - is_simlar (int): == 0 => KNOWN face (30005 + 4B LE uid + optional role 32005..36005);
    //                      != 0 => STRANGER (31005).
    //   - Known face with largest area takes priority over any stranger!
    int64_t disappear = 0;
    if (json_mini::get_int64(json, "face_disappear", disappear)) {
        if (disappear == 2) {
            out.push_back(mk_resp(31000)); // FACE_DISAPPEAR
        }
        if (disappear == 1 || disappear == 2) return;
    }

    auto extract_face_objects = [](const std::string& s) -> std::vector<std::string> {
        std::vector<std::string> objs;
        const size_t n = s.size();
        size_t pos = s.find("\"face_info\"");
        if (pos == std::string::npos) {
            objs.push_back(s); // flat single-face JSON fallback
            return objs;
        }
        size_t p = pos + 11; // strlen("\"face_info\"")
        while (p < n && (s[p] == ' ' || s[p] == '\t' || s[p] == '\r' || s[p] == '\n')) ++p;
        if (p >= n || s[p] != ':') return objs;
        ++p;
        while (p < n && (s[p] == ' ' || s[p] == '\t' || s[p] == '\r' || s[p] == '\n')) ++p;
        if (p >= n || s[p] != '[') return objs; // e.g. "face_info": null
        size_t i = p + 1;
        bool in_str = false;
        int arr_depth = 1;
        while (i < n && arr_depth > 0) {
            char c = s[i];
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
                size_t start = i;
                int obj_depth = 1;
                ++i;
                while (i < n && obj_depth > 0) {
                    char oc = s[i];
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
                    objs.push_back(s.substr(start, i - start));
                }
                continue;
            }
            ++i;
        }
        return objs;
    };

    auto parse_uid = [](const std::string& obj) -> int32_t {
        std::string uid_s;
        if (json_mini::get_string(obj, "uid", uid_s)) {
            if (uid_s == "friend_1") return 0;
            if (uid_s.find("stranger") != std::string::npos) return -1;
            if (!uid_s.empty()) {
                errno = 0;
                char* end = nullptr;
                const long long v = std::strtoll(uid_s.c_str(), &end, 10);
                if (errno != ERANGE && end && end != uid_s.c_str() && *end == '\0' &&
                    v >= static_cast<long long>(INT32_MIN) && v <= static_cast<long long>(INT32_MAX)) {
                    return static_cast<int32_t>(v);
                }
            }
            return 0;
        }
        int64_t uid_i = 0;
        if (json_mini::get_int64(obj, "uid", uid_i)) return static_cast<int32_t>(uid_i);
        return 0;
    };

    auto parse_area = [](const std::string& obj) -> double {
        double x1 = 0.0, x2 = 0.0, y1 = 0.0, y2 = 0.0;
        // Real robot SmartPlugin JSON nests bbox under face_info[i]["box"]["x1"|"x2"|"y1"|"y2"]!
        if (json_mini::get_double(obj, "x1", x1, /*top_level_only=*/false) &&
            json_mini::get_double(obj, "x2", x2, /*top_level_only=*/false) &&
            json_mini::get_double(obj, "y1", y1, /*top_level_only=*/false) &&
            json_mini::get_double(obj, "y2", y2, /*top_level_only=*/false)) {
            return std::fabs((x1 - x2) * (y1 - y2));
        }
        return 0.0;
    };

    struct KnownFaceHit {
        int32_t uid = 0;
        double area = 0.0;
        int role = -1;
    };
    std::vector<KnownFaceHit> known_hits;
    bool has_stranger = false;

    const auto faces = extract_face_objects(json);
    for (const auto& obj : faces) {
        int64_t sim_int = 0;
        bool known = false;
        bool found_flag = false;
        // Exact polarity: integer is_simlar == 0 is KNOWN, != 0 is STRANGER!
        if (json_mini::get_int64(obj, "is_simlar", sim_int) ||
            json_mini::get_int64(obj, "is_similar", sim_int)) {
            known = (sim_int == 0);
            found_flag = true;
        } else {
            // Only if explicit JSON boolean literal true/false (non-stock synthetic tests)
            bool sim_bool = false;
            if (json_mini::get_bool(obj, "is_simlar", sim_bool) ||
                json_mini::get_bool(obj, "is_similar", sim_bool)) {
                known = sim_bool;
                found_flag = true;
            }
        }
        if (!found_flag) continue;

        if (known) {
            const int32_t uid = parse_uid(obj);
            // Auto-cached "stranger-YYYYMMDDHHMMSS" entries in LoonaFaceID_v0.0.1.db match with
            // is_simlar == 0 on subsequent frames; parse_uid returns -1 for them so they NEVER
            // masquerade as a known family member or shadow a smaller real family face in the frame!
            if (uid < 0) {
                has_stranger = true;
                continue;
            }
            const double area = parse_area(obj);
            int role = known_face_role;
            int64_t role_i = -1;
            if (json_mini::get_int64(obj, "role", role_i) && role_i >= 0 && role_i <= 4) {
                role = static_cast<int>(role_i);
            }
            auto existing = std::find_if(known_hits.begin(), known_hits.end(),
                                         [uid](const KnownFaceHit& h) { return h.uid == uid; });
            if (existing == known_hits.end()) {
                known_hits.push_back(KnownFaceHit{uid, area, role});
            } else if (area > existing->area) {
                existing->area = area;
                existing->role = role;
            }
        } else {
            has_stranger = true;
        }
    }

    if (!known_hits.empty()) {
        std::stable_sort(known_hits.begin(), known_hits.end(),
                         [](const KnownFaceHit& a, const KnownFaceHit& b) {
                             return a.area > b.area;
                         });
        const KnownFaceHit& best = known_hits.front();
        if (extra_known_uids_out && known_hits.size() > 1U) {
            extra_known_uids_out->reserve(known_hits.size() - 1U);
            // Order smaller->larger so when emitted before best.uid, the closest/largest face ends up primary last_seen
            for (size_t idx = known_hits.size() - 1U; idx >= 1U; --idx) {
                extra_known_uids_out->push_back(known_hits[idx].uid);
            }
        }
        SensorEvent ev = mk_resp(30005); // RECOGNIZED_1 with 4-byte LE uid param
        const uint32_t u = static_cast<uint32_t>(best.uid);
        ev.param = {
            static_cast<uint8_t>(u & 0xFF),
            static_cast<uint8_t>((u >> 8) & 0xFF),
            static_cast<uint8_t>((u >> 16) & 0xFF),
            static_cast<uint8_t>((u >> 24) & 0xFF),
        };
        out.push_back(std::move(ev));
        if (best.role >= 0 && best.role <= 4) {
            // 0->32005 PAPA, 1->33005 MAMA, 2->34005 KIDDO, 3->35005 BRO, 4->36005 FRIEND
            out.push_back(mk_resp(32005 + best.role * 1000));
        }
    } else if (has_stranger) {
        out.push_back(mk_resp(31005)); // UNRECOGNIZED
    }
}

void parse_persondet_json(const std::string& json, std::vector<SensorEvent>& out) {
    static const std::unordered_map<std::string, int32_t> kGestures = {
        {"stone", 30010}, {"love", 30011}, {"heart", 30011}, {"flick", 30012},
        {"good", 30013}, {"rock", 30014}, {"left", 30015}, {"right", 30016},
        {"one", 30017}, {"bad", 30019}, {"five", 30027}, {"quiet", 30031},
        {"hi", 30032}, {"squat", 30033}, {"bend", 30034}, {"applaud", 30035},
        {"come", 30036}, {"touchchin", 30038}, {"dontmove", 30039}, {"behind", 30140},
        {"shoot", 30143}, {"handshakeL", 30144}, {"handshakeR", 30145},
        {"bobo", 30146}, {"jab", 30147},
    };
    std::string g;
    if (json_mini::get_string(json, "gesture", g, /*top_level_only=*/false) && !g.empty()) {
        auto it = kGestures.find(g);
        if (it != kGestures.end()) {
            out.push_back(mk_resp(it->second));
        }
    }
}

void parse_objdet_json(const std::string& json, std::vector<SensorEvent>& out, bool* prev_stuck) {
    bool stuck = false;
    // Exact match to VisionReadGameBall::callback_sub @ 12614: top-level "stuck" key only
    if (json_mini::get_bool(json, "stuck", stuck, /*top_level_only=*/true)) {
        // Edge-trigger STUCK (20012) on false -> true (VisionReadGameBall @ 12788)
        const bool was_stuck = prev_stuck ? *prev_stuck : false;
        if (stuck && !was_stuck) {
            out.push_back(mk_resp(EventCode::STUCK)); // 20012
        }
        if (prev_stuck) *prev_stuck = stuck;
    }
}

namespace {

// Extract balanced JSON object value "{...}" for a direct key inside a JSON object string.
bool extract_json_object_field(const std::string& json, const char* key, std::string& out_obj) {
    const std::string needle = std::string("\"") + key + "\"";
    bool in_str = false;
    bool esc = false;
    int depth = 0;
    const size_t n = json.size();
    for (size_t i = 0; i < n; ++i) {
        const char c = json[i];
        if (in_str) {
            if (esc) {
                esc = false;
            } else if (c == '\\') {
                esc = true;
            } else if (c == '"') {
                in_str = false;
            }
            continue;
        }
        if (c == '"') {
            if (depth == 1 && i + needle.size() <= n && json.compare(i, needle.size(), needle) == 0) {
                size_t p = i + needle.size();
                while (p < n && (json[p] == ' ' || json[p] == '\t' || json[p] == '\r' || json[p] == '\n')) ++p;
                if (p < n && json[p] == ':') {
                    ++p;
                    while (p < n && (json[p] == ' ' || json[p] == '\t' || json[p] == '\r' || json[p] == '\n')) ++p;
                    if (p < n && json[p] == '{') {
                        const size_t start = p;
                        int obj_depth = 0;
                        bool s_in = false;
                        bool s_esc = false;
                        for (size_t q = start; q < n; ++q) {
                            const char qc = json[q];
                            if (s_in) {
                                if (s_esc) s_esc = false;
                                else if (qc == '\\') s_esc = true;
                                else if (qc == '"') s_in = false;
                                continue;
                            }
                            if (qc == '"') s_in = true;
                            else if (qc == '{') ++obj_depth;
                            else if (qc == '}') {
                                --obj_depth;
                                if (obj_depth == 0) {
                                    out_obj = json.substr(start, q - start + 1);
                                    return true;
                                }
                            }
                        }
                        return false;
                    }
                }
            }
            in_str = true;
            continue;
        }
        if (c == '{') ++depth;
        else if (c == '}') --depth;
    }
    return false;
}

} // namespace

bool parse_charge_json(const std::string& json, double& out_rel_x, double& out_rel_y) {
    constexpr double kPi = 3.14159265358979323846;
    constexpr double kCamWidthPx = 1600.0;
    constexpr double kCamHfovDeg = 77.3;
    constexpr double kCamHalfHfovDeg = 38.65;

    // 1. Primary native FastDDS "charge" schema from SmartPlugin::SendChargeStationResult:
    //    {"charge_station":{"box":{"x1":...,"x2":...,"y1":...,"y2":...},"distance":<cm>,...}}
    //    - Vision::update_charge_data: dis_mm = distance_cm * 10 + 200 -> dist_m = distance_cm * 0.01 + 0.20
    //    - Utils::rotate_vision (x_rot = 1600 - x_raw) + UpdateStationVisionFusion (HFOV=77.3 deg) +
    //      self_charging::plan fneg (+CCW = +left): bearing_deg = (x_mid / 1600.0) * 77.3 - 38.65
    std::string station_obj;
    if (extract_json_object_field(json, "charge_station", station_obj)) {
        std::string box_obj;
        double dist_cm = 0.0;
        double x1 = 0.0, x2 = 0.0;
        if (extract_json_object_field(station_obj, "box", box_obj) &&
            json_mini::get_double(station_obj, "distance", dist_cm) &&
            json_mini::get_double(box_obj, "x1", x1) &&
            json_mini::get_double(box_obj, "x2", x2) &&
            std::isfinite(dist_cm) && std::isfinite(x1) && std::isfinite(x2) &&
            dist_cm > 0.0 && dist_cm < 380.0 &&
            x1 >= 0.0 && x2 <= kCamWidthPx && (x2 - x1) >= 4.0) {
            const double dist_m = dist_cm * 0.01 + 0.20;
            if (dist_m > 0.10 && dist_m < 4.0) {
                const double x_mid = 0.5 * (x1 + x2);
                const double bearing_deg = (x_mid / kCamWidthPx) * kCamHfovDeg - kCamHalfHfovDeg;
                const double rad = bearing_deg * (kPi / 180.0);
                out_rel_x = dist_m * std::cos(rad);
                out_rel_y = dist_m * std::sin(rad);
                return true;
            }
        }
    }

    // 2. Explicit fallback schema: {"distance_m": <m> | "dis_mid": <mm>, "angle_deg": <+CCW deg>}
    double dist_m = 0.0;
    double dis_mid = 0.0;
    double ang_deg = 0.0;
    bool has_dist = false;
    if (json_mini::get_double(json, "distance_m", dist_m) && std::isfinite(dist_m)) {
        has_dist = true;
    } else if (json_mini::get_double(json, "dis_mid", dis_mid) && std::isfinite(dis_mid)) {
        dist_m = dis_mid * 0.001;
        has_dist = true;
    }
    if (has_dist && dist_m > 0.08 && dist_m < 4.0) {
        (void)json_mini::get_double(json, "angle_deg", ang_deg);
        if (!std::isfinite(ang_deg)) ang_deg = 0.0;
        const double rad = ang_deg * (kPi / 180.0);
        out_rel_x = dist_m * std::cos(rad);
        out_rel_y = dist_m * std::sin(rad);
        return true;
    }
    return false;
}

} // namespace loona_hal
