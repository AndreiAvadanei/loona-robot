#pragma once

#include <dirent.h>
#include <sys/stat.h>
#include <unistd.h>

#include <cctype>
#include <cstring>
#include <string>
#include <tuple>

namespace loona_hal {

namespace detail {

inline bool mii_dir_exists(const std::string& p) {
    struct stat st {};
    return ::stat(p.c_str(), &st) == 0 && S_ISDIR(st.st_mode);
}

inline bool parse_mii_semver(const std::string& name,
                             const char* suffix,
                             std::tuple<int, int, int>& out) {
    const size_t slen = std::strlen(suffix);
    if (name.size() <= slen || name.compare(name.size() - slen, slen, suffix) != 0) {
        return false;
    }
    const size_t end = name.size() - slen;
    int parts[3] = {0, 0, 0};
    size_t pos = 0;
    for (int i = 0; i < 3; ++i) {
        if (pos >= end || !std::isdigit(static_cast<unsigned char>(name[pos]))) return false;
        int val = 0;
        while (pos < end && std::isdigit(static_cast<unsigned char>(name[pos]))) {
            val = val * 10 + (name[pos] - '0');
            if (val > 1000000) return false;
            ++pos;
        }
        parts[i] = val;
        if (i < 2) {
            if (pos >= end || name[pos] != '.') return false;
            ++pos;
        }
    }
    if (pos != end) return false;
    out = std::make_tuple(parts[0], parts[1], parts[2]);
    return true;
}

inline std::string join_rootfs_path(const std::string& rootfs, const char* abs_path) {
    if (rootfs.empty()) return std::string(abs_path);
    if (rootfs.back() == '/') return rootfs.substr(0, rootfs.size() - 1) + abs_path;
    return rootfs + abs_path;
}

} // namespace detail

// Auto-detect newest /app/MII/<maj>.<min>.<patch>.MII bundle directory (matching /usr/sbin/init.sh).
// Prefers bundles containing lib/ or solution_configs/; falls back to <rootfs>/app/MII/1.5.22.MII.
inline std::string detect_mii_app_dir(const std::string& rootfs = "") {
    const std::string base = detail::join_rootfs_path(rootfs, "/app/MII");
    DIR* d = ::opendir(base.c_str());
    if (d) {
        std::string best_with_libs;
        std::tuple<int, int, int> best_libs_ver{-1, -1, -1};
        std::string best_any;
        std::tuple<int, int, int> best_any_ver{-1, -1, -1};
        while (auto* ent = ::readdir(d)) {
            std::string name = ent->d_name;
            std::tuple<int, int, int> ver{};
            if (!detail::parse_mii_semver(name, ".MII", ver)) continue;
            const std::string full = base + "/" + name;
            if (!detail::mii_dir_exists(full)) continue;
            if (ver > best_any_ver) {
                best_any_ver = ver;
                best_any = full;
            }
            if ((detail::mii_dir_exists(full + "/lib") ||
                 detail::mii_dir_exists(full + "/solution_configs")) &&
                ver > best_libs_ver) {
                best_libs_ver = ver;
                best_with_libs = full;
            }
        }
        ::closedir(d);
        if (!best_with_libs.empty()) return best_with_libs;
        if (!best_any.empty()) return best_any;
    }
    return detail::join_rootfs_path(rootfs, "/app/MII/1.5.22.MII");
}

// Auto-detect active material directory:
// 1. On the robot (rootfs empty), prefer the active bundle's stock symlink <app_dir>/resource/material
//    when it resolves to a readable material.db.
// 2. Otherwise pick the newest <maj>.<min>.<patch>.MII.material under <rootfs>/app/MII/resource/material
//    (preferring one with readable material.db).
// 3. Fallback to <rootfs>/app/MII/resource/material/1.2.70.MII.material.
inline std::string detect_mii_material_dir(const std::string& rootfs = "") {
    if (rootfs.empty()) {
        const std::string linked = detect_mii_app_dir() + "/resource/material";
        const std::string linked_db = linked + "/material.db";
        if (::access(linked_db.c_str(), R_OK) == 0) {
            return linked;
        }
    }
    const std::string base = detail::join_rootfs_path(rootfs, "/app/MII/resource/material");
    DIR* d = ::opendir(base.c_str());
    if (d) {
        std::string best_with_db;
        std::tuple<int, int, int> best_db_ver{-1, -1, -1};
        std::string best_any;
        std::tuple<int, int, int> best_any_ver{-1, -1, -1};
        while (auto* ent = ::readdir(d)) {
            std::string name = ent->d_name;
            std::tuple<int, int, int> ver{};
            if (!detail::parse_mii_semver(name, ".MII.material", ver)) continue;
            const std::string full = base + "/" + name;
            if (!detail::mii_dir_exists(full)) continue;
            if (ver > best_any_ver) {
                best_any_ver = ver;
                best_any = full;
            }
            const std::string db = full + "/material.db";
            if (::access(db.c_str(), R_OK) == 0 && ver > best_db_ver) {
                best_db_ver = ver;
                best_with_db = full;
            }
        }
        ::closedir(d);
        if (!best_with_db.empty()) return best_with_db;
        if (!best_any.empty()) return best_any;
    }
    return detail::join_rootfs_path(rootfs, "/app/MII/resource/material/1.2.70.MII.material");
}

} // namespace loona_hal
