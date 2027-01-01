#pragma once

#include <atomic>
#include <chrono>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <string>
#include <vector>

namespace loona_hal {

enum class FacePack : uint8_t {
    Classic     = 0, // Enhanced stock silhouette (+ optional color/FX, pure passthrough if palette==Original)
    CyberVisor  = 1, // Chamfered cyber visor + inner neon contour + scanlines + corner HUD brackets + aura
    KawaiiStar  = 2, // Soft superellipse anime eyes + dual 4-point twinkling stars + pink cheek blush + rising stars
    NeonFox     = 3, // Tilted feline/fox silhouette + breathing vertical slit pupil + glowing whisker sparks
    PixelArcade = 4, // Crisp quantized LED dot-matrix eyes + phosphor cores + pixel particles + boot sweep
    SuperKitty  = 5, // Kids superhero kitten (Super Pisicuțe): cute cat-mask eyes + glowing ears + nose + paw sparkles
    SpiderHero  = 6, // Kids spider hero (Păienjenel & Spin): bold white spider-lenses + black frame + suit trim + web FX
};

enum class FacePalette : uint8_t {
    Turquoise = 0, // Albastru Turcoaz (#14F1D9 / #00E5FF / #06B6D4) - signature hero color
    Violet    = 1, // Nebulă Violet (#C4A1FF / #8B5CF6 / #5B21B6)
    Sakura    = 2, // Roz Sakura (#FF9EC4 / #FF5C9D / #D6336C)
    Emerald   = 3, // Aurora Smarald (#6BFFB8 / #10E88A / #059669)
    Solar     = 4, // Auriu Solar (#FFE066 / #FFB81F / #D97706)
    Rainbow   = 5, // Aurora Dinamică (live smooth 8s hue cycle)
    Original  = 6, // Stock factory amber/original (no chroma remap)
    Crimson   = 7, // Roșu Eroic (#FF6B7A / #FF2442 / #B91C1C) - Spidey / Super Hero Red
};

enum class FaceThemeMode : uint8_t {
    Fixed       = 0, // Always use user's selected pack + palette
    Auto        = 1, // React to real hardware/behavior triggers (petting, voice, music, games, charging, night)
    Shuffle     = 2, // Periodically randomize pack + palette on clip boundaries
    AutoShuffle = 3, // Periodic random variety + live hardware trigger reactions
};

// Tri-state FX override: -1 = pack default, 0 = force off, 1 = force on
struct FaceFxOverrides {
    int8_t scanlines = -1;
    int8_t sparkles  = -1;
    int8_t blush     = -1;
    int8_t aura      = -1;
};

struct FaceThemeConfig {
    FacePack pack           = FacePack::CyberVisor;
    FacePalette palette     = FacePalette::Turquoise;
    FaceThemeMode mode      = FaceThemeMode::AutoShuffle;
    bool lock_pack          = false;
    bool lock_palette       = false;
    int shuffle_interval_s  = 90;
    float intensity         = 1.0f; // 0.35 .. 1.0
    FaceFxOverrides fx;
};

// Live runtime context fed by hald / BehaviorEngine / intentd for smart trigger evaluation
struct FaceRuntimeContext {
    int mode_id          = 1;
    int state_id         = 0;
    int battery_pct      = 80;
    int charge_type      = 0;
    bool tts_playing     = false;
    bool mic_capturing   = false;
    bool music_playing   = false;
    bool live_active     = false;
    std::string clip_name;
};

struct FaceThemeStatus {
    FaceThemeConfig user_cfg;
    FacePack effective_pack       = FacePack::CyberVisor;
    FacePalette effective_palette = FacePalette::Turquoise;
    std::string active_trigger;   // "" when none
    uint64_t frames_processed     = 0;
    uint64_t frames_themed        = 0;
    uint64_t frames_passthrough   = 0;
    double avg_process_us         = 0.0;
    bool has_preview              = false;
};

const char* face_pack_to_str(FacePack p);
bool face_pack_from_str(const std::string& s, FacePack& out);

const char* face_palette_to_str(FacePalette c);
bool face_palette_from_str(const std::string& s, FacePalette& out);

const char* face_mode_to_str(FaceThemeMode m);
bool face_mode_from_str(const std::string& s, FaceThemeMode& out);

// Fast zero-heap real-time C++17 eye & face transformation engine for Loona's 320x256 YUV420P
// and 320x240 NV12 pipelines.
//
// Core invariant: NEVER modifies caller's FFmpeg AVFrame in place (avoids H.264 reference frame
// corruption!). Copies into internal pre-allocated scratch planes, detects eye blobs + protects
// non-eye props (UFO, cowboy hat, wolf scene), carves pack shape via pre-computed 64x64 SDF LUT,
// remaps eye chroma via 16x256 BT.601 YUV LUT, and composites pack FX (contours, scanlines,
// corner HUD brackets, twinkling 4-point stars, cheek blush, fox slit pupil + whiskers, LED dot
// matrix, floating particles, burst hearts/sparkles).
class FaceThemeEngine {
public:
    static constexpr int kW = 320;
    static constexpr int kH256 = 256;
    static constexpr int kH240 = 240;

