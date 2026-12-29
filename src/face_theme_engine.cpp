#include "loona_hal/face_theme_engine.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fstream>
#include <sstream>

namespace loona_hal {

namespace {

constexpr double kPi = 3.14159265358979323846;

inline uint8_t clamp_u8(int v) {
    return static_cast<uint8_t>(v < 0 ? 0 : (v > 255 ? 255 : v));
}

inline int clamp_i(int v, int lo, int hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

inline float clamp_f(float v, float lo, float hi) {
    return v < lo ? lo : (v > hi ? hi : v);
}

inline float smoothstep(float e0, float e1, float x) {
    float t = clamp_f((x - e0) / (e1 - e0), 0.0f, 1.0f);
    return t * t * (3.0f - 2.0f * t);
}

inline double steady_now_sec() {
    using clk = std::chrono::steady_clock;
    return std::chrono::duration<double>(clk::now().time_since_epoch()).count();
}

struct RgbF { float r, g, b; };

// Convert sRGB [0..255] to BT.601 limited-range YUV (Y: 16..235, U/V: 16..240)
inline void rgb_to_bt601(float r, float g, float b, uint8_t& y, uint8_t& u, uint8_t& v) {
    const int yi = static_cast<int>(std::lround(16.0f + (65.481f * r + 128.553f * g + 24.966f * b) / 255.0f));
    const int ui = static_cast<int>(std::lround(128.0f + (-37.797f * r - 74.203f * g + 112.0f * b) / 255.0f));
    const int vi = static_cast<int>(std::lround(128.0f + (112.0f * r - 93.786f * g - 18.214f * b) / 255.0f));
    y = static_cast<uint8_t>(clamp_i(yi, 16, 235));
    u = static_cast<uint8_t>(clamp_i(ui, 16, 240));
    v = static_cast<uint8_t>(clamp_i(vi, 16, 240));
}

inline RgbF hsv_to_rgb(float h_deg, float s, float v) {
    float h = std::fmod(h_deg, 360.0f);
    if (h < 0.0f) h += 360.0f;
    const float c = v * s;
    const float x = c * (1.0f - std::fabs(std::fmod(h / 60.0f, 2.0f) - 1.0f));
    const float m = v - c;
    float r = 0, g = 0, b = 0;
    if (h < 60.0f)       { r = c; g = x; b = 0; }
    else if (h < 120.0f) { r = x; g = c; b = 0; }
    else if (h < 180.0f) { r = 0; g = c; b = x; }
    else if (h < 240.0f) { r = 0; g = x; b = c; }
    else if (h < 300.0f) { r = x; g = 0; b = c; }
    else                 { r = c; g = 0; b = x; }
    return { (r + m) * 255.0f, (g + m) * 255.0f, (b + m) * 255.0f };
}

inline RgbF lerp_rgb(const RgbF& a, const RgbF& b, float t) {
    return { a.r + (b.r - a.r) * t, a.g + (b.g - a.g) * t, a.b + (b.b - a.b) * t };
}

struct PaletteSpec {
    RgbF top, mid, edge, core;
};

PaletteSpec get_palette_spec(FacePalette pal, double now_s) {
    switch (pal) {
        case FacePalette::Turquoise:
            // Albastru Turcoaz — electric aqua top, vivid cyan-turquoise body, deep teal edge, icy core
            return { {20.0f, 241.0f, 217.0f}, {0.0f, 229.0f, 255.0f}, {6.0f, 178.0f, 212.0f}, {232.0f, 255.0f, 255.0f} };
        case FacePalette::Violet:
            return { {196.0f, 161.0f, 255.0f}, {139.0f, 92.0f, 246.0f}, {91.0f, 33.0f, 182.0f}, {243.0f, 235.0f, 255.0f} };
        case FacePalette::Sakura:
            return { {255.0f, 158.0f, 196.0f}, {255.0f, 92.0f, 157.0f}, {214.0f, 51.0f, 108.0f}, {255.0f, 240.0f, 245.0f} };
        case FacePalette::Emerald:
            return { {107.0f, 255.0f, 184.0f}, {16.0f, 232.0f, 138.0f}, {5.0f, 150.0f, 105.0f}, {237.0f, 255.0f, 246.0f} };
        case FacePalette::Solar:
            return { {255.0f, 224.0f, 102.0f}, {255.0f, 184.0f, 31.0f}, {217.0f, 119.0f, 6.0f}, {255.0f, 248.0f, 225.0f} };
        case FacePalette::Crimson:
            // Roșu Eroic — vivid cartoon superhero crimson red (Păienjenel / Super Hero!)
            return { {255.0f, 112.0f, 126.0f}, {255.0f, 36.0f, 66.0f}, {185.0f, 22.0f, 34.0f}, {255.0f, 244.0f, 246.0f} };
        case FacePalette::Rainbow: {
            const float hue = static_cast<float>(std::fmod(now_s * 45.0, 360.0)); // 8s full cycle
            return {
                hsv_to_rgb(hue - 62.0f, 0.85f, 1.0f),
                hsv_to_rgb(hue,         0.92f, 1.0f),
                hsv_to_rgb(hue + 68.0f, 0.95f, 0.88f),
                {248.0f, 252.0f, 255.0f}
            };
        }
        case FacePalette::Original:
        default:
            return { {255.0f, 220.0f, 105.0f}, {250.0f, 180.0f, 55.0f}, {205.0f, 115.0f, 20.0f}, {255.0f, 252.0f, 240.0f} };
    }
}

// Blend a single pixel in YUV420P (alpha in 0..256)
inline void blend_yuv_px(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                         int w, int h, int x, int y,
                         uint8_t cy, uint8_t cu, uint8_t cv, int alpha256,
                         const uint8_t* bg_check_y = nullptr, uint8_t bg_thresh = 255) {
    if (x < 0 || x >= w || y < 0 || y >= h || alpha256 <= 0) return;
    const size_t idx = static_cast<size_t>(y) * w + x;
    if (bg_check_y && bg_check_y[idx] >= bg_thresh) return;
    if (alpha256 >= 256) {
        wy[idx] = cy;
    } else {
        const int inv = 256 - alpha256;
        wy[idx] = static_cast<uint8_t>((wy[idx] * inv + cy * alpha256) >> 8);
    }
    const size_t uv_idx = static_cast<size_t>(y >> 1) * (w >> 1) + (x >> 1);
    const int uv_a = alpha256 >= 256 ? 256 : ((alpha256 + 1) >> 1); // softer chroma blend for subsampled UV
    const int inv_uv = 256 - uv_a;
    wu[uv_idx] = static_cast<uint8_t>((wu[uv_idx] * inv_uv + cu * uv_a) >> 8);
    wv[uv_idx] = static_cast<uint8_t>((wv[uv_idx] * inv_uv + cv * uv_a) >> 8);
}

// Additive-style glowing pixel on dark background (great for aura, blush, sparkles, whiskers)
inline void glow_yuv_px(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                        int w, int h, int x, int y,
                        uint8_t cy, uint8_t cu, uint8_t cv, int alpha256,
                        const uint8_t* orig_y = nullptr, uint8_t max_orig_y = 255) {
    if (x < 0 || x >= w || y < 0 || y >= h || alpha256 <= 0) return;
    const size_t idx = static_cast<size_t>(y) * w + x;
    if (orig_y && orig_y[idx] > max_orig_y) return;
    const int add_y = ((static_cast<int>(cy) - 16) * alpha256) >> 8;
    const int ny = std::min(235, static_cast<int>(wy[idx]) + add_y);
    wy[idx] = static_cast<uint8_t>(ny);
    const size_t uv_idx = static_cast<size_t>(y >> 1) * (w >> 1) + (x >> 1);
    const int inv = 256 - alpha256;
    wu[uv_idx] = static_cast<uint8_t>((wu[uv_idx] * inv + cu * alpha256) >> 8);
    wv[uv_idx] = static_cast<uint8_t>((wv[uv_idx] * inv + cv * alpha256) >> 8);
}

// Draw crisp 4-point star sparkle ✦ inside an eye or on background
void draw_four_point_star(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                          int w, int h, int cx, int cy_pos, int radius,
                          uint8_t sy, uint8_t su, uint8_t sv, int max_alpha,
                          const uint8_t* orig_y = nullptr, uint8_t max_orig_y = 255) {
    if (radius < 2) return;
    const float inv_r = 1.0f / static_cast<float>(radius);
    for (int dy = -radius; dy <= radius; ++dy) {
        const int py = cy_pos + dy;
        if (py < 0 || py >= h) continue;
        const float ay = std::fabs(static_cast<float>(dy)) * inv_r;
        for (int dx = -radius; dx <= radius; ++dx) {
            const int px = cx + dx;
            if (px < 0 || px >= w) continue;
            const float ax = std::fabs(static_cast<float>(dx)) * inv_r;
            // Sharp concave astroid star: sqrt(ax) + sqrt(ay) <= 1.0
            const float s_dist = std::sqrt(ax) + std::sqrt(ay);
            if (s_dist >= 1.05f) continue;
            float cov = clamp_f((1.05f - s_dist) * 3.2f, 0.0f, 1.0f);
            // Bright central core
            if (ax * ax + ay * ay < 0.09f) cov = 1.0f;
            const int a = static_cast<int>(cov * max_alpha);
            if (orig_y) {
                glow_yuv_px(wy, wu, wv, w, h, px, py, sy, su, sv, a, orig_y, max_orig_y);
            } else {
                blend_yuv_px(wy, wu, wv, w, h, px, py, sy, su, sv, a);
            }
        }
    }
}

// Draw soft glowing oval (cheek blush) on background below eyes
void draw_soft_oval_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                       const uint8_t* orig_y, int w, int h, int safe_y0,
                       int cx, int cy_pos, int rx, int ry,
                       uint8_t by, uint8_t bu, uint8_t bv, int max_alpha) {
    for (int dy = -ry; dy <= ry; ++dy) {
        const int py = cy_pos + dy;
        if (py < safe_y0 || py >= h) continue;
        const float ny = static_cast<float>(dy) / static_cast<float>(ry);
        for (int dx = -rx; dx <= rx; ++dx) {
            const int px = cx + dx;
            if (px < 0 || px >= w) continue;
            const float nx = static_cast<float>(dx) / static_cast<float>(rx);
            const float r2 = nx * nx + ny * ny;
            if (r2 >= 1.0f) continue;
            const float falloff = (1.0f - r2) * (1.0f - r2);
            const int a = static_cast<int>(falloff * max_alpha);
            glow_yuv_px(wy, wu, wv, w, h, px, py, by, bu, bv, a, orig_y, 26);
        }
    }
}

// Draw small cute pixel heart on background (petting trigger)
void draw_mini_heart_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                        const uint8_t* orig_y, int w, int h, int safe_y0,
                        int cx, int cy_pos, int radius,
                        uint8_t hy, uint8_t hu, uint8_t hv, int alpha256) {
    const float inv_r = 1.0f / static_cast<float>(std::max(3, radius));
    for (int dy = -radius; dy <= radius; ++dy) {
        const int py = cy_pos + dy;
        if (py < safe_y0 || py >= h) continue;
        const float y = -static_cast<float>(dy) * inv_r * 1.25f;
        for (int dx = -radius; dx <= radius; ++dx) {
            const int px = cx + dx;
            if (px < 0 || px >= w) continue;
            const float x = static_cast<float>(dx) * inv_r * 1.25f;
            const float a_val = x * x + y * y - 0.85f;
            const float f = a_val * a_val * a_val - x * x * y * y * y;
            if (f <= 0.0f) {
                glow_yuv_px(wy, wu, wv, w, h, px, py, hy, hu, hv, alpha256, orig_y, 28);
            }
        }
    }
}

// Draw cute glowing cartoon superhero kitty ear triangle above an eye (SuperKitty)
void draw_kitty_ear_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                       const uint8_t* orig_y, int w, int h, int safe_y0,
                       int base_x, int base_y, int ear_w, int ear_h, int tilt_x,
                       uint8_t oy, uint8_t ou, uint8_t ov,
                       uint8_t iy, uint8_t iu, uint8_t iv) {
    if (ear_w < 6 || ear_h < 6) return;
    const float x0 = static_cast<float>(base_x - ear_w / 2);
    const float y0 = static_cast<float>(base_y);
    const float x1 = static_cast<float>(base_x + ear_w / 2);
    const float y1 = static_cast<float>(base_y);
    const float x2 = static_cast<float>(base_x + tilt_x);
    const float y2 = static_cast<float>(base_y - ear_h);

    auto edge_fn = [](float ax, float ay, float bx, float by, float px, float py) {
        return (px - ax) * (by - ay) - (py - ay) * (bx - ax);
    };
    const float area = edge_fn(x0, y0, x1, y1, x2, y2);
    if (std::fabs(area) < 1.0f) return;
    const float inv_area = 1.0f / area;

    const int minx = std::max(0, static_cast<int>(std::floor(std::min({x0, x1, x2}))) - 1);
    const int maxx = std::min(w - 1, static_cast<int>(std::ceil(std::max({x0, x1, x2}))) + 1);
    const int miny = std::max(safe_y0, static_cast<int>(std::floor(y2)) - 1);
    const int maxy = std::min(h - 1, base_y + 1);

    for (int py = miny; py <= maxy; ++py) {
        for (int px = minx; px <= maxx; ++px) {
            const float fx = static_cast<float>(px);
            const float fy = static_cast<float>(py);
            const float w0 = edge_fn(x1, y1, x2, y2, fx, fy) * inv_area;
            const float w1 = edge_fn(x2, y2, x0, y0, fx, fy) * inv_area;
            const float w2 = edge_fn(x0, y0, x1, y1, fx, fy) * inv_area;
            const float mn = std::min({w0, w1, w2});
            if (mn < -0.04f) continue;
            const float cov = clamp_f((mn + 0.04f) * 14.0f, 0.0f, 1.0f);
            // Cute soft pink inner ear triangle when safely inside all 3 edges
            const bool is_inner = (w0 > 0.22f && w1 > 0.22f && w2 > 0.14f);
            const int a = static_cast<int>(cov * (is_inner ? 215.0f : 230.0f));
            if (is_inner) {
                glow_yuv_px(wy, wu, wv, w, h, px, py, iy, iu, iv, a, orig_y, 28);
            } else {
                glow_yuv_px(wy, wu, wv, w, h, px, py, oy, ou, ov, a, orig_y, 28);
            }
        }
    }
}

