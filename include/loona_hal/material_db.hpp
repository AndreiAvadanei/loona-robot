#pragma once

#include <cstdint>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace loona_hal {

struct AlgSpec {
    uint32_t alg_id  = 0;
    uint32_t attr_id = 0; // bit 0: continuous, bit 1: high-priority
};

struct AlgorithmMeta {
    uint32_t alg_id  = 0;
    uint32_t attr_id = 0;
    std::string alg_name;
    std::string alg_description;
};

struct BlockInterval {
    int32_t event_code = 0;
    int64_t srt_ms     = 0;
    int64_t end_ms     = 0;
};

struct OsPair {
    int64_t os_id          = 0;
    int32_t rsp_type       = 0;
    int32_t start_time_sec = 0;
    int32_t stop_time_sec  = 0;
};

struct OsTimelineEvent {
    uint32_t op       = 0; // 0 = START, 1 = STOP
    int64_t os_id     = 0;
    int32_t rsp_type  = 0;
    int32_t time_sec  = 0;
};

struct RspVariant {
    uint64_t rsp_uid         = 0;
    uint64_t rsp_id          = 0;
    int32_t rsp_type         = 0;
    std::string rsp_name;
    std::string rsp_description;
    int32_t rsp_duration     = 0;
    int32_t rsp_max_range    = -1;
    int32_t delay_time       = 0;
    double wake_up_threshold = 0.9; // exact default from DBRsp ctor (0x3feccccccccccccd)
    bool is_mp4              = false;
    bool is_txt              = false;
    int32_t is_adjust_waist  = 0;
};

// Resolved runtime DBRsp matching DBControl::get_DBRsp()
struct ResolvedRsp {
    RspVariant info;
    std::vector<int> play_types; // sorted ascending: 0=TXT, 1=MP4, 2=ALG
    std::vector<AlgSpec> algs;
    bool is_uninterrupted = false;
    std::unordered_map<int32_t, std::vector<BlockInterval>> block_intervals;
    std::vector<int64_t> osg_ids;
};

struct TransitionEdge {
    uint64_t srt_rsp_id = 0;  // 0 = wildcard (matches any current rsp_id in state)
    uint64_t target_id  = 0;  // end_rsp_id / end_state_id / end_mode_id
    uint8_t type        = 0;  // 1=rsp_rsp, 2=rsp_state, 3=rsp_mode
    uint8_t probability = 50; // rsp_state probability (0..100); 50 for rsp_rsp/rsp_mode
};

struct CommEdge {
    uint64_t srt_rsp_id           = 0;
    uint64_t end_communication_id = 0;
};

struct AccuRule {
    int32_t accu_id        = 0;
    uint32_t mode_id       = 0;
    int32_t event_code     = 0;
    int32_t max_count      = 0;
    uint32_t state_id      = 0;
    int32_t cool_down_time = 0; // ms
    bool count_zero        = false;
    bool mode_out_clear    = false;
};

struct StateNode {
    uint32_t state_id   = 0;
    uint32_t mode_id    = 0;
    int32_t state_type  = 0;
    std::string describe;
    std::string weighting;
    std::string is_recession;

    std::unordered_set<int32_t> ignored_events;
    // Keyed by event_code for O(1) runtime lookup
    std::unordered_map<int32_t, std::vector<TransitionEdge>> transitions;
    std::unordered_map<int32_t, std::vector<CommEdge>> communications;
};

struct MaterialDbStats {
    size_t modes              = 0;
    size_t states             = 0;
    size_t rsps               = 0;
    size_t rsp_state_edges    = 0;
    size_t rsp_mode_edges     = 0;
    size_t rsp_rsp_edges      = 0;
    size_t rsp_comm_edges     = 0;
    size_t rsp_alg_rows       = 0;
    size_t ignore_rows        = 0;
    size_t accumulate_rows    = 0;
    size_t algorithms         = 0;
    size_t osg_os_rows        = 0;
    size_t taskline_egroups   = 0;
    double load_ms            = 0.0;
};

