#include "loona_hal/material_db.hpp"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <chrono>
#include <climits>
#include <cmath>
#include <cstdlib>
#include <fstream>
#include <sqlite3.h>
#include <sstream>
#include <unordered_set>

namespace loona_hal {

namespace {

std::string col_text(sqlite3_stmt* st, int idx) {
    const unsigned char* s = sqlite3_column_text(st, idx);
    return s ? reinterpret_cast<const char*>(s) : std::string();
}

int32_t col_int_or(sqlite3_stmt* st, int idx, int32_t def_val) {
    const int t = sqlite3_column_type(st, idx);
    if (t == SQLITE_NULL) return def_val;
    if (t == SQLITE_INTEGER || t == SQLITE_FLOAT) return sqlite3_column_int(st, idx);
    if (t == SQLITE_TEXT) {
        const unsigned char* raw = sqlite3_column_text(st, idx);
        if (!raw) return def_val;
        const char* p = reinterpret_cast<const char*>(raw);
        while (*p && std::isspace(static_cast<unsigned char>(*p))) ++p;
        if (*p == '\0') return def_val;
        char* endp = nullptr;
        errno = 0;
        const long long v = std::strtoll(p, &endp, 10);
        if (endp == p || errno == ERANGE || v < INT32_MIN || v > INT32_MAX) return def_val;
        while (*endp && std::isspace(static_cast<unsigned char>(*endp))) ++endp;
        if (*endp != '\0') return def_val;
        return static_cast<int32_t>(v);
    }
    return def_val;
}

double col_double_or(sqlite3_stmt* st, int idx, double def_val) {
    const int t = sqlite3_column_type(st, idx);
    if (t == SQLITE_NULL) return def_val;
    if (t == SQLITE_INTEGER || t == SQLITE_FLOAT) {
        const double v = sqlite3_column_double(st, idx);
        return std::isfinite(v) ? v : def_val;
    }
    if (t == SQLITE_TEXT) {
        const unsigned char* raw = sqlite3_column_text(st, idx);
        if (!raw) return def_val;
        const char* p = reinterpret_cast<const char*>(raw);
        while (*p && std::isspace(static_cast<unsigned char>(*p))) ++p;
        if (*p == '\0') return def_val;
        char* endp = nullptr;
        errno = 0;
        const double v = std::strtod(p, &endp);
        if (endp == p || errno == ERANGE || !std::isfinite(v)) return def_val;
        while (*endp && std::isspace(static_cast<unsigned char>(*endp))) ++endp;
        if (*endp != '\0') return def_val;
        return v;
    }
    return def_val;
}

bool table_exists(sqlite3* db, const char* name) {
    const char* sql = "SELECT 1 FROM sqlite_master WHERE type='table' AND name=? LIMIT 1;";
    sqlite3_stmt* st = nullptr;
    if (sqlite3_prepare_v2(db, sql, -1, &st, nullptr) != SQLITE_OK) return false;
    sqlite3_bind_text(st, 1, name, -1, SQLITE_STATIC);
    bool exists = (sqlite3_step(st) == SQLITE_ROW);
    sqlite3_finalize(st);
    return exists;
}

} // namespace

std::vector<BlockInterval> MaterialDb::parse_block_info(const std::string& block_info) {
    // Exact match to DBControl::extract_timepoint @ behavior_engine.clean.c:35123-35217:
    // scans unsigned decimal integers ([0-9]+), rejects nums.size() % 3 != 0, and maps each
    // 12-byte triplet to: nums[i+0]=srt_ms, nums[i+1]=end_ms, nums[i+2]=event_code!
    std::vector<uint32_t> nums;
    const char* p = block_info.c_str();
    const char* const end = p + block_info.size();
    while (p < end) {
        while (p < end && (*p < '0' || *p > '9')) ++p;
        if (p >= end) break;
        uint64_t v = 0;
        while (p < end && *p >= '0' && *p <= '9') {
            v = v * 10U + static_cast<uint64_t>(*p - '0');
            if (v > 0xFFFFFFFFULL) return {};
            ++p;
        }
        nums.push_back(static_cast<uint32_t>(v));
    }
    if (nums.empty() || (nums.size() % 3U) != 0) {
        return {};
    }
    std::vector<BlockInterval> out;
    out.reserve(nums.size() / 3);
    for (size_t i = 0; i + 2 < nums.size(); i += 3) {
        BlockInterval b;
        b.srt_ms     = static_cast<int64_t>(nums[i]);
        b.end_ms     = static_cast<int64_t>(nums[i + 1]);
        b.event_code = static_cast<int32_t>(nums[i + 2]);
        out.push_back(b);
    }
    return out;
}

std::vector<OsTimelineEvent> MaterialDb::build_os_timeline(const std::vector<OsPair>& pairs) {
    // Exact match to SendOs::get_osinfos @ 0xf2d370
    std::vector<OsPair> valid;
    valid.reserve(pairs.size());
    for (const auto& p : pairs) {
        if (p.os_id < 0 || p.start_time_sec < 0 || p.stop_time_sec < 0 ||
            p.start_time_sec > p.stop_time_sec) {
            continue;
        }
        valid.push_back(p);
    }

    std::vector<OsTimelineEvent> out;
    out.reserve(valid.size() * 2);
    std::unordered_set<int32_t> stop_times_added;

    for (const auto& p : valid) {
        OsTimelineEvent st;
        st.op = 0; // START
        st.os_id = p.os_id;
        st.rsp_type = p.rsp_type;
        st.time_sec = p.start_time_sec;
        out.push_back(st);

        // Emit STOP only if no other os_id covers stop_time_sec and no duplicate STOP exists
        bool covered = false;
        for (const auto& other : valid) {
            if (other.os_id != p.os_id &&
                other.start_time_sec <= p.stop_time_sec &&
                p.stop_time_sec < other.stop_time_sec) {
                covered = true;
                break;
            }
        }
        if (!covered && stop_times_added.find(p.stop_time_sec) == stop_times_added.end()) {
            stop_times_added.insert(p.stop_time_sec);
            OsTimelineEvent sp;
            sp.op = 1; // STOP
            sp.os_id = p.os_id;
            sp.rsp_type = p.rsp_type;
            sp.time_sec = p.stop_time_sec;
            out.push_back(sp);
        }
    }

    std::stable_sort(out.begin(), out.end(),
                     [](const OsTimelineEvent& a, const OsTimelineEvent& b) {
                         return a.time_sec < b.time_sec;
                     });
    return out;
}

bool MaterialDb::load(const std::string& db_path, std::string& err) {
    const auto t0 = std::chrono::steady_clock::now();
    loaded_ = false;
    stats_ = {};
    mode_names_.clear();
    event_names_.clear();
    algorithms_.clear();
    mode_init_algs_.clear();
    states_.clear();
    mode_state_types_.clear();
    accu_by_mode_.clear();
    rsps_.clear();
    rsp_algs_.clear();
    blocks_.clear();
    rsp_osgs_.clear();
    osg_os_.clear();
    taskline_egroups_.clear();
    extra_clips_.clear();

    sqlite3* db = nullptr;
    if (sqlite3_open_v2(db_path.c_str(), &db, SQLITE_OPEN_READONLY, nullptr) != SQLITE_OK) {
        err = "Failed to open material.db: " + (db ? std::string(sqlite3_errmsg(db)) : db_path);
        if (db) sqlite3_close(db);
        return false;
    }

    auto run_query = [&](const char* sql, auto&& on_row) -> bool {
        sqlite3_stmt* st = nullptr;
        if (sqlite3_prepare_v2(db, sql, -1, &st, nullptr) != SQLITE_OK) {
            err = std::string("SQLite prepare failed (") + sql + "): " + sqlite3_errmsg(db);
            return false;
        }
        int rc = SQLITE_OK;
        while ((rc = sqlite3_step(st)) == SQLITE_ROW) {
            on_row(st);
        }
        sqlite3_finalize(st);
        if (rc != SQLITE_DONE) {
            err = std::string("SQLite step failed (") + sql + "): " + sqlite3_errmsg(db);
            return false;
        }
        return true;
    };

    // 1. mode
    if (!run_query("SELECT mode_id, mode_describe FROM mode;", [&](sqlite3_stmt* st) {
            mode_names_[static_cast<uint32_t>(sqlite3_column_int(st, 0))] = col_text(st, 1);
            ++stats_.modes;
        })) {
        sqlite3_close(db);
        return false;
    }

    // 2. event
    if (table_exists(db, "event")) {
        if (!run_query("SELECT event_code, event_name FROM event;", [&](sqlite3_stmt* st) {
                event_names_[sqlite3_column_int(st, 0)] = col_text(st, 1);
            })) {
            sqlite3_close(db);
            return false;
        }
    }

    // 3. algorithm
    if (!run_query("SELECT alg_id, alg_name, alg_description, attr_id FROM algorithm;",
                   [&](sqlite3_stmt* st) {
                       AlgorithmMeta m;
                       m.alg_id = static_cast<uint32_t>(sqlite3_column_int(st, 0));
                       m.alg_name = col_text(st, 1);
                       m.alg_description = col_text(st, 2);
                       m.attr_id = static_cast<uint32_t>(sqlite3_column_int(st, 3));
                       algorithms_[m.alg_id] = std::move(m);
                       ++stats_.algorithms;
                   })) {
        sqlite3_close(db);
        return false;
    }

    // 4. Exact DBControl::get_algs_by_mode 3-way JOIN (for model preload init/deinit, NOT auto-start!)
    //    (real material.db has NO mode_alg table)
    if (!run_query(
            "SELECT s.mode_id, ra.alg_id FROM rsp_alg ra "
            "JOIN rsp_rsp rr ON rr.end_rsp_id = ra.rsp_id "
            "JOIN state s ON s.state_id = rr.state_id "
            "GROUP BY s.mode_id, ra.alg_id;",
            [&](sqlite3_stmt* st) {
                uint32_t mode_id = static_cast<uint32_t>(sqlite3_column_int(st, 0));
                uint32_t alg_id  = static_cast<uint32_t>(sqlite3_column_int(st, 1));
                uint32_t attr = 0;
                auto it = algorithms_.find(alg_id);
                if (it != algorithms_.end()) attr = it->second.attr_id;
                mode_init_algs_[mode_id].push_back(AlgSpec{alg_id, attr});
            })) {
        sqlite3_close(db);
        return false;
    }

    // 5. state
    if (!run_query("SELECT state_id, state_describe, mode_id, state_type, weighting, is_recession FROM state;",
                   [&](sqlite3_stmt* st) {
                       StateNode node;
                       node.state_id = static_cast<uint32_t>(sqlite3_column_int(st, 0));
                       node.describe = col_text(st, 1);
                       node.mode_id = static_cast<uint32_t>(sqlite3_column_int(st, 2));
                       node.state_type = sqlite3_column_int(st, 3);
                       node.weighting = col_text(st, 4);
                       node.is_recession = col_text(st, 5);
                       mode_state_types_[node.mode_id][node.state_type].push_back(node.state_id);
                       states_[node.state_id] = std::move(node);
                       ++stats_.states;
                   })) {
        sqlite3_close(db);
        return false;
    }

    // 6. ignore
    if (!run_query("SELECT state_id, event_code FROM ignore;", [&](sqlite3_stmt* st) {
            uint32_t sid = static_cast<uint32_t>(sqlite3_column_int(st, 0));
            int32_t ev   = sqlite3_column_int(st, 1);
            auto it = states_.find(sid);
            if (it != states_.end()) {
                it->second.ignored_events.insert(ev);
            }
            ++stats_.ignore_rows;
        })) {
        sqlite3_close(db);
        return false;
    }

    // 7. accumulate (keyed by mode_id per DBControl::get_DBState L1!)
    if (!run_query("SELECT accu_id, mode_id, event_code, max_count, state_id, cool_down_time, count_zero, mode_out_clear FROM accumulate;",
                   [&](sqlite3_stmt* st) {
                       AccuRule r;
                       r.accu_id        = sqlite3_column_int(st, 0);
                       r.mode_id        = static_cast<uint32_t>(sqlite3_column_int(st, 1));
                       r.event_code     = sqlite3_column_int(st, 2);
                       r.max_count      = sqlite3_column_int(st, 3);
                       r.state_id       = static_cast<uint32_t>(sqlite3_column_int(st, 4));
                       r.cool_down_time = sqlite3_column_int(st, 5);
                       r.count_zero     = sqlite3_column_int(st, 6) != 0;
                       r.mode_out_clear = sqlite3_column_int(st, 7) != 0;
                       accu_by_mode_[r.mode_id][r.event_code].push_back(r);
                       ++stats_.accumulate_rows;
                   })) {
        sqlite3_close(db);
        return false;
    }

    // 8. rsp_rsp (type = 1, prob = 50)
    if (!run_query("SELECT state_id, srt_rsp_id, event_code, end_rsp_id FROM rsp_rsp;",
                   [&](sqlite3_stmt* st) {
                       uint32_t sid = static_cast<uint32_t>(sqlite3_column_int(st, 0));
                       auto it = states_.find(sid);
                       if (it != states_.end()) {
                           TransitionEdge e;
                           e.srt_rsp_id  = static_cast<uint64_t>(sqlite3_column_int64(st, 1));
                           int32_t ev    = sqlite3_column_int(st, 2);
                           e.target_id   = static_cast<uint64_t>(sqlite3_column_int64(st, 3));
                           e.type        = 1;
                           e.probability = 50;
                           it->second.transitions[ev].push_back(e);
                       }
                       ++stats_.rsp_rsp_edges;
                   })) {
        sqlite3_close(db);
        return false;
    }

    // 9. rsp_state (type = 2, explicit probability)
    if (!run_query("SELECT state_id, srt_rsp_id, event_code, end_state_id, probability FROM rsp_state;",
                   [&](sqlite3_stmt* st) {
                       uint32_t sid = static_cast<uint32_t>(sqlite3_column_int(st, 0));
                       auto it = states_.find(sid);
                       if (it != states_.end()) {
                           TransitionEdge e;
                           e.srt_rsp_id  = static_cast<uint64_t>(sqlite3_column_int64(st, 1));
                           int32_t ev    = sqlite3_column_int(st, 2);
                           e.target_id   = static_cast<uint64_t>(sqlite3_column_int64(st, 3));
                           e.type        = 2;
                           int p         = sqlite3_column_int(st, 4);
                           e.probability = static_cast<uint8_t>(std::max(0, std::min(255, p)));
                           it->second.transitions[ev].push_back(e);
                       }
                       ++stats_.rsp_state_edges;
                   })) {
        sqlite3_close(db);
        return false;
    }

    // 10. rsp_mode (type = 3, prob = 50)
    if (!run_query("SELECT state_id, srt_rsp_id, event_code, end_mode_id FROM rsp_mode;",
                   [&](sqlite3_stmt* st) {
                       uint32_t sid = static_cast<uint32_t>(sqlite3_column_int(st, 0));
                       auto it = states_.find(sid);
                       if (it != states_.end()) {
                           TransitionEdge e;
                           e.srt_rsp_id  = static_cast<uint64_t>(sqlite3_column_int64(st, 1));
                           int32_t ev    = sqlite3_column_int(st, 2);
                           e.target_id   = static_cast<uint64_t>(sqlite3_column_int64(st, 3));
                           e.type        = 3;
                           e.probability = 50;
                           it->second.transitions[ev].push_back(e);
                       }
                       ++stats_.rsp_mode_edges;
                   })) {
        sqlite3_close(db);
        return false;
    }

    // 11. rsp_communication (pre-expanded UNION with event_group when present, matching 0xef9db0!)
    const char* comm_sql =
        table_exists(db, "event_group")
            ? "SELECT rc.state_id, rc.srt_rsp_id, rc.event_code, rc.end_communication_id "
              "FROM rsp_communication rc WHERE rc.egroup_code = 0 "
              "UNION "
              "SELECT rc.state_id, rc.srt_rsp_id, eg.event_code, rc.end_communication_id "
              "FROM rsp_communication rc JOIN event_group eg ON rc.egroup_code = eg.egroup_code "
              "WHERE rc.egroup_code <> 0;"
            : "SELECT state_id, srt_rsp_id, event_code, end_communication_id FROM rsp_communication;";
    if (!run_query(
            comm_sql,
            [&](sqlite3_stmt* st) {
                uint32_t sid = static_cast<uint32_t>(sqlite3_column_int(st, 0));
                auto it = states_.find(sid);
                if (it != states_.end()) {
                    CommEdge c;
                    c.srt_rsp_id           = static_cast<uint64_t>(sqlite3_column_int64(st, 1));
                    int32_t ev             = sqlite3_column_int(st, 2);
                    c.end_communication_id = static_cast<uint64_t>(sqlite3_column_int64(st, 3));
                    it->second.communications[ev].push_back(c);
                }
                ++stats_.rsp_comm_edges;
            })) {
        sqlite3_close(db);
        return false;
    }

    // 12. rsp
    if (!run_query(
            "SELECT rsp_uid, rsp_id, rsp_name, rsp_description, rsp_type, rsp_duration, "
            "is_mp4, rsp_max_range, is_txt, delay_time, wake_up_threshold, is_adjust_waist FROM rsp;",
            [&](sqlite3_stmt* st) {
                RspVariant v;
                v.rsp_uid         = static_cast<uint64_t>(sqlite3_column_int64(st, 0));
                v.rsp_id          = static_cast<uint64_t>(sqlite3_column_int64(st, 1));
                v.rsp_name        = col_text(st, 2);
                v.rsp_description = col_text(st, 3);
                v.rsp_type        = sqlite3_column_int(st, 4);
                v.rsp_duration    = sqlite3_column_int(st, 5);
                v.is_mp4          = sqlite3_column_int(st, 6) != 0;
                v.rsp_max_range   = col_int_or(st, 7, -1);
                v.is_txt          = sqlite3_column_int(st, 8) != 0;
                v.delay_time      = sqlite3_column_int(st, 9);
                v.wake_up_threshold = col_double_or(st, 10, 0.9);
                v.is_adjust_waist = sqlite3_column_int(st, 11);
                rsps_[v.rsp_id].push_back(std::move(v));
                ++stats_.rsps;
            })) {
        sqlite3_close(db);
        return false;
    }

    // 13. rsp_alg
    if (!run_query("SELECT rsp_id, rsp_type, alg_id FROM rsp_alg;", [&](sqlite3_stmt* st) {
            uint64_t rid   = static_cast<uint64_t>(sqlite3_column_int64(st, 0));
            int32_t rtype  = sqlite3_column_int(st, 1);
            uint32_t aid   = static_cast<uint32_t>(sqlite3_column_int(st, 2));
            uint32_t attr  = 0;
            auto it = algorithms_.find(aid);
            if (it != algorithms_.end()) attr = it->second.attr_id;
            rsp_algs_[rid][rtype].push_back(AlgSpec{aid, attr});
            ++stats_.rsp_alg_rows;
        })) {
        sqlite3_close(db);
        return false;
    }

    // 14. block (keyed by rsp_id only, exact match to DBControl::get_DBRsp @ 0xefc1d0)
    if (table_exists(db, "block")) {
        if (!run_query("SELECT rsp_id, is_uninterrupted, block_info FROM block;",
                       [&](sqlite3_stmt* st) {
                           uint64_t rid = static_cast<uint64_t>(sqlite3_column_int64(st, 0));
                           BlockRow& b = blocks_[rid];
                           b.is_uninterrupted = b.is_uninterrupted || (sqlite3_column_int(st, 1) != 0);
                           auto ivs = parse_block_info(col_text(st, 2));
                           b.intervals.insert(b.intervals.end(), ivs.begin(), ivs.end());
                       })) {
            sqlite3_close(db);
            return false;
        }
    }

    // 15. rsp_osg & osg_os
    if (table_exists(db, "rsp_osg")) {
        if (!run_query("SELECT rsp_id, osg_id FROM rsp_osg;", [&](sqlite3_stmt* st) {
                uint64_t rid = static_cast<uint64_t>(sqlite3_column_int64(st, 0));
                int64_t oid  = sqlite3_column_int64(st, 1);
                rsp_osgs_[rid].push_back(oid);
            })) {
            sqlite3_close(db);
            return false;
        }
    }
    if (table_exists(db, "osg_os")) {
        if (!run_query("SELECT osg_id, os_id, rsp_type, start_time, stop_time FROM osg_os;",
                       [&](sqlite3_stmt* st) {
                           int64_t osg_id = sqlite3_column_int64(st, 0);
                           OsPair p;
                           p.os_id          = sqlite3_column_int64(st, 1);
                           p.rsp_type       = sqlite3_column_int(st, 2);
                           p.start_time_sec = sqlite3_column_int(st, 3);
                           p.stop_time_sec  = sqlite3_column_int(st, 4);
                           osg_os_[osg_id][p.rsp_type].push_back(p);
                           ++stats_.osg_os_rows;
                       })) {
            sqlite3_close(db);
            return false;
        }
    }

    // 16. taskline_event_group
    if (table_exists(db, "taskline_event_group")) {
        if (!run_query("SELECT event_code, egroup_code FROM taskline_event_group;", [&](sqlite3_stmt* st) {
                taskline_egroups_[sqlite3_column_int(st, 0)].push_back(sqlite3_column_int(st, 1));
                ++stats_.taskline_egroups;
            })) {
            sqlite3_close(db);
            return false;
        }
    }

    sqlite3_close(db);

    const auto t1 = std::chrono::steady_clock::now();
    stats_.load_ms = std::chrono::duration<double, std::milli>(t1 - t0).count();
    loaded_ = true;
    return true;
}

size_t MaterialDb::load_extra_acts(const std::string& tsv_path) {
    constexpr int32_t kSing = 45002;
    struct Template { uint32_t state; uint32_t first_id; };
    const Template templates[] = {{24001, 97200000}, {44001, 97400000}}; // in FACE and in VOICE

    std::ifstream in(tsv_path);
    std::string line;
    uint32_t n = 0;
    while (std::getline(in, line)) {
        const size_t tab = line.find('\t');
        if (tab == std::string::npos || tab == 0) continue;
        const std::string clip = line.substr(0, tab);
        std::vector<int32_t> events;
        std::istringstream list(line.substr(tab + 1));
        for (std::string e; std::getline(list, e, ',');) {
            const int v = std::atoi(e.c_str());
            if (v > 0) events.push_back(v);
        }
        if (events.empty() || extra_clips_.count(clip)) continue;

        bool added = false;
        for (const auto& t : templates) {
            const auto src = states_.find(t.state);
            const uint32_t state_id = t.first_id + n;
            const uint64_t rsp_id = static_cast<uint64_t>(state_id) * 10 + 1;
            if (src == states_.end() || states_.count(state_id) || rsps_.count(rsp_id)) continue;
            const auto entry = src->second.transitions.find(0);
            if (entry == src->second.transitions.end() || entry->second.empty()) continue;
            const uint64_t old_rsp = entry->second.front().target_id;
            const auto old_variants = rsps_.find(old_rsp);
            if (old_variants == rsps_.end()) continue;

            std::vector<RspVariant> variants = old_variants->second;
            for (auto& v : variants) {
                v.rsp_id = rsp_id;
                v.rsp_name = clip;
                v.rsp_description = clip;
            }
            StateNode node = src->second;
            node.state_id = state_id;
            node.describe = clip;
            for (auto& tr : node.transitions) {
                for (auto& e : tr.second) {
                    if (e.srt_rsp_id == old_rsp) e.srt_rsp_id = rsp_id;
                    if (e.type == 1 && e.target_id == old_rsp) e.target_id = rsp_id;
                }
            }
            rsps_[rsp_id] = std::move(variants);
            mode_state_types_[node.mode_id][node.state_type].push_back(state_id);
            states_[state_id] = std::move(node);

            for (auto& st : states_) {
                auto& tr = st.second.transitions;
                const auto sing = tr.find(kSing);
                if (sing == tr.end()) continue;
                const std::vector<TransitionEdge> sing_edges = sing->second; // a copy: tr changes below
                for (TransitionEdge e : sing_edges) {
                    if (e.type != 2 || e.target_id != t.state) continue;
                    e.target_id = state_id;
                    for (int32_t ev : events) tr[ev].push_back(e);
                }
            }
            added = true;
        }
        if (!added) continue;
        extra_clips_.insert(clip);
        ++n;
        // Where she answers "sing" with something else (she keeps you company and shakes her head), same answer here
        for (auto& st : states_) {
            auto& tr = st.second.transitions;
            const auto sing = tr.find(kSing);
            if (sing == tr.end()) continue;
            const std::vector<TransitionEdge> sing_edges = sing->second;
            for (int32_t ev : events) {
                if (tr.find(ev) == tr.end()) tr[ev] = sing_edges;
            }
        }
    }
    return n;
}

bool MaterialDb::resolve_rsp(uint64_t rsp_id,
                             int target_behavior,
                             ResolvedRsp& out,
                             uint32_t state_id) const {
    auto it = rsps_.find(rsp_id);
    if (it == rsps_.end() || it->second.empty()) return false;

    // Exact personality resolution: target_behavior -> 0 -> target_behavior+100 -> 100
    // (192 FaceToFace mode-30 animations in material.db use rsp_type 100/101/110/111 with no 0 row!)
    // The factory files have no "affectionate" (2, 12) animations: 12 is an astronaut too, not the standard Loona
    if (target_behavior == 12) target_behavior = 10;
    const RspVariant* chosen = nullptr;
    const RspVariant* def0 = nullptr;
    const RspVariant* mdm_exact = nullptr;
    const RspVariant* mdm_def = nullptr;
    for (const auto& v : it->second) {
        if (v.rsp_type == target_behavior) {
            chosen = &v;
            break;
        }
        if (v.rsp_type == 0) def0 = &v;
        else if (v.rsp_type == target_behavior + 100) mdm_exact = &v;
        else if (v.rsp_type == 100) mdm_def = &v;
    }
    if (!chosen) chosen = def0;
    if (!chosen) chosen = mdm_exact;
    if (!chosen) chosen = mdm_def;
    if (!chosen) return false;

    out = ResolvedRsp{};
    out.info = *chosen;

    if (out.info.is_txt) out.play_types.push_back(0); // PlayType::TXT
    if (out.info.is_mp4) out.play_types.push_back(1); // PlayType::MP4

    // Exact rsp_alg lookup: target_behavior -> 0 -> target_behavior+100 -> 100
    auto ait = rsp_algs_.find(rsp_id);
    if (ait != rsp_algs_.end()) {
        auto bit = ait->second.find(target_behavior);
        if (bit == ait->second.end() || bit->second.empty()) bit = ait->second.find(0);
        if (bit == ait->second.end() || bit->second.empty()) bit = ait->second.find(target_behavior + 100);
        if (bit == ait->second.end() || bit->second.empty()) bit = ait->second.find(100);
        if (bit != ait->second.end() && !bit->second.empty()) {
            out.algs = bit->second;
            out.play_types.push_back(2); // PlayType::ALG
        }
    }

    std::sort(out.play_types.begin(), out.play_types.end());

    // Block intervals keyed by rsp_id (exact match to DBControl::get_DBRsp @ 0xefc1d0)
    (void)state_id;
    auto bkit = blocks_.find(rsp_id);
    if (bkit != blocks_.end()) {
        out.is_uninterrupted = bkit->second.is_uninterrupted;
        for (const auto& iv : bkit->second.intervals) {
            out.block_intervals[iv.event_code].push_back(iv);
        }
    }

    // rsp_osg IDs
    auto oit = rsp_osgs_.find(rsp_id);
    if (oit != rsp_osgs_.end()) {
        out.osg_ids = oit->second;
    }

    return true;
}

const std::vector<OsPair>* MaterialDb::get_osg_pairs(int64_t osg_id, int target_behavior) const {
    auto it = osg_os_.find(osg_id);
    if (it == osg_os_.end()) return nullptr;
    if (target_behavior == 12) target_behavior = 10; // as in resolve_rsp
    auto bit = it->second.find(target_behavior);
    if (bit != it->second.end() && !bit->second.empty()) {
        return &bit->second;
    }
    auto d0 = it->second.find(0);
    if (d0 != it->second.end() && !d0->second.empty()) {
        return &d0->second;
    }
    auto m1 = it->second.find(target_behavior + 100);
    if (m1 != it->second.end() && !m1->second.empty()) {
        return &m1->second;
    }
    auto m0 = it->second.find(100);
    if (m0 != it->second.end() && !m0->second.empty()) {
        return &m0->second;
    }
    return nullptr;
}

const StateNode* MaterialDb::get_state(uint32_t state_id) const {
    auto it = states_.find(state_id);
    return (it == states_.end()) ? nullptr : &it->second;
}

std::vector<uint32_t> MaterialDb::get_states_by_type(uint32_t mode_id, int32_t state_type) const {
    auto mit = mode_state_types_.find(mode_id);
    if (mit == mode_state_types_.end()) return {};
    auto tit = mit->second.find(state_type);
    if (tit == mit->second.end()) return {};
    return tit->second;
}

const std::vector<AlgSpec>* MaterialDb::get_mode_init_algs(uint32_t mode_id) const {
    auto it = mode_init_algs_.find(mode_id);
    return (it == mode_init_algs_.end()) ? nullptr : &it->second;
}

const std::vector<AccuRule>* MaterialDb::get_accu_rules(uint32_t mode_id, int32_t event_code) const {
    auto mit = accu_by_mode_.find(mode_id);
    if (mit == accu_by_mode_.end()) return nullptr;
    auto eit = mit->second.find(event_code);
    if (eit == mit->second.end()) return nullptr;
    return &eit->second;
}

std::vector<int32_t> MaterialDb::get_taskline_egroups(int32_t event_code) const {
    auto it = taskline_egroups_.find(event_code);
    if (it == taskline_egroups_.end() || it->second.empty()) {
        return {0}; // Exact match to DBControl::get_egroup_by_id @ 0xef0c30
    }
    return it->second;
}

const AlgorithmMeta* MaterialDb::get_algorithm(uint32_t alg_id) const {
    auto it = algorithms_.find(alg_id);
    return (it == algorithms_.end()) ? nullptr : &it->second;
}

bool MaterialDb::has_mode(uint32_t mode_id) const {
    return mode_names_.count(mode_id) != 0 || mode_state_types_.count(mode_id) != 0;
}

std::string MaterialDb::get_mode_name(uint32_t mode_id) const {
    auto it = mode_names_.find(mode_id);
    return (it == mode_names_.end()) ? ("mode_" + std::to_string(mode_id)) : it->second;
}

std::string MaterialDb::get_event_name(int32_t event_code) const {
    auto it = event_names_.find(event_code);
    return (it == event_names_.end()) ? ("event_" + std::to_string(event_code)) : it->second;
}

} // namespace loona_hal