// Draw tiny adorable rounded pink kitty nose ▼ + cute mini ':3' kitty mouth between eyes (SuperKitty)
void draw_kitty_nose_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                        const uint8_t* orig_y, int w, int h, int safe_y0,
                        int cx, int cy_pos, int rx, int ry,
                        uint8_t ny, uint8_t nu, uint8_t nv) {
    for (int dy = -ry; dy <= ry; ++dy) {
        const int py = cy_pos + dy;
        if (py < safe_y0 || py >= h) continue;
        // Inverted soft triangle: wide at top (dy=-ry), cute rounded tip at bottom (dy=+ry)
        const float t = static_cast<float>(dy + ry) / static_cast<float>(std::max(1, 2 * ry)); // 0=top .. 1=bottom
        const float half_w = static_cast<float>(rx) * (1.0f - 0.78f * t) * std::sqrt(std::max(0.0f, 1.0f - std::pow(2.0f * t - 1.0f, 4.0f) * 0.35f));
        for (int dx = -rx; dx <= rx; ++dx) {
            const int px = cx + dx;
            if (px < 0 || px >= w) continue;
            const float dist = half_w - std::fabs(static_cast<float>(dx));
            if (dist < -0.5f) continue;
            const float cov = clamp_f(dist + 0.5f, 0.0f, 1.0f);
            glow_yuv_px(wy, wu, wv, w, h, px, py, ny, nu, nv, static_cast<int>(cov * 235.0f), orig_y, 28);
        }
    }
    // Cute mini 'ω' (:3) kitten smile right beneath the nose!
    const int my0 = cy_pos + ry + 2;
    if (my0 + 6 < h) {
        for (int side = -1; side <= 1; side += 2) {
            const float scx = static_cast<float>(cx + side * 6);
            const float scy = static_cast<float>(my0);
            for (int deg = 15; deg <= 165; deg += 10) {
                const float rad = static_cast<float>(deg) * (static_cast<float>(kPi) / 180.0f);
                const int px = static_cast<int>(std::lround(scx + std::cos(rad) * 6.0f));
                const int py = static_cast<int>(std::lround(scy + std::sin(rad) * 4.2f));
                glow_yuv_px(wy, wu, wv, w, h, px, py,     ny, nu, nv, 200, orig_y, 26);
                glow_yuv_px(wy, wu, wv, w, h, px, py + 1, ny, nu, nv, 145, orig_y, 26);
            }
        }
    }
}

// Draw tiny cute glowing paw print 🐾 on background (SuperKitty ambient particles)
void draw_mini_paw_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                      const uint8_t* orig_y, int w, int h, int safe_y0,
                      int cx, int cy_pos,
                      uint8_t py_c, uint8_t pu_c, uint8_t pv_c, int alpha256) {
    auto dot = [&](int dx0, int dy0, int rad) {
        for (int dy = -rad; dy <= rad; ++dy) {
            const int py = cy_pos + dy0 + dy;
            if (py < safe_y0 || py >= h) continue;
            for (int dx = -rad; dx <= rad; ++dx) {
                const int px = cx + dx0 + dx;
                if (px < 0 || px >= w) continue;
                if (dx * dx + dy * dy <= rad * rad) {
                    glow_yuv_px(wy, wu, wv, w, h, px, py, py_c, pu_c, pv_c, alpha256, orig_y, 26);
                }
            }
        }
    };
    dot(0, 2, 3);    // main paw pad
    dot(-4, -3, 1);  // left toe bean
    dot(0, -5, 1);   // center toe bean
    dot(4, -3, 1);   // right toe bean
}

// Draw crisp glowing comic-book spider-web corner with optional animated electric Spin pulse (SpiderHero)
void draw_spider_web_corner_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                               const uint8_t* orig_y, int w, int h, int safe_y0,
                               int ox, int oy, int dir_x, int radius, float spark_phase,
                               uint8_t base_y, uint8_t base_u, uint8_t base_v,
                               uint8_t core_y, uint8_t core_u, uint8_t core_v) {
    auto seg = [&](float x0, float y0, float x1, float y1, int base_a, bool with_spark) {
        const int steps = std::max(1, static_cast<int>(std::ceil(std::max(std::fabs(x1 - x0), std::fabs(y1 - y0)))));
        for (int i = 0; i <= steps; ++i) {
            const float t = static_cast<float>(i) / static_cast<float>(steps);
            const int px = static_cast<int>(std::lround(x0 + (x1 - x0) * t));
            const int py = static_cast<int>(std::lround(y0 + (y1 - y0) * t));
            if (py < safe_y0 || py >= h || px < 0 || px >= w) continue;
            const float spark = with_spark ? std::exp(-std::pow((t - spark_phase) * 6.5f, 2.0f)) : 0.0f;
            const int a = clamp_i(static_cast<int>(base_a * (1.0f - 0.35f * t) + spark * 130.0f), 0, 245);
            const uint8_t ly = (spark > 0.45f) ? core_y : base_y;
            const uint8_t lu = (spark > 0.45f) ? core_u : base_u;
            const uint8_t lv = (spark > 0.45f) ? core_v : base_v;
            glow_yuv_px(wy, wu, wv, w, h, px, py, ly, lu, lv, a, orig_y, 26);
        }
    };
    // 4 spokes fanning into the corner quadrant (angles 12..78 degrees)
    static constexpr float kAng[4] = { 0.22f, 0.58f, 0.96f, 1.34f };
    float sx[4], sy[4];
    for (int k = 0; k < 4; ++k) {
        sx[k] = static_cast<float>(ox) + static_cast<float>(dir_x) * std::cos(kAng[k]) * static_cast<float>(radius);
        sy[k] = static_cast<float>(oy) + std::sin(kAng[k]) * static_cast<float>(radius);
        seg(static_cast<float>(ox), static_cast<float>(oy), sx[k], sy[k], 145, (k == 1 || k == 2));
    }
    // 3 curved web rings connecting adjacent spokes (with subtle inward scallop!)
    static constexpr float kRing[3] = { 0.32f, 0.62f, 0.90f };
    for (int r = 0; r < 3; ++r) {
        const float rf = kRing[r];
        for (int k = 0; k < 3; ++k) {
            const float ax = ox + (sx[k] - ox) * rf;
            const float ay = oy + (sy[k] - oy) * rf;
            const float bx = ox + (sx[k + 1] - ox) * rf;
            const float by = oy + (sy[k + 1] - oy) * rf;
            // Midpoint pulled slightly inward toward origin for iconic scalloped comic spider-web!
            const float mx = ox + (0.5f * (ax + bx) - ox) * 0.88f;
            const float my = oy + (0.5f * (ay + by) - oy) * 0.88f;
            seg(ax, ay, mx, my, 128, false);
            seg(mx, my, bx, by, 128, false);
        }
    }
}

// Draw glowing HUD corner L-brackets around an eye bbox (CyberVisor)
void draw_hud_brackets_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                          const uint8_t* orig_y, int w, int h, int safe_y0,
                          int x0, int y0, int x1, int y1, int arm, int thick,
                          uint8_t cy, uint8_t cu, uint8_t cv, int alpha256) {
    auto hline = [&](int sx, int sy, int len) {
        for (int t = 0; t < thick; ++t)
            for (int i = 0; i < len; ++i)
                if (sy + t >= safe_y0)
                    glow_yuv_px(wy, wu, wv, w, h, sx + i, sy + t, cy, cu, cv, alpha256, orig_y, 32);
    };
    auto vline = [&](int sx, int sy, int len) {
        for (int t = 0; t < thick; ++t)
            for (int i = 0; i < len; ++i)
                if (sy + i >= safe_y0)
                    glow_yuv_px(wy, wu, wv, w, h, sx + t, sy + i, cy, cu, cv, alpha256, orig_y, 32);
    };
    // Top-left
    hline(x0, y0, arm); vline(x0, y0, arm);
    // Top-right
    hline(x1 - arm + 1, y0, arm); vline(x1 - thick + 1, y0, arm);
    // Bottom-left
    hline(x0, y1 - thick + 1, arm); vline(x0, y1 - arm + 1, arm);
    // Bottom-right
    hline(x1 - arm + 1, y1 - thick + 1, arm); vline(x1 - thick + 1, y1 - arm + 1, arm);
}

// Draw glowing slanted line on background (NeonFox whiskers with traveling spark!)
void draw_whisker_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                     const uint8_t* orig_y, int w, int h, int safe_y0,
                     int x0, int y0, int x1, int y1, float spark_pos,
                     uint8_t base_y, uint8_t base_u, uint8_t base_v,
                     uint8_t core_y, uint8_t core_u, uint8_t core_v) {
    const int steps = std::max(std::abs(x1 - x0), std::abs(y1 - y0));
    if (steps <= 0) return;
    for (int i = 0; i <= steps; ++i) {
        const float t = static_cast<float>(i) / static_cast<float>(steps);
        const int px = static_cast<int>(std::lround(x0 + (x1 - x0) * t));
        const int py = static_cast<int>(std::lround(y0 + (y1 - y0) * t));
        if (py < safe_y0) continue;
        // Fade toward outer tip + bright traveling spark pulse
        const float tip_fade = 1.0f - 0.55f * t;
        const float spark = std::exp(-std::pow((t - spark_pos) * 5.0f, 2.0f));
        const int a = static_cast<int>(clamp_f(tip_fade * 0.72f + spark * 0.45f, 0.0f, 1.0f) * 255.0f);
        const uint8_t ly = spark > 0.45f ? core_y : base_y;
        const uint8_t lu = spark > 0.45f ? core_u : base_u;
        const uint8_t lv = spark > 0.45f ? core_v : base_v;
        glow_yuv_px(wy, wu, wv, w, h, px, py, ly, lu, lv, a, orig_y, 28);
        glow_yuv_px(wy, wu, wv, w, h, px, py + 1, ly, lu, lv, a * 2 / 3, orig_y, 28);
    }
}

void encode_yuv420p_to_bmp24(const uint8_t* y_plane, const uint8_t* u_plane, const uint8_t* v_plane,
                             int w, int h, std::vector<uint8_t>& out_bmp) {
    const size_t pix_bytes = static_cast<size_t>(w) * h * 3U;
    out_bmp.resize(54U + pix_bytes);
    uint8_t* hdr = out_bmp.data();
    std::memset(hdr, 0, 54U);
    hdr[0] = 'B'; hdr[1] = 'M';
    const uint32_t file_sz = static_cast<uint32_t>(54U + pix_bytes);
    std::memcpy(hdr + 2, &file_sz, 4);
    const uint32_t off_bits = 54U;
    std::memcpy(hdr + 10, &off_bits, 4);
    const uint32_t dib_sz = 40U;
    std::memcpy(hdr + 14, &dib_sz, 4);
    const int32_t bw = w, bh = h;
    std::memcpy(hdr + 18, &bw, 4);
    std::memcpy(hdr + 22, &bh, 4);
    const uint16_t planes = 1, bpp = 24;
    std::memcpy(hdr + 26, &planes, 2);
    std::memcpy(hdr + 28, &bpp, 2);
    const uint32_t img_sz = static_cast<uint32_t>(pix_bytes);
    std::memcpy(hdr + 34, &img_sz, 4);

    uint8_t* dst = out_bmp.data() + 54U;
    const int uv_w = w / 2;
    for (int y = 0; y < h; ++y) {
        const int src_y_row = (h - 1) - y;
        const uint8_t* yr = y_plane + static_cast<size_t>(src_y_row) * w;
        const uint8_t* ur = u_plane + static_cast<size_t>(src_y_row >> 1) * uv_w;
        const uint8_t* vr = v_plane + static_cast<size_t>(src_y_row >> 1) * uv_w;
        uint8_t* out_row = dst + static_cast<size_t>(y) * w * 3U;
        for (int x = 0; x < w; ++x) {
            const int C = 298 * (static_cast<int>(yr[x]) - 16);
            const int U = static_cast<int>(ur[x >> 1]) - 128;
            const int V = static_cast<int>(vr[x >> 1]) - 128;
            out_row[x * 3 + 0] = clamp_u8((C + 516 * U + 128) >> 8);
            out_row[x * 3 + 1] = clamp_u8((C - 100 * U - 208 * V + 128) >> 8);
            out_row[x * 3 + 2] = clamp_u8((C + 409 * V + 128) >> 8);
        }
    }
}

bool is_game_mode_or_clip(int mode_id, const std::string& clip) {
    if (mode_id == 7 || mode_id == 8 || mode_id == 70 || mode_id == 911 ||
        mode_id == 912 || mode_id == 921 || mode_id == 922 || mode_id == 923) {
        return true;
    }
    return clip.rfind("GPT_game_", 0) == 0 || clip.rfind("Bu_", 0) == 0;
}

bool is_dance_mode_or_clip(int mode_id, const std::string& clip) {
    return mode_id == 6 || clip.rfind("Da_", 0) == 0;
}

bool is_sleep_mode_or_clip(int mode_id, const std::string& clip) {
    return mode_id == 16000 || clip.rfind("SL_", 0) == 0 || clip.rfind("PB_sleep", 0) == 0 ||
           clip.rfind("AJ_sleep", 0) == 0;
}

// Tiny JSON string / int / bool / float parser helpers (zero external JSON deps)
bool extract_json_str(const std::string& s, const char* key, std::string& out) {
    const std::string pat = std::string("\"") + key + "\"";
    size_t p = s.find(pat);
    if (p == std::string::npos) return false;
    p = s.find(':', p + pat.size());
    if (p == std::string::npos) return false;
    p = s.find('"', p + 1);
    if (p == std::string::npos) return false;
    size_t e = s.find('"', p + 1);
    if (e == std::string::npos) return false;
    out = s.substr(p + 1, e - p - 1);
    return true;
}

bool extract_json_int(const std::string& s, const char* key, int& out) {
    const std::string pat = std::string("\"") + key + "\"";
    size_t p = s.find(pat);
    if (p == std::string::npos) return false;
    p = s.find(':', p + pat.size());
    if (p == std::string::npos) return false;
    ++p;
    while (p < s.size() && (s[p] == ' ' || s[p] == '\t')) ++p;
    char* endp = nullptr;
    long v = std::strtol(s.c_str() + p, &endp, 10);
    if (endp == s.c_str() + p) return false;
    out = static_cast<int>(v);
    return true;
}

bool extract_json_float(const std::string& s, const char* key, float& out) {
    const std::string pat = std::string("\"") + key + "\"";
    size_t p = s.find(pat);
    if (p == std::string::npos) return false;
    p = s.find(':', p + pat.size());
    if (p == std::string::npos) return false;
    ++p;
    while (p < s.size() && (s[p] == ' ' || s[p] == '\t')) ++p;
    char* endp = nullptr;
    float v = std::strtof(s.c_str() + p, &endp);
    if (endp == s.c_str() + p) return false;
    out = v;
    return true;
}

bool extract_json_bool(const std::string& s, const char* key, bool& out) {
    const std::string pat = std::string("\"") + key + "\"";
    size_t p = s.find(pat);
    if (p == std::string::npos) return false;
    p = s.find(':', p + pat.size());
    if (p == std::string::npos) return false;
    ++p;
    while (p < s.size() && (s[p] == ' ' || s[p] == '\t')) ++p;
    if (s.compare(p, 4, "true") == 0)  { out = true; return true; }
    if (s.compare(p, 5, "false") == 0) { out = false; return true; }
    return false;
}

} // namespace