    FaceThemeEngine();

    // Thread-safe config & persistence
    void set_config(const FaceThemeConfig& cfg);
    FaceThemeConfig get_config() const;
    bool load_json_file(const std::string& path);
    bool save_json_file(const std::string& path) const;

    // Instant random pack + palette (never repeats current combo; switches cleanly!)
    FaceThemeConfig randomize_now(bool keep_locked = true);

    // Runtime state + hardware event hooks (called from hald threads, lock-light)
    void update_runtime_context(const FaceRuntimeContext& ctx);
    void on_clip_started(const std::string& clip_name);
    void notify_petting();     // head pet -> Kawaii + Sakura + blush + hearts (6s hold)
    void notify_tap();         // quick tap -> sparkle burst (1.6s hold)
    void notify_voice_wake();  // KWS/voice -> Cyber + Turquoise (3s hold)
    void notify_music_state(bool playing);

    FaceThemeStatus get_status() const;
    std::string status_to_json() const;

    // Returns true if processing is currently a zero-cost passthrough (Classic + Original + no FX)
    bool is_pure_passthrough() const;

    // Process a 320x256 YUV420P frame (from FFmpeg MP4 decode).
    // Returns pointers to internal scratch Y/U/V planes (contiguous: stride 320 / 160 / 160),
    // valid until the next process_* call on this engine.
    // If passthrough, returns false (caller should send original AVFrame directly at zero copy cost).
    bool process_yuv420p_320x256(const uint8_t* src_y, int y_stride,
                                 const uint8_t* src_u, int u_stride,
                                 const uint8_t* src_v, int v_stride,
                                 const uint8_t*& out_y,
                                 const uint8_t*& out_u,
                                 const uint8_t*& out_v,
                                 double now_sec_override = -1.0);

    // Process a 320x240 NV12 frame (from VividEyes).
    // Returns true and sets out_nv12 to internal 115,200 B buffer; returns false on passthrough.
    bool process_nv12_320x240(const uint8_t* src_nv12,
                              const uint8_t*& out_nv12,
                              double now_sec_override = -1.0);

    // Export latest processed frame (cropped to visible 320x240) as 24-bit BMP for Web App live preview!
    bool get_preview_bmp(std::vector<uint8_t>& out_bmp) const;

    // Render a deterministic preview of any (pack, palette) applied to a built-in synthetic Loona eye frame
    // (used when no video clip has been played yet or for instant Web App gallery cards).
    static void render_synthetic_preview_bmp(FacePack pack,
                                             FacePalette palette,
                                             double t_sec,
                                             std::vector<uint8_t>& out_bmp);

private:
    struct YuvTriplet { uint8_t y, u, v; };
    struct EyeBlob {
        int x0 = 0, y0 = 0, x1 = 0, y1 = 0;
        int w = 0, h = 0;
        float cx = 0.0f, cy = 0.0f;
        int area = 0;
        int eye_color_px = 0;
        int white_px = 0;
        bool is_blue = false;
        float fill_ratio = 0.0f;
        float curve = 0.0f;
        float thick_ratio = 1.0f;
        int body_y = 185;
        uint8_t label = 0;
        bool valid = false;
    };

    struct EffectiveState {
        FacePack pack           = FacePack::CyberVisor;
        FacePalette palette     = FacePalette::Turquoise;
        float global_gain       = 1.0f;
        bool hearts             = false;
        bool sparkle_burst      = false;
        float blush_boost       = 0.0f;
        float particle_speed    = 1.0f;
        int battery_pct         = 80;
        bool charge_wave        = false;
        bool gaze               = false; // our own clips (LX_*): drawn pupils look where the eye's glow is
        std::string trigger_id;
    };