// Preloads all material.db tables ONCE into flat memory structures for O(1) <1 us lookups
// (replaces stock MII_app's 10 SQLite queries across a 5-thread pool per state/rsp switch).
class MaterialDb {
public:
    bool load(const std::string& db_path, std::string& err);
    bool is_loaded() const { return loaded_; }
    // Adds the performances we made ourselves, on top of the factory ones. Each line of the list is
    // "<clip>\t<event>,<event>..."; the clip becomes a state like the factory song 24001/44001, and each event chooses
    // it at random, from every state where "sing" (45002) works. Returns how many clips were added.
    size_t load_extra_acts(const std::string& tsv_path);
    bool is_extra_clip(const std::string& name) const { return extra_clips_.count(name) != 0; }
    const MaterialDbStats& stats() const { return stats_; }

    // 2-tier exact personality resolution: target_behavior -> 0 (matches DBControl::get_DBRsp @ 0xefc1d0)
    bool resolve_rsp(uint64_t rsp_id, int target_behavior, ResolvedRsp& out, uint32_t state_id = 0) const;
    const std::vector<OsPair>* get_osg_pairs(int64_t osg_id, int target_behavior) const;

    const StateNode* get_state(uint32_t state_id) const;
    std::vector<uint32_t> get_states_by_type(uint32_t mode_id, int32_t state_type) const;
    // Exact DBControl::get_algs_by_mode 3-way JOIN (for call_alg_init / call_alg_deinit preload)
    const std::vector<AlgSpec>* get_mode_init_algs(uint32_t mode_id) const;
    const std::vector<AlgSpec>* get_mode_algs(uint32_t mode_id) const { return get_mode_init_algs(mode_id); }
    const std::vector<AccuRule>* get_accu_rules(uint32_t mode_id, int32_t event_code) const;
    std::vector<int32_t> get_taskline_egroups(int32_t event_code) const;
    const AlgorithmMeta* get_algorithm(uint32_t alg_id) const;
    bool has_mode(uint32_t mode_id) const;
    std::string get_mode_name(uint32_t mode_id) const;
    std::string get_event_name(int32_t event_code) const;

    // Parse block_info string into (srt_ms, end_ms, event_code) triplets (exact match to 0xefb770)
    static std::vector<BlockInterval> parse_block_info(const std::string& block_info);

    // Compile osg_os pairs into sorted START/STOP timeline (exact match to SendOs::get_osinfos @ 0xf2d370)
    static std::vector<OsTimelineEvent> build_os_timeline(const std::vector<OsPair>& pairs);

private:
    bool loaded_ = false;
    MaterialDbStats stats_{};

    std::unordered_map<uint32_t, std::string> mode_names_;
    std::unordered_map<int32_t, std::string> event_names_;
    std::unordered_map<uint32_t, AlgorithmMeta> algorithms_;
    std::unordered_map<uint32_t, std::vector<AlgSpec>> mode_init_algs_;

    std::unordered_map<uint32_t, StateNode> states_;
    // mode_id -> state_type -> [state_ids]
    std::unordered_map<uint32_t, std::unordered_map<int32_t, std::vector<uint32_t>>> mode_state_types_;

    // mode_id -> event_code -> [AccuRule]
    std::unordered_map<uint32_t, std::unordered_map<int32_t, std::vector<AccuRule>>> accu_by_mode_;

    // rsp_id -> [RspVariant]
    std::unordered_map<uint64_t, std::vector<RspVariant>> rsps_;
    // rsp_id -> rsp_type -> [AlgSpec]
    std::unordered_map<uint64_t, std::unordered_map<int32_t, std::vector<AlgSpec>>> rsp_algs_;
    // rsp_id -> (is_uninterrupted, intervals) (matches DBControl::get_DBRsp @ 0xefc1d0, no state_id filter)
    struct BlockRow {
        bool is_uninterrupted = false;
        std::vector<BlockInterval> intervals;
    };
    std::unordered_map<uint64_t, BlockRow> blocks_;
    // rsp_id -> [osg_id]
    std::unordered_map<uint64_t, std::vector<int64_t>> rsp_osgs_;
    // osg_id -> rsp_type -> [OsPair]
    std::unordered_map<int64_t, std::unordered_map<int32_t, std::vector<OsPair>>> osg_os_;

    // event_code -> [egroup_code] (from taskline_event_group)
    std::unordered_map<int32_t, std::vector<int32_t>> taskline_egroups_;
    std::unordered_set<std::string> extra_clips_;
};

} // namespace loona_hal