const char* face_pack_to_str(FacePack p) {
    switch (p) {
        case FacePack::Classic:     return "classic";
        case FacePack::CyberVisor:  return "cyber_visor";
        case FacePack::KawaiiStar:  return "kawaii_star";
        case FacePack::NeonFox:     return "neon_fox";
        case FacePack::PixelArcade: return "pixel_arcade";
        case FacePack::SuperKitty:  return "super_kitty";
        case FacePack::SpiderHero:  return "spider_hero";
    }
    return "cyber_visor";
}

bool face_pack_from_str(const std::string& s, FacePack& out) {
    if (s == "classic" || s == "original") { out = FacePack::Classic; return true; }
    if (s == "cyber_visor" || s == "cyber") { out = FacePack::CyberVisor; return true; }
    if (s == "kawaii_star" || s == "kawaii") { out = FacePack::KawaiiStar; return true; }
    if (s == "neon_fox" || s == "fox") { out = FacePack::NeonFox; return true; }
    if (s == "pixel_arcade" || s == "pixel") { out = FacePack::PixelArcade; return true; }
    if (s == "super_kitty" || s == "kitty" || s == "pisicute" || s == "super_pisicute") { out = FacePack::SuperKitty; return true; }
    if (s == "spider_hero" || s == "spider" || s == "spidey" || s == "spin" || s == "paienjenel") { out = FacePack::SpiderHero; return true; }
    return false;
}

const char* face_palette_to_str(FacePalette c) {
    switch (c) {
        case FacePalette::Turquoise: return "turquoise";
        case FacePalette::Violet:    return "violet";
        case FacePalette::Sakura:    return "sakura";
        case FacePalette::Emerald:   return "emerald";
        case FacePalette::Solar:     return "solar";
        case FacePalette::Rainbow:   return "rainbow";
        case FacePalette::Original:  return "original";
        case FacePalette::Crimson:   return "crimson";
    }
    return "turquoise";
}

bool face_palette_from_str(const std::string& s, FacePalette& out) {
    if (s == "turquoise" || s == "turcoaz" || s == "cyan") { out = FacePalette::Turquoise; return true; }
    if (s == "violet" || s == "purple") { out = FacePalette::Violet; return true; }
    if (s == "sakura" || s == "pink" || s == "roz") { out = FacePalette::Sakura; return true; }
    if (s == "emerald" || s == "green" || s == "smarald") { out = FacePalette::Emerald; return true; }
    if (s == "solar" || s == "gold" || s == "auriu") { out = FacePalette::Solar; return true; }
    if (s == "crimson" || s == "red" || s == "rosu") { out = FacePalette::Crimson; return true; }
    if (s == "rainbow" || s == "aurora") { out = FacePalette::Rainbow; return true; }
    if (s == "original" || s == "stock") { out = FacePalette::Original; return true; }
    return false;
}

const char* face_mode_to_str(FaceThemeMode m) {
    switch (m) {
        case FaceThemeMode::Fixed:       return "fixed";
        case FaceThemeMode::Auto:        return "auto";
        case FaceThemeMode::Shuffle:     return "shuffle";
        case FaceThemeMode::AutoShuffle: return "auto_shuffle";
    }
    return "auto";
}

bool face_mode_from_str(const std::string& s, FaceThemeMode& out) {
    if (s == "fixed" || s == "manual") { out = FaceThemeMode::Fixed; return true; }
    if (s == "auto" || s == "triggers") { out = FaceThemeMode::Auto; return true; }
    if (s == "shuffle" || s == "random") { out = FaceThemeMode::Shuffle; return true; }
    if (s == "auto_shuffle" || s == "triggers_random") { out = FaceThemeMode::AutoShuffle; return true; }
    return false;
}

FaceThemeEngine::FaceThemeEngine() {
    start_t_ = steady_now_sec();
    next_shuffle_t_ = start_t_ + 90.0;
    work_y_.resize(kW * kH256, 16);
    work_u_.resize((kW / 2) * (kH256 / 2), 128);
    work_v_.resize((kW / 2) * (kH256 / 2), 128);
    orig_y_.resize(kW * kH256, 16);
    work_nv12_.resize(kW * kH240 * 3 / 2, 16);

    mask_cls_.resize((kW / 2) * (kH256 / 2), 0);
    mask_lbl_.resize((kW / 2) * (kH256 / 2), 0);
    dist_map_.resize((kW / 2) * (kH256 / 2), 0);
    ff_stack_.resize((kW / 2) * (kH256 / 2), 0);

    preview_y_.resize(kW * kH240, 16);
    preview_u_.resize((kW / 2) * (kH240 / 2), 128);
    preview_v_.resize((kW / 2) * (kH240 / 2), 128);

    init_sdf_luts();
    rebuild_palette_lut(cfg_.palette, 0.0, cfg_.intensity);
}

void FaceThemeEngine::init_sdf_luts() {
    for (int iy = 0; iy < kSdfN; ++iy) {
        const float v = -1.0f + 2.0f * (static_cast<float>(iy) + 0.5f) / static_cast<float>(kSdfN);
        for (int ix = 0; ix < kSdfN; ++ix) {
            const float u = -1.0f + 2.0f * (static_cast<float>(ix) + 0.5f) / static_cast<float>(kSdfN);
            const size_t idx = static_cast<size_t>(iy) * kSdfN + ix;

            // 1. Cyber Visor: crisp asymmetric beveled sci-fi visor (sharp top-outer & bottom-inner chamfer)
            {
                const float c = (u > 0.0f && v < 0.0f) ? 0.62f
                              : (u < 0.0f && v > 0.0f) ? 0.44f
                              : 0.18f;
                const float ax = std::fabs(u);
                const float ay = std::fabs(v);
                const float d_box = std::max(ax - 0.98f, ay - 0.98f);
                const float d_cham = (ax + ay - (1.96f - c)) * 0.70710678f;
                sdf_chamfer_[idx] = std::max(d_box, d_cham);
            }

            // 2. Kawaii Starlight: plush superellipse (n=2.4) with cute slight outer-corner lift
            {
                const float vv = v + 0.05f * u;
                const float au = std::fabs(u);
                const float av = std::fabs(vv);
                const float p = std::pow(au, 2.4f) + std::pow(av, 2.4f);
                sdf_kawaii_[idx] = std::pow(p, 1.0f / 2.4f) - 0.99f;
            }

            // 3. Neon Fox: sleek expressive feline/fox eye (slanted brow + dramatic outer cat-wing lift)
            {
                const float t = 0.5f * (u + 1.0f); // 0=inner .. 1=outer
                const float top_edge = -0.96f + 0.44f * (1.0f - t) + 0.14f * (t - 0.55f) * (t - 0.55f);
                const float bot_edge = 0.88f * std::sqrt(std::max(0.0f, 1.0f - u * u * 0.85f)) + 0.12f - 0.44f * t * t;
                const float d_v = std::max(top_edge - v, v - bot_edge);
                const float d_u = std::fabs(u) - 0.98f;
                sdf_cat_[idx] = std::max(d_v, d_u);
            }

            // 4. Super Pisicuțe (SuperKitty): big joyful hero-kitten eye with cute playful outer cat-wing lift!
            {
                const float pos_u = std::max(0.0f, u);
                const float vv = v + 0.19f * pos_u * pos_u - 0.04f;
                const float au = std::fabs(u);
                const float av = std::fabs(vv);
                const float p = std::pow(au, 2.35f) + std::pow(av, 2.35f);
                sdf_super_kitty_[idx] = std::pow(p, 1.0f / 2.35f) - 0.99f;
            }

            // 5. Păienjenel & Spin (SpiderHero): iconic friendly tapered spider-mask superhero lens!
            {
                const float t = 0.5f * (u + 1.0f); // 0=inner nose bridge .. 1=outer temple wing
                const float top_edge = -0.96f + 0.72f * std::pow(1.0f - t, 1.55f);
                const float zn = (t - 0.48f) / 0.56f;
                const float arch = std::sqrt(std::max(0.0f, 1.0f - zn * zn));
                const float bot_edge = -0.14f + 1.12f * arch - 0.34f * std::pow(t, 2.5f);
                const float d_v = std::max(top_edge - v, v - bot_edge);
                const float d_u = std::fabs(u) - 0.97f;
                sdf_spider_[idx] = std::max(d_v, d_u);
            }
        }
    }
}

void FaceThemeEngine::rebuild_palette_lut(FacePalette pal, double now_s, float gain) {
    if (pal != FacePalette::Rainbow && pal == lut_built_pal_ && std::fabs(gain - lut_built_gain_) < 0.01f) {
        return;
    }
    if (pal == FacePalette::Rainbow && lut_built_pal_ == FacePalette::Rainbow &&
        std::fabs(now_s - lut_built_rainbow_t_) < 0.035 && std::fabs(gain - lut_built_gain_) < 0.01f) {
        return;
    }

    const PaletteSpec sp = get_palette_spec(pal, now_s);
    const RgbF black{0.0f, 0.0f, 0.0f};
    const float g = clamp_f(gain, 0.35f, 1.05f);

    for (int band = 0; band < kBands; ++band) {
        const float v_pos = static_cast<float>(band) / static_cast<float>(kBands - 1);
        const RgbF body = (v_pos < 0.5f)
            ? lerp_rgb(sp.top, sp.mid, v_pos * 2.0f)
            : lerp_rgb(sp.mid, sp.edge, (v_pos - 0.5f) * 2.0f);
        const RgbF dark_edge = lerp_rgb(black, sp.edge, 0.45f);

        for (int yi = 0; yi < 256; ++yi) {
            RgbF c;
            if (yi <= 18) {
                c = black;
            } else if (yi <= 62) {
                c = lerp_rgb(black, dark_edge, static_cast<float>(yi - 18) / 44.0f);
            } else if (yi <= 108) {
                c = lerp_rgb(dark_edge, sp.edge, static_cast<float>(yi - 62) / 46.0f);
            } else if (yi <= 194) {
                c = lerp_rgb(sp.edge, body, static_cast<float>(yi - 108) / 86.0f);
            } else if (yi <= 232) {
                c = lerp_rgb(body, sp.core, static_cast<float>(yi - 194) / 38.0f);
            } else {
                c = sp.core;
            }
            uint8_t oy, ou, ov;
            rgb_to_bt601(clamp_f(c.r * g, 0.0f, 255.0f),
                         clamp_f(c.g * g, 0.0f, 255.0f),
                         clamp_f(c.b * g, 0.0f, 255.0f), oy, ou, ov);
            pal_lut_[band][yi] = {oy, ou, ov};
        }
    }

    lut_built_pal_ = pal;
    lut_built_gain_ = gain;
    lut_built_rainbow_t_ = now_s;
}

void FaceThemeEngine::set_config(const FaceThemeConfig& cfg) {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    if (cfg.pack != cfg_.pack) {
        pack_changed_t_ = steady_now_sec();
    }
    cfg_ = cfg;
    cfg_.intensity = clamp_f(cfg_.intensity, 0.35f, 1.0f);
    cfg_.shuffle_interval_s = clamp_i(cfg_.shuffle_interval_s, 15, 3600);
    shuffle_pack_ = cfg_.pack;
    shuffle_pal_ = cfg_.palette;
    next_shuffle_t_ = steady_now_sec() + static_cast<double>(cfg_.shuffle_interval_s);
}

FaceThemeConfig FaceThemeEngine::get_config() const {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    return cfg_;
}

FaceThemeConfig FaceThemeEngine::randomize_now(bool keep_locked) {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    struct HeroCombo { FacePack pk; FacePalette pl; };
    // Curated iconic combos so random & Auto+Random always look awesome (kids heroes + signature Turquoise!)
    static constexpr HeroCombo kCurated[12] = {
        { FacePack::CyberVisor,  FacePalette::Turquoise },
        { FacePack::SuperKitty,  FacePalette::Turquoise },
        { FacePack::SpiderHero,  FacePalette::Crimson   },
        { FacePack::SpiderHero,  FacePalette::Turquoise },
        { FacePack::KawaiiStar,  FacePalette::Sakura    },
        { FacePack::SuperKitty,  FacePalette::Solar     },
        { FacePack::NeonFox,     FacePalette::Violet    },
        { FacePack::PixelArcade, FacePalette::Emerald   },
        { FacePack::SpiderHero,  FacePalette::Violet    },
        { FacePack::SuperKitty,  FacePalette::Sakura    },
        { FacePack::PixelArcade, FacePalette::Rainbow   },
        { FacePack::CyberVisor,  FacePalette::Violet    },
    };
    static constexpr FacePack kPacks[6] = {
        FacePack::CyberVisor, FacePack::KawaiiStar, FacePack::NeonFox,
        FacePack::PixelArcade, FacePack::SuperKitty, FacePack::SpiderHero
    };
    static constexpr FacePalette kPals[7] = {
        FacePalette::Turquoise, FacePalette::Crimson, FacePalette::Violet,
        FacePalette::Sakura, FacePalette::Emerald, FacePalette::Solar, FacePalette::Rainbow
    };
    auto next_u32 = [&]() -> uint32_t {
        uint32_t x = rng_state_;
        x ^= x << 13; x ^= x >> 17; x ^= x << 5;
        rng_state_ = x ? x : 0xA341316Cu;
        return rng_state_;
    };
    const bool lk_pk = keep_locked && cfg_.lock_pack;
    const bool lk_pl = keep_locked && cfg_.lock_palette;
    FacePack np = cfg_.pack;
    FacePalette nc = cfg_.palette;
    for (int tries = 0; tries < 12; ++tries) {
        if (!lk_pk && !lk_pl) {
            const auto& c = kCurated[next_u32() % 12U];
            np = c.pk;
            nc = c.pl;
            if (np != cfg_.pack) break; // Always show a visibly different pack!
        } else {
            if (!lk_pk) np = kPacks[next_u32() % 6U];
            if (!lk_pl) nc = kPals[next_u32() % 7U];
            if (np != cfg_.pack || nc != cfg_.palette) break;
        }
    }
    cfg_.pack = np;
    cfg_.palette = nc;
    shuffle_pack_ = np;
    shuffle_pal_ = nc;
    pack_changed_t_ = steady_now_sec();
    next_shuffle_t_ = pack_changed_t_ + static_cast<double>(cfg_.shuffle_interval_s);
    return cfg_;
}