    EffectiveState resolve_effective_locked(double now_s);
    void init_sdf_luts();
    void rebuild_palette_lut(FacePalette pal, double now_s, float gain);
    void process_yuv420p_core(int frame_h, int safe_y0, const EffectiveState& eff, double now_s);
    void snapshot_preview_from_work(int frame_h, int safe_y0);

    struct EyeRunCtx;
    template <FacePack Pack>
    void process_eye_pixels(const EyeBlob& eye, bool is_right, float morph,
                            const EffectiveState& eff, const EyeRunCtx& rc);

    mutable std::mutex cfg_mtx_;
    FaceThemeConfig cfg_;
    FaceRuntimeContext rt_ctx_;

    // Timed triggers & shuffle state (monotonic seconds)
    double start_t_ = 0.0;
    double pet_until_ = 0.0;
    double tap_until_ = 0.0;
    double voice_until_ = 0.0;
    double pack_changed_t_ = 0.0;
    double next_shuffle_t_ = 0.0;
    FacePack shuffle_pack_ = FacePack::CyberVisor;
    FacePalette shuffle_pal_ = FacePalette::Turquoise;
    FacePack last_pack_seen_ = FacePack::CyberVisor;
    uint32_t rng_state_ = 0x51A7C0DEu;
    uint32_t pet_count_ = 0;
    uint32_t clip_seq_ = 0;
    std::string last_active_trigger_;

    // Stats
    std::atomic<uint64_t> frames_processed_{0};
    std::atomic<uint64_t> frames_themed_{0};
    std::atomic<uint64_t> frames_passthrough_{0};
    double ema_process_us_ = 0.0;

    // Pre-allocated scratch planes (zero per-frame heap alloc!)
    std::vector<uint8_t> work_y_;    // 320 * 256
    std::vector<uint8_t> work_u_;    // 160 * 128
    std::vector<uint8_t> work_v_;    // 160 * 128
    std::vector<uint8_t> orig_y_;    // 320 * 256 (clean reference for background checks & masks)
    std::vector<uint8_t> work_nv12_; // 320 * 240 * 3 / 2

    // Half-res (160x128) detection buffers
    std::vector<uint8_t> mask_cls_;   // 0=bg, 1=warm, 2=blue, 3=white, 4=other_bright
    std::vector<uint8_t> mask_lbl_;   // connected component label per 2x2 cell
    std::vector<uint8_t> dist_map_;   // chamfer inner distance (in 2x2 units) for contour FX
    std::vector<int32_t> ff_stack_;   // fixed flood-fill stack (160*128)

    // Pre-computed 64x64 SDF lookup tables (u,v in [-1..1] -> signed distance in [-1..1])
    static constexpr int kSdfN = 64;
    float sdf_chamfer_[kSdfN * kSdfN];
    float sdf_kawaii_[kSdfN * kSdfN];
    float sdf_cat_[kSdfN * kSdfN];
    float sdf_super_kitty_[kSdfN * kSdfN];
    float sdf_spider_[kSdfN * kSdfN];

    // Palette LUT (SoA for cache-friendly L1 access): 16 vertical bands x 256 luminance levels
    static constexpr int kBands = 16;
    uint8_t pal_y_[kBands][256];
    uint8_t pal_u_[kBands][256];
    uint8_t pal_v_[kBands][256];
    FacePalette lut_built_pal_ = FacePalette::Original;
    float lut_built_gain_ = -1.0f;
    double lut_built_rainbow_t_ = -10.0;

    // Temporal tracker for left & right eyes (eliminates jitter & handles prop overlap)
    EyeBlob prev_l_, prev_r_;
    int tracker_ttl_ = 0;
    float morph_ema_l_ = 0.0f;
    float morph_ema_r_ = 0.0f;
    float body_y_ema_ = 185.0f;

    // Thread-safe preview snapshot (320x240 YUV420P)
    mutable std::mutex preview_mtx_;
    std::vector<uint8_t> preview_y_; // 320 * 240
    std::vector<uint8_t> preview_u_; // 160 * 120
    std::vector<uint8_t> preview_v_; // 160 * 120
    bool has_preview_ = false;
};

} // namespace loona_hal
