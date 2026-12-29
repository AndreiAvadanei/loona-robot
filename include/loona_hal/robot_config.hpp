#pragma once

#include "loona_hal/behavior_engine.hpp"

#include <cstdint>
#include <string>
#include <unordered_map>

namespace loona_hal {

// Exact stock robot configuration file paths (verified from 1.2.82.MII_app & /etc/init.d/appinit.sh)
inline constexpr const char* kDefaultSettingsIniPath     = "/userdata/configs/settings.ini";
inline constexpr const char* kFactorySettingsIniPath     = "/etc/configs/settings.ini";
inline constexpr const char* kDefaultMiiConfigDir        = "/userdata/MII/config";
inline constexpr const char* kLowBatteryCfgFileName      = "low_battery_cfg";
inline constexpr const char* kBehaviorSettingsFileName   = "behavior_settings_cfg";
inline constexpr const char* kVersionFlagFileName        = "version_flag";
inline constexpr const char* kFaceCallCfgFileName        = "face_call_cfg";

struct RobotSettings {
    int brightness = 80; // [0..100], stock default 80 (setter clamps [10..100] like 0xfdfc50)
    int volume     = 60; // [0..100], stock default 60
};

// Parse /userdata/configs/settings.ini ([SETTING] section: brightness, volume).
// Falls back to defaults (80 / 60) on missing file or invalid values; returns true if file was read.
bool load_settings_ini(const std::string& path, RobotSettings& out);
bool save_settings_ini(const std::string& path, const RobotSettings& s);

// Parse / save /userdata/MII/config/low_battery_cfg (exact 11 integer keys from 0xfe2840).
// Preserves defaults for any omitted key; returns true if file existed and was parsed.
bool load_low_battery_cfg(const std::string& path, LowBatteryConfig& out);
bool save_low_battery_cfg(const std::string& path, const LowBatteryConfig& cfg);
std::string low_battery_cfg_to_json(const LowBatteryConfig& cfg);
bool update_low_battery_cfg_from_json(const std::string& json, LowBatteryConfig& inout);

// Parse /userdata/MII/config/behavior_settings_cfg ({"behavior_settings": <int>})
// and /userdata/MII/config/version_flag (plain ASCII 0 or 1; values > 1 rejected).
bool load_personality_cfg(const std::string& config_dir, int& behavior_out, int& version_flag_out);
bool save_personality_cfg(const std::string& config_dir, int behavior, int version_flag);

// Parse /userdata/MII/config/face_call_cfg:
//   - Modern format: JSON array of {"index": <int uid>, "callingNameIndex": <0..4>, ...}
//   - Legacy format: {"face_call": ...}
// Populates out_roles[uid] = callingNameIndex (0=Papa..4=Friend).
bool load_face_call_cfg(const std::string& path, std::unordered_map<int32_t, int>& out_roles);

} // namespace loona_hal