bool FaceThemeEngine::load_json_file(const std::string& path) {
    std::ifstream ifs(path);
    if (!ifs.is_open()) return false;
    std::stringstream ss;
    ss << ifs.rdbuf();
    const std::string s = ss.str();

    FaceThemeConfig loaded = get_config();
    std::string tmp;
    if (extract_json_str(s, "pack", tmp))    face_pack_from_str(tmp, loaded.pack);
    if (extract_json_str(s, "palette", tmp)) face_palette_from_str(tmp, loaded.palette);
    if (extract_json_str(s, "mode", tmp))    face_mode_from_str(tmp, loaded.mode);
    extract_json_bool(s, "lock_pack", loaded.lock_pack);
    extract_json_bool(s, "lock_palette", loaded.lock_palette);
    extract_json_int(s, "shuffle_interval_s", loaded.shuffle_interval_s);
    extract_json_float(s, "intensity", loaded.intensity);
    int v = -1;
    if (extract_json_int(s, "fx_scanlines", v)) loaded.fx.scanlines = static_cast<int8_t>(clamp_i(v, -1, 1));
    if (extract_json_int(s, "fx_sparkles", v))  loaded.fx.sparkles  = static_cast<int8_t>(clamp_i(v, -1, 1));
    if (extract_json_int(s, "fx_blush", v))     loaded.fx.blush     = static_cast<int8_t>(clamp_i(v, -1, 1));
    if (extract_json_int(s, "fx_aura", v))      loaded.fx.aura      = static_cast<int8_t>(clamp_i(v, -1, 1));
    set_config(loaded);
    return true;
}

bool FaceThemeEngine::save_json_file(const std::string& path) const {
    const FaceThemeConfig c = get_config();
    const std::string tmp = path + ".tmp";
    std::ofstream ofs(tmp, std::ios::trunc);
    if (!ofs.is_open()) return false;
    ofs << "{\n"
        << "  \"pack\": \"" << face_pack_to_str(c.pack) << "\",\n"
        << "  \"palette\": \"" << face_palette_to_str(c.palette) << "\",\n"
        << "  \"mode\": \"" << face_mode_to_str(c.mode) << "\",\n"
        << "  \"lock_pack\": " << (c.lock_pack ? "true" : "false") << ",\n"
        << "  \"lock_palette\": " << (c.lock_palette ? "true" : "false") << ",\n"
        << "  \"shuffle_interval_s\": " << c.shuffle_interval_s << ",\n"
        << "  \"intensity\": " << c.intensity << ",\n"
        << "  \"fx_scanlines\": " << static_cast<int>(c.fx.scanlines) << ",\n"
        << "  \"fx_sparkles\": " << static_cast<int>(c.fx.sparkles) << ",\n"
        << "  \"fx_blush\": " << static_cast<int>(c.fx.blush) << ",\n"
        << "  \"fx_aura\": " << static_cast<int>(c.fx.aura) << "\n"
        << "}\n";
    ofs.close();
    if (!ofs) return false;
    return std::rename(tmp.c_str(), path.c_str()) == 0;
}

void FaceThemeEngine::update_runtime_context(const FaceRuntimeContext& ctx) {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    rt_ctx_ = ctx;
}

void FaceThemeEngine::on_clip_started(const std::string& clip_name) {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    rt_ctx_.clip_name = clip_name;
    ++clip_seq_;
    // Reset temporal morph EMA cleanly on clip switch
    tracker_ttl_ = 0;
    morph_ema_l_ = 0.0f;
    morph_ema_r_ = 0.0f;

    // Shuffle cleanly on clip boundary when interval elapsed (curated hero & kids combos!)
    const double now = steady_now_sec();
    if ((cfg_.mode == FaceThemeMode::Shuffle || cfg_.mode == FaceThemeMode::AutoShuffle) &&
        now >= next_shuffle_t_) {
        struct HeroCombo { FacePack pk; FacePalette pl; };
        static constexpr HeroCombo kCurated[12] = {
            { FacePack::CyberVisor,  FacePalette::Turquoise },
            { FacePack::SuperKitty,  FacePalette::Turquoise },
            { FacePack::SpiderHero,  FacePalette::Crimson   },
            { FacePack::SpiderHero,  FacePalette::Turquoise },
            { FacePack::KawaiiStar,  FacePalette::Sakura    },
            { FacePack::SuperKitty,  FacePalette::Solar     },
            { FacePack::NeonFox,     FacePalette::Violet    },
            { FacePack::PixelArcade, FacePalette::Emerald   },
            { FacePack::SpiderHero,  FacePalette::Violet    },
            { FacePack::SuperKitty,  FacePalette::Sakura    },
            { FacePack::PixelArcade, FacePalette::Rainbow   },
            { FacePack::CyberVisor,  FacePalette::Violet    },
        };
        static constexpr FacePack kPacks[6] = {
            FacePack::CyberVisor, FacePack::KawaiiStar, FacePack::NeonFox,
            FacePack::PixelArcade, FacePack::SuperKitty, FacePack::SpiderHero
        };
        static constexpr FacePalette kPals[7] = {
            FacePalette::Turquoise, FacePalette::Crimson, FacePalette::Violet,
            FacePalette::Sakura, FacePalette::Emerald, FacePalette::Solar, FacePalette::Rainbow
        };
        auto next_u32 = [&]() -> uint32_t {
            uint32_t x = rng_state_;
            x ^= x << 13; x ^= x >> 17; x ^= x << 5;
            rng_state_ = x ? x : 0xCAFEBABEu;
            return rng_state_;
        };
        const FacePack prev_pk = shuffle_pack_;
        const FacePalette prev_pl = shuffle_pal_;
        for (int tries = 0; tries < 12; ++tries) {
            if (!cfg_.lock_pack && !cfg_.lock_palette) {
                const auto& c = kCurated[next_u32() % 12U];
                shuffle_pack_ = c.pk;
                shuffle_pal_  = c.pl;
                if (shuffle_pack_ != prev_pk) break;
            } else {
                if (!cfg_.lock_pack)    shuffle_pack_ = kPacks[next_u32() % 6U];
                if (!cfg_.lock_palette) shuffle_pal_  = kPals[next_u32() % 7U];
                if (shuffle_pack_ != prev_pk || shuffle_pal_ != prev_pl) break;
            }
        }
        pack_changed_t_ = now;
        next_shuffle_t_ = now + static_cast<double>(cfg_.shuffle_interval_s);
    }
}

void FaceThemeEngine::notify_petting() {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    ++pet_count_;
    pet_until_ = steady_now_sec() + 6.5;
}

void FaceThemeEngine::notify_tap() {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    tap_until_ = steady_now_sec() + 1.8;
}

void FaceThemeEngine::notify_voice_wake() {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    voice_until_ = steady_now_sec() + 3.5;
}

void FaceThemeEngine::notify_music_state(bool playing) {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    rt_ctx_.music_playing = playing;
}

FaceThemeEngine::EffectiveState FaceThemeEngine::resolve_effective_locked(double now_s) {
    EffectiveState e;
    const bool is_shuf = (cfg_.mode == FaceThemeMode::Shuffle || cfg_.mode == FaceThemeMode::AutoShuffle);
    e.pack        = is_shuf ? (cfg_.lock_pack ? cfg_.pack : shuffle_pack_) : cfg_.pack;
    e.palette     = is_shuf ? (cfg_.lock_palette ? cfg_.palette : shuffle_pal_) : cfg_.palette;
    e.global_gain = cfg_.intensity;
    e.battery_pct = rt_ctx_.battery_pct;
    e.gaze        = rt_ctx_.clip_name.rfind("LX_", 0) == 0;

    const bool use_triggers = (cfg_.mode == FaceThemeMode::Auto || cfg_.mode == FaceThemeMode::AutoShuffle);
    if (!use_triggers) {
        return e;
    }

    auto apply_pack = [&](FacePack p) { if (!cfg_.lock_pack) e.pack = p; };
    auto apply_pal  = [&](FacePalette c) { if (!cfg_.lock_palette) e.palette = c; };

    // Priority order (highest first): low_battery > petting > tap > voice > game > dance > sleep > charging > night
    if (rt_ctx_.charge_type == 0 && rt_ctx_.battery_pct > 0 && rt_ctx_.battery_pct <= 15) {
        e.trigger_id = "low_battery";
        apply_pal(FacePalette::Solar);
        e.global_gain *= 0.68f;
    } else if (now_s < pet_until_) {
        e.trigger_id = "petting";
        // Alternate between adorable Super Pisicuțe & Kawaii Starlight when petted!
        if ((pet_count_ & 1U) != 0U) {
            apply_pack(FacePack::SuperKitty);
            apply_pal(((pet_count_ >> 1) & 1U) ? FacePalette::Turquoise : FacePalette::Sakura);
        } else {
            apply_pack(FacePack::KawaiiStar);
            apply_pal(FacePalette::Sakura);
        }
        e.hearts = true;
        e.blush_boost = 0.25f;
    } else if (now_s < tap_until_) {
        e.trigger_id = "tap";
        e.sparkle_burst = true;
    } else if (now_s < voice_until_ || rt_ctx_.mode_id == 4 || rt_ctx_.mode_id == 200 ||
               rt_ctx_.tts_playing || rt_ctx_.mic_capturing || rt_ctx_.live_active) {
        e.trigger_id = "voice";
        apply_pack(FacePack::CyberVisor);
        apply_pal(FacePalette::Turquoise);
    } else if (is_game_mode_or_clip(rt_ctx_.mode_id, rt_ctx_.clip_name)) {
        e.trigger_id = "game";
        // Alternate games between Păienjenel / Spin superhero mode & Pixel Arcade!
        if ((clip_seq_ & 1U) != 0U) {
            apply_pack(FacePack::SpiderHero);
            apply_pal(((clip_seq_ >> 1) & 1U) ? FacePalette::Turquoise : FacePalette::Crimson);
        } else {
            apply_pack(FacePack::PixelArcade);
            apply_pal(FacePalette::Emerald);
        }
    } else if (rt_ctx_.music_playing || is_dance_mode_or_clip(rt_ctx_.mode_id, rt_ctx_.clip_name)) {
        e.trigger_id = "dance";
        apply_pack(FacePack::PixelArcade);
        apply_pal(FacePalette::Rainbow);
        e.particle_speed = 2.0f;
    } else if (is_sleep_mode_or_clip(rt_ctx_.mode_id, rt_ctx_.clip_name)) {
        e.trigger_id = "sleep";
        apply_pal(FacePalette::Violet);
        e.global_gain *= 0.55f;
    } else if (rt_ctx_.charge_type > 0 || rt_ctx_.mode_id == 18000) {
        e.trigger_id = "charging";
        apply_pal(FacePalette::Emerald);
        e.charge_wave = true;
    } else {
        // Gentle night mode (22:00..06:59 local time)
        const std::time_t tt = std::time(nullptr);
        std::tm lt{};
#ifdef _WIN32
        localtime_s(&lt, &tt);
#else
        localtime_r(&tt, &lt);
#endif
        if (lt.tm_hour >= 22 || lt.tm_hour < 7) {
            e.trigger_id = "night";
            apply_pal(FacePalette::Violet);
            e.global_gain *= 0.78f;
        }
    }

    if (e.pack != last_pack_seen_) {
        last_pack_seen_ = e.pack;
        pack_changed_t_ = now_s;
    }
    return e;
}

bool FaceThemeEngine::is_pure_passthrough() const {
    std::lock_guard<std::mutex> lk(cfg_mtx_);
    if (cfg_.mode != FaceThemeMode::Fixed) return false;
    return cfg_.pack == FacePack::Classic &&
           cfg_.palette == FacePalette::Original &&
           cfg_.fx.scanlines != 1 &&
           cfg_.fx.sparkles != 1 &&
           cfg_.fx.blush != 1 &&
           cfg_.fx.aura != 1 &&
           cfg_.intensity >= 0.98f;
}

FaceThemeStatus FaceThemeEngine::get_status() const {
    FaceThemeStatus st;
    const double now_s = steady_now_sec();
    {
        std::lock_guard<std::mutex> lk(cfg_mtx_);
        st.user_cfg = cfg_;
        // Resolve effective without mutating
        FaceThemeEngine* self = const_cast<FaceThemeEngine*>(this);
        const EffectiveState eff = self->resolve_effective_locked(now_s);
        st.effective_pack = eff.pack;
        st.effective_palette = eff.palette;
        st.active_trigger = eff.trigger_id;
        st.avg_process_us = ema_process_us_;
    }
    {
        std::lock_guard<std::mutex> plk(preview_mtx_);
        st.has_preview = has_preview_;
    }
    st.frames_processed = frames_processed_.load(std::memory_order_relaxed);
    st.frames_themed = frames_themed_.load(std::memory_order_relaxed);
    st.frames_passthrough = frames_passthrough_.load(std::memory_order_relaxed);
    return st;
}

std::string FaceThemeEngine::status_to_json() const {
    const FaceThemeStatus st = get_status();
    char buf[768];
    std::snprintf(
        buf, sizeof(buf),
        "{\"pack\":\"%s\",\"palette\":\"%s\",\"mode\":\"%s\","
        "\"effective_pack\":\"%s\",\"effective_palette\":\"%s\","
        "\"active_trigger\":\"%s\",\"lock_pack\":%s,\"lock_palette\":%s,"
        "\"shuffle_interval_s\":%d,\"intensity\":%.2f,"
        "\"fx\":{\"scanlines\":%d,\"sparkles\":%d,\"blush\":%d,\"aura\":%d},"
        "\"frames_processed\":%llu,\"frames_themed\":%llu,\"frames_passthrough\":%llu,"
        "\"avg_process_us\":%.1f,\"has_preview\":%s}",
        face_pack_to_str(st.user_cfg.pack),
        face_palette_to_str(st.user_cfg.palette),
        face_mode_to_str(st.user_cfg.mode),
        face_pack_to_str(st.effective_pack),
        face_palette_to_str(st.effective_palette),
        st.active_trigger.c_str(),
        st.user_cfg.lock_pack ? "true" : "false",
        st.user_cfg.lock_palette ? "true" : "false",
        st.user_cfg.shuffle_interval_s,
        static_cast<double>(st.user_cfg.intensity),
        static_cast<int>(st.user_cfg.fx.scanlines),
        static_cast<int>(st.user_cfg.fx.sparkles),
        static_cast<int>(st.user_cfg.fx.blush),
        static_cast<int>(st.user_cfg.fx.aura),
        static_cast<unsigned long long>(st.frames_processed),
        static_cast<unsigned long long>(st.frames_themed),
        static_cast<unsigned long long>(st.frames_passthrough),
        st.avg_process_us,
        st.has_preview ? "true" : "false");
    return std::string(buf);
}

