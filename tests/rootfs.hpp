// The robot's unpacked file system, for the tests that read its real database and animations. It belongs to the
// manufacturer, so it is not in the repository: without it those tests are skipped.
#pragma once

#include "loona_hal/mii_paths.hpp"

#include <unistd.h>

#include <cstdio>
#include <cstdlib>
#include <string>

inline std::string robot_rootfs() {
    const char* dir = std::getenv("LOONA_ROOTFS");
    return (dir && *dir) ? dir : "../system/rootfs";
}

inline std::string robot_materials() {
    return loona_hal::detect_mii_material_dir(robot_rootfs());
}

inline bool have_robot_file(const std::string& path, const char* tests) {
    if (::access(path.c_str(), R_OK) == 0) return true;
    std::printf("[SKIP] %s: %s is not here (set LOONA_ROOTFS)\n", tests, path.c_str());
    return false;
}