void FaceThemeEngine::process_yuv420p_core(int frame_h, int safe_y0, const EffectiveState& eff, double now_s) {
    const int hw = kW / 2;       // 160
    const int hh = frame_h / 2;  // 128 or 120

    // Keep clean reference of original Y before mutations
    std::memcpy(orig_y_.data(), work_y_.data(), static_cast<size_t>(kW) * frame_h);

    // 1. Full-scene guard: average luminance of 4px visible border -> skip non-black full scenes (cowboy hat, wolf face)
    {
        uint64_t border_sum = 0;
        uint32_t border_cnt = 0;
        for (int y = safe_y0; y < safe_y0 + 4 && y < frame_h; ++y) {
            const uint8_t* r = orig_y_.data() + static_cast<size_t>(y) * kW;
            for (int x = 0; x < kW; x += 4) { border_sum += r[x]; ++border_cnt; }
        }
        for (int y = frame_h - 4; y < frame_h; ++y) {
            const uint8_t* r = orig_y_.data() + static_cast<size_t>(y) * kW;
            for (int x = 0; x < kW; x += 4) { border_sum += r[x]; ++border_cnt; }
        }
        for (int y = safe_y0 + 4; y < frame_h - 4; y += 4) {
            const uint8_t* r = orig_y_.data() + static_cast<size_t>(y) * kW;
            border_sum += r[0] + r[2] + r[kW - 3] + r[kW - 1];
            border_cnt += 4;
        }
        if (border_cnt > 0 && (border_sum / border_cnt) > 40U) {
            frames_passthrough_.fetch_add(1, std::memory_order_relaxed);
            snapshot_preview_from_work(frame_h, safe_y0);
            return;
        }
    }

    // 2. Half-res (160x128) pixel classification mask:
    //    0=bg, 1=warm amber eye, 2=stock blue eye, 3=white specular inside eye, 4=other bright prop (UFO/green/red)
    const int safe_hy0 = safe_y0 / 2;
    std::memset(mask_cls_.data(), 0, static_cast<size_t>(hw) * hh);
    std::memset(mask_lbl_.data(), 0, static_cast<size_t>(hw) * hh);

    for (int hy = safe_hy0; hy < hh; ++hy) {
        const uint8_t* r0 = orig_y_.data() + static_cast<size_t>(hy * 2) * kW;
        const uint8_t* r1 = orig_y_.data() + static_cast<size_t>(hy * 2 + 1) * kW;
        const uint8_t* ur = work_u_.data() + static_cast<size_t>(hy) * hw;
        const uint8_t* vr = work_v_.data() + static_cast<size_t>(hy) * hw;
        uint8_t* cr = mask_cls_.data() + static_cast<size_t>(hy) * hw;
        for (int hx = 0; hx < hw; ++hx) {
            const uint8_t ym = std::max({r0[hx * 2], r0[hx * 2 + 1], r1[hx * 2], r1[hx * 2 + 1]});
            if (ym <= 48) continue;
            const int u = ur[hx];
            const int v = vr[hx];
            if (u < 118 && v > 125) {
                cr[hx] = 1; // Warm amber/gold eye
            } else if (u > 148 && v < 114) {
                cr[hx] = 2; // Stock blue eye (rare clips)
            } else if (std::abs(u - 128) + std::abs(v - 128) < 22 && ym > 155) {
                cr[hx] = 3; // Bright white specular highlight
            } else {
                cr[hx] = 4; // Non-eye colored prop (e.g. green UFO lights, red accents)
            }
        }
    }

    // 3. 8-connected flood-fill ONLY on eye-compatible pixels (cls 1, 2, 3) -> separates eyes from props!
    std::vector<EyeBlob> cands;
    cands.reserve(12);
    uint8_t next_lbl = 1;
    int hist_y[32];

    for (int hy = safe_hy0; hy < hh; ++hy) {
        for (int hx = 0; hx < hw; ++hx) {
            const int start_i = hy * hw + hx;
            const uint8_t c0 = mask_cls_[start_i];
            if (c0 < 1 || c0 > 3 || mask_lbl_[start_i] != 0) continue;
            if (next_lbl >= 250) break;

            const uint8_t lbl = next_lbl++;
            int sp = 0;
            ff_stack_[sp++] = start_i;
            mask_lbl_[start_i] = lbl;

            int minx = hx, maxx = hx, miny = hy, maxy = hy;
            int area = 0, warm_cnt = 0, blue_cnt = 0, white_cnt = 0;
            double sumx = 0.0, sumy = 0.0;
            std::memset(hist_y, 0, sizeof(hist_y));

            while (sp > 0) {
                const int ci = ff_stack_[--sp];
                const int cx_i = ci % hw;
                const int cy_i = ci / hw;
                const uint8_t cls = mask_cls_[ci];
                ++area;
                sumx += cx_i;
                sumy += cy_i;
                if (cx_i < minx) minx = cx_i;
                if (cx_i > maxx) maxx = cx_i;
                if (cy_i < miny) miny = cy_i;
                if (cy_i > maxy) maxy = cy_i;
                if (cls == 1) {
                    ++warm_cnt;
                    const uint8_t yv = orig_y_[static_cast<size_t>(cy_i * 2) * kW + cx_i * 2];
                    ++hist_y[yv >> 3];
                } else if (cls == 2) {
                    ++blue_cnt;
                    const uint8_t yv = orig_y_[static_cast<size_t>(cy_i * 2) * kW + cx_i * 2];
                    ++hist_y[yv >> 3];
                } else if (cls == 3) {
                    ++white_cnt;
                }

                // 8-neighbors
                for (int dy = -1; dy <= 1; ++dy) {
                    const int ny = cy_i + dy;
                    if (ny < safe_hy0 || ny >= hh) continue;
                    for (int dx = -1; dx <= 1; ++dx) {
                        if (dx == 0 && dy == 0) continue;
                        const int nx = cx_i + dx;
                        if (nx < 0 || nx >= hw) continue;
                        const int ni = ny * hw + nx;
                        if (mask_lbl_[ni] != 0) continue;
                        const uint8_t nc = mask_cls_[ni];
                        // Don't merge warm amber eyes into blue props if both exist!
                        if (nc == 3 || (nc == 1 && blue_cnt == 0) || (nc == 2 && warm_cnt == 0)) {
                            mask_lbl_[ni] = lbl;
                            ff_stack_[sp++] = ni;
                        }
                    }
                }
            }

            // Convert to full-res metrics
            EyeBlob b;
            b.x0 = minx * 2;
            b.y0 = miny * 2;
            b.x1 = maxx * 2 + 1;
            b.y1 = maxy * 2 + 1;
            b.w = b.x1 - b.x0 + 1;
            b.h = b.y1 - b.y0 + 1;
            b.cx = static_cast<float>(sumx / std::max(1, area)) * 2.0f;
            b.cy = static_cast<float>(sumy / std::max(1, area)) * 2.0f;
            b.area = area * 4;
            b.eye_color_px = (warm_cnt + blue_cnt) * 4;
            b.white_px = white_cnt * 4;
            b.is_blue = (blue_cnt > warm_cnt);
            b.fill_ratio = static_cast<float>(b.area) / static_cast<float>(std::max(1, b.w * b.h));
            b.label = lbl;

            // Compute 75th percentile body luminance (normalizes darker stock blue eyes cleanly!)
            const int color_tot = warm_cnt + blue_cnt;
            if (color_tot > 0) {
                int acc = 0, p75_bin = 22;
                const int target = (color_tot * 3) / 4;
                for (int bi = 0; bi < 32; ++bi) {
                    acc += hist_y[bi];
                    if (acc >= target) { p75_bin = bi; break; }
                }
                b.body_y = clamp_i(p75_bin * 8 + 4, 80, 228);
            }

            // Candidate filter (generous enough for happy arcs, winks, and blinks!)
            if (b.area >= 160 && b.w >= 46 && b.w <= 168 && b.h >= 8 && b.h <= 195 &&
                b.cy > static_cast<float>(safe_y0 + 10) && b.cy < static_cast<float>(frame_h - 10) &&
                b.eye_color_px >= static_cast<int>(0.32f * b.area)) {
                // Estimate arc curvature & vertical thickness at left / center / right columns
                auto col_stats = [&](int qx, float& mid_y, int& span_y) {
                    const int col_hx = clamp_i(qx / 2, minx, maxx);
                    int cy0 = maxy, cy1 = miny, cnt = 0;
                    for (int y = miny; y <= maxy; ++y) {
                        if (mask_lbl_[y * hw + col_hx] == lbl) {
                            if (y < cy0) cy0 = y;
                            if (y > cy1) cy1 = y;
                            ++cnt;
                        }
                    }
                    if (cnt > 0) { mid_y = static_cast<float>(cy0 + cy1); span_y = cnt * 2; }
                    else         { mid_y = b.cy; span_y = 0; }
                };
                float ml = 0, mc = 0, mr = 0;
                int sl = 0, sc = 0, sr = 0;
                col_stats(b.x0 + b.w / 5, ml, sl);
                col_stats((b.x0 + b.x1) / 2, mc, sc);
                col_stats(b.x1 - b.w / 5, mr, sr);
                b.curve = (mc - 0.5f * (ml + mr)) / static_cast<float>(std::max(1, b.h));
                b.thick_ratio = static_cast<float>(sc) / static_cast<float>(std::max(1, b.h));
                b.valid = true;
                cands.push_back(b);
            }
        }
    }

    // 4. Select best left & right eye pair (or single valid eye during extreme wink/glance)
    EyeBlob eye_l, eye_r;
    bool found_pair = false;
    float best_score = -1.0f;
    for (size_t i = 0; i < cands.size(); ++i) {
        for (size_t j = i + 1; j < cands.size(); ++j) {
            const EyeBlob& a = (cands[i].cx < cands[j].cx) ? cands[i] : cands[j];
            const EyeBlob& b = (cands[i].cx < cands[j].cx) ? cands[j] : cands[i];
            const float dx = b.cx - a.cx;
            if (dx < 82.0f || dx > 215.0f) continue;
            if (std::fabs(a.cy - b.cy) > 58.0f) continue;
            if (std::min(a.area, b.area) < 0.20f * std::max(a.area, b.area)) continue;
            const float sym = 1.0f - std::fabs((a.cx + b.cx) * 0.5f - 160.0f) / 160.0f;
            const float sc = static_cast<float>(a.area + b.area) * (0.5f + sym);
            if (sc > best_score) {
                best_score = sc;
                eye_l = a;
                eye_r = b;
                found_pair = true;
            }
        }
    }

    bool tracker_fallback = false;
    if (found_pair) {
        prev_l_ = eye_l;
        prev_r_ = eye_r;
        tracker_ttl_ = 12;
        body_y_ema_ += 0.25f * (0.5f * (eye_l.body_y + eye_r.body_y) - body_y_ema_);
    } else if (cands.size() == 1) {
        // Single visible eye (e.g., side glance or full wink!)
        if (cands[0].cx < 160.0f) eye_l = cands[0];
        else                      eye_r = cands[0];
        body_y_ema_ += 0.25f * (static_cast<float>(cands[0].body_y) - body_y_ema_);
    } else if (tracker_ttl_ > 0) {
        // Tracker fallback (e.g. eye merged temporarily with a prop): recolor only inside dilated old bbox, morph=0!
        --tracker_ttl_;
        eye_l = prev_l_;
        eye_r = prev_r_;
        eye_l.label = 0; // accept warm/white pixels in bbox
        eye_r.label = 0;
        tracker_fallback = true;
    }

    // 5. Rebuild BT.601 palette LUT (only if palette/gain changed or rainbow tick)
    const bool recolor = (eff.palette != FacePalette::Original);
    if (recolor) {
        rebuild_palette_lut(eff.palette, now_s, eff.global_gain);
    }

    // Resolve FX switches (user override or pack default)
    FaceFxOverrides fx_ov;
    double pack_dt = 10.0;
    {
        std::lock_guard<std::mutex> lk(cfg_mtx_);
        fx_ov = cfg_.fx;
        pack_dt = (now_s >= pack_changed_t_) ? (now_s - pack_changed_t_) : 10.0;
    }
    const bool en_scanlines = (fx_ov.scanlines >= 0) ? (fx_ov.scanlines > 0) : (eff.pack == FacePack::CyberVisor);
    const bool en_sparkles  = (fx_ov.sparkles >= 0)  ? (fx_ov.sparkles > 0)  : (eff.pack == FacePack::KawaiiStar || eff.pack == FacePack::PixelArcade || eff.pack == FacePack::SuperKitty || eff.sparkle_burst);
    const bool en_blush     = (fx_ov.blush >= 0)     ? (fx_ov.blush > 0)     : (eff.pack == FacePack::KawaiiStar || eff.pack == FacePack::SuperKitty || eff.hearts);
    const bool en_aura      = (fx_ov.aura >= 0)      ? (fx_ov.aura > 0)      : (eff.pack == FacePack::CyberVisor || eff.pack == FacePack::NeonFox || eff.pack == FacePack::SpiderHero);

    // Precompute accent colors in BT.601 for FX
    const PaletteSpec sp = get_palette_spec(recolor ? eff.palette : FacePalette::Solar, now_s);
    uint8_t top_y, top_u, top_v, mid_y, mid_u, mid_v, core_y, core_u, core_v;
    rgb_to_bt601(sp.top.r * eff.global_gain, sp.top.g * eff.global_gain, sp.top.b * eff.global_gain, top_y, top_u, top_v);
    rgb_to_bt601(sp.mid.r * eff.global_gain, sp.mid.g * eff.global_gain, sp.mid.b * eff.global_gain, mid_y, mid_u, mid_v);
    rgb_to_bt601(sp.core.r * eff.global_gain, sp.core.g * eff.global_gain, sp.core.b * eff.global_gain, core_y, core_u, core_v);

    // 6. Compute half-res inner chamfer distance for CyberVisor & SpiderHero contours (follows curves & arcs too!)
    if ((eff.pack == FacePack::CyberVisor || eff.pack == FacePack::SpiderHero) && (eye_l.valid || eye_r.valid)) {
        std::memset(dist_map_.data(), 0, static_cast<size_t>(hw) * hh);
        for (int hy = safe_hy0 + 1; hy < hh - 1; ++hy) {
            for (int hx = 1; hx < hw - 1; ++hx) {
                const uint8_t l = mask_lbl_[hy * hw + hx];
                if ((eye_l.valid && l == eye_l.label && l != 0) ||
                    (eye_r.valid && l == eye_r.label && l != 0)) {
                    const uint8_t up = dist_map_[(hy - 1) * hw + hx];
                    const uint8_t lf = dist_map_[hy * hw + (hx - 1)];
                    dist_map_[hy * hw + hx] = static_cast<uint8_t>(std::min<int>(250, std::min(up, lf) + 1));
                }
            }
        }
        for (int hy = hh - 2; hy >= safe_hy0 + 1; --hy) {
            for (int hx = hw - 2; hx >= 1; --hx) {
                const uint8_t cur = dist_map_[hy * hw + hx];
                if (cur == 0) continue;
                const uint8_t dn = dist_map_[(hy + 1) * hw + hx];
                const uint8_t rt = dist_map_[hy * hw + (hx + 1)];
                dist_map_[hy * hw + hx] = static_cast<uint8_t>(std::min<int>(cur, std::min(dn, rt) + 1));
            }
        }
    }

    // SDF sampler (bilinear on 64x64 LUT, zero pow/sqrt!)
    auto sample_sdf = [](const float* lut, float u, float v) -> float {
        const float fx = clamp_f((u + 1.0f) * 0.5f * static_cast<float>(kSdfN) - 0.5f, 0.0f, static_cast<float>(kSdfN - 1.001f));
        const float fy = clamp_f((v + 1.0f) * 0.5f * static_cast<float>(kSdfN) - 0.5f, 0.0f, static_cast<float>(kSdfN - 1.001f));
        const int ix = static_cast<int>(fx);
        const int iy = static_cast<int>(fy);
        const float tx = fx - ix;
        const float ty = fy - iy;
        const float d00 = lut[iy * kSdfN + ix];
        const float d10 = lut[iy * kSdfN + ix + 1];
        const float d01 = lut[(iy + 1) * kSdfN + ix];
        const float d11 = lut[(iy + 1) * kSdfN + ix + 1];
        return (d00 * (1.0f - tx) + d10 * tx) * (1.0f - ty) + (d01 * (1.0f - tx) + d11 * tx) * ty;
    };

    // 7. Process each eye: Shape carve (alpha = stock * shape) + LUT Recolor + Inner FX
    auto process_eye = [&](const EyeBlob& eye, bool is_right, float& morph_ema) {
        if (!eye.valid) return;
        const float aspect = static_cast<float>(eye.h) / static_cast<float>(std::max(1, eye.w));
        const bool closed = eye.h < 22;
        const bool is_arc = !closed && std::fabs(eye.curve) > 0.14f && eye.thick_ratio < 0.72f;
        float m_raw = (tracker_fallback || closed || is_arc || eff.pack == FacePack::Classic)
            ? 0.0f
            : smoothstep(0.42f, 0.68f, aspect) * smoothstep(0.58f, 0.78f, eye.fill_ratio);
        morph_ema += 0.55f * (m_raw - morph_ema);
        const float morph = (eff.pack == FacePack::Classic || tracker_fallback) ? 0.0f : morph_ema;

        const int pad = tracker_fallback ? 6 : 2;
        const int bx0 = std::max(0, eye.x0 - pad);
        const int by0 = std::max(safe_y0, eye.y0 - pad);
        const int bx1 = std::min(kW - 1, eye.x1 + pad);
        const int by1 = std::min(frame_h - 1, eye.y1 + pad);
        const float inv_hw = 2.0f / static_cast<float>(std::max(4, eye.w));
        const float inv_hh = 2.0f / static_cast<float>(std::max(4, eye.h));
        const float mid_x = 0.5f * (eye.x0 + eye.x1);
        const float mid_y = 0.5f * (eye.y0 + eye.y1);
        const float min_dim = static_cast<float>(std::min(eye.w, eye.h));
        const int body_y_ref = std::max(56, static_cast<int>(body_y_ema_) - 16);

        // Where she looks: the white glow sits off-centre in the eye. u is mirrored like below (>0 = outer edge)
        float gaze_u = 0.0f, gaze_v = 0.0f;
        if (eff.gaze && eye.label != 0 && morph > 0.25f) {
            int64_t sx = 0, sy = 0, n = 0;
            for (int hy = eye.y0 / 2; hy <= eye.y1 / 2; ++hy) {
                for (int hx = eye.x0 / 2; hx <= eye.x1 / 2; ++hx) {
                    const int i = hy * hw + hx;
                    if (mask_lbl_[i] == eye.label && mask_cls_[i] == 3) { sx += hx * 2; sy += hy * 2; ++n; }
                }
            }
            if (n * 4 * 20 > eye.area) {
                const auto off = [](float d, float gain, float lim) { // small offsets are just how the eye is drawn
                    const float m = std::max(0.0f, std::fabs(d) - 0.12f) * gain;
                    return std::copysign(std::min(m, lim), d);
                };
                gaze_u = off((static_cast<float>(sx) / n - mid_x) * inv_hw, 0.95f, 0.40f);
                gaze_v = off((static_cast<float>(sy) / n - mid_y) * inv_hh + 0.12f, 0.80f, 0.30f);
                if (!is_right) gaze_u = -gaze_u;
            }
        }

        // Animated parameters for packs
        const int scan_scroll = static_cast<int>(now_s * 12.0) & 3;
        const float fox_slit_hw = 0.135f + 0.055f * std::sin(static_cast<float>(now_s * (2.0 * kPi / 3.2)));
        const int led_pitch = (eye.h < 32) ? 6 : 8;
        const int led_dot   = (eye.h < 32) ? 4 : 6;
        const int led_ox    = (static_cast<int>(eye.cx) & ~1);
        const int led_oy    = (static_cast<int>(eye.cy) & ~1);
        const int sweep_y   = (eff.pack == FacePack::PixelArcade && pack_dt >= 0.0 && pack_dt < 0.55)
            ? (safe_y0 + static_cast<int>(pack_dt * 440.0))
            : frame_h + 10;

        // First pass: Y plane (+ save alpha per 2x2 block for accurate chroma masking)
        // Stack buffer for UV cell alpha & band (max eye ~180x200 -> 95x105 = 9975 bytes)
        const int u_x0 = bx0 >> 1, u_x1 = bx1 >> 1;
        const int u_y0 = by0 >> 1, u_y1 = by1 >> 1;
        const int uw = u_x1 - u_x0 + 1;
        const int uh = u_y1 - u_y0 + 1;
        // Use small local vectors (fast, typically ~6KB)
        uint16_t uv_a_sum[100 * 110];
        uint8_t  uv_band[100 * 110];
        uint8_t  uv_y_sum[100 * 110];
        uint8_t  uv_cnt[100 * 110];
        const bool uv_fit = (uw <= 100 && uh <= 110);
        if (uv_fit) {
            std::memset(uv_a_sum, 0, static_cast<size_t>(uw) * uh * sizeof(uint16_t));
            std::memset(uv_cnt,   0, static_cast<size_t>(uw) * uh);
            std::memset(uv_y_sum, 0, static_cast<size_t>(uw) * uh);
            std::memset(uv_band,  0, static_cast<size_t>(uw) * uh);
        }

        const float* sdf_lut = (eff.pack == FacePack::CyberVisor) ? sdf_chamfer_
                             : (eff.pack == FacePack::KawaiiStar) ? sdf_kawaii_
                             : (eff.pack == FacePack::NeonFox)    ? sdf_cat_
                             : (eff.pack == FacePack::SuperKitty) ? sdf_super_kitty_
                             : (eff.pack == FacePack::SpiderHero) ? sdf_spider_
                             : nullptr;

        for (int y = by0; y <= by1; ++y) {
            const float v = (static_cast<float>(y) - mid_y) * inv_hh; // -1..1
            const float vn = clamp_f(0.5f * (v + 1.0f), 0.0f, 1.0f);
            // Kawaii & SuperKitty use richer top-to-bottom anime iris depth (darker top, brighter bottom)
            const int band = (eff.pack == FacePack::KawaiiStar || eff.pack == FacePack::SuperKitty)
                ? clamp_i(static_cast<int>((1.0f - vn) * (kBands - 1)), 0, kBands - 1)
                : clamp_i(static_cast<int>(vn * (kBands - 1)), 0, kBands - 1);

            const int hy = y >> 1;
            const uint8_t* oy_row = orig_y_.data() + static_cast<size_t>(y) * kW;
            uint8_t* wy_row = work_y_.data() + static_cast<size_t>(y) * kW;
            const uint8_t* lbl_row = mask_lbl_.data() + static_cast<size_t>(hy) * hw;
            const uint8_t* cls_row = mask_cls_.data() + static_cast<size_t>(hy) * hw;
            const uint8_t* dst_row = dist_map_.data() + static_cast<size_t>(hy) * hw;
            const bool is_scan_dark = en_scanlines && (((y + scan_scroll) & 3) == 0);

            for (int x = bx0; x <= bx1; ++x) {
                const int hx = x >> 1;
                const uint8_t cls = cls_row[hx];
                // Prop protection: never touch non-eye prop pixels (cls==4)!
                if (cls == 4) continue;
                if (eye.label != 0 && lbl_row[hx] != eye.label) {
                    // Allow soft 2px anti-aliased fringe of stock eye (cls==0 && orig_y > 18) ONLY if adjacent to eye
                    if (oy_row[x] <= 20) continue;
                    const bool near_eye = (hx > 0 && lbl_row[hx - 1] == eye.label) ||
                                          (hx + 1 < hw && lbl_row[hx + 1] == eye.label) ||
                                          (hy > safe_hy0 && mask_lbl_[(hy - 1) * hw + hx] == eye.label) ||
                                          (hy + 1 < hh && mask_lbl_[(hy + 1) * hw + hx] == eye.label);
                    if (!near_eye) continue;
                }
                if (eye.label == 0 && (cls == 0 || cls == 2)) continue; // tracker fallback: warm/white only

                const int sy = oy_row[x];
                if (sy <= 17) continue;

                // Mirror u so u>0 always means "toward outer edge of face"
                float u = (static_cast<float>(x) - mid_x) * inv_hw;
                if (!is_right) u = -u;

                float alpha = 1.0f;
                float sdf_d = -1.0f;
                if (sdf_lut && morph > 0.01f) {
                    sdf_d = sample_sdf(sdf_lut, u, v);
                    const float a_shape = clamp_f(0.5f - sdf_d * 0.45f * min_dim, 0.0f, 1.0f);
                    // SpiderHero cuts cleanly even when partially occluded by a prop (no ghost outer box!)
                    const float m_cut = (eff.pack == FacePack::SpiderHero) ? smoothstep(0.12f, 0.45f, morph) : morph;
                    alpha = 1.0f - m_cut * (1.0f - a_shape);
                }

                // Pixel Arcade: crisp LED dot-matrix grid anchored to eye center
                bool led_phosphor_core = false;
                if (eff.pack == FacePack::PixelArcade) {
                    if (y > sweep_y) {
                        alpha = 0.0f;
                    } else {
                        int rx = (x - led_ox) % led_pitch; if (rx < 0) rx += led_pitch;
                        int ry = (y - led_oy) % led_pitch; if (ry < 0) ry += led_pitch;
                        if (rx >= led_dot || ry >= led_dot) {
                            alpha = 0.0f; // dark inter-LED gap
                        } else {
                            // Round LED corners softly
                            if ((rx == 0 || rx == led_dot - 1) && (ry == 0 || ry == led_dot - 1)) {
                                alpha *= 0.60f;
                            }
                            if (led_dot >= 6 && rx >= 2 && rx <= 3 && ry >= 2 && ry <= 3 && sy > 150) {
                                led_phosphor_core = true;
                            }
                        }
                    }
                }

                // Neon Fox: breathing vertical glowing-rimmed slit pupil!
                bool fox_slit_dark = false;
                bool fox_slit_rim = false;
                if (eff.pack == FacePack::NeonFox && morph > 0.25f) {
                    const float pu = (u - gaze_u) / fox_slit_hw;
                    const float pv = (v - 0.02f - 0.4f * gaze_v) / 0.76f;
                    const float pd = pu * pu + pv * pv;
                    if (pd < 1.0f) {
                        fox_slit_dark = true;
                        alpha *= (1.0f - morph * clamp_f((1.0f - pd) * 2.4f, 0.0f, 0.94f));
                    } else if (pd < 1.38f) {
                        fox_slit_rim = true;
                    }
                }

                // Normalize stock luma so darker stock blue eyes stay luminous
                int yn = (cls == 3) ? sy : clamp_i(16 + (sy - 16) * 166 / body_y_ref, 16, 235);
                if (eff.pack == FacePack::PixelArcade) {
                    // 4-step retro luminance quantization
                    yn = 16 + ((yn - 16) / 55) * 55 + 24;
                    yn = clamp_i(yn, 16, 232);
                }

                // Target Y from palette LUT (or original Y if palette==Original)
                int out_y = recolor ? pal_lut_[band][yn].y : sy;
                int uv_yn_override = -1;

                // Super Pisicuțe (SuperKitty): lush soulful anime kitten eye + deep plush pupil + giant glossy catchlight!
                if (eff.pack == FacePack::SuperKitty && morph > 0.25f) {
                    const float pu = (u - gaze_u) / 0.45f;
                    const float pv = (v - 0.03f - gaze_v) / 0.48f;
                    const float pd = pu * pu + pv * pv;
                    // Giant glossy cartoon bubble catchlight (top-left of iris, overlapping pupil edge!)
                    const float hu = (u - 0.8f * gaze_u + 0.24f) / 0.27f;
                    const float hv = (v - 0.8f * gaze_v + 0.30f) / 0.25f;
                    const float hd = hu * hu + hv * hv;
                    // Secondary cute sparkle dot (bottom-right)
                    const float h2u = (u - 0.28f) / 0.13f;
                    const float h2v = (v - 0.28f) / 0.13f;
                    const float h2d = h2u * h2u + h2v * h2v;
                    if (hd < 1.0f || h2d < 1.0f) {
                        out_y = 235;
                        uv_yn_override = 250; // pure glossy white catchlight!
                    } else if (pd < 1.0f) {
                        // Deep velvety kitten pupil (smoothly shaded, darker in center -> soulful anime look!)
                        const float kdim = 1.0f - morph * clamp_f((1.0f - pd) * 1.65f, 0.0f, 0.72f);
                        out_y = 16 + static_cast<int>((out_y - 16) * kdim);
                        uv_yn_override = 122;
                    } else if (pd < 1.75f && v > 0.12f) {
                        // Bright luminous lower-iris superhero gleam crescent
                        out_y = std::min(235, out_y + static_cast<int>(30.0f * morph));
                    }
                    // Crisp glowing superhero mask highlight along upper brow
                    if (sdf_lut && sdf_d > -0.09f && sdf_d <= 0.0f && v < 0.02f && alpha > 0.45f) {
                        out_y = std::max(out_y, static_cast<int>(core_y));
                    }
                }

                // Păienjenel & Spin (SpiderHero): 3-layer iconic comic superhero spider-lens!
                //   Layer 1 (outer): vibrant hero suit trim in chosen palette (Crimson=Păienjenel, Turquoise=Spin, Violet=Ghost-Spider)
                //   Layer 2 (mid):   bold comic-book black mask border (separates suit trim from glowing lens)
                //   Layer 3 (core):  bright expressive white superhero lens with glossy diagonal highlight!
                if (eff.pack == FacePack::SpiderHero && alpha > 0.05f) {
                    const float d_px = (sdf_lut && morph > 0.2f)
                        ? std::min(-sdf_d * 0.5f * min_dim, static_cast<float>(dst_row[hx]) * 2.0f)
                        : static_cast<float>(dst_row[hx]) * 2.0f;
                    const float rim_w   = (eye.h >= 44) ? 5.2f : 3.2f;
                    const float frame_w = (eye.h >= 44) ? 12.2f : 7.4f;
                    if (d_px < rim_w) {
                        // Vivid superhero suit border
                        out_y = recolor ? pal_lut_[band][172].y : std::min(220, sy + 16);
                        uv_yn_override = 172;
                    } else if (d_px < frame_w) {
                        // Bold black comic-book mask outline (smooth 1.5px AA edge)
                        const float edge_a = std::min(clamp_f((rim_w + 1.2f - d_px), 0.0f, 1.0f),
                                                      clamp_f((d_px - (frame_w - 1.2f)), 0.0f, 1.0f));
                        alpha *= edge_a;
                        out_y = 18;
                    } else {
                        // Crisp glowing white expressive spider-lens with subtle diagonal comic sheen
                        const float sheen = (u - v > -0.12f && u - v < 0.38f) ? 1.0f : 0.0f;
                        const int base_white = (sheen > 0.5f) ? 235 : 216;
                        out_y = clamp_i(static_cast<int>(base_white * eff.global_gain), 16, 235);
                        uv_yn_override = 250; // maps to icy white sp.core in palette LUT!
                    }
                }

                // CyberVisor inner neon contour line + body dim for futuristic contrast
                if (eff.pack == FacePack::CyberVisor) {
                    const float d_px = (sdf_lut && morph > 0.2f)
                        ? std::min(-sdf_d * 0.5f * min_dim, static_cast<float>(dst_row[hx]) * 2.0f)
                        : static_cast<float>(dst_row[hx]) * 2.0f;
                    if (d_px >= 4.0f && d_px <= 7.2f && alpha > 0.5f) {
                        out_y = core_y; // glowing neon inner rim!
                    } else {
                        out_y = 16 + ((out_y - 16) * 218) / 256;
                    }
                }
                if (led_phosphor_core || fox_slit_rim) {
                    out_y = std::max(out_y, static_cast<int>(core_y));
                }
                if (is_scan_dark) {
                    out_y = 16 + ((out_y - 16) * 162) / 256;
                }
                if (eff.charge_wave && vn > (1.0f - clamp_f(eff.battery_pct / 100.0f, 0.1f, 1.0f))) {
                    const float wave = 0.08f * std::sin(static_cast<float>(now_s * 4.0 - y * 0.12));
                    out_y = clamp_i(static_cast<int>(out_y * (1.0f + wave)), 16, 235);
                }

                const int a256 = clamp_i(static_cast<int>(alpha * 256.0f), 0, 256);
                wy_row[x] = static_cast<uint8_t>(16 + (((out_y - 16) * a256) >> 8));

                if (uv_fit) {
                    const int ui = (hy - u_y0) * uw + (hx - u_x0);
                    uv_a_sum[ui] += static_cast<uint16_t>(a256);
                    const int eff_uv_y = (uv_yn_override >= 0)
                        ? uv_yn_override
                        : ((led_phosphor_core || fox_slit_rim) ? 235 : yn);
                    uv_y_sum[ui] = static_cast<uint8_t>(std::max<int>(uv_y_sum[ui], eff_uv_y));
                    uv_band[ui] = static_cast<uint8_t>(band);
                    ++uv_cnt[ui];
                }
                (void)fox_slit_dark;
            }
        }

        // Second pass: chroma UV plane (2x2 averaged alpha -> zero color bleeding on edges!)
        if (uv_fit) {
            for (int hy = u_y0; hy <= u_y1; ++hy) {
                uint8_t* wu_row = work_u_.data() + static_cast<size_t>(hy) * hw;
                uint8_t* wv_row = work_v_.data() + static_cast<size_t>(hy) * hw;
                for (int hx = u_x0; hx <= u_x1; ++hx) {
                    const int ui = (hy - u_y0) * uw + (hx - u_x0);
                    const uint8_t cnt = uv_cnt[ui];
                    if (cnt == 0) continue;
                    const int avg_a = static_cast<int>(uv_a_sum[ui] / cnt);
                    if (recolor) {
                        const YuvTriplet& c = pal_lut_[uv_band[ui]][uv_y_sum[ui]];
                        wu_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(c.u) - 128) * avg_a) >> 8));
                        wv_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(c.v) - 128) * avg_a) >> 8));
                    } else if (eff.pack == FacePack::SpiderHero && uv_y_sum[ui] >= 248) {
                        // Keep SpiderHero inner lens crisp white even when palette == Original
                        wu_row[hx] = 128;
                        wv_row[hx] = 128;
                    } else {
                        wu_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(wu_row[hx]) - 128) * avg_a) >> 8));
                        wv_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(wv_row[hx]) - 128) * avg_a) >> 8));
                    }
                }
            }
        }

        // 8. Per-eye signature FX overlays
        // 8a. Kawaii Starlight & Super Pisicuțe: dual twinkling 4-point stars ✦ inside each open eye!
        if ((eff.pack == FacePack::KawaiiStar || eff.pack == FacePack::SuperKitty) && eye.h >= 36 && !is_arc) {
            const float tw = 0.80f + 0.20f * std::sin(static_cast<float>(now_s * (2.0 * kPi / 1.6) + (is_right ? 0.6 : 0.0)));
            const int sx1 = static_cast<int>(mid_x - eye.w * 0.22f);
            const int sy1 = static_cast<int>(mid_y - eye.h * 0.24f);
            const int r1  = std::max(5, static_cast<int>(std::min(eye.w, eye.h) * (eff.pack == FacePack::SuperKitty ? 0.19f : 0.17f) * tw));
            draw_four_point_star(work_y_.data(), work_u_.data(), work_v_.data(), kW, frame_h,
                                 sx1, sy1, r1, 235, 128, 128, 250);
            const int sx2 = static_cast<int>(mid_x + eye.w * 0.23f);
            const int sy2 = static_cast<int>(mid_y + eye.h * 0.23f);
            const int r2  = std::max(4, r1 / 2 + 1);
            draw_four_point_star(work_y_.data(), work_u_.data(), work_v_.data(), kW, frame_h,
                                 sx2, sy2, r2, 235, 128, 128, 225);
        }

        // 8a-ii. Super Pisicuțe: cute pointed glowing superhero kitty ears above eyes + playful upturned whiskers!
        if (eff.pack == FacePack::SuperKitty) {
            uint8_t pk_y, pk_u, pk_v;
            rgb_to_bt601(255.0f * eff.global_gain, 132.0f * eff.global_gain, 186.0f * eff.global_gain, pk_y, pk_u, pk_v);
            const int ear_h = clamp_i(eye.y0 - safe_y0 - 2, 16, 34);
            const int ear_w = clamp_i(ear_h + 14, 28, 46);
            const int ear_bx = static_cast<int>(mid_x + (is_right ? eye.w * 0.22f : -eye.w * 0.22f));
            const int ear_by = std::max(safe_y0 + ear_h + 2, eye.y0 - 1);
            const int tilt_x = is_right ? 11 : -11;
            draw_kitty_ear_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                              kW, frame_h, safe_y0, ear_bx, ear_by, ear_w, ear_h, tilt_x,
                              top_y, top_u, top_v, pk_y, pk_u, pk_v);

            // 2 playful upturned glowing kitten whiskers on each cheek
            const int dir = is_right ? 1 : -1;
            const int wx0 = is_right ? (eye.x1 + 5) : (eye.x0 - 5);
            const float sp_pos = static_cast<float>(std::fmod(now_s * 0.9 + (is_right ? 0.5 : 0.0), 1.0));
            for (int k = 0; k < 2; ++k) {
                const int wy0 = static_cast<int>(mid_y + 10 + k * 14);
                const int wx1 = wx0 + dir * 20;
                const int wy1 = wy0 + (k == 0 ? -4 : 3);
                draw_whisker_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                                kW, frame_h, safe_y0, wx0, wy0, wx1, wy1, sp_pos,
                                top_y, top_u, top_v, core_y, core_u, core_v);
            }
        }

        // 8b. Cheek Blush (Kawaii / petting trigger / user override) — background only!
        if (en_blush) {
            uint8_t by, bu, bv;
            rgb_to_bt601(255.0f * eff.global_gain, 102.0f * eff.global_gain, 168.0f * eff.global_gain, by, bu, bv);
            const int blush_x = static_cast<int>(mid_x + (is_right ? 12 : -12));
            const int blush_y = std::min(frame_h - 10, eye.y1 + 8);
            const int ba = clamp_i(static_cast<int>((0.64f + eff.blush_boost) * 255.0f), 70, 235);
            draw_soft_oval_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                              kW, frame_h, safe_y0, blush_x, blush_y, 26, 10, by, bu, bv, ba);
        }

        // 8c. Cyber Visor: corner HUD targeting brackets around eye!
        if (eff.pack == FacePack::CyberVisor && eye.h >= 24) {
            const int p = 7;
            draw_hud_brackets_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                                 kW, frame_h, safe_y0,
                                 eye.x0 - p, eye.y0 - p, eye.x1 + p, eye.y1 + p,
                                 13, 2, top_y, top_u, top_v, 195);
        }

        // 8d. Neon Fox: 3 glowing animated whisker sparks on outer cheeks!
        if (eff.pack == FacePack::NeonFox) {
            const int dir = is_right ? 1 : -1;
            const int wx0 = is_right ? (eye.x1 + 5) : (eye.x0 - 5);
            const float sp_pos = static_cast<float>(std::fmod(now_s * 1.1 + (is_right ? 0.35 : 0.0), 1.0));
            for (int k = 0; k < 3; ++k) {
                const int wy0 = static_cast<int>(mid_y + (k - 1) * 14);
                const int wx1 = wx0 + dir * 24;
                const int wy1 = wy0 + (k - 1) * 5;
                draw_whisker_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                                kW, frame_h, safe_y0, wx0, wy0, wx1, wy1, sp_pos,
                                mid_y, mid_u, mid_v, core_y, core_u, core_v);
            }
        }

        // 8e. Fast O(1) 2-pass chamfer organic neon aura hugging the NEW carved eye silhouette!
        if (en_aura) {
            constexpr int kHalo = 4; // 4 half-res cells = 8px organic glow
            const int ux0 = std::max(1, (eye.x0 >> 1) - kHalo);
            const int uy0 = std::max(safe_hy0 + 1, (eye.y0 >> 1) - kHalo);
            const int ux1 = std::min(hw - 2, (eye.x1 >> 1) + kHalo);
            const int uy1 = std::min(hh - 2, (eye.y1 >> 1) + kHalo);
            const int aw = ux1 - ux0 + 1;
            const int ah = uy1 - uy0 + 1;
            if (aw > 0 && ah > 0 && aw <= 120 && ah <= 120) {
                uint8_t od[120 * 120];
                for (int j = 0; j < ah; ++j) {
                    const int py = (uy0 + j) * 2;
                    const uint8_t* wyr = work_y_.data() + static_cast<size_t>(py) * kW;
                    for (int i = 0; i < aw; ++i) {
                        const int px = (ux0 + i) * 2;
                        od[j * aw + i] = (wyr[px] > 32 && orig_y_[static_cast<size_t>(py) * kW + px] > 20) ? 0 : 25;
                    }
                }
                for (int j = 1; j < ah; ++j) {
                    for (int i = 1; i < aw; ++i) {
                        uint8_t d = od[j * aw + i];
                        if (d == 0) continue;
                        uint8_t mn = std::min<uint8_t>(od[(j - 1) * aw + i] + 2, od[j * aw + (i - 1)] + 2);
                        mn = std::min<uint8_t>(mn, static_cast<uint8_t>(od[(j - 1) * aw + (i - 1)] + 3));
                        if (mn < d) od[j * aw + i] = mn;
                    }
                }
                for (int j = ah - 2; j >= 0; --j) {
                    for (int i = aw - 2; i >= 0; --i) {
                        uint8_t d = od[j * aw + i];
                        if (d == 0) continue;
                        uint8_t mn = std::min<uint8_t>(od[(j + 1) * aw + i] + 2, od[j * aw + (i + 1)] + 2);
                        mn = std::min<uint8_t>(mn, static_cast<uint8_t>(od[(j + 1) * aw + (i + 1)] + 3));
                        if (mn < d) od[j * aw + i] = mn;
                    }
                }
                constexpr int kMaxD = kHalo * 2 + 1;
                for (int j = 0; j < ah; ++j) {
                    const int py = (uy0 + j) * 2;
                    for (int i = 0; i < aw; ++i) {
                        const int d = od[j * aw + i];
                        if (d == 0 || d > kMaxD) continue;
                        const int px = (ux0 + i) * 2;
                        if (orig_y_[static_cast<size_t>(py) * kW + px] > 24) continue;
                        const float fall = 1.0f - static_cast<float>(d) / static_cast<float>(kMaxD + 1);
                        const int a = static_cast<int>(fall * fall * 86.0f);
                        glow_yuv_px(work_y_.data(), work_u_.data(), work_v_.data(), kW, frame_h, px,     py,     mid_y, mid_u, mid_v, a, orig_y_.data(), 24);
                        glow_yuv_px(work_y_.data(), work_u_.data(), work_v_.data(), kW, frame_h, px + 1, py,     mid_y, mid_u, mid_v, a, orig_y_.data(), 24);
                        glow_yuv_px(work_y_.data(), work_u_.data(), work_v_.data(), kW, frame_h, px,     py + 1, mid_y, mid_u, mid_v, a, orig_y_.data(), 24);
                        glow_yuv_px(work_y_.data(), work_u_.data(), work_v_.data(), kW, frame_h, px + 1, py + 1, mid_y, mid_u, mid_v, a, orig_y_.data(), 24);
                    }
                }
            }
        }
    };

    process_eye(eye_l, false, morph_ema_l_);
    process_eye(eye_r, true,  morph_ema_r_);

    // 8f. Face-wide kids pack overlays (strictly background-only so props stay untouched!)
    if (eff.pack == FacePack::SuperKitty && eye_l.valid && eye_r.valid) {
        // Adorable glowing pink kitty nose ▼ right between the lower inner cheeks
        uint8_t ny, nu, nv;
        rgb_to_bt601(255.0f * eff.global_gain, 118.0f * eff.global_gain, 178.0f * eff.global_gain, ny, nu, nv);
        const int ncx = static_cast<int>(0.5f * (eye_l.cx + eye_r.cx));
        const int ncy = std::min(frame_h - 14, std::max(eye_l.y1, eye_r.y1) - 4);
        draw_kitty_nose_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                           kW, frame_h, safe_y0, ncx, ncy, 10, 6, ny, nu, nv);
    }
    if (eff.pack == FacePack::SpiderHero && (eye_l.valid || eye_r.valid)) {
        // Crisp glowing comic spider-webs in both top corners with animated electric Spin pulse!
        const float sp_ph = static_cast<float>(std::fmod(now_s * 0.85, 1.0));
        draw_spider_web_corner_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                                  kW, frame_h, safe_y0, 0, safe_y0, 1, 66, sp_ph,
                                  mid_y, mid_u, mid_v, core_y, core_u, core_v);
        draw_spider_web_corner_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                                  kW, frame_h, safe_y0, kW - 1, safe_y0, -1, 66,
                                  static_cast<float>(std::fmod(sp_ph + 0.5f, 1.0f)),
                                  mid_y, mid_u, mid_v, core_y, core_u, core_v);
    }

    // 7b. Prop-split eye fragments (e.g. bottom sliver of eye peeking below UFO!):
    // Recolor any smaller warm-eye fragments overlapping eye_l/eye_r horizontally so no raw amber leaks!
    if (recolor && (eye_l.valid || eye_r.valid)) {
        for (const auto& frag : cands) {
            if (!frag.valid || frag.label == eye_l.label || frag.label == eye_r.label || frag.is_blue) continue;
            auto overlaps_eye = [&](const EyeBlob& main_eye) {
                if (!main_eye.valid) return false;
                const bool x_ov = (frag.x0 <= main_eye.x1 + 8) && (frag.x1 >= main_eye.x0 - 8);
                const bool y_near = (frag.y0 <= main_eye.y1 + 65) && (frag.y1 >= main_eye.y0 - 40);
                return x_ov && y_near;
            };
            if (!overlaps_eye(eye_l) && !overlaps_eye(eye_r)) continue;
            const int body_y_ref = std::max(56, static_cast<int>(body_y_ema_) - 16);
            const int fy0 = std::max(safe_y0, frag.y0);
            const int fy1 = std::min(frame_h - 1, frag.y1);
            const int fx0 = std::max(0, frag.x0);
            const int fx1 = std::min(kW - 1, frag.x1);
            for (int y = fy0; y <= fy1; ++y) {
                const int hy = y >> 1;
                const uint8_t* oy_r = orig_y_.data() + static_cast<size_t>(y) * kW;
                uint8_t* wy_r = work_y_.data() + static_cast<size_t>(y) * kW;
                for (int x = fx0; x <= fx1; ++x) {
                    const int hx = x >> 1;
                    if (mask_lbl_[hy * hw + hx] != frag.label) continue;
                    const int sy = oy_r[x];
                    const int yn = clamp_i(16 + (sy - 16) * 166 / body_y_ref, 16, 235);
                    const YuvTriplet& c = pal_lut_[kBands - 1][yn];
                    wy_r[x] = c.y;
                    work_u_[hy * hw + hx] = c.u;
                    work_v_[hy * hw + hx] = c.v;
                }
            }
        }
    }

    // 9. Ambient screen-wide particles (drifting micro-stars, pixel arcade squares, petting hearts, tap burst)
    if (en_sparkles || eff.hearts || eff.sparkle_burst) {
        const double t_anim = now_s * static_cast<double>(eff.particle_speed);
        const int n_part = eff.sparkle_burst ? 12 : (eff.pack == FacePack::PixelArcade ? 8 : 6);
        for (int i = 0; i < n_part; ++i) {
            // Deterministic golden-ratio spread across safe canvas
            const int px = 14 + ((i * 97 + 31) % (kW - 28));
            const double speed = (eff.pack == FacePack::PixelArcade) ? 18.0 : 10.0;
            const double t_step = (eff.pack == FacePack::PixelArcade) ? (std::floor(t_anim * 8.0) / 8.0) : t_anim;
            const int span_h = frame_h - safe_y0 - 20;
            int py = frame_h - 10 - (static_cast<int>(t_step * speed + i * 37) % std::max(1, span_h));
            if (py < safe_y0 + 6) py = safe_y0 + 6;
            const float pulse = 0.55f + 0.45f * std::sin(static_cast<float>(now_s * 3.1 + i * 1.3));

            if (eff.hearts && (i % 2 == 0)) {
                uint8_t hy, hu, hv;
                rgb_to_bt601(255.0f, 80.0f, 140.0f, hy, hu, hv);
                draw_mini_heart_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                                   kW, frame_h, safe_y0, px, py, 6, hy, hu, hv, static_cast<int>(220 * pulse));
            } else if (eff.pack == FacePack::SuperKitty && (i % 2 == 0)) {
                draw_mini_paw_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                                 kW, frame_h, safe_y0, px, py, top_y, top_u, top_v, static_cast<int>(210 * pulse));
            } else if (eff.pack == FacePack::PixelArcade) {
                const int sz = (i & 1) ? 4 : 6;
                const int a = static_cast<int>(190 * pulse);
                for (int dy = 0; dy < sz; ++dy)
                    for (int dx = 0; dx < sz; ++dx)
                        glow_yuv_px(work_y_.data(), work_u_.data(), work_v_.data(), kW, frame_h,
                                    px + dx, py + dy, top_y, top_u, top_v, a, orig_y_.data(), 24);
            } else {
                draw_four_point_star(work_y_.data(), work_u_.data(), work_v_.data(), kW, frame_h,
                                     px, py, (i & 1) ? 4 : 6, core_y, core_u, core_v,
                                     static_cast<int>(210 * pulse), orig_y_.data(), 24);
            }
        }
    }

    frames_themed_.fetch_add(1, std::memory_order_relaxed);
    snapshot_preview_from_work(frame_h, safe_y0);
}

void FaceThemeEngine::snapshot_preview_from_work(int frame_h, int safe_y0) {
    // Capture visible 320x240 slice (for 320x256, visible region is y in [16..255] or [0..239];
    // use safe_y0 so Web App preview matches physical cropped 320x240!)
    std::lock_guard<std::mutex> lk(preview_mtx_);
    const int y_off = (frame_h >= kH240 + safe_y0) ? safe_y0 : 0;
    const int uv_off = y_off / 2;
    std::memcpy(preview_y_.data(), work_y_.data() + static_cast<size_t>(y_off) * kW, kW * kH240);
    std::memcpy(preview_u_.data(), work_u_.data() + static_cast<size_t>(uv_off) * (kW / 2), (kW / 2) * (kH240 / 2));
    std::memcpy(preview_v_.data(), work_v_.data() + static_cast<size_t>(uv_off) * (kW / 2), (kW / 2) * (kH240 / 2));
    has_preview_ = true;
}

bool FaceThemeEngine::process_yuv420p_320x256(const uint8_t* src_y, int y_stride,
                                            const uint8_t* src_u, int u_stride,
                                            const uint8_t* src_v, int v_stride,
                                            const uint8_t*& out_y,
                                            const uint8_t*& out_u,
                                            const uint8_t*& out_v,
                                            double now_sec_override) {
    if (!src_y || !src_u || !src_v) return false;
    frames_processed_.fetch_add(1, std::memory_order_relaxed);

    const double now_s = (now_sec_override >= 0.0) ? now_sec_override : steady_now_sec();
    EffectiveState eff;
    FaceFxOverrides fx_ov;
    {
        std::lock_guard<std::mutex> lk(cfg_mtx_);
        eff = resolve_effective_locked(now_s);
        fx_ov = cfg_.fx;
        last_active_trigger_ = eff.trigger_id;
    }

    const bool pure_pass = (eff.pack == FacePack::Classic &&
                            eff.palette == FacePalette::Original &&
                            eff.global_gain >= 0.98f &&
                            !eff.hearts && !eff.sparkle_burst &&
                            fx_ov.scanlines != 1 && fx_ov.sparkles != 1 &&
                            fx_ov.blush != 1 && fx_ov.aura != 1);

    // Always copy into contiguous work buffer (NEVER mutate caller's FFmpeg AVFrame!)
    const auto t0 = std::chrono::steady_clock::now();
    for (int y = 0; y < kH256; ++y) {
        std::memcpy(work_y_.data() + static_cast<size_t>(y) * kW,
                    src_y + static_cast<ptrdiff_t>(y) * y_stride, kW);
    }
    for (int hy = 0; hy < kH256 / 2; ++hy) {
        std::memcpy(work_u_.data() + static_cast<size_t>(hy) * (kW / 2),
                    src_u + static_cast<ptrdiff_t>(hy) * u_stride, kW / 2);
        std::memcpy(work_v_.data() + static_cast<size_t>(hy) * (kW / 2),
                    src_v + static_cast<ptrdiff_t>(hy) * v_stride, kW / 2);
    }

    if (pure_pass) {
        frames_passthrough_.fetch_add(1, std::memory_order_relaxed);
        snapshot_preview_from_work(kH256, 16);
        return false;
    }

    process_yuv420p_core(kH256, 16, eff, now_s);
    const double dt_us = std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - t0).count();
    {
        std::lock_guard<std::mutex> lk(cfg_mtx_);
        ema_process_us_ = (ema_process_us_ <= 0.0) ? dt_us : (ema_process_us_ * 0.9 + dt_us * 0.1);
    }

    out_y = work_y_.data();
    out_u = work_u_.data();
    out_v = work_v_.data();
    return true;
}

bool FaceThemeEngine::process_nv12_320x240(const uint8_t* src_nv12,
                                         const uint8_t*& out_nv12,
                                         double now_sec_override) {
    if (!src_nv12) return false;
    frames_processed_.fetch_add(1, std::memory_order_relaxed);

    const double now_s = (now_sec_override >= 0.0) ? now_sec_override : steady_now_sec();
    EffectiveState eff;
    FaceFxOverrides fx_ov;
    {
        std::lock_guard<std::mutex> lk(cfg_mtx_);
        eff = resolve_effective_locked(now_s);
        fx_ov = cfg_.fx;
        last_active_trigger_ = eff.trigger_id;
    }

    const bool pure_pass = (eff.pack == FacePack::Classic &&
                            eff.palette == FacePalette::Original &&
                            eff.global_gain >= 0.98f &&
                            !eff.hearts && !eff.sparkle_burst &&
                            fx_ov.scanlines != 1 && fx_ov.sparkles != 1 &&
                            fx_ov.blush != 1 && fx_ov.aura != 1);

    const auto t0 = std::chrono::steady_clock::now();
    std::memcpy(work_y_.data(), src_nv12, kW * kH240);
    const uint8_t* suv = src_nv12 + kW * kH240;
    constexpr int kUvCount = (kW / 2) * (kH240 / 2);
    for (int i = 0; i < kUvCount; ++i) {
        work_u_[i] = suv[i * 2];
        work_v_[i] = suv[i * 2 + 1];
    }

    if (pure_pass) {
        frames_passthrough_.fetch_add(1, std::memory_order_relaxed);
        snapshot_preview_from_work(kH240, 0);
        return false;
    }

    process_yuv420p_core(kH240, 0, eff, now_s);
    std::memcpy(work_nv12_.data(), work_y_.data(), kW * kH240);
    uint8_t* duv = work_nv12_.data() + kW * kH240;
    for (int i = 0; i < kUvCount; ++i) {
        duv[i * 2]     = work_u_[i];
        duv[i * 2 + 1] = work_v_[i];
    }
    const double dt_us = std::chrono::duration<double, std::micro>(std::chrono::steady_clock::now() - t0).count();
    {
        std::lock_guard<std::mutex> lk(cfg_mtx_);
        ema_process_us_ = (ema_process_us_ <= 0.0) ? dt_us : (ema_process_us_ * 0.9 + dt_us * 0.1);
    }

    out_nv12 = work_nv12_.data();
    return true;
}

bool FaceThemeEngine::get_preview_bmp(std::vector<uint8_t>& out_bmp) const {
    std::vector<uint8_t> py, pu, pv;
    {
        std::lock_guard<std::mutex> lk(preview_mtx_);
        if (!has_preview_) return false;
        py = preview_y_;
        pu = preview_u_;
        pv = preview_v_;
    }
    encode_yuv420p_to_bmp24(py.data(), pu.data(), pv.data(), kW, kH240, out_bmp);
    return true;
}

void FaceThemeEngine::render_synthetic_preview_bmp(FacePack pack,
                                                   FacePalette palette,
                                                   double t_sec,
                                                   std::vector<uint8_t>& out_bmp) {
    // Synthesize a clean stock-amber Loona 320x256 eye frame matching KEYi's exact geometry,
    // then run the real FaceThemeEngine on it so Web App previews match the physical robot 100%!
    std::vector<uint8_t> sy(kW * kH256, 16);
    std::vector<uint8_t> su((kW / 2) * (kH256 / 2), 128);
    std::vector<uint8_t> sv((kW / 2) * (kH256 / 2), 128);

    const float centers[2][2] = { {88.0f, 134.0f}, {232.0f, 134.0f} };
    const float rx = 56.0f, ry = 76.0f;
    for (int y = 24; y < 248; ++y) {
        for (int x = 16; x < 304; ++x) {
            for (int e = 0; e < 2; ++e) {
                const float dx = (x - centers[e][0]) / rx;
                const float dy = (y - centers[e][1]) / ry;
                const float p = std::pow(std::fabs(dx), 3.6f) + std::pow(std::fabs(dy), 3.6f);
                if (p > 1.05f) continue;
                const float cov = clamp_f((1.05f - p) * 6.0f, 0.0f, 1.0f);
                // Luminous radial core + top-right specular dot (exact stock Loona eye look)
                const float r_core = std::sqrt((dx - 0.05f) * (dx - 0.05f) + (dy - 0.05f) * (dy - 0.05f));
                const float r_spec = std::sqrt((dx - 0.42f) * (dx - 0.42f) + (dy + 0.50f) * (dy + 0.50f));
                const float wh = (r_spec < 0.24f) ? 1.0f : clamp_f(1.0f - r_core * 1.15f, 0.0f, 0.72f);
                const float cr = (242.0f + (255.0f - 242.0f) * wh) * cov;
                const float cg = (176.0f + (255.0f - 176.0f) * wh) * cov;
                const float cb = (56.0f  + (255.0f - 56.0f)  * wh) * cov;
                uint8_t oy, ou, ov;
                rgb_to_bt601(cr, cg, cb, oy, ou, ov);
                sy[static_cast<size_t>(y) * kW + x] = oy;
                su[static_cast<size_t>(y >> 1) * (kW / 2) + (x >> 1)] = ou;
                sv[static_cast<size_t>(y >> 1) * (kW / 2) + (x >> 1)] = ov;
            }
        }
    }

    FaceThemeEngine eng;
    FaceThemeConfig cfg;
    cfg.pack = pack;
    cfg.palette = palette;
    cfg.mode = FaceThemeMode::Fixed;
    eng.set_config(cfg);
    // Start fully morphed for crisp single-frame static pack thumbnails
    eng.morph_ema_l_ = 1.0f;
    eng.morph_ema_r_ = 1.0f;

    const uint8_t *oy = nullptr, *ou = nullptr, *ov = nullptr;
    eng.process_yuv420p_320x256(sy.data(), kW, su.data(), kW / 2, sv.data(), kW / 2, oy, ou, ov, t_sec);
    eng.get_preview_bmp(out_bmp);
}

} // namespace loona_hal
