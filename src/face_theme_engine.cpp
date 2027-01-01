#include "loona_hal/face_theme_engine.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <cstring>
#include <ctime>
#include <fstream>
#include <sstream>
#if defined(__aarch64__)
#include <arm_neon.h>
#endif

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
    if (radius < 2 || max_alpha <= 0) return;
    const float inv_r = 1.0f / static_cast<float>(radius);
    const int hw = w >> 1;
    const int sy_m16 = static_cast<int>(sy) - 16;

    // Precompute sqrt(k * inv_r) once for k = 0..radius (eliminates ~99% of std::sqrt calls)
    float sq_stack[65];
    std::vector<float> sq_heap;
    float* sq_tbl = sq_stack;
    if (radius > 64) {
        sq_heap.resize(static_cast<size_t>(radius) + 1U);
        sq_tbl = sq_heap.data();
    }
    for (int k = 0; k <= radius; ++k) {
        sq_tbl[k] = std::sqrt(static_cast<float>(k) * inv_r);
    }

    const int dy_min = std::max(-radius, -cy_pos);
    const int dy_max = std::min(radius, h - 1 - cy_pos);
    for (int dy = dy_min; dy <= dy_max; ++dy) {
        const int abs_dy = dy < 0 ? -dy : dy;
        const float sq_ay = sq_tbl[abs_dy];
        const float rem = 1.05f - sq_ay;
        if (rem <= 0.0f) continue;

        const int py = cy_pos + dy;
        const float ay = static_cast<float>(abs_dy) * inv_r;
        const float ay2 = ay * ay;
        const int max_dx = std::min(radius, static_cast<int>(rem * rem * static_cast<float>(radius)) + 1);
        const int dx_min = std::max(-max_dx, -cx);
        const int dx_max = std::min(max_dx, w - 1 - cx);

        uint8_t* wy_r = wy + static_cast<size_t>(py) * w;
        uint8_t* wu_r = wu + static_cast<size_t>(py >> 1) * hw;
        uint8_t* wv_r = wv + static_cast<size_t>(py >> 1) * hw;
        const uint8_t* oy_r = orig_y ? (orig_y + static_cast<size_t>(py) * w) : nullptr;

        for (int dx = dx_min; dx <= dx_max; ++dx) {
            const int abs_dx = dx < 0 ? -dx : dx;
            const float s_dist = sq_tbl[abs_dx] + sq_ay;
            if (s_dist >= 1.05f) continue;
            const float ax = static_cast<float>(abs_dx) * inv_r;
            float cov = clamp_f((1.05f - s_dist) * 3.2f, 0.0f, 1.0f);
            if (ax * ax + ay2 < 0.09f) cov = 1.0f;
            const int a = static_cast<int>(cov * max_alpha);
            if (a <= 0) continue;
            const int px = cx + dx;
            const int hx = px >> 1;
            if (oy_r) {
                if (oy_r[px] > max_orig_y) continue;
                const int add_y = (sy_m16 * a) >> 8;
                const int ny = static_cast<int>(wy_r[px]) + add_y;
                wy_r[px] = static_cast<uint8_t>(ny > 235 ? 235 : ny);
                const int inv = 256 - a;
                wu_r[hx] = static_cast<uint8_t>((wu_r[hx] * inv + su * a) >> 8);
                wv_r[hx] = static_cast<uint8_t>((wv_r[hx] * inv + sv * a) >> 8);
            } else {
                if (a >= 256) {
                    wy_r[px] = sy;
                    wu_r[hx] = su;
                    wv_r[hx] = sv;
                } else {
                    const int inv = 256 - a;
                    wy_r[px] = static_cast<uint8_t>((wy_r[px] * inv + sy * a) >> 8);
                    const int uv_a = (a + 1) >> 1;
                    const int inv_uv = 256 - uv_a;
                    wu_r[hx] = static_cast<uint8_t>((wu_r[hx] * inv_uv + su * uv_a) >> 8);
                    wv_r[hx] = static_cast<uint8_t>((wv_r[hx] * inv_uv + sv * uv_a) >> 8);
                }
            }
        }
    }
}

// Draw soft glowing oval (cheek blush) on background below eyes
void draw_soft_oval_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                       const uint8_t* orig_y, int w, int h, int safe_y0,
                       int cx, int cy_pos, int rx, int ry,
                       uint8_t by, uint8_t bu, uint8_t bv, int max_alpha) {
    if (rx <= 0 || ry <= 0 || max_alpha <= 0) return;
    const float inv_rx = 1.0f / static_cast<float>(rx);
    const float inv_ry = 1.0f / static_cast<float>(ry);
    const int hw = w >> 1;
    const int by_m16 = static_cast<int>(by) - 16;
    const float f_max_a = static_cast<float>(max_alpha);
    float nx2_stack[65];
    std::vector<float> nx2_heap;
    float* nx2_tbl = nx2_stack;
    if (rx > 64) {
        nx2_heap.resize(static_cast<size_t>(rx) + 1U);
        nx2_tbl = nx2_heap.data();
    }
    for (int k = 0; k <= rx; ++k) {
        const float nx = static_cast<float>(k) * inv_rx;
        nx2_tbl[k] = nx * nx;
    }
    const int dy_min = std::max(-ry, safe_y0 - cy_pos);
    const int dy_max = std::min(ry, h - 1 - cy_pos);
    for (int dy = dy_min; dy <= dy_max; ++dy) {
        const float ny = static_cast<float>(dy) * inv_ry;
        const float ny2 = ny * ny;
        if (ny2 >= 1.0f) continue;
        const int py = cy_pos + dy;
        const int max_dx = std::min(rx, static_cast<int>(std::sqrt(1.0f - ny2) * static_cast<float>(rx)) + 1);
        const int dx_min = std::max(-max_dx, -cx);
        const int dx_max = std::min(max_dx, w - 1 - cx);
        uint8_t* wy_r = wy + static_cast<size_t>(py) * w;
        uint8_t* wu_r = wu + static_cast<size_t>(py >> 1) * hw;
        uint8_t* wv_r = wv + static_cast<size_t>(py >> 1) * hw;
        const uint8_t* oy_r = orig_y + static_cast<size_t>(py) * w;
        for (int dx = dx_min; dx <= dx_max; ++dx) {
            const int adx = dx < 0 ? -dx : dx;
            const float r2 = nx2_tbl[adx] + ny2;
            if (r2 >= 1.0f) continue;
            const float om = 1.0f - r2;
            const int a = static_cast<int>(om * om * f_max_a);
            if (a <= 0) continue;
            const int px = cx + dx;
            if (oy_r[px] > 26) continue;
            const int ny_v = static_cast<int>(wy_r[px]) + ((by_m16 * a) >> 8);
            wy_r[px] = static_cast<uint8_t>(ny_v > 235 ? 235 : ny_v);
            const int hx = px >> 1;
            const int inv = 256 - a;
            wu_r[hx] = static_cast<uint8_t>((wu_r[hx] * inv + bu * a) >> 8);
            wv_r[hx] = static_cast<uint8_t>((wv_r[hx] * inv + bv * a) >> 8);
        }
    }
}

// Draw small cute pixel heart on background (petting trigger)
void draw_mini_heart_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                        const uint8_t* orig_y, int w, int h, int safe_y0,
                        int cx, int cy_pos, int radius,
                        uint8_t hy, uint8_t hu, uint8_t hv, int alpha256) {
    if (alpha256 <= 0) return;
    const float inv_r = 1.0f / static_cast<float>(std::max(3, radius));
    const int hw = w >> 1;
    const int add_y = ((static_cast<int>(hy) - 16) * alpha256) >> 8;
    const int inv = 256 - alpha256;
    const int hu_a = static_cast<int>(hu) * alpha256;
    const int hv_a = static_cast<int>(hv) * alpha256;
    const int dy_min = std::max(-radius, safe_y0 - cy_pos);
    const int dy_max = std::min(radius, h - 1 - cy_pos);
    const int dx_min = std::max(-radius, -cx);
    const int dx_max = std::min(radius, w - 1 - cx);
    for (int dy = dy_min; dy <= dy_max; ++dy) {
        const int py = cy_pos + dy;
        const float y = -static_cast<float>(dy) * inv_r * 1.25f;
        const float y2 = y * y;
        const float y3 = y2 * y;
        uint8_t* wy_r = wy + static_cast<size_t>(py) * w;
        uint8_t* wu_r = wu + static_cast<size_t>(py >> 1) * hw;
        uint8_t* wv_r = wv + static_cast<size_t>(py >> 1) * hw;
        const uint8_t* oy_r = orig_y + static_cast<size_t>(py) * w;
        for (int dx = dx_min; dx <= dx_max; ++dx) {
            const float x = static_cast<float>(dx) * inv_r * 1.25f;
            const float x2 = x * x;
            const float a_val = x2 + y2 - 0.85f;
            const float f = a_val * a_val * a_val - x2 * y3;
            if (f <= 0.0f) {
                const int px = cx + dx;
                if (oy_r[px] > 28) continue;
                const int ny_v = static_cast<int>(wy_r[px]) + add_y;
                wy_r[px] = static_cast<uint8_t>(ny_v > 235 ? 235 : ny_v);
                const int hx = px >> 1;
                wu_r[hx] = static_cast<uint8_t>((wu_r[hx] * inv + hu_a) >> 8);
                wv_r[hx] = static_cast<uint8_t>((wv_r[hx] * inv + hv_a) >> 8);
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

    const float dw0_dx = (y2 - y1) * inv_area;
    const float dw1_dx = (y0 - y2) * inv_area;
    const int hw = w >> 1;
    const int oy_m16 = static_cast<int>(oy) - 16;
    const int iy_m16 = static_cast<int>(iy) - 16;

    for (int py = miny; py <= maxy; ++py) {
        const float fy = static_cast<float>(py);
        // w2 depends only on fy because y0 == y1 == base_y
        const float w2 = edge_fn(x0, y0, x1, y1, static_cast<float>(minx), fy) * inv_area;
        if (w2 < -0.04f) continue;

        const float w0_base = edge_fn(x1, y1, x2, y2, static_cast<float>(minx), fy) * inv_area;
        const float w1_base = edge_fn(x2, y2, x0, y0, static_cast<float>(minx), fy) * inv_area;

        // Intersect w0 >= -0.04 and w1 >= -0.04 to clip x span (1px safety margin preserves exactness)
        float lo_f = 0.0f;
        float hi_f = static_cast<float>(maxx - minx);
        auto clip_halfplane = [&](float wb, float dw) {
            if (dw > 1e-9f)       lo_f = std::max(lo_f, (-0.04f - wb) / dw);
            else if (dw < -1e-9f) hi_f = std::min(hi_f, (-0.04f - wb) / dw);
            else if (wb < -0.04f) hi_f = -1.0f;
        };
        clip_halfplane(w0_base, dw0_dx);
        clip_halfplane(w1_base, dw1_dx);
        const int dx_lo = std::max(0, static_cast<int>(std::floor(lo_f)) - 1);
        const int dx_hi = std::min(maxx - minx, static_cast<int>(std::ceil(hi_f)) + 1);
        if (dx_lo > dx_hi) continue;

        uint8_t* wy_r = wy + static_cast<size_t>(py) * w;
        uint8_t* wu_r = wu + static_cast<size_t>(py >> 1) * hw;
        uint8_t* wv_r = wv + static_cast<size_t>(py >> 1) * hw;
        const uint8_t* oy_r = orig_y + static_cast<size_t>(py) * w;

        for (int dx = dx_lo; dx <= dx_hi; ++dx) {
            const float fdx = static_cast<float>(dx);
            const float w0 = w0_base + fdx * dw0_dx;
            const float w1 = w1_base + fdx * dw1_dx;
            const float mn = std::min(std::min(w0, w1), w2);
            if (mn < -0.04f) continue;
            const int px = minx + dx;
            if (oy_r[px] > 28) continue;
            const float cov = clamp_f((mn + 0.04f) * 14.0f, 0.0f, 1.0f);
            const bool is_inner = (w0 > 0.22f && w1 > 0.22f && w2 > 0.14f);
            const int a = static_cast<int>(cov * (is_inner ? 215.0f : 230.0f));
            if (a <= 0) continue;
            const int hx = px >> 1;
            const int inv = 256 - a;
            if (is_inner) {
                const int ny_v = static_cast<int>(wy_r[px]) + ((iy_m16 * a) >> 8);
                wy_r[px] = static_cast<uint8_t>(ny_v > 235 ? 235 : ny_v);
                wu_r[hx] = static_cast<uint8_t>((wu_r[hx] * inv + iu * a) >> 8);
                wv_r[hx] = static_cast<uint8_t>((wv_r[hx] * inv + iv * a) >> 8);
            } else {
                const int ny_v = static_cast<int>(wy_r[px]) + ((oy_m16 * a) >> 8);
                wy_r[px] = static_cast<uint8_t>(ny_v > 235 ? 235 : ny_v);
                wu_r[hx] = static_cast<uint8_t>((wu_r[hx] * inv + ou * a) >> 8);
                wv_r[hx] = static_cast<uint8_t>((wv_r[hx] * inv + ov * a) >> 8);
            }
        }
    }
}

// Draw tiny adorable rounded pink kitty nose ▼ + cute mini ':3' kitty mouth between eyes (SuperKitty)
void draw_kitty_nose_bg(uint8_t* wy, uint8_t* wu, uint8_t* wv,
                        const uint8_t* orig_y, int w, int h, int safe_y0,
                        int cx, int cy_pos, int rx, int ry,
                        uint8_t ny, uint8_t nu, uint8_t nv) {
    const int hw = w >> 1;
    const int ny_m16 = static_cast<int>(ny) - 16;
    const int dy_min = std::max(-ry, safe_y0 - cy_pos);
    const int dy_max = std::min(ry, h - 1 - cy_pos);
    const float inv_2ry = 1.0f / static_cast<float>(std::max(1, 2 * ry));
    for (int dy = dy_min; dy <= dy_max; ++dy) {
        const int py = cy_pos + dy;
        const float t = static_cast<float>(dy + ry) * inv_2ry;
        const float u4 = 2.0f * t - 1.0f;
        const float u4_sq = u4 * u4;
        const float half_w = static_cast<float>(rx) * (1.0f - 0.78f * t) * std::sqrt(std::max(0.0f, 1.0f - u4_sq * u4_sq * 0.35f));
        const int max_dx = std::min(rx, static_cast<int>(std::ceil(half_w + 0.5f)));
        const int dx_min = std::max(-max_dx, -cx);
        const int dx_max = std::min(max_dx, w - 1 - cx);
        uint8_t* wy_r = wy + static_cast<size_t>(py) * w;
        uint8_t* wu_r = wu + static_cast<size_t>(py >> 1) * hw;
        uint8_t* wv_r = wv + static_cast<size_t>(py >> 1) * hw;
        const uint8_t* oy_r = orig_y + static_cast<size_t>(py) * w;
        for (int dx = dx_min; dx <= dx_max; ++dx) {
            const float dist = half_w - std::fabs(static_cast<float>(dx));
            if (dist < -0.5f) continue;
            const int px = cx + dx;
            if (oy_r[px] > 28) continue;
            const float cov = clamp_f(dist + 0.5f, 0.0f, 1.0f);
            const int a = static_cast<int>(cov * 235.0f);
            if (a <= 0) continue;
            const int ny_v = static_cast<int>(wy_r[px]) + ((ny_m16 * a) >> 8);
            wy_r[px] = static_cast<uint8_t>(ny_v > 235 ? 235 : ny_v);
            const int hx = px >> 1;
            const int inv = 256 - a;
            wu_r[hx] = static_cast<uint8_t>((wu_r[hx] * inv + nu * a) >> 8);
            wv_r[hx] = static_cast<uint8_t>((wv_r[hx] * inv + nv * a) >> 8);
        }
    }
    // Cute mini 'ω' (:3) kitten smile right beneath the nose!
    const int my0 = cy_pos + ry + 2;
    if (my0 + 6 < h) {
        static constexpr float kSmileCos[16] = {
            0.9659258f, 0.9063078f, 0.8191520f, 0.7071068f, 0.5735764f, 0.4226183f, 0.2588190f, 0.0871557f,
           -0.0871557f,-0.2588190f,-0.4226183f,-0.5735764f,-0.7071068f,-0.8191520f,-0.9063078f,-0.9659258f
        };
        static constexpr float kSmileSin[16] = {
            0.2588190f, 0.4226183f, 0.5735764f, 0.7071068f, 0.8191520f, 0.9063078f, 0.9659258f, 0.9961947f,
            0.9961947f, 0.9659258f, 0.9063078f, 0.8191520f, 0.7071068f, 0.5735764f, 0.4226183f, 0.2588190f
        };
        for (int side = -1; side <= 1; side += 2) {
            const float scx = static_cast<float>(cx + side * 6);
            const float scy = static_cast<float>(my0);
            for (int k = 0; k < 16; ++k) {
                const int px = static_cast<int>(std::lround(scx + kSmileCos[k] * 6.0f));
                const int py = static_cast<int>(std::lround(scy + kSmileSin[k] * 4.2f));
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
            const float ds = (t - spark_phase) * 6.5f;
            const float spark = with_spark ? std::exp(-(ds * ds)) : 0.0f;
            const int a = clamp_i(static_cast<int>(base_a * (1.0f - 0.35f * t) + spark * 130.0f), 0, 245);
            const uint8_t ly = (spark > 0.45f) ? core_y : base_y;
            const uint8_t lu = (spark > 0.45f) ? core_u : base_u;
            const uint8_t lv = (spark > 0.45f) ? core_v : base_v;
            glow_yuv_px(wy, wu, wv, w, h, px, py, ly, lu, lv, a, orig_y, 26);
        }
    };
    // 4 spokes fanning into the corner quadrant (angles 0.22, 0.58, 0.96, 1.34 rad)
    static constexpr float kCos[4] = { 0.97589745f, 0.83646311f, 0.57351999f, 0.22875281f };
    static constexpr float kSin[4] = { 0.21822962f, 0.54802325f, 0.81919157f, 0.97348454f };
    float sx[4], sy[4];
    for (int k = 0; k < 4; ++k) {
        sx[k] = static_cast<float>(ox) + static_cast<float>(dir_x) * kCos[k] * static_cast<float>(radius);
        sy[k] = static_cast<float>(oy) + kSin[k] * static_cast<float>(radius);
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
        const float ds = (t - spark_pos) * 5.0f;
        const float spark = std::exp(-(ds * ds));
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
    const RgbF dark_edge = lerp_rgb(black, sp.edge, 0.45f);

    uint8_t core_y, core_u, core_v;
    rgb_to_bt601(clamp_f(sp.core.r * g, 0.0f, 255.0f),
                 clamp_f(sp.core.g * g, 0.0f, 255.0f),
                 clamp_f(sp.core.b * g, 0.0f, 255.0f), core_y, core_u, core_v);

    auto fill_seg = [&](uint8_t* py, uint8_t* pu, uint8_t* pv,
                        int y_beg, int y_end, int y_ref, float inv_span,
                        const RgbF& a, const RgbF& b) {
        const float dr = b.r - a.r;
        const float dg = b.g - a.g;
        const float db = b.b - a.b;
        int yi = y_beg;
#if defined(__aarch64__)
        const float32x4_t v_zero = vdupq_n_f32(0.0f);
        const float32x4_t v_255  = vdupq_n_f32(255.0f);
        const float32x4_t v_g    = vdupq_n_f32(g);
        const float32x4_t v_inv  = vdupq_n_f32(inv_span);
        const float32x4_t v_ar   = vdupq_n_f32(a.r), v_dr = vdupq_n_f32(dr);
        const float32x4_t v_ag   = vdupq_n_f32(a.g), v_dg = vdupq_n_f32(dg);
        const float32x4_t v_ab   = vdupq_n_f32(a.b), v_db = vdupq_n_f32(db);
        const float32x4_t v_16   = vdupq_n_f32(16.0f);
        const float32x4_t v_128  = vdupq_n_f32(128.0f);
        const float32x4_t v_yr   = vdupq_n_f32(65.481f),  v_yg = vdupq_n_f32(128.553f), v_yb = vdupq_n_f32(24.966f);
        const float32x4_t v_ur   = vdupq_n_f32(-37.797f), v_ug = vdupq_n_f32(-74.203f), v_ub = vdupq_n_f32(112.0f);
        const float32x4_t v_vr   = vdupq_n_f32(112.0f),   v_vg = vdupq_n_f32(-93.786f), v_vb = vdupq_n_f32(-18.214f);
        const int32x4_t vi_16    = vdupq_n_s32(16);
        const int32x4_t vi_235   = vdupq_n_s32(235);
        const int32x4_t vi_240   = vdupq_n_s32(240);
        const float step_arr[4]  = {0.0f, 1.0f, 2.0f, 3.0f};
        const float32x4_t v_step = vld1q_f32(step_arr);

        for (; yi + 3 <= y_end; yi += 4) {
            const float32x4_t vt = vmulq_f32(vaddq_f32(vdupq_n_f32(static_cast<float>(yi - y_ref)), v_step), v_inv);
            const float32x4_t r  = vminq_f32(vmaxq_f32(vmulq_f32(vmlaq_f32(v_ar, v_dr, vt), v_g), v_zero), v_255);
            const float32x4_t gr = vminq_f32(vmaxq_f32(vmulq_f32(vmlaq_f32(v_ag, v_dg, vt), v_g), v_zero), v_255);
            const float32x4_t bl = vminq_f32(vmaxq_f32(vmulq_f32(vmlaq_f32(v_ab, v_db, vt), v_g), v_zero), v_255);

            const float32x4_t yf = vaddq_f32(v_16,  vdivq_f32(vmlaq_f32(vmlaq_f32(vmulq_f32(v_yr, r), v_yg, gr), v_yb, bl), v_255));
            const float32x4_t uf = vaddq_f32(v_128, vdivq_f32(vmlaq_f32(vmlaq_f32(vmulq_f32(v_ur, r), v_ug, gr), v_ub, bl), v_255));
            const float32x4_t vf = vaddq_f32(v_128, vdivq_f32(vmlaq_f32(vmlaq_f32(vmulq_f32(v_vr, r), v_vg, gr), v_vb, bl), v_255));

            const int32x4_t yq = vminq_s32(vmaxq_s32(vcvtaq_s32_f32(yf), vi_16), vi_235);
            const int32x4_t uq = vminq_s32(vmaxq_s32(vcvtaq_s32_f32(uf), vi_16), vi_240);
            const int32x4_t vq = vminq_s32(vmaxq_s32(vcvtaq_s32_f32(vf), vi_16), vi_240);

            int32_t ya[4], ua[4], va[4];
            vst1q_s32(ya, yq); vst1q_s32(ua, uq); vst1q_s32(va, vq);
            py[yi + 0] = static_cast<uint8_t>(ya[0]); py[yi + 1] = static_cast<uint8_t>(ya[1]);
            py[yi + 2] = static_cast<uint8_t>(ya[2]); py[yi + 3] = static_cast<uint8_t>(ya[3]);
            pu[yi + 0] = static_cast<uint8_t>(ua[0]); pu[yi + 1] = static_cast<uint8_t>(ua[1]);
            pu[yi + 2] = static_cast<uint8_t>(ua[2]); pu[yi + 3] = static_cast<uint8_t>(ua[3]);
            pv[yi + 0] = static_cast<uint8_t>(va[0]); pv[yi + 1] = static_cast<uint8_t>(va[1]);
            pv[yi + 2] = static_cast<uint8_t>(va[2]); pv[yi + 3] = static_cast<uint8_t>(va[3]);
        }
#endif
        for (; yi <= y_end; ++yi) {
            const float t = static_cast<float>(yi - y_ref) * inv_span;
            const float r  = clamp_f((a.r + dr * t) * g, 0.0f, 255.0f);
            const float gr = clamp_f((a.g + dg * t) * g, 0.0f, 255.0f);
            const float bl = clamp_f((a.b + db * t) * g, 0.0f, 255.0f);
            rgb_to_bt601(r, gr, bl, py[yi], pu[yi], pv[yi]);
        }
    };

    // Segments 0..108 and 233..255 are identical across all 16 bands! Compute band 0 once and memcpy to bands 1..15!
    std::memset(pal_y_[0], 16, 19);
    std::memset(pal_u_[0], 128, 19);
    std::memset(pal_v_[0], 128, 19);
    fill_seg(pal_y_[0], pal_u_[0], pal_v_[0], 19,  62,  18, 1.0f / 44.0f, black,     dark_edge);
    fill_seg(pal_y_[0], pal_u_[0], pal_v_[0], 63, 108,  62, 1.0f / 46.0f, dark_edge, sp.edge);
    std::memset(pal_y_[0] + 233, core_y, 23);
    std::memset(pal_u_[0] + 233, core_u, 23);
    std::memset(pal_v_[0] + 233, core_v, 23);

    for (int band = 0; band < kBands; ++band) {
        if (band > 0) {
            std::memcpy(pal_y_[band], pal_y_[0], 109);
            std::memcpy(pal_u_[band], pal_u_[0], 109);
            std::memcpy(pal_v_[band], pal_v_[0], 109);
            std::memset(pal_y_[band] + 233, core_y, 23);
            std::memset(pal_u_[band] + 233, core_u, 23);
            std::memset(pal_v_[band] + 233, core_v, 23);
        }
        const float v_pos = static_cast<float>(band) / static_cast<float>(kBands - 1);
        const RgbF body = (v_pos < 0.5f)
            ? lerp_rgb(sp.top, sp.mid, v_pos * 2.0f)
            : lerp_rgb(sp.mid, sp.edge, (v_pos - 0.5f) * 2.0f);
        fill_seg(pal_y_[band], pal_u_[band], pal_v_[band], 109, 194, 108, 1.0f / 86.0f, sp.edge, body);
        fill_seg(pal_y_[band], pal_u_[band], pal_v_[band], 195, 232, 194, 1.0f / 38.0f, body,    sp.core);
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

// Static identity LUT [0..255] in .rodata (zero runtime init)
struct IdLutTable {
    uint8_t v[256];
    constexpr IdLutTable() : v{} {
        for (int i = 0; i < 256; ++i) v[i] = static_cast<uint8_t>(i);
    }
};
static constexpr IdLutTable kIdLutObj{};
static constexpr const uint8_t* kIdLut = kIdLutObj.v;

struct RowUvCell {
    uint16_t a;
    uint8_t  ymax;
    uint8_t  cnt_band; // bits [7:4] = cnt (0..4), bits [3:0] = band (0..15)
};

// Standalone __restrict__ pure-LUT fast span kernel (zero [&] capture indirection, zero register spills!)
template <typename FallbackFn>
__attribute__((noinline))
static void run_pure_lut_span_fast(
    int h_beg, int h_end,
    const uint8_t* __restrict__ cell_st,
    const uint8_t* __restrict__ oy_r,
    uint8_t* __restrict__ wy_r,
    RowUvCell* __restrict__ row_uv,
    const uint8_t* __restrict__ ly0,
    const uint8_t* __restrict__ ly1,
    const uint8_t* __restrict__ yn_lut,
    const uint8_t* __restrict__ yn_cls3_lut,
    uint8_t b_u8,
    FallbackFn&& fallback_pair) {
    for (int hx = h_beg; hx + 1 <= h_end; hx += 2) {
        const uint8_t st0 = cell_st[hx];
        const uint8_t st1 = cell_st[hx + 1];
        if ((st0 | st1) == 0) continue;

        const int x = hx * 2;
        if (st0 == 1 && st1 == 1) {
            const uint8_t s0 = oy_r[x + 0], s1 = oy_r[x + 1], s2 = oy_r[x + 2], s3 = oy_r[x + 3];
            const uint8_t m0 = s0 < s1 ? s0 : s1;
            const uint8_t m1 = s2 < s3 ? s2 : s3;
            if ((m0 < m1 ? m0 : m1) > 17) {
                const uint32_t out4 = static_cast<uint32_t>(ly0[s0])
                                    | (static_cast<uint32_t>(ly0[s1]) << 8)
                                    | (static_cast<uint32_t>(ly0[s2]) << 16)
                                    | (static_cast<uint32_t>(ly0[s3]) << 24);
                std::memcpy(wy_r + x, &out4, 4);

                const uint8_t ym0 = yn_lut[s0 > s1 ? s0 : s1];
                const uint8_t ym1 = yn_lut[s2 > s3 ? s2 : s3];
                RowUvCell& c0 = row_uv[hx];
                c0.a += 512;
                if (ym0 > c0.ymax) c0.ymax = ym0;
                c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | b_u8);
                RowUvCell& c1 = row_uv[hx + 1];
                c1.a += 512;
                if (ym1 > c1.ymax) c1.ymax = ym1;
                c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | b_u8);
                continue;
            }
        } else if ((st0 == 1 || st0 == 2) && (st1 == 1 || st1 == 2)) {
            const uint8_t s0 = oy_r[x + 0], s1 = oy_r[x + 1], s2 = oy_r[x + 2], s3 = oy_r[x + 3];
            const uint8_t m0 = s0 < s1 ? s0 : s1;
            const uint8_t m1 = s2 < s3 ? s2 : s3;
            if ((m0 < m1 ? m0 : m1) > 17) {
                const uint8_t* cly0 = (st0 == 2) ? ly1 : ly0;
                const uint8_t* cly1 = (st1 == 2) ? ly1 : ly0;
                const uint32_t out4 = static_cast<uint32_t>(cly0[s0])
                                    | (static_cast<uint32_t>(cly0[s1]) << 8)
                                    | (static_cast<uint32_t>(cly1[s2]) << 16)
                                    | (static_cast<uint32_t>(cly1[s3]) << 24);
                std::memcpy(wy_r + x, &out4, 4);

                const uint8_t s01 = s0 > s1 ? s0 : s1;
                const uint8_t s23 = s2 > s3 ? s2 : s3;
                const uint8_t ym0 = (st0 == 2) ? yn_cls3_lut[s01] : yn_lut[s01];
                const uint8_t ym1 = (st1 == 2) ? yn_cls3_lut[s23] : yn_lut[s23];
                RowUvCell& c0 = row_uv[hx];
                c0.a += 512;
                if (ym0 > c0.ymax) c0.ymax = ym0;
                c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | b_u8);
                RowUvCell& c1 = row_uv[hx + 1];
                c1.a += 512;
                if (ym1 > c1.ymax) c1.ymax = ym1;
                c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | b_u8);
                continue;
            }
        }
        fallback_pair(hx);
    }
}

// Generic pure-LUT span kernel when scanlines, charge_wave, or !uv_fit is active
template <typename FallbackFn>
__attribute__((noinline))
static void run_pure_lut_span_slow(
    int h_beg, int h_end,
    const uint8_t* __restrict__ cell_st,
    const uint8_t* __restrict__ oy_r,
    uint8_t* __restrict__ wy_r,
    RowUvCell* __restrict__ row_uv,
    const uint8_t* __restrict__ ly0,
    const uint8_t* __restrict__ ly1,
    const uint8_t* __restrict__ yn_lut,
    const uint8_t* __restrict__ yn_cls3_lut,
    uint8_t b_u8, bool scan_dk, bool do_wave, float w_mul, bool uv_fit,
    FallbackFn&& fallback_pair) {
    for (int hx = h_beg; hx + 1 <= h_end; hx += 2) {
        const uint8_t st0 = cell_st[hx];
        const uint8_t st1 = cell_st[hx + 1];
        if ((st0 | st1) == 0) continue;

        const int x = hx * 2;
        if ((st0 == 1 || st0 == 2) && (st1 == 1 || st1 == 2)) {
            const uint8_t s0 = oy_r[x + 0], s1 = oy_r[x + 1], s2 = oy_r[x + 2], s3 = oy_r[x + 3];
            const uint8_t m0 = s0 < s1 ? s0 : s1;
            const uint8_t m1 = s2 < s3 ? s2 : s3;
            if ((m0 < m1 ? m0 : m1) > 17) {
                const uint8_t* cly0 = (st0 == 2) ? ly1 : ly0;
                const uint8_t* cly1 = (st1 == 2) ? ly1 : ly0;
                uint8_t o0 = cly0[s0], o1 = cly0[s1], o2 = cly1[s2], o3 = cly1[s3];
                if (scan_dk) {
                    o0 = static_cast<uint8_t>(16 + (((static_cast<int>(o0) - 16) * 162) >> 8));
                    o1 = static_cast<uint8_t>(16 + (((static_cast<int>(o1) - 16) * 162) >> 8));
                    o2 = static_cast<uint8_t>(16 + (((static_cast<int>(o2) - 16) * 162) >> 8));
                    o3 = static_cast<uint8_t>(16 + (((static_cast<int>(o3) - 16) * 162) >> 8));
                }
                if (do_wave) {
                    o0 = static_cast<uint8_t>(clamp_i(static_cast<int>(o0 * w_mul), 16, 235));
                    o1 = static_cast<uint8_t>(clamp_i(static_cast<int>(o1 * w_mul), 16, 235));
                    o2 = static_cast<uint8_t>(clamp_i(static_cast<int>(o2 * w_mul), 16, 235));
                    o3 = static_cast<uint8_t>(clamp_i(static_cast<int>(o3 * w_mul), 16, 235));
                }
                const uint32_t out4 = static_cast<uint32_t>(o0)
                                    | (static_cast<uint32_t>(o1) << 8)
                                    | (static_cast<uint32_t>(o2) << 16)
                                    | (static_cast<uint32_t>(o3) << 24);
                std::memcpy(wy_r + x, &out4, 4);
                if (uv_fit) {
                    const uint8_t s01 = s0 > s1 ? s0 : s1;
                    const uint8_t s23 = s2 > s3 ? s2 : s3;
                    const uint8_t ym0 = (st0 == 2) ? yn_cls3_lut[s01] : yn_lut[s01];
                    const uint8_t ym1 = (st1 == 2) ? yn_cls3_lut[s23] : yn_lut[s23];
                    RowUvCell& c0 = row_uv[hx];
                    c0.a += 512;
                    if (ym0 > c0.ymax) c0.ymax = ym0;
                    c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | b_u8);
                    RowUvCell& c1 = row_uv[hx + 1];
                    c1.a += 512;
                    if (ym1 > c1.ymax) c1.ymax = ym1;
                    c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | b_u8);
                }
                continue;
            }
        }
        fallback_pair(hx);
    }
}

struct FaceThemeEngine::EyeRunCtx {
    int frame_h = 0;
    int safe_y0 = 0;
    int hw = 0;
    int hh = 0;
    int safe_hy0 = 0;
    bool tracker_fallback = false;
    bool recolor = false;
    bool en_scanlines = false;
    uint8_t core_y = 235;
    double now_s = 0.0;
    double pack_dt = 10.0;
};

template <FacePack Pack>
void FaceThemeEngine::process_eye_pixels(const EyeBlob& eye, bool is_right, float morph,
                                         const EffectiveState& eff, const EyeRunCtx& rc) {
    // Copy EyeRunCtx & EffectiveState scalars to locals so writes to uint8_t* planes cannot alias them!
    const int frame_h = rc.frame_h;
    const int safe_y0 = rc.safe_y0;
    const int hw = rc.hw;
    const int hh = rc.hh;
    const int safe_hy0 = rc.safe_hy0;
    const bool tracker_fallback = rc.tracker_fallback;
    const bool recolor = rc.recolor;
    const bool en_scanlines = rc.en_scanlines;
    const int core_y = static_cast<int>(rc.core_y);
    const double now_s = rc.now_s;
    const double pack_dt = rc.pack_dt;
    const bool charge_wave = eff.charge_wave;
    const float global_gain = eff.global_gain;

    const int pad = tracker_fallback ? 6 : 2;
    const int bx0 = std::max(0, eye.x0 - pad);
    const int by0 = std::max(safe_y0, eye.y0 - pad);
    const int bx1 = std::min(kW - 1, eye.x1 + pad);
    const int by1 = std::min(frame_h - 1, eye.y1 + pad);
    const float half_w = 0.5f * static_cast<float>(std::max(4, eye.w));
    const float inv_hw = 1.0f / half_w;
    const float inv_hh = 2.0f / static_cast<float>(std::max(4, eye.h));
    const float mid_x = 0.5f * (eye.x0 + eye.x1);
    const float mid_y = 0.5f * (eye.y0 + eye.y1);
    const float min_dim = static_cast<float>(std::min(eye.w, eye.h));
    const int body_y_ref = std::max(56, static_cast<int>(body_y_ema_) - 16);

    // Where she looks: the white glow sits off-centre in the eye. u is mirrored like below (>0 = outer edge)
    float gaze_u = 0.0f, gaze_v = 0.0f;
    if (eff.gaze && eye.label != 0 && morph > 0.25f) {
        int64_t sx = 0, sy = 0, n = 0;
        const int g_hy0 = eye.y0 >> 1, g_hy1 = eye.y1 >> 1;
        const int g_hx0 = eye.x0 >> 1, g_hx1 = eye.x1 >> 1;
        for (int hy = g_hy0; hy <= g_hy1; ++hy) {
            const uint8_t* lr = mask_lbl_.data() + static_cast<size_t>(hy) * hw;
            const uint8_t* cr = mask_cls_.data() + static_cast<size_t>(hy) * hw;
            for (int hx = g_hx0; hx <= g_hx1; ++hx) {
                if (lr[hx] == eye.label && cr[hx] == 3) {
                    sx += hx * 2;
                    sy += hy * 2;
                    ++n;
                }
            }
        }
        if (n * 4 * 20 > eye.area) {
            const auto off = [](float d, float gain, float lim) {
                const float m = std::max(0.0f, std::fabs(d) - 0.12f) * gain;
                return std::copysign(std::min(m, lim), d);
            };
            gaze_u = off((static_cast<float>(sx) / n - mid_x) * inv_hw, 0.95f, 0.40f);
            gaze_v = off((static_cast<float>(sy) / n - mid_y) * inv_hh + 0.12f, 0.80f, 0.30f);
            if (!is_right) gaze_u = -gaze_u;
        }
    }

    // Precompute exact 256-entry luma normalization LUTs (eliminates per-pixel integer division!)
    uint8_t yn_lut[256];
    [[maybe_unused]] uint8_t yn_cls3_buf[256];
    for (int sy = 0; sy < 256; ++sy) {
        int yn = clamp_i(16 + (sy - 16) * 166 / body_y_ref, 16, 235);
        if constexpr (Pack == FacePack::PixelArcade) {
            yn = clamp_i(16 + ((yn - 16) / 55) * 55 + 24, 16, 232);
            const int yn3 = clamp_i(16 + ((sy - 16) / 55) * 55 + 24, 16, 232);
            yn_cls3_buf[sy] = static_cast<uint8_t>(yn3);
        }
        yn_lut[sy] = static_cast<uint8_t>(yn);
    }
    const uint8_t* const yn_cls3_lut = (Pack == FacePack::PixelArcade) ? yn_cls3_buf : kIdLut;

    const int scan_scroll = static_cast<int>(now_s * 12.0) & 3;
    const float fox_slit_hw = 0.135f + 0.055f * std::sin(static_cast<float>(now_s * (2.0 * kPi / 3.2)));
    const int led_pitch = (eye.h < 32) ? 6 : 8;
    const int led_dot   = (eye.h < 32) ? 4 : 6;
    const int led_ox    = (static_cast<int>(eye.cx) & ~1);
    const int led_oy    = (static_cast<int>(eye.cy) & ~1);
    const int sweep_y   = (Pack == FacePack::PixelArcade && pack_dt >= 0.0 && pack_dt < 0.55)
        ? (safe_y0 + static_cast<int>(pack_dt * 440.0))
        : frame_h + 10;

    const float* sdf_lut = nullptr;
    if constexpr (Pack == FacePack::CyberVisor)  sdf_lut = sdf_chamfer_;
    if constexpr (Pack == FacePack::KawaiiStar)  sdf_lut = sdf_kawaii_;
    if constexpr (Pack == FacePack::NeonFox)     sdf_lut = sdf_cat_;
    if constexpr (Pack == FacePack::SuperKitty)  sdf_lut = sdf_super_kitty_;
    if constexpr (Pack == FacePack::SpiderHero)  sdf_lut = sdf_spider_;
    const bool use_sdf = (sdf_lut != nullptr) && (morph > 0.01f);
    [[maybe_unused]] const float m_cut = (Pack == FacePack::SpiderHero) ? smoothstep(0.12f, 0.45f, morph) : morph;
    [[maybe_unused]] const float sdf_alpha_scale = 0.45f * min_dim;
    [[maybe_unused]] const float dpx_scale = -0.5f * min_dim;
    [[maybe_unused]] const bool has_morph_25 = (morph > 0.25f);
    [[maybe_unused]] const bool has_morph_20 = (morph > 0.2f);
    [[maybe_unused]] const float rim_w   = (eye.h >= 44) ? 5.2f : 3.2f;
    [[maybe_unused]] const float frame_w = (eye.h >= 44) ? 12.2f : 7.4f;
    [[maybe_unused]] const int dst_lens_min = (eye.h >= 44) ? 7 : 4;
    [[maybe_unused]] const int sp_white_hi = clamp_i(static_cast<int>(235.0f * global_gain), 16, 235);
    [[maybe_unused]] const int sp_white_lo = clamp_i(static_cast<int>(216.0f * global_gain), 16, 235);
    [[maybe_unused]] const int kitty_gleam = static_cast<int>(30.0f * morph);
    const float charge_thresh = 1.0f - clamp_f(eff.battery_pct / 100.0f, 0.1f, 1.0f);

    // Precompute per-x tables once per eye (stays tiny in L1 cache!)
    [[maybe_unused]] float u_tbl[kW];
    [[maybe_unused]] int16_t sdf_ix[kW];
    [[maybe_unused]] float sdf_tx[kW];
    [[maybe_unused]] float aux_u0[kW]; // SuperKitty pu^2 or NeonFox pu^2
    [[maybe_unused]] float aux_u1[kW]; // SuperKitty hu^2
    [[maybe_unused]] float aux_u2[kW]; // SuperKitty h2u^2
    [[maybe_unused]] uint8_t led_rx[kW];
    [[maybe_unused]] uint16_t led_a_mid[kW];
    [[maybe_unused]] uint16_t led_a_edge[kW];
    [[maybe_unused]] uint8_t led_core_x[kW];

    const float inv_fox_hw = 1.0f / fox_slit_hw;
    const float sk_inv_pu  = 1.0f / 0.45f;
    const float sk_inv_hu  = 1.0f / 0.27f;
    const float sk_inv_h2u = 1.0f / 0.13f;

    for (int x = bx0; x <= bx1; ++x) {
        float u = (static_cast<float>(x) - mid_x) * inv_hw;
        if (!is_right) u = -u;
        u_tbl[x] = u;
        if constexpr (Pack == FacePack::CyberVisor || Pack == FacePack::KawaiiStar ||
                      Pack == FacePack::NeonFox    || Pack == FacePack::SuperKitty ||
                      Pack == FacePack::SpiderHero) {
            if (use_sdf) {
                const float fx = clamp_f((u + 1.0f) * (0.5f * static_cast<float>(kSdfN)) - 0.5f,
                                         0.0f, static_cast<float>(kSdfN - 1.001f));
                const int ix = static_cast<int>(fx);
                sdf_ix[x] = static_cast<int16_t>(ix);
                sdf_tx[x] = fx - static_cast<float>(ix);
            }
        }
        if constexpr (Pack == FacePack::SuperKitty) {
            if (has_morph_25) {
                const float pu  = (u - gaze_u) * sk_inv_pu;
                const float hu  = (u - 0.8f * gaze_u + 0.24f) * sk_inv_hu;
                const float h2u = (u - 0.28f) * sk_inv_h2u;
                aux_u0[x] = pu * pu;
                aux_u1[x] = hu * hu;
                aux_u2[x] = h2u * h2u;
            }
        } else if constexpr (Pack == FacePack::NeonFox) {
            if (has_morph_25) {
                const float pu = (u - gaze_u) * inv_fox_hw;
                aux_u0[x] = pu * pu;
            }
        } else if constexpr (Pack == FacePack::PixelArcade) {
            int rx = (x - led_ox) % led_pitch;
            if (rx < 0) rx += led_pitch;
            led_rx[x] = static_cast<uint8_t>(rx);
            led_a_mid[x]  = (rx >= led_dot) ? 0U : 256U;
            led_a_edge[x] = (rx >= led_dot) ? 0U : ((rx == 0 || rx == led_dot - 1) ? 153U : 256U);
            led_core_x[x] = (led_dot >= 6 && rx >= 2 && rx <= 3) ? 1U : 0U;
        }
    }

    const int u_x0 = bx0 >> 1, u_x1 = bx1 >> 1;
    const int u_y0 = by0 >> 1, u_y1 = by1 >> 1;
    const bool uv_fit = ((u_x1 - u_x0 + 1) <= 100 && (u_y1 - u_y0 + 1) <= 110);

    // Compact 4-byte per-cell 1D UV accumulator (only 640 bytes in L1, 1 base ptr, zero memset@plt!)
    RowUvCell row_uv[kW / 2];
    uint8_t   cell_st[kW / 2]; // 0=skip, 1=own_norm, 2=own_cls3, 3=fringe_norm, 4=fringe_cls3
    float     sdf_row_buf[kSdfN];

    // Composed 1-hop per-band Y LUTs (rebuilt only when band changes -> <=16 times per eye!)
    uint8_t row_py0[256];
    [[maybe_unused]] uint8_t row_py1[256];
    [[maybe_unused]] uint8_t row_py0_cv[256];
    [[maybe_unused]] uint8_t row_py1_cv[256];
    int cached_b = -1;
    if (!recolor) {
        if constexpr (Pack == FacePack::CyberVisor) {
            for (int s = 18; s < 256; ++s) {
                const uint8_t dv = static_cast<uint8_t>(16 + (((s - 16) * 218) >> 8));
                row_py0_cv[s] = dv;
                row_py1_cv[s] = dv;
            }
        }
    }

    [[maybe_unused]] const int hx_fast_beg = (bx0 + 1) >> 1; // first hx where 2*hx >= bx0
    [[maybe_unused]] const int hx_fast_end = ((bx1 - 1) >> 1); // last hx where 2*hx + 1 <= bx1
    const uint8_t* const orig_y_base = orig_y_.data();
    uint8_t* const work_y_base = work_y_.data();
    uint8_t* const work_u_base = work_u_.data();
    uint8_t* const work_v_base = work_v_.data();
    const uint8_t* const lbl_base = mask_lbl_.data();
    const uint8_t* const cls_base = mask_cls_.data();
    const uint8_t* const dst_base = dist_map_.data();

    for (int hy = u_y0; hy <= u_y1; ++hy) {
        const int y0 = std::max(by0, hy * 2);
        const int y1 = std::min(by1, hy * 2 + 1);
        const int n_rows = y1 - y0 + 1;

        const uint8_t* lbl_row = lbl_base + static_cast<size_t>(hy) * hw;
        const uint8_t* lbl_up  = (hy > safe_hy0) ? (lbl_row - hw) : nullptr;
        const uint8_t* lbl_dn  = (hy + 1 < hh)   ? (lbl_row + hw) : nullptr;
        const uint8_t* cls_row = cls_base + static_cast<size_t>(hy) * hw;
        [[maybe_unused]] const uint8_t* dst_row = dst_base + static_cast<size_t>(hy) * hw;
        const uint8_t* oy_r0   = orig_y_base + static_cast<size_t>(y0) * kW;
        const uint8_t* oy_r1   = (n_rows == 2) ? (oy_r0 + kW) : oy_r0;

        // Classify each half-res cell in [u_x0..u_x1] once for both full-res rows y0, y1
        bool any_active = false;
        if (eye.label != 0) {
            const uint8_t elbl = eye.label;
            for (int hx = u_x0; hx <= u_x1; ++hx) {
                const uint8_t cls = cls_row[hx];
                if (cls == 4) { cell_st[hx] = 0; continue; }
                if (lbl_row[hx] == elbl) {
                    cell_st[hx] = (cls == 3) ? 2 : 1;
                    any_active = true;
                } else if ((hx > 0 && lbl_row[hx - 1] == elbl) ||
                           (hx + 1 < hw && lbl_row[hx + 1] == elbl) ||
                           (lbl_up && lbl_up[hx] == elbl) ||
                           (lbl_dn && lbl_dn[hx] == elbl)) {
                    const int cx0 = std::max(bx0, hx * 2);
                    const int cx1 = std::min(bx1, hx * 2 + 1);
                    const bool gt20 = (oy_r0[cx0] > 20 || oy_r0[cx1] > 20 ||
                                       (n_rows == 2 && (oy_r1[cx0] > 20 || oy_r1[cx1] > 20)));
                    if (gt20) {
                        cell_st[hx] = (cls == 3) ? 4 : 3;
                        any_active = true;
                    } else {
                        cell_st[hx] = 0;
                    }
                } else {
                    cell_st[hx] = 0;
                }
            }
        } else {
            for (int hx = u_x0; hx <= u_x1; ++hx) {
                const uint8_t cls = cls_row[hx];
                if (cls == 0 || cls == 2 || cls == 4) {
                    cell_st[hx] = 0;
                } else {
                    cell_st[hx] = (cls == 3) ? 2 : 1;
                    any_active = true;
                }
            }
        }
        if (!any_active) continue;

        if (uv_fit) {
            for (int hx = u_x0; hx <= u_x1; ++hx) {
                row_uv[hx] = {0, 0, 0};
            }
        }

        for (int r = 0; r < n_rows; ++r) {
            const int y = y0 + r;
            const float v = (static_cast<float>(y) - mid_y) * inv_hh;
            const float vn = clamp_f(0.5f * (v + 1.0f), 0.0f, 1.0f);
            const int b = (Pack == FacePack::KawaiiStar || Pack == FacePack::SuperKitty)
                ? clamp_i(static_cast<int>((1.0f - vn) * (kBands - 1)), 0, kBands - 1)
                : clamp_i(static_cast<int>(vn * (kBands - 1)), 0, kBands - 1);
            const uint8_t b_u8 = static_cast<uint8_t>(b);
            const uint8_t* const py_lut = pal_y_[b];

            if (recolor && b != cached_b) {
                cached_b = b;
                for (int s = 18; s < 256; ++s) {
                    const uint8_t p0 = py_lut[yn_lut[s]];
                    row_py0[s] = p0;
                    if constexpr (Pack == FacePack::PixelArcade) {
                        row_py1[s] = py_lut[yn_cls3_buf[s]];
                    } else if constexpr (Pack == FacePack::CyberVisor) {
                        row_py0_cv[s] = static_cast<uint8_t>(16 + (((static_cast<int>(p0) - 16) * 218) >> 8));
                        row_py1_cv[s] = static_cast<uint8_t>(16 + (((static_cast<int>(py_lut[s]) - 16) * 218) >> 8));
                    }
                }
            }

            [[maybe_unused]] const uint8_t* const lut_y0 = recolor ? row_py0 : kIdLut;
            [[maybe_unused]] const uint8_t* const lut_y1 = (Pack == FacePack::PixelArcade)
                ? (recolor ? row_py1 : kIdLut)
                : (recolor ? py_lut : kIdLut);

            const uint8_t* const oy_r = orig_y_base + static_cast<size_t>(y) * kW;
            uint8_t* const wy_r = work_y_base + static_cast<size_t>(y) * kW;
            const bool scan_dk = en_scanlines && (((y + scan_scroll) & 3) == 0);
            const bool do_wave = charge_wave && (vn > charge_thresh);
            const float w_mul = do_wave ? (1.0f + 0.08f * std::sin(static_cast<float>(now_s * 4.0 - y * 0.12))) : 1.0f;

            if constexpr (Pack == FacePack::CyberVisor || Pack == FacePack::KawaiiStar ||
                          Pack == FacePack::NeonFox    || Pack == FacePack::SuperKitty ||
                          Pack == FacePack::SpiderHero) {
                if (use_sdf) {
                    const float fy = clamp_f((v + 1.0f) * (0.5f * static_cast<float>(kSdfN)) - 0.5f,
                                             0.0f, static_cast<float>(kSdfN - 1.001f));
                    const int iy = static_cast<int>(fy);
                    const float ty = fy - static_cast<float>(iy);
                    const float omt = 1.0f - ty;
                    const float* sr0 = sdf_lut + iy * kSdfN;
                    const float* sr1 = sdf_lut + (iy + 1) * kSdfN;
#if defined(__aarch64__)
                    const float32x4_t v_omt = vdupq_n_f32(omt);
                    const float32x4_t v_ty  = vdupq_n_f32(ty);
                    for (int k = 0; k < kSdfN; k += 4) {
                        const float32x4_t a = vld1q_f32(sr0 + k);
                        const float32x4_t b4 = vld1q_f32(sr1 + k);
                        vst1q_f32(sdf_row_buf + k, vmlaq_f32(vmulq_f32(a, v_omt), b4, v_ty));
                    }
#else
                    for (int k = 0; k < kSdfN; ++k) {
                        sdf_row_buf[k] = sr0[k] * omt + sr1[k] * ty;
                    }
#endif
                }
            }

            [[maybe_unused]] float sk_pv2 = 0.0f, sk_hv2 = 0.0f, sk_h2v2 = 0.0f;
            [[maybe_unused]] float nf_pv2 = 0.0f;
            [[maybe_unused]] int led_ry_v = 0;
            if constexpr (Pack == FacePack::SuperKitty) {
                if (has_morph_25) {
                    const float pv  = (v - 0.03f - gaze_v) / 0.48f;
                    const float hv  = (v - 0.8f * gaze_v + 0.30f) / 0.25f;
                    const float h2v = (v - 0.28f) / 0.13f;
                    sk_pv2  = pv * pv;
                    sk_hv2  = hv * hv;
                    sk_h2v2 = h2v * h2v;
                }
            } else if constexpr (Pack == FacePack::NeonFox) {
                if (has_morph_25) {
                    const float pv = (v - 0.02f - 0.4f * gaze_v) / 0.76f;
                    nf_pv2 = pv * pv;
                }
            } else if constexpr (Pack == FacePack::PixelArcade) {
                led_ry_v = (y - led_oy) % led_pitch;
                if (led_ry_v < 0) led_ry_v += led_pitch;
            }

            // Scalar single-pixel helper (used for boundary/fringe/tail pixels)
            auto do_scalar_px = [&](int x, int hx, const uint8_t* cur_yn_lut, int min_sy) {
                const int sy = oy_r[x];
                if (sy <= min_sy) return;

                float alpha = 1.0f;
                float sdf_d = -1.0f;
                if constexpr (Pack == FacePack::CyberVisor || Pack == FacePack::KawaiiStar ||
                              Pack == FacePack::NeonFox    || Pack == FacePack::SuperKitty ||
                              Pack == FacePack::SpiderHero) {
                    if (use_sdf) {
                        const int ix = sdf_ix[x];
                        const float tx = sdf_tx[x];
                        sdf_d = sdf_row_buf[ix] * (1.0f - tx) + sdf_row_buf[ix + 1] * tx;
                        const float a_shape = clamp_f(0.5f - sdf_d * sdf_alpha_scale, 0.0f, 1.0f);
                        alpha = 1.0f - m_cut * (1.0f - a_shape);
                    }
                }

                const int yn = cur_yn_lut[sy];
                int out_y = recolor ? static_cast<int>(py_lut[yn]) : sy;
                int eff_uv_y = yn;

                if constexpr (Pack == FacePack::PixelArcade) {
                    if (y > sweep_y) {
                        alpha = 0.0f;
                    } else {
                        const int rx = led_rx[x];
                        if (rx >= led_dot || led_ry_v >= led_dot) {
                            alpha = 0.0f;
                        } else {
                            if ((rx == 0 || rx == led_dot - 1) && (led_ry_v == 0 || led_ry_v == led_dot - 1)) {
                                alpha *= 0.60f;
                            }
                            if (led_dot >= 6 && rx >= 2 && rx <= 3 && led_ry_v >= 2 && led_ry_v <= 3 && sy > 150) {
                                if (core_y > out_y) out_y = core_y;
                                eff_uv_y = 235;
                            }
                        }
                    }
                } else if constexpr (Pack == FacePack::NeonFox) {
                    if (has_morph_25) {
                        const float pd = aux_u0[x] + nf_pv2;
                        if (pd < 1.0f) {
                            alpha *= (1.0f - morph * clamp_f((1.0f - pd) * 2.4f, 0.0f, 0.94f));
                        } else if (pd < 1.38f) {
                            if (core_y > out_y) out_y = core_y;
                            eff_uv_y = 235;
                        }
                    }
                } else if constexpr (Pack == FacePack::SuperKitty) {
                    if (has_morph_25) {
                        const float pd  = aux_u0[x] + sk_pv2;
                        const float hd  = aux_u1[x] + sk_hv2;
                        const float h2d = aux_u2[x] + sk_h2v2;
                        if (hd < 1.0f || h2d < 1.0f) {
                            out_y = 235;
                            eff_uv_y = 250;
                        } else if (pd < 1.0f) {
                            const float kdim = 1.0f - morph * clamp_f((1.0f - pd) * 1.65f, 0.0f, 0.72f);
                            out_y = 16 + static_cast<int>((out_y - 16) * kdim);
                            eff_uv_y = 122;
                        } else if (pd < 1.75f && v > 0.12f) {
                            out_y = std::min(235, out_y + kitty_gleam);
                        }
                        if (use_sdf && sdf_d > -0.09f && sdf_d <= 0.0f && v < 0.02f && alpha > 0.45f) {
                            if (core_y > out_y) out_y = core_y;
                        }
                    }
                } else if constexpr (Pack == FacePack::SpiderHero) {
                    if (alpha > 0.05f) {
                        const float dst_px = static_cast<float>(dst_row[hx]) * 2.0f;
                        const float d_px = (use_sdf && has_morph_20)
                            ? std::min(sdf_d * dpx_scale, dst_px)
                            : dst_px;
                        if (d_px < rim_w) {
                            out_y = recolor ? static_cast<int>(py_lut[172]) : std::min(220, sy + 16);
                            eff_uv_y = 172;
                        } else if (d_px < frame_w) {
                            const float edge_a = std::min(clamp_f(rim_w + 1.2f - d_px, 0.0f, 1.0f),
                                                          clamp_f(d_px - (frame_w - 1.2f), 0.0f, 1.0f));
                            alpha *= edge_a;
                            out_y = 18;
                        } else {
                            const float uv_diff = u_tbl[x] - v;
                            out_y = (uv_diff > -0.12f && uv_diff < 0.38f) ? sp_white_hi : sp_white_lo;
                            eff_uv_y = 250;
                        }
                    }
                } else if constexpr (Pack == FacePack::CyberVisor) {
                    const float dst_px = static_cast<float>(dst_row[hx]) * 2.0f;
                    const float d_px = (use_sdf && has_morph_20)
                        ? std::min(sdf_d * dpx_scale, dst_px)
                        : dst_px;
                    if (d_px >= 4.0f && d_px <= 7.2f && alpha > 0.5f) {
                        out_y = core_y;
                    } else {
                        out_y = 16 + ((out_y - 16) * 218) / 256;
                    }
                }

                if (scan_dk) {
                    out_y = 16 + ((out_y - 16) * 162) / 256;
                }
                if (do_wave) {
                    out_y = clamp_i(static_cast<int>(out_y * w_mul), 16, 235);
                }

                const int a256 = clamp_i(static_cast<int>(alpha * 256.0f), 0, 256);
                wy_r[x] = static_cast<uint8_t>(16 + (((out_y - 16) * a256) >> 8));

                if (uv_fit) {
                    RowUvCell& c = row_uv[hx];
                    c.a += static_cast<uint16_t>(a256);
                    if (eff_uv_y > static_cast<int>(c.ymax)) c.ymax = static_cast<uint8_t>(eff_uv_y);
                    c.cnt_band = static_cast<uint8_t>(((c.cnt_band & 0xF0U) + 0x10U) | b_u8);
                }
            };

            auto do_fallback_pair = [&](int hx) {
                for (int c = 0; c < 2; ++c) {
                    const int chx = hx + c;
                    const uint8_t st = cell_st[chx];
                    if (st == 0) continue;
                    const uint8_t* lut = (st == 2 || st == 4) ? yn_cls3_lut : yn_lut;
                    const int msy = (st >= 3) ? 20 : 17;
                    do_scalar_px(chx * 2,     chx, lut, msy);
                    do_scalar_px(chx * 2 + 1, chx, lut, msy);
                }
            };

            // Dispatches to standalone __restrict__ noinline pure-LUT kernel (zero [&] register spill!)
            [[maybe_unused]] auto run_pure_lut_span = [&](int h_beg, int h_end,
                                                          const uint8_t* ly0, const uint8_t* ly1) {
                if (h_beg + 1 > h_end) return;
                if (!scan_dk && !do_wave && uv_fit) {
                    run_pure_lut_span_fast(h_beg, h_end, cell_st, oy_r, wy_r, row_uv,
                                           ly0, ly1, yn_lut, yn_cls3_lut, b_u8, do_fallback_pair);
                } else {
                    run_pure_lut_span_slow(h_beg, h_end, cell_st, oy_r, wy_r, row_uv,
                                           ly0, ly1, yn_lut, yn_cls3_lut, b_u8,
                                           scan_dk, do_wave, w_mul, uv_fit, do_fallback_pair);
                }
            };

#if defined(__aarch64__)
            int hx = u_x0;
            // Leading edge cell if bx0 is odd
            if (hx < hx_fast_beg && hx <= u_x1) {
                const uint8_t st = cell_st[hx];
                if (st != 0) {
                    const uint8_t* lut = (st == 2 || st == 4) ? yn_cls3_lut : yn_lut;
                    const int msy = (st >= 3) ? 20 : 17;
                    for (int x = std::max(bx0, hx * 2); x <= std::min(bx1, hx * 2 + 1); ++x) {
                        do_scalar_px(x, hx, lut, msy);
                    }
                }
                ++hx;
            }

            const int fast_pairs_end = (hx_fast_beg <= hx_fast_end)
                ? (hx_fast_beg + (((hx_fast_end - hx_fast_beg + 1) & ~1) - 1))
                : (hx_fast_beg - 1);

            if constexpr (Pack == FacePack::Classic) {
                if (hx_fast_beg <= fast_pairs_end) {
                    run_pure_lut_span(hx_fast_beg, fast_pairs_end, lut_y0, lut_y1);
                    hx = fast_pairs_end + 1;
                }
            } else if constexpr (Pack == FacePack::PixelArcade) {
                const uint16_t* const led_a_row = (led_ry_v == 0 || led_ry_v == led_dot - 1) ? led_a_edge : led_a_mid;
                const bool led_core_row = (led_dot >= 6 && led_ry_v >= 2 && led_ry_v <= 3);
                const bool row_black = (y > sweep_y || led_ry_v >= led_dot);
                for (; hx + 1 <= fast_pairs_end; hx += 2) {
                    const uint8_t st0 = cell_st[hx];
                    const uint8_t st1 = cell_st[hx + 1];
                    if ((st0 | st1) == 0) continue;

                    const int x = hx * 2;
                    if ((st0 == 1 || st0 == 2) && (st1 == 1 || st1 == 2)) {
                        const uint8_t s0 = oy_r[x + 0], s1 = oy_r[x + 1], s2 = oy_r[x + 2], s3 = oy_r[x + 3];
                        const uint8_t m0 = s0 < s1 ? s0 : s1;
                        const uint8_t m1 = s2 < s3 ? s2 : s3;
                        if ((m0 < m1 ? m0 : m1) > 17) {
                            if (row_black) {
                                static constexpr uint32_t kBlack4 = 0x10101010U;
                                std::memcpy(wy_r + x, &kBlack4, 4);
                                if (uv_fit) {
                                    const uint8_t s01 = s0 > s1 ? s0 : s1;
                                    const uint8_t s23 = s2 > s3 ? s2 : s3;
                                    const uint8_t ym0 = (st0 == 2) ? yn_cls3_lut[s01] : yn_lut[s01];
                                    const uint8_t ym1 = (st1 == 2) ? yn_cls3_lut[s23] : yn_lut[s23];
                                    RowUvCell& c0 = row_uv[hx];
                                    if (ym0 > c0.ymax) c0.ymax = ym0;
                                    c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                    RowUvCell& c1 = row_uv[hx + 1];
                                    if (ym1 > c1.ymax) c1.ymax = ym1;
                                    c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                }
                            } else {
                                const uint8_t* cly0 = (st0 == 2) ? lut_y1 : lut_y0;
                                const uint8_t* cly1 = (st1 == 2) ? lut_y1 : lut_y0;
                                const uint8_t* cyn0 = (st0 == 2) ? yn_cls3_lut : yn_lut;
                                const uint8_t* cyn1 = (st1 == 2) ? yn_cls3_lut : yn_lut;
                                auto led_px = [&](int px, uint8_t sv, const uint8_t* cly, const uint8_t* cyn,
                                                  uint16_t& a_acc, uint8_t& ym_acc) -> uint8_t {
                                    const int a256 = led_a_row[px];
                                    uint8_t uvy = cyn[sv];
                                    if (a256 == 0) {
                                        if (uvy > ym_acc) ym_acc = uvy;
                                        return 16;
                                    }
                                    int oy = static_cast<int>(cly[sv]);
                                    if (led_core_row && led_core_x[px] && sv > 150) {
                                        if (core_y > oy) oy = core_y;
                                        uvy = 235;
                                    }
                                    if (scan_dk) oy = 16 + (((oy - 16) * 162) >> 8);
                                    if (do_wave) oy = clamp_i(static_cast<int>(oy * w_mul), 16, 235);
                                    a_acc += static_cast<uint16_t>(a256);
                                    if (uvy > ym_acc) ym_acc = uvy;
                                    return (a256 == 256)
                                        ? static_cast<uint8_t>(oy)
                                        : static_cast<uint8_t>(16 + (((oy - 16) * a256) >> 8));
                                };
                                uint16_t as0 = 0, as1 = 0;
                                uint8_t ym0 = 0, ym1 = 0;
                                const uint8_t o0 = led_px(x + 0, s0, cly0, cyn0, as0, ym0);
                                const uint8_t o1 = led_px(x + 1, s1, cly0, cyn0, as0, ym0);
                                const uint8_t o2 = led_px(x + 2, s2, cly1, cyn1, as1, ym1);
                                const uint8_t o3 = led_px(x + 3, s3, cly1, cyn1, as1, ym1);
                                const uint32_t out4 = static_cast<uint32_t>(o0)
                                                    | (static_cast<uint32_t>(o1) << 8)
                                                    | (static_cast<uint32_t>(o2) << 16)
                                                    | (static_cast<uint32_t>(o3) << 24);
                                std::memcpy(wy_r + x, &out4, 4);
                                if (uv_fit) {
                                    RowUvCell& c0 = row_uv[hx];
                                    c0.a += as0;
                                    if (ym0 > c0.ymax) c0.ymax = ym0;
                                    c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                    RowUvCell& c1 = row_uv[hx + 1];
                                    c1.a += as1;
                                    if (ym1 > c1.ymax) c1.ymax = ym1;
                                    c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                }
                            }
                            continue;
                        }
                    }
                    do_fallback_pair(hx);
                }
            } else {
                // 5 SDF packs: compute exact guaranteed deep-interior span [hx_deep0 .. hx_deep1]
                // where alpha == 1.0f (and pack border checks are guaranteed inactive)!
                const float32x4_t v_0 = vdupq_n_f32(0.0f);
                const float32x4_t v_1 = vdupq_n_f32(1.0f);
                const float32x4_t v_half = vdupq_n_f32(0.5f);
                const float32x4_t v_256 = vdupq_n_f32(256.0f);
                const float32x4_t v_sdf_sc = vdupq_n_f32(sdf_alpha_scale);
                const float32x4_t v_mcut = vdupq_n_f32(m_cut);
                const int32x4_t vi_0 = vdupq_n_s32(0);
                const int32x4_t vi_16 = vdupq_n_s32(16);
                const int32x4_t vi_235 = vdupq_n_s32(235);
                const int32x4_t vi_256 = vdupq_n_s32(256);
                [[maybe_unused]] const int32x4_t vi_core_y = vdupq_n_s32(core_y);
                const float32x4_t v_wmul = vdupq_n_f32(w_mul);

                int hx_deep0 = fast_pairs_end + 1;
                int hx_deep1 = hx_fast_beg - 1;
                if (hx_fast_beg <= fast_pairs_end) {
                    if (!use_sdf) {
                        hx_deep0 = hx_fast_beg;
                        hx_deep1 = fast_pairs_end;
                    } else {
                        float deep_thresh = -0.5f / sdf_alpha_scale;
                        if constexpr (Pack == FacePack::SuperKitty) {
                            if (has_morph_25 && v < 0.02f && -0.09f < deep_thresh) deep_thresh = -0.09f;
                        } else if constexpr (Pack == FacePack::CyberVisor) {
                            if (has_morph_20) {
                                const float t_cv = -7.2f / (0.5f * min_dim);
                                if (t_cv < deep_thresh) deep_thresh = t_cv;
                            }
                        } else if constexpr (Pack == FacePack::SpiderHero) {
                            if (has_morph_20) {
                                const float t_sp = -frame_w / (0.5f * min_dim);
                                if (t_sp < deep_thresh) deep_thresh = t_sp;
                            }
                        }
                        deep_thresh -= 1e-4f;

                        int k_lo = 0;
                        while (k_lo < kSdfN && sdf_row_buf[k_lo] > deep_thresh) ++k_lo;
                        int k_hi = k_lo;
                        while (k_hi < kSdfN && sdf_row_buf[k_hi] <= deep_thresh) ++k_hi;
                        --k_hi;
                        if (k_hi - k_lo >= 2) {
                            const float u_lo = (static_cast<float>(k_lo) + 0.5f) * (2.0f / static_cast<float>(kSdfN)) - 1.0f;
                            const float u_hi = (static_cast<float>(k_hi - 1) + 0.5f) * (2.0f / static_cast<float>(kSdfN)) - 1.0f;
                            const int xl = is_right ? static_cast<int>(std::ceil(mid_x + u_lo * half_w))
                                                    : static_cast<int>(std::ceil(mid_x - u_hi * half_w));
                            const int xr = is_right ? static_cast<int>(std::floor(mid_x + u_hi * half_w))
                                                    : static_cast<int>(std::floor(mid_x - u_lo * half_w));
                            int d0 = std::max(hx_fast_beg, (xl + 1) >> 1);
                            int d1 = std::min(fast_pairs_end, (xr - 1) >> 1);
                            auto x_is_deep = [&](int xx) -> bool {
                                const int ix = sdf_ix[xx];
                                return ix >= k_lo && ix + 1 <= k_hi;
                            };
                            while (d0 <= d1 && (!x_is_deep(d0 * 2) || !x_is_deep(d0 * 2 + 1))) ++d0;
                            while (d1 >= d0 && (!x_is_deep(d1 * 2) || !x_is_deep(d1 * 2 + 1))) --d1;
                            if ((d0 - hx_fast_beg) & 1) ++d0;
                            if (d1 >= d0 && ((d1 - d0 + 1) & 1)) --d1;
                            if (d0 <= d1) {
                                hx_deep0 = d0;
                                hx_deep1 = d1;
                            }
                        }
                    }
                }

                // Full SDF+Pack 4-wide NEON span helper (loop INSIDE function -> 1 call per border, zero per-pair call overhead!)
                auto run_sdf_border_span = [&](int sp_beg, int sp_end) {
                    const uint8_t* const __restrict__ l_cell_st = cell_st;
                    const uint8_t* const __restrict__ l_oy_r    = oy_r;
                    uint8_t*       const __restrict__ l_wy_r    = wy_r;
                    RowUvCell*     const __restrict__ l_row_uv  = row_uv;
                    const uint8_t* const __restrict__ l_ly0     = lut_y0;
                    const uint8_t* const __restrict__ l_ly1     = lut_y1;
                    const uint8_t* const __restrict__ l_yn0     = yn_lut;
                    const uint8_t* const __restrict__ l_yn1     = yn_cls3_lut;
                    const float*   const __restrict__ l_sdf_row = sdf_row_buf;
                    const int16_t* const __restrict__ l_sdf_ix  = sdf_ix;
                    const float*   const __restrict__ l_sdf_tx  = sdf_tx;
                    [[maybe_unused]] const uint8_t* const __restrict__ l_dst = dst_row;
                    [[maybe_unused]] const float* const __restrict__ l_u0 = aux_u0;
                    [[maybe_unused]] const float* const __restrict__ l_u1 = aux_u1;
                    [[maybe_unused]] const float* const __restrict__ l_u2 = aux_u2;
                    [[maybe_unused]] const float* const __restrict__ l_ut = u_tbl;
                    const bool l_use_sdf = use_sdf;
                    const bool l_scan_dk = scan_dk;
                    const bool l_do_wave = do_wave;
                    const bool l_uv_fit  = uv_fit;
                    const uint8_t l_b_u8 = b_u8;

                    for (int cur_hx = sp_beg; cur_hx + 1 <= sp_end; cur_hx += 2) {
                        const uint8_t st0 = l_cell_st[cur_hx];
                        const uint8_t st1 = l_cell_st[cur_hx + 1];
                        if ((st0 | st1) == 0) continue;

                        const int x = cur_hx * 2;
                        if ((st0 == 1 || st0 == 2) && (st1 == 1 || st1 == 2)) {
                            const uint8_t s0 = l_oy_r[x + 0], s1 = l_oy_r[x + 1], s2 = l_oy_r[x + 2], s3 = l_oy_r[x + 3];
                            const uint8_t m0 = s0 < s1 ? s0 : s1;
                            const uint8_t m1 = s2 < s3 ? s2 : s3;
                            if ((m0 < m1 ? m0 : m1) > 17) {
                                float32x4_t v_alpha = v_1;
                                float32x4_t v_sdf   = vdupq_n_f32(-1.0f);
                                if (l_use_sdf) {
                                    const float32x2_t p0 = vld1_f32(l_sdf_row + l_sdf_ix[x + 0]);
                                    const float32x2_t p1 = vld1_f32(l_sdf_row + l_sdf_ix[x + 1]);
                                    const float32x2_t p2 = vld1_f32(l_sdf_row + l_sdf_ix[x + 2]);
                                    const float32x2_t p3 = vld1_f32(l_sdf_row + l_sdf_ix[x + 3]);
                                    const float32x4_t p01 = vcombine_f32(p0, p1);
                                    const float32x4_t p23 = vcombine_f32(p2, p3);
                                    const float32x4_t vd0 = vuzp1q_f32(p01, p23);
                                    const float32x4_t vd1 = vuzp2q_f32(p01, p23);
                                    const float32x4_t vtx = vld1q_f32(l_sdf_tx + x);
                                    v_sdf = vaddq_f32(vmulq_f32(vd0, vsubq_f32(v_1, vtx)), vmulq_f32(vd1, vtx));
                                    const float32x4_t v_ashape = vminq_f32(vmaxq_f32(vsubq_f32(v_half, vmulq_f32(v_sdf, v_sdf_sc)), v_0), v_1);
                                    v_alpha = vsubq_f32(v_1, vmulq_f32(v_mcut, vsubq_f32(v_1, v_ashape)));
                                }

                                const uint8_t* cly0 = (st0 == 2) ? l_ly1 : l_ly0;
                                const uint8_t* cly1 = (st1 == 2) ? l_ly1 : l_ly0;
                                const uint8_t* cyn0 = (st0 == 2) ? l_yn1 : l_yn0;
                                const uint8_t* cyn1 = (st1 == 2) ? l_yn1 : l_yn0;
                                const int32_t oy_a[4] = { cly0[s0], cly0[s1], cly1[s2], cly1[s3] };
                                int32x4_t v_oy = vld1q_s32(oy_a);
                                [[maybe_unused]] int32x4_t v_uv;
                                if constexpr (Pack == FacePack::NeonFox || Pack == FacePack::SuperKitty || Pack == FacePack::SpiderHero) {
                                    const int32_t uv_a[4] = { cyn0[s0], cyn0[s1], cyn1[s2], cyn1[s3] };
                                    v_uv = vld1q_s32(uv_a);
                                }

                                if constexpr (Pack == FacePack::NeonFox) {
                                    if (has_morph_25) {
                                        const float32x4_t v_pd = vaddq_f32(vld1q_f32(l_u0 + x), vdupq_n_f32(nf_pv2));
                                        const uint32x4_t m_lt1 = vcltq_f32(v_pd, v_1);
                                        const uint32x4_t m_rim = vbicq_u32(vcltq_f32(v_pd, vdupq_n_f32(1.38f)), m_lt1);
                                        const float32x4_t v_dim = vsubq_f32(v_1, vmulq_f32(vdupq_n_f32(morph),
                                            vminq_f32(vmaxq_f32(vmulq_f32(vsubq_f32(v_1, v_pd), vdupq_n_f32(2.4f)), v_0), vdupq_n_f32(0.94f))));
                                        v_alpha = vbslq_f32(m_lt1, vmulq_f32(v_alpha, v_dim), v_alpha);
                                        v_oy    = vbslq_s32(m_rim, vmaxq_s32(v_oy, vi_core_y), v_oy);
                                        v_uv    = vbslq_s32(m_rim, vi_235, v_uv);
                                    }
                                } else if constexpr (Pack == FacePack::SuperKitty) {
                                    if (has_morph_25) {
                                        const float32x4_t v_pd  = vaddq_f32(vld1q_f32(l_u0 + x), vdupq_n_f32(sk_pv2));
                                        const float32x4_t v_hd  = vaddq_f32(vld1q_f32(l_u1 + x), vdupq_n_f32(sk_hv2));
                                        const float32x4_t v_h2d = vaddq_f32(vld1q_f32(l_u2 + x), vdupq_n_f32(sk_h2v2));
                                        const uint32x4_t m_cat  = vorrq_u32(vcltq_f32(v_hd, v_1), vcltq_f32(v_h2d, v_1));
                                        const uint32x4_t m_pup  = vbicq_u32(vcltq_f32(v_pd, v_1), m_cat);
                                        const uint32x4_t m_glm  = (v > 0.12f)
                                            ? vbicq_u32(vbicq_u32(vcltq_f32(v_pd, vdupq_n_f32(1.75f)), m_cat), m_pup)
                                            : vdupq_n_u32(0);

                                        const float32x4_t v_kdim = vsubq_f32(v_1, vmulq_f32(vdupq_n_f32(morph),
                                            vminq_f32(vmaxq_f32(vmulq_f32(vsubq_f32(v_1, v_pd), vdupq_n_f32(1.65f)), v_0), vdupq_n_f32(0.72f))));
                                        const int32x4_t v_pup_y = vaddq_s32(vi_16,
                                            vcvtq_s32_f32(vmulq_f32(vcvtq_f32_s32(vsubq_s32(v_oy, vi_16)), v_kdim)));
                                        const int32x4_t v_glm_y = vminq_s32(vi_235, vaddq_s32(v_oy, vdupq_n_s32(kitty_gleam)));

                                        v_oy = vbslq_s32(m_glm, v_glm_y, v_oy);
                                        v_oy = vbslq_s32(m_pup, v_pup_y, v_oy);
                                        v_oy = vbslq_s32(m_cat, vi_235,  v_oy);
                                        v_uv = vbslq_s32(m_pup, vdupq_n_s32(122), v_uv);
                                        v_uv = vbslq_s32(m_cat, vdupq_n_s32(250), v_uv);

                                        if (l_use_sdf && v < 0.02f) {
                                            const uint32x4_t m_brow = vandq_u32(
                                                vandq_u32(vcgtq_f32(v_sdf, vdupq_n_f32(-0.09f)), vcleq_f32(v_sdf, v_0)),
                                                vcgtq_f32(v_alpha, vdupq_n_f32(0.45f)));
                                            v_oy = vbslq_s32(m_brow, vmaxq_s32(v_oy, vi_core_y), v_oy);
                                        }
                                    }
                                } else if constexpr (Pack == FacePack::CyberVisor) {
                                    const float d0 = static_cast<float>(l_dst[cur_hx]) * 2.0f;
                                    const float d1 = static_cast<float>(l_dst[cur_hx + 1]) * 2.0f;
                                    float32x4_t v_dpx = vcombine_f32(vdup_n_f32(d0), vdup_n_f32(d1));
                                    if (l_use_sdf && has_morph_20) {
                                        v_dpx = vminq_f32(vmulq_f32(v_sdf, vdupq_n_f32(dpx_scale)), v_dpx);
                                    }
                                    const uint32x4_t m_rim = vandq_u32(
                                        vandq_u32(vcgeq_f32(v_dpx, vdupq_n_f32(4.0f)), vcleq_f32(v_dpx, vdupq_n_f32(7.2f))),
                                        vcgtq_f32(v_alpha, v_half));
                                    const int32x4_t v_dim_y = vaddq_s32(vi_16,
                                        vshrq_n_s32(vmulq_s32(vsubq_s32(v_oy, vi_16), vdupq_n_s32(218)), 8));
                                    v_oy = vbslq_s32(m_rim, vi_core_y, v_dim_y);
                                } else if constexpr (Pack == FacePack::SpiderHero) {
                                    const uint32x4_t m_act = vcgtq_f32(v_alpha, vdupq_n_f32(0.05f));
                                    const float d0 = static_cast<float>(l_dst[cur_hx]) * 2.0f;
                                    const float d1 = static_cast<float>(l_dst[cur_hx + 1]) * 2.0f;
                                    float32x4_t v_dpx = vcombine_f32(vdup_n_f32(d0), vdup_n_f32(d1));
                                    if (l_use_sdf && has_morph_20) {
                                        v_dpx = vminq_f32(vmulq_f32(v_sdf, vdupq_n_f32(dpx_scale)), v_dpx);
                                    }
                                    const uint32x4_t m_rim = vandq_u32(m_act, vcltq_f32(v_dpx, vdupq_n_f32(rim_w)));
                                    const uint32x4_t m_frm = vandq_u32(vbicq_u32(m_act, m_rim), vcltq_f32(v_dpx, vdupq_n_f32(frame_w)));
                                    const uint32x4_t m_len = vbicq_u32(vbicq_u32(m_act, m_rim), m_frm);

                                    const int32x4_t v_rim_y = recolor
                                        ? vdupq_n_s32(static_cast<int>(py_lut[172]))
                                        : vminq_s32(vdupq_n_s32(220), vaddq_s32(v_oy, vi_16));
                                    const float32x4_t e1 = vminq_f32(vmaxq_f32(vsubq_f32(vdupq_n_f32(rim_w + 1.2f), v_dpx), v_0), v_1);
                                    const float32x4_t e2 = vminq_f32(vmaxq_f32(vsubq_f32(v_dpx, vdupq_n_f32(frame_w - 1.2f)), v_0), v_1);
                                    const float32x4_t v_ea = vminq_f32(e1, e2);

                                    const float32x4_t v_uvd = vsubq_f32(vld1q_f32(l_ut + x), vdupq_n_f32(v));
                                    const uint32x4_t m_shn = vandq_u32(vcgtq_f32(v_uvd, vdupq_n_f32(-0.12f)), vcltq_f32(v_uvd, vdupq_n_f32(0.38f)));
                                    const int32x4_t v_len_y = vbslq_s32(m_shn, vdupq_n_s32(sp_white_hi), vdupq_n_s32(sp_white_lo));

                                    v_alpha = vbslq_f32(m_frm, vmulq_f32(v_alpha, v_ea), v_alpha);
                                    v_oy = vbslq_s32(m_rim, v_rim_y, v_oy);
                                    v_oy = vbslq_s32(m_frm, vdupq_n_s32(18), v_oy);
                                    v_oy = vbslq_s32(m_len, v_len_y, v_oy);
                                    v_uv = vbslq_s32(m_rim, vdupq_n_s32(172), v_uv);
                                    v_uv = vbslq_s32(m_len, vdupq_n_s32(250), v_uv);
                                }

                                if (l_scan_dk) {
                                    v_oy = vaddq_s32(vi_16, vshrq_n_s32(vmulq_s32(vsubq_s32(v_oy, vi_16), vdupq_n_s32(162)), 8));
                                }
                                if (l_do_wave) {
                                    v_oy = vminq_s32(vmaxq_s32(vcvtq_s32_f32(vmulq_f32(vcvtq_f32_s32(v_oy), v_wmul)), vi_16), vi_235);
                                }

                                const int32x4_t v_a256 = vminq_s32(vmaxq_s32(vcvtq_s32_f32(vmulq_f32(v_alpha, v_256)), vi_0), vi_256);
                                const int32x4_t v_wy   = vaddq_s32(vi_16, vshrq_n_s32(vmulq_s32(vsubq_s32(v_oy, vi_16), v_a256), 8));

                                const uint16x4_t w16 = vmovn_u32(vreinterpretq_u32_s32(v_wy));
                                const uint32_t wy4 = vget_lane_u32(vreinterpret_u32_u8(vmovn_u16(vcombine_u16(w16, w16))), 0);
                                std::memcpy(l_wy_r + x, &wy4, 4);

                                if (l_uv_fit) {
                                    const int32x4_t a_pair = vpaddq_s32(v_a256, v_a256);
                                    uint8_t ym0, ym1;
                                    if constexpr (Pack == FacePack::NeonFox || Pack == FacePack::SuperKitty || Pack == FacePack::SpiderHero) {
                                        const int32x4_t uv_pair = vpmaxq_s32(v_uv, v_uv);
                                        ym0 = static_cast<uint8_t>(vgetq_lane_s32(uv_pair, 0));
                                        ym1 = static_cast<uint8_t>(vgetq_lane_s32(uv_pair, 1));
                                    } else {
                                        ym0 = cyn0[s0 > s1 ? s0 : s1];
                                        ym1 = cyn1[s2 > s3 ? s2 : s3];
                                    }
                                    RowUvCell& c0 = l_row_uv[cur_hx];
                                    c0.a += static_cast<uint16_t>(vgetq_lane_s32(a_pair, 0));
                                    if (ym0 > c0.ymax) c0.ymax = ym0;
                                    c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | l_b_u8);
                                    RowUvCell& c1 = l_row_uv[cur_hx + 1];
                                    c1.a += static_cast<uint16_t>(vgetq_lane_s32(a_pair, 1));
                                    if (ym1 > c1.ymax) c1.ymax = ym1;
                                    c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | l_b_u8);
                                }
                                continue;
                            }
                        }
                        do_fallback_pair(cur_hx);
                    }
                };

                if (hx_fast_beg <= fast_pairs_end) {
                    if (hx_deep0 > hx_deep1) {
                        run_sdf_border_span(hx_fast_beg, fast_pairs_end);
                    } else {
                        // 1. Left SDF border
                        if (hx_fast_beg < hx_deep0) {
                            run_sdf_border_span(hx_fast_beg, hx_deep0 - 1);
                        }

                        // 2. Deep interior [hx_deep0 .. hx_deep1]: alpha==1.0f guaranteed, NO SDF!
                        if constexpr (Pack == FacePack::KawaiiStar) {
                            run_pure_lut_span(hx_deep0, hx_deep1, lut_y0, lut_y1);
                        } else if constexpr (Pack == FacePack::SuperKitty) {
                            if (!has_morph_25) {
                                run_pure_lut_span(hx_deep0, hx_deep1, lut_y0, lut_y1);
                            } else {
                                const bool row_hd  = (sk_hv2  < 1.0f);
                                const bool row_h2d = (sk_h2v2 < 1.0f);
                                const bool row_pup = (sk_pv2  < 1.0f);
                                const bool row_glm = (v > 0.12f) && (sk_pv2 < 1.75f);
                                if (!row_hd && !row_h2d && !row_pup && !row_glm) {
                                    run_pure_lut_span(hx_deep0, hx_deep1, lut_y0, lut_y1);
                                } else {
                                    // Compute exact x bounding box of active pupil/catchlight/gleam circles on this row
                                    float u_lo = 1e9f, u_hi = -1e9f;
                                    auto exp_u = [&](float uc, float r) {
                                        if (uc - r < u_lo) u_lo = uc - r;
                                        if (uc + r > u_hi) u_hi = uc + r;
                                    };
                                    if (row_hd)  exp_u(0.8f * gaze_u - 0.24f, 0.27f * std::sqrt(1.0f - sk_hv2) + 0.02f);
                                    if (row_h2d) exp_u(0.28f,                 0.13f * std::sqrt(1.0f - sk_h2v2) + 0.02f);
                                    if (row_glm)      exp_u(gaze_u, 0.45f * std::sqrt(1.75f - sk_pv2) + 0.02f);
                                    else if (row_pup) exp_u(gaze_u, 0.45f * std::sqrt(1.0f  - sk_pv2) + 0.02f);

                                    const int xl = is_right ? static_cast<int>(std::floor(mid_x + u_lo * half_w))
                                                            : static_cast<int>(std::floor(mid_x - u_hi * half_w));
                                    const int xr = is_right ? static_cast<int>(std::ceil(mid_x + u_hi * half_w))
                                                            : static_cast<int>(std::ceil(mid_x - u_lo * half_w));
                                    int fx0 = std::max(hx_deep0, (xl >> 1) - 1);
                                    int fx1 = std::min(hx_deep1, (xr >> 1) + 1);
                                    if (fx0 > fx1) {
                                        run_pure_lut_span(hx_deep0, hx_deep1, lut_y0, lut_y1);
                                    } else {
                                        if ((fx0 - hx_deep0) & 1) --fx0;
                                        if (fx0 < hx_deep0) fx0 = hx_deep0;
                                        if (((fx1 - fx0 + 1) & 1)) ++fx1;
                                        if (fx1 > hx_deep1) fx1 = hx_deep1;

                                        if (fx0 > hx_deep0) {
                                            run_pure_lut_span(hx_deep0, fx0 - 1, lut_y0, lut_y1);
                                        }
                                        // Deep-interior SuperKitty NEON (NO SDF, NO v_alpha, NO v_a256, NO vpaddq!)
                                        const float32x4_t v_sk_pv2  = vdupq_n_f32(sk_pv2);
                                        const float32x4_t v_sk_hv2  = vdupq_n_f32(sk_hv2);
                                        const float32x4_t v_sk_h2v2 = vdupq_n_f32(sk_h2v2);
                                        const float32x4_t v_morph   = vdupq_n_f32(morph);
                                        const float32x4_t v_165     = vdupq_n_f32(1.65f);
                                        const float32x4_t v_072     = vdupq_n_f32(0.72f);
                                        const float32x4_t v_175     = vdupq_n_f32(1.75f);
                                        const int32x4_t   vi_gleam  = vdupq_n_s32(kitty_gleam);
                                        const int32x4_t   vi_122    = vdupq_n_s32(122);
                                        const int32x4_t   vi_250    = vdupq_n_s32(250);
                                        const bool need_uv_mod = row_hd || row_h2d || row_pup;

                                        for (int cur_hx = fx0; cur_hx + 1 <= fx1; cur_hx += 2) {
                                            const uint8_t st0 = cell_st[cur_hx];
                                            const uint8_t st1 = cell_st[cur_hx + 1];
                                            if ((st0 | st1) == 0) continue;
                                            const int x = cur_hx * 2;
                                            if ((st0 == 1 || st0 == 2) && (st1 == 1 || st1 == 2)) {
                                                const uint8_t s0 = oy_r[x + 0], s1 = oy_r[x + 1], s2 = oy_r[x + 2], s3 = oy_r[x + 3];
                                                const uint8_t m0 = s0 < s1 ? s0 : s1;
                                                const uint8_t m1 = s2 < s3 ? s2 : s3;
                                                if ((m0 < m1 ? m0 : m1) > 17) {
                                                    const uint8_t* cly0 = (st0 == 2) ? lut_y1 : lut_y0;
                                                    const uint8_t* cly1 = (st1 == 2) ? lut_y1 : lut_y0;
                                                    const uint8_t* cyn0 = (st0 == 2) ? yn_cls3_lut : yn_lut;
                                                    const uint8_t* cyn1 = (st1 == 2) ? yn_cls3_lut : yn_lut;
                                                    const int32_t oy_a[4] = { cly0[s0], cly0[s1], cly1[s2], cly1[s3] };
                                                    int32x4_t v_oy = vld1q_s32(oy_a);

                                                    uint32x4_t m_cat = vdupq_n_u32(0);
                                                    if (row_hd)  m_cat = vcltq_f32(vaddq_f32(vld1q_f32(aux_u1 + x), v_sk_hv2), v_1);
                                                    if (row_h2d) m_cat = vorrq_u32(m_cat, vcltq_f32(vaddq_f32(vld1q_f32(aux_u2 + x), v_sk_h2v2), v_1));

                                                    uint32x4_t m_pup = vdupq_n_u32(0);
                                                    if (row_pup || row_glm) {
                                                        const float32x4_t v_pd = vaddq_f32(vld1q_f32(aux_u0 + x), v_sk_pv2);
                                                        if (row_pup) {
                                                            m_pup = vbicq_u32(vcltq_f32(v_pd, v_1), m_cat);
                                                        }
                                                        if (row_glm) {
                                                            const uint32x4_t m_glm = vbicq_u32(vbicq_u32(vcltq_f32(v_pd, v_175), m_cat), m_pup);
                                                            v_oy = vbslq_s32(m_glm, vminq_s32(vi_235, vaddq_s32(v_oy, vi_gleam)), v_oy);
                                                        }
                                                        if (row_pup) {
                                                            const float32x4_t v_kdim = vsubq_f32(v_1, vmulq_f32(v_morph,
                                                                vminq_f32(vmaxq_f32(vmulq_f32(vsubq_f32(v_1, v_pd), v_165), v_0), v_072)));
                                                            const int32x4_t v_pup_y = vaddq_s32(vi_16,
                                                                vcvtq_s32_f32(vmulq_f32(vcvtq_f32_s32(vsubq_s32(v_oy, vi_16)), v_kdim)));
                                                            v_oy = vbslq_s32(m_pup, v_pup_y, v_oy);
                                                        }
                                                    }
                                                    if (row_hd || row_h2d) {
                                                        v_oy = vbslq_s32(m_cat, vi_235, v_oy);
                                                    }

                                                    if (scan_dk) {
                                                        v_oy = vaddq_s32(vi_16, vshrq_n_s32(vmulq_s32(vsubq_s32(v_oy, vi_16), vdupq_n_s32(162)), 8));
                                                    }
                                                    if (do_wave) {
                                                        v_oy = vminq_s32(vmaxq_s32(vcvtq_s32_f32(vmulq_f32(vcvtq_f32_s32(v_oy), v_wmul)), vi_16), vi_235);
                                                    }

                                                    const uint16x4_t w16 = vmovn_u32(vreinterpretq_u32_s32(v_oy));
                                                    const uint32_t wy4 = vget_lane_u32(vreinterpret_u32_u8(vmovn_u16(vcombine_u16(w16, w16))), 0);
                                                    std::memcpy(wy_r + x, &wy4, 4);

                                                    if (uv_fit) {
                                                        uint8_t ym0, ym1;
                                                        if (need_uv_mod) {
                                                            const int32_t uv_a[4] = { cyn0[s0], cyn0[s1], cyn1[s2], cyn1[s3] };
                                                            int32x4_t v_uv = vld1q_s32(uv_a);
                                                            if (row_pup)            v_uv = vbslq_s32(m_pup, vi_122, v_uv);
                                                            if (row_hd || row_h2d)  v_uv = vbslq_s32(m_cat, vi_250, v_uv);
                                                            const int32x4_t uv_pair = vpmaxq_s32(v_uv, v_uv);
                                                            ym0 = static_cast<uint8_t>(vgetq_lane_s32(uv_pair, 0));
                                                            ym1 = static_cast<uint8_t>(vgetq_lane_s32(uv_pair, 1));
                                                        } else {
                                                            ym0 = cyn0[s0 > s1 ? s0 : s1];
                                                            ym1 = cyn1[s2 > s3 ? s2 : s3];
                                                        }
                                                        RowUvCell& c0 = row_uv[cur_hx];
                                                        c0.a += 512;
                                                        if (ym0 > c0.ymax) c0.ymax = ym0;
                                                        c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                                        RowUvCell& c1 = row_uv[cur_hx + 1];
                                                        c1.a += 512;
                                                        if (ym1 > c1.ymax) c1.ymax = ym1;
                                                        c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                                    }
                                                    continue;
                                                }
                                            }
                                            do_fallback_pair(cur_hx);
                                        }
                                        if (fx1 < hx_deep1) {
                                            run_pure_lut_span(fx1 + 1, hx_deep1, lut_y0, lut_y1);
                                        }
                                    }
                                }
                            }
                        } else if constexpr (Pack == FacePack::NeonFox) {
                            if (!has_morph_25 || nf_pv2 >= 1.38f) {
                                run_pure_lut_span(hx_deep0, hx_deep1, lut_y0, lut_y1);
                            } else {
                                const float r_u = fox_slit_hw * std::sqrt(1.38f - nf_pv2) + 0.02f;
                                const float u_lo = gaze_u - r_u;
                                const float u_hi = gaze_u + r_u;
                                const int xl = is_right ? static_cast<int>(std::floor(mid_x + u_lo * half_w))
                                                        : static_cast<int>(std::floor(mid_x - u_hi * half_w));
                                const int xr = is_right ? static_cast<int>(std::ceil(mid_x + u_hi * half_w))
                                                        : static_cast<int>(std::ceil(mid_x - u_lo * half_w));
                                int fx0 = std::max(hx_deep0, (xl >> 1) - 1);
                                int fx1 = std::min(hx_deep1, (xr >> 1) + 1);
                                if (fx0 > fx1) {
                                    run_pure_lut_span(hx_deep0, hx_deep1, lut_y0, lut_y1);
                                } else {
                                    if ((fx0 - hx_deep0) & 1) --fx0;
                                    if (fx0 < hx_deep0) fx0 = hx_deep0;
                                    if (((fx1 - fx0 + 1) & 1)) ++fx1;
                                    if (fx1 > hx_deep1) fx1 = hx_deep1;

                                    if (fx0 > hx_deep0) run_pure_lut_span(hx_deep0, fx0 - 1, lut_y0, lut_y1);
                                    const float32x4_t v_nf_pv2 = vdupq_n_f32(nf_pv2);
                                    const float32x4_t v_138    = vdupq_n_f32(1.38f);
                                    const float32x4_t v_24     = vdupq_n_f32(2.4f);
                                    const float32x4_t v_094    = vdupq_n_f32(0.94f);
                                    const float32x4_t v_morph  = vdupq_n_f32(morph);
                                    for (int cur_hx = fx0; cur_hx + 1 <= fx1; cur_hx += 2) {
                                        const uint8_t st0 = cell_st[cur_hx];
                                        const uint8_t st1 = cell_st[cur_hx + 1];
                                        if ((st0 | st1) == 0) continue;
                                        const int x = cur_hx * 2;
                                        if ((st0 == 1 || st0 == 2) && (st1 == 1 || st1 == 2)) {
                                            const uint8_t s0 = oy_r[x + 0], s1 = oy_r[x + 1], s2 = oy_r[x + 2], s3 = oy_r[x + 3];
                                            const uint8_t m0 = s0 < s1 ? s0 : s1;
                                            const uint8_t m1 = s2 < s3 ? s2 : s3;
                                            if ((m0 < m1 ? m0 : m1) > 17) {
                                                const uint8_t* cly0 = (st0 == 2) ? lut_y1 : lut_y0;
                                                const uint8_t* cly1 = (st1 == 2) ? lut_y1 : lut_y0;
                                                const uint8_t* cyn0 = (st0 == 2) ? yn_cls3_lut : yn_lut;
                                                const uint8_t* cyn1 = (st1 == 2) ? yn_cls3_lut : yn_lut;
                                                const int32_t oy_a[4] = { cly0[s0], cly0[s1], cly1[s2], cly1[s3] };
                                                const int32_t uv_a[4] = { cyn0[s0], cyn0[s1], cyn1[s2], cyn1[s3] };
                                                int32x4_t v_oy = vld1q_s32(oy_a);
                                                int32x4_t v_uv = vld1q_s32(uv_a);
                                                const float32x4_t v_pd = vaddq_f32(vld1q_f32(aux_u0 + x), v_nf_pv2);
                                                const uint32x4_t m_lt1 = vcltq_f32(v_pd, v_1);
                                                const uint32x4_t m_rim = vbicq_u32(vcltq_f32(v_pd, v_138), m_lt1);
                                                const float32x4_t v_dim = vsubq_f32(v_1, vmulq_f32(v_morph,
                                                    vminq_f32(vmaxq_f32(vmulq_f32(vsubq_f32(v_1, v_pd), v_24), v_0), v_094)));
                                                const float32x4_t v_alpha = vbslq_f32(m_lt1, v_dim, v_1);
                                                v_oy = vbslq_s32(m_rim, vmaxq_s32(v_oy, vi_core_y), v_oy);
                                                v_uv = vbslq_s32(m_rim, vi_235, v_uv);
                                                if (scan_dk) {
                                                    v_oy = vaddq_s32(vi_16, vshrq_n_s32(vmulq_s32(vsubq_s32(v_oy, vi_16), vdupq_n_s32(162)), 8));
                                                }
                                                if (do_wave) {
                                                    v_oy = vminq_s32(vmaxq_s32(vcvtq_s32_f32(vmulq_f32(vcvtq_f32_s32(v_oy), v_wmul)), vi_16), vi_235);
                                                }
                                                const int32x4_t v_a256 = vminq_s32(vmaxq_s32(vcvtq_s32_f32(vmulq_f32(v_alpha, v_256)), vi_0), vi_256);
                                                const int32x4_t v_wy   = vaddq_s32(vi_16, vshrq_n_s32(vmulq_s32(vsubq_s32(v_oy, vi_16), v_a256), 8));
                                                const uint16x4_t w16 = vmovn_u32(vreinterpretq_u32_s32(v_wy));
                                                const uint32_t wy4 = vget_lane_u32(vreinterpret_u32_u8(vmovn_u16(vcombine_u16(w16, w16))), 0);
                                                std::memcpy(wy_r + x, &wy4, 4);
                                                if (uv_fit) {
                                                    const int32x4_t a_pair  = vpaddq_s32(v_a256, v_a256);
                                                    const int32x4_t uv_pair = vpmaxq_s32(v_uv, v_uv);
                                                    const uint8_t ym0 = static_cast<uint8_t>(vgetq_lane_s32(uv_pair, 0));
                                                    const uint8_t ym1 = static_cast<uint8_t>(vgetq_lane_s32(uv_pair, 1));
                                                    RowUvCell& c0 = row_uv[cur_hx];
                                                    c0.a += static_cast<uint16_t>(vgetq_lane_s32(a_pair, 0));
                                                    if (ym0 > c0.ymax) c0.ymax = ym0;
                                                    c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                                    RowUvCell& c1 = row_uv[cur_hx + 1];
                                                    c1.a += static_cast<uint16_t>(vgetq_lane_s32(a_pair, 1));
                                                    if (ym1 > c1.ymax) c1.ymax = ym1;
                                                    c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                                }
                                                continue;
                                            }
                                        }
                                        do_fallback_pair(cur_hx);
                                    }
                                    if (fx1 < hx_deep1) run_pure_lut_span(fx1 + 1, hx_deep1, lut_y0, lut_y1);
                                }
                            }
                        } else if constexpr (Pack == FacePack::CyberVisor) {
                            int cur_hx = hx_deep0;
                            while (cur_hx + 1 <= hx_deep1) {
                                if (dst_row[cur_hx] >= 4 && dst_row[cur_hx + 1] >= 4) {
                                    const int run_beg = cur_hx;
                                    cur_hx += 2;
                                    while (cur_hx + 1 <= hx_deep1 && dst_row[cur_hx] >= 4 && dst_row[cur_hx + 1] >= 4) {
                                        cur_hx += 2;
                                    }
                                    run_pure_lut_span(run_beg, cur_hx - 1, row_py0_cv, row_py1_cv);
                                } else {
                                    const int run_beg = cur_hx;
                                    cur_hx += 2;
                                    while (cur_hx + 1 <= hx_deep1 && !(dst_row[cur_hx] >= 4 && dst_row[cur_hx + 1] >= 4)) {
                                        cur_hx += 2;
                                    }
                                    run_sdf_border_span(run_beg, cur_hx - 1);
                                }
                            }
                        } else if constexpr (Pack == FacePack::SpiderHero) {
                            int hi_v = sp_white_hi, lo_v = sp_white_lo;
                            if (scan_dk) {
                                hi_v = 16 + (((hi_v - 16) * 162) >> 8);
                                lo_v = 16 + (((lo_v - 16) * 162) >> 8);
                            }
                            if (do_wave) {
                                hi_v = clamp_i(static_cast<int>(hi_v * w_mul), 16, 235);
                                lo_v = clamp_i(static_cast<int>(lo_v * w_mul), 16, 235);
                            }
                            const uint8_t hi_u8 = static_cast<uint8_t>(hi_v);
                            const uint8_t lo_u8 = static_cast<uint8_t>(lo_v);
                            int cur_hx = hx_deep0;
                            while (cur_hx + 1 <= hx_deep1) {
                                if (dst_row[cur_hx] >= dst_lens_min && dst_row[cur_hx + 1] >= dst_lens_min) {
                                    const uint8_t st0 = cell_st[cur_hx];
                                    const uint8_t st1 = cell_st[cur_hx + 1];
                                    if ((st0 | st1) == 0) { cur_hx += 2; continue; }
                                    const int x = cur_hx * 2;
                                    if ((st0 == 1 || st0 == 2) && (st1 == 1 || st1 == 2)) {
                                        const uint8_t s0 = oy_r[x + 0], s1 = oy_r[x + 1], s2 = oy_r[x + 2], s3 = oy_r[x + 3];
                                        const uint8_t m0 = s0 < s1 ? s0 : s1;
                                        const uint8_t m1 = s2 < s3 ? s2 : s3;
                                        if ((m0 < m1 ? m0 : m1) > 17) {
                                            const float d0 = u_tbl[x + 0] - v;
                                            const float d1 = u_tbl[x + 1] - v;
                                            const float d2 = u_tbl[x + 2] - v;
                                            const float d3 = u_tbl[x + 3] - v;
                                            const uint8_t o0 = (d0 > -0.12f && d0 < 0.38f) ? hi_u8 : lo_u8;
                                            const uint8_t o1 = (d1 > -0.12f && d1 < 0.38f) ? hi_u8 : lo_u8;
                                            const uint8_t o2 = (d2 > -0.12f && d2 < 0.38f) ? hi_u8 : lo_u8;
                                            const uint8_t o3 = (d3 > -0.12f && d3 < 0.38f) ? hi_u8 : lo_u8;
                                            const uint32_t out4 = static_cast<uint32_t>(o0)
                                                                | (static_cast<uint32_t>(o1) << 8)
                                                                | (static_cast<uint32_t>(o2) << 16)
                                                                | (static_cast<uint32_t>(o3) << 24);
                                            std::memcpy(wy_r + x, &out4, 4);
                                            if (uv_fit) {
                                                RowUvCell& c0 = row_uv[cur_hx];
                                                c0.a += 512;
                                                c0.ymax = 250;
                                                c0.cnt_band = static_cast<uint8_t>(((c0.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                                RowUvCell& c1 = row_uv[cur_hx + 1];
                                                c1.a += 512;
                                                c1.ymax = 250;
                                                c1.cnt_band = static_cast<uint8_t>(((c1.cnt_band & 0xF0U) + 0x20U) | b_u8);
                                            }
                                            cur_hx += 2;
                                            continue;
                                        }
                                    }
                                    do_fallback_pair(cur_hx);
                                    cur_hx += 2;
                                } else {
                                    const int run_beg = cur_hx;
                                    cur_hx += 2;
                                    while (cur_hx + 1 <= hx_deep1 &&
                                           !(dst_row[cur_hx] >= dst_lens_min && dst_row[cur_hx + 1] >= dst_lens_min)) {
                                        cur_hx += 2;
                                    }
                                    run_sdf_border_span(run_beg, cur_hx - 1);
                                }
                            }
                        }

                        // 3. Right SDF border
                        if (hx_deep1 < fast_pairs_end) {
                            run_sdf_border_span(hx_deep1 + 1, fast_pairs_end);
                        }
                    }
                    hx = fast_pairs_end + 1;
                }
            }

            // Trailing cells
            for (; hx <= u_x1; ++hx) {
                const uint8_t st = cell_st[hx];
                if (st == 0) continue;
                const uint8_t* lut = (st == 2 || st == 4) ? yn_cls3_lut : yn_lut;
                const int msy = (st >= 3) ? 20 : 17;
                for (int x = std::max(bx0, hx * 2); x <= std::min(bx1, hx * 2 + 1); ++x) {
                    do_scalar_px(x, hx, lut, msy);
                }
            }
#else
            for (int hx = u_x0; hx <= u_x1; ++hx) {
                const uint8_t st = cell_st[hx];
                if (st == 0) continue;
                const uint8_t* lut = (st == 2 || st == 4) ? yn_cls3_lut : yn_lut;
                const int msy = (st >= 3) ? 20 : 17;
                const int cx0 = std::max(bx0, hx * 2);
                const int cx1 = std::min(bx1, hx * 2 + 1);
                for (int x = cx0; x <= cx1; ++x) {
                    do_scalar_px(x, hx, lut, msy);
                }
            }
#endif
        }

        // Write chroma UV for this half-res row directly from tiny 4B/cell L1 accumulators!
        if (uv_fit) {
            uint8_t* const wu_row = work_u_base + static_cast<size_t>(hy) * hw;
            uint8_t* const wv_row = work_v_base + static_cast<size_t>(hy) * hw;
            for (int hx = u_x0; hx <= u_x1; ++hx) {
                const uint8_t cb = row_uv[hx].cnt_band;
                const int cnt = cb >> 4;
                if (cnt == 0) continue;
                const int a_sum = row_uv[hx].a;
                const int ym = row_uv[hx].ymax;
                const int lb = cb & 0x0F;
                if (cnt == 4 && a_sum == 1024) {
                    if (recolor) {
                        wu_row[hx] = pal_u_[lb][ym];
                        wv_row[hx] = pal_v_[lb][ym];
                    } else if constexpr (Pack == FacePack::SpiderHero) {
                        if (ym >= 248) { wu_row[hx] = 128; wv_row[hx] = 128; }
                    }
                } else {
                    const int avg_a = (cnt == 4) ? (a_sum >> 2)
                                    : (cnt == 2) ? (a_sum >> 1)
                                    : (cnt == 1) ? a_sum
                                    : ((a_sum * 43691) >> 17);
                    if (recolor) {
                        wu_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(pal_u_[lb][ym]) - 128) * avg_a) >> 8));
                        wv_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(pal_v_[lb][ym]) - 128) * avg_a) >> 8));
                    } else if constexpr (Pack == FacePack::SpiderHero) {
                        if (ym >= 248) {
                            wu_row[hx] = 128;
                            wv_row[hx] = 128;
                        } else {
                            wu_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(wu_row[hx]) - 128) * avg_a) >> 8));
                            wv_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(wv_row[hx]) - 128) * avg_a) >> 8));
                        }
                    } else {
                        wu_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(wu_row[hx]) - 128) * avg_a) >> 8));
                        wv_row[hx] = static_cast<uint8_t>(128 + (((static_cast<int>(wv_row[hx]) - 128) * avg_a) >> 8));
                    }
                }
            }
        }
    }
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
    if (safe_hy0 > 0) {
        std::memset(mask_cls_.data(), 0, static_cast<size_t>(hw) * safe_hy0);
    }
    std::memset(mask_lbl_.data(), 0, static_cast<size_t>(hw) * hh);

#if defined(__aarch64__)
    {
        const uint8x16_t v_0   = vdupq_n_u8(0);
        const uint8x16_t v_1   = vdupq_n_u8(1);
        const uint8x16_t v_2   = vdupq_n_u8(2);
        const uint8x16_t v_3   = vdupq_n_u8(3);
        const uint8x16_t v_4   = vdupq_n_u8(4);
        const uint8x16_t v_48  = vdupq_n_u8(48);
        const uint8x16_t v_114 = vdupq_n_u8(114);
        const uint8x16_t v_118 = vdupq_n_u8(118);
        const uint8x16_t v_125 = vdupq_n_u8(125);
        const uint8x16_t v_128 = vdupq_n_u8(128);
        const uint8x16_t v_148 = vdupq_n_u8(148);
        const uint8x16_t v_155 = vdupq_n_u8(155);
        const uint8x16_t v_22  = vdupq_n_u8(22);

        for (int hy = safe_hy0; hy < hh; ++hy) {
            const uint8_t* r0 = orig_y_.data() + static_cast<size_t>(hy * 2) * kW;
            const uint8_t* r1 = orig_y_.data() + static_cast<size_t>(hy * 2 + 1) * kW;
            const uint8_t* ur = work_u_.data() + static_cast<size_t>(hy) * hw;
            const uint8_t* vr = work_v_.data() + static_cast<size_t>(hy) * hw;
            uint8_t* cr = mask_cls_.data() + static_cast<size_t>(hy) * hw;
            for (int hx = 0; hx < hw; hx += 16) {
                const uint8x16x2_t y0 = vld2q_u8(r0 + hx * 2);
                const uint8x16x2_t y1 = vld2q_u8(r1 + hx * 2);
                const uint8x16_t ym = vmaxq_u8(vmaxq_u8(y0.val[0], y0.val[1]),
                                               vmaxq_u8(y1.val[0], y1.val[1]));
                const uint8x16_t bright = vcgtq_u8(ym, v_48);
                if (vmaxvq_u8(bright) == 0) {
                    vst1q_u8(cr + hx, v_0);
                    continue;
                }
                const uint8x16_t u = vld1q_u8(ur + hx);
                const uint8x16_t v = vld1q_u8(vr + hx);
                const uint8x16_t m_warm  = vandq_u8(vcltq_u8(u, v_118), vcgtq_u8(v, v_125));
                const uint8x16_t m_blue  = vandq_u8(vcgtq_u8(u, v_148), vcltq_u8(v, v_114));
                const uint8x16_t d_uv    = vqaddq_u8(vabdq_u8(u, v_128), vabdq_u8(v, v_128));
                const uint8x16_t m_white = vandq_u8(vcltq_u8(d_uv, v_22), vcgtq_u8(ym, v_155));

                uint8x16_t cls = vbslq_u8(m_white, v_3, v_4);
                cls = vbslq_u8(m_blue, v_2, cls);
                cls = vbslq_u8(m_warm, v_1, cls);
                cls = vandq_u8(cls, bright);
                vst1q_u8(cr + hx, cls);
            }
        }
    }
#else
    for (int hy = safe_hy0; hy < hh; ++hy) {
        const uint8_t* r0 = orig_y_.data() + static_cast<size_t>(hy * 2) * kW;
        const uint8_t* r1 = orig_y_.data() + static_cast<size_t>(hy * 2 + 1) * kW;
        const uint8_t* ur = work_u_.data() + static_cast<size_t>(hy) * hw;
        const uint8_t* vr = work_v_.data() + static_cast<size_t>(hy) * hw;
        uint8_t* cr = mask_cls_.data() + static_cast<size_t>(hy) * hw;
        for (int hx = 0; hx < hw; ++hx) {
            const uint8_t ym = std::max({r0[hx * 2], r0[hx * 2 + 1], r1[hx * 2], r1[hx * 2 + 1]});
            if (ym <= 48) { cr[hx] = 0; continue; }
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
#endif

    // 3. 8-connected flood-fill ONLY on eye-compatible pixels (cls 1, 2, 3) -> separates eyes from props!
    std::vector<EyeBlob> cands;
    cands.reserve(12);
    uint8_t next_lbl = 1;
    int hist_y[32];
    const uint8_t* const cls_base = mask_cls_.data();
    uint8_t* const lbl_base = mask_lbl_.data();
    const uint8_t* const oy_base = orig_y_.data();
    int32_t* const stack_base = ff_stack_.data();

    for (int hy = safe_hy0; hy < hh && next_lbl < 250; ++hy) {
        const int row_off = hy * hw;
        for (int hx_blk = 0; hx_blk < hw && next_lbl < 250; hx_blk += 8) {
            uint64_t w64;
            std::memcpy(&w64, cls_base + row_off + hx_blk, 8);
            if (w64 == 0) continue;
            uint64_t l64;
            std::memcpy(&l64, lbl_base + row_off + hx_blk, 8);
            // Mycroft SWAR haszero: if no zero byte in l64, all 8 cells are already labeled!
            if (((l64 - 0x0101010101010101ULL) & ~l64 & 0x8080808080808080ULL) == 0ULL) continue;

            for (int k = 0; k < 8; ++k) {
                const int hx = hx_blk + k;
                const int start_i = row_off + hx;
                const uint8_t c0 = cls_base[start_i];
                if (c0 < 1 || c0 > 3 || lbl_base[start_i] != 0) continue;
                if (next_lbl >= 250) break;

                const uint8_t lbl = next_lbl++;
                int minx = hx, maxx = hx, miny = hy, maxy = hy;
                int area = 0, warm_cnt = 0, blue_cnt = 0, white_cnt = 0;
                int64_t sumx = 0, sumy = 0;
                std::memset(hist_y, 0, sizeof(hist_y));

                if (c0 == 1 || c0 == 2) {
                    // Fast 8-connected directional scanline span flood-fill (avoids parent re-scan + memset@plt!)
                    const uint8_t allow_cls = c0;
                    int color_cnt = 0;
                    int sp = 0;

                    auto commit_span = [&](int sy_row, int lx, int rx, int dir_bit, int plx, int prx) {
                        const int r_off = sy_row * hw;
                        const int len = rx - lx + 1;
                        area += len;
                        sumx += (static_cast<int64_t>(len) * static_cast<int64_t>(lx + rx)) >> 1;
                        sumy += static_cast<int64_t>(len) * static_cast<int64_t>(sy_row);
                        if (lx < minx) minx = lx;
                        if (rx > maxx) maxx = rx;
                        if (sy_row < miny) miny = sy_row;
                        if (sy_row > maxy) maxy = sy_row;
                        uint8_t* lr = lbl_base + r_off;
                        const uint8_t* cr = cls_base + r_off;
                        const uint8_t* oyr = oy_base + static_cast<size_t>(sy_row * 2) * kW;
                        for (int x = lx; x <= rx; ++x) {
                            lr[x] = lbl;
                            if (cr[x] == 3) {
                                ++white_cnt;
                            } else {
                                ++color_cnt;
                                ++hist_y[oyr[x * 2] >> 3];
                            }
                        }
                        stack_base[sp++] = (dir_bit << 24) | (sy_row << 16) | (lx << 8) | rx;
                        stack_base[sp++] = (plx << 8) | prx;
                    };

                    auto scan_row_range = [&](int ny, int r_lo, int r_hi, int new_dir_bit, int cur_lx, int cur_rx) {
                        if (ny < safe_hy0 || ny >= hh || r_lo > r_hi) return;
                        const int n_off = ny * hw;
                        const uint8_t* ncr = cls_base + n_off;
                        const uint8_t* nlr = lbl_base + n_off;
                        int x = r_lo;
                        while (x <= r_hi) {
                            const uint8_t nc = ncr[x];
                            if (nlr[x] != 0 || (nc != allow_cls && nc != 3)) {
                                ++x;
                                continue;
                            }
                            int nlx = x;
                            if (x == r_lo) {
                                while (nlx > 0 && nlr[nlx - 1] == 0) {
                                    const uint8_t pc = ncr[nlx - 1];
                                    if (pc != allow_cls && pc != 3) break;
                                    --nlx;
                                }
                            }
                            int nrx = x;
                            while (nrx + 1 < hw && nlr[nrx + 1] == 0) {
                                const uint8_t pc = ncr[nrx + 1];
                                if (pc != allow_cls && pc != 3) break;
                                ++nrx;
                            }
                            commit_span(ny, nlx, nrx, new_dir_bit, cur_lx, cur_rx);
                            x = nrx + 1;
                        }
                    };

                    // Initial seed span on row hy
                    int init_rx = hx;
                    while (init_rx + 1 < hw && lbl_base[row_off + init_rx + 1] == 0) {
                        const uint8_t nc = cls_base[row_off + init_rx + 1];
                        if (nc != allow_cls && nc != 3) break;
                        ++init_rx;
                    }
                    // plx=0xFF, prx=0 signals seed span: check both hy+1 and hy-1 fully
                    commit_span(hy, hx, init_rx, 1, 0xFF, 0);

                    while (sp > 0) {
                        const int p_rng  = stack_base[--sp];
                        const int packed = stack_base[--sp];
                        const int dir_bit = (packed >> 24) & 1;
                        const int dir     = dir_bit ? 1 : -1;
                        const int cy      = (packed >> 16) & 0xFF;
                        const int lx      = (packed >> 8) & 0xFF;
                        const int rx      = packed & 0xFF;
                        const int plx     = (p_rng >> 8) & 0xFF;
                        const int prx     = p_rng & 0xFF;
                        const int s_lo    = (lx > 0) ? (lx - 1) : 0;
                        const int s_hi    = (rx + 1 < hw) ? (rx + 1) : (hw - 1);

                        // Forward row: always scan full [s_lo .. s_hi]
                        scan_row_range(cy + dir, s_lo, s_hi, dir_bit, lx, rx);

                        // Backward row: skip already-labeled parent span [plx .. prx]!
                        const int ny_bwd = cy - dir;
                        if (plx > prx) {
                            scan_row_range(ny_bwd, s_lo, s_hi, dir_bit ^ 1, lx, rx);
                        } else {
                            if (s_lo < plx) scan_row_range(ny_bwd, s_lo, plx - 1, dir_bit ^ 1, lx, rx);
                            if (s_hi > prx) scan_row_range(ny_bwd, prx + 1, s_hi, dir_bit ^ 1, lx, rx);
                        }
                    }
                    if (allow_cls == 1) warm_cnt = color_cnt;
                    else                blue_cnt = color_cnt;
                } else {
                    // Rare white-only seed (c0 == 3): exact 8-connected DFS preserving warm/blue non-merge rule
                    int sp = 0;
                    stack_base[sp++] = (hy << 8) | hx;
                    lbl_base[start_i] = lbl;

                    while (sp > 0) {
                        const int packed = stack_base[--sp];
                        const int cx_i = packed & 0xFF;
                        const int cy_i = packed >> 8;
                        const int ci = cy_i * hw + cx_i;
                        const uint8_t cls = cls_base[ci];
                        ++area;
                        sumx += cx_i;
                        sumy += cy_i;
                        if (cx_i < minx) minx = cx_i;
                        if (cx_i > maxx) maxx = cx_i;
                        if (cy_i < miny) miny = cy_i;
                        if (cy_i > maxy) maxy = cy_i;
                        if (cls == 1) {
                            ++warm_cnt;
                            const uint8_t yv = oy_base[static_cast<size_t>(cy_i * 2) * kW + cx_i * 2];
                            ++hist_y[yv >> 3];
                        } else if (cls == 2) {
                            ++blue_cnt;
                            const uint8_t yv = oy_base[static_cast<size_t>(cy_i * 2) * kW + cx_i * 2];
                            ++hist_y[yv >> 3];
                        } else if (cls == 3) {
                            ++white_cnt;
                        }

                        const uint8_t allow = static_cast<uint8_t>(
                            0x08u | (blue_cnt == 0 ? 0x02u : 0u) | (warm_cnt == 0 ? 0x04u : 0u));

                        for (int dy = -1; dy <= 1; ++dy) {
                            const int ny = cy_i + dy;
                            if (ny < safe_hy0 || ny >= hh) continue;
                            const int ny_off = ny * hw;
                            for (int dx = -1; dx <= 1; ++dx) {
                                if (dx == 0 && dy == 0) continue;
                                const int nx = cx_i + dx;
                                if (nx < 0 || nx >= hw) continue;
                                const int ni = ny_off + nx;
                                if (lbl_base[ni] == 0 && ((allow >> cls_base[ni]) & 1u)) {
                                    lbl_base[ni] = lbl;
                                    stack_base[sp++] = (ny << 8) | nx;
                                }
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
                b.cx = static_cast<float>(static_cast<double>(sumx) / std::max(1, area)) * 2.0f;
                b.cy = static_cast<float>(static_cast<double>(sumy) / std::max(1, area)) * 2.0f;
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
                    auto col_stats = [&](int qx, float& mid_y, int& span_y) {
                        const int col_hx = clamp_i(qx / 2, minx, maxx);
                        int cy0 = maxy, cy1 = miny, cnt = 0;
                        for (int y = miny; y <= maxy; ++y) {
                            if (lbl_base[y * hw + col_hx] == lbl) {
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
        if (cands[0].cx < 160.0f) eye_l = cands[0];
        else                      eye_r = cands[0];
        body_y_ema_ += 0.25f * (static_cast<float>(cands[0].body_y) - body_y_ema_);
    } else if (tracker_ttl_ > 0) {
        --tracker_ttl_;
        eye_l = prev_l_;
        eye_r = prev_r_;
        eye_l.label = 0;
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

    // 6. Compute half-res inner chamfer distance for CyberVisor & SpiderHero contours (tight per-eye bbox!)
    if ((eff.pack == FacePack::CyberVisor || eff.pack == FacePack::SpiderHero) && (eye_l.valid || eye_r.valid)) {
        auto compute_chamfer_box = [&](int ux0, int uy0, int ux1, int uy1, uint8_t l1, uint8_t l2) {
            const int zx0 = std::max(0, ux0 - 4);
            const int zy0 = std::max(safe_hy0, uy0 - 4);
            const int zx1 = std::min(hw - 1, ux1 + 4);
            const int zy1 = std::min(hh - 1, uy1 + 4);
            const size_t zspan = static_cast<size_t>(zx1 - zx0 + 1);
            for (int hy = zy0; hy <= zy1; ++hy) {
                std::memset(dist_map_.data() + static_cast<size_t>(hy) * hw + zx0, 0, zspan);
            }
            if (l1 == 0 && l2 == 0) return;

            const int dx0 = std::max(1, ux0);
            const int dy0 = std::max(safe_hy0 + 1, uy0);
            const int dx1 = std::min(hw - 2, ux1);
            const int dy1 = std::min(hh - 2, uy1);
            if (l2 == 0) {
                for (int hy = dy0; hy <= dy1; ++hy) {
                    const uint8_t* lr = mask_lbl_.data() + static_cast<size_t>(hy) * hw;
                    uint8_t* dr = dist_map_.data() + static_cast<size_t>(hy) * hw;
                    const uint8_t* dup = dr - hw;
                    uint8_t lf = dr[dx0 - 1];
                    for (int hx = dx0; hx <= dx1; ++hx) {
                        if (lr[hx] == l1) {
                            const uint8_t up = dup[hx];
                            const int v = (up < lf ? up : lf) + 1;
                            lf = static_cast<uint8_t>(v > 250 ? 250 : v);
                            dr[hx] = lf;
                        } else {
                            lf = 0;
                        }
                    }
                }
            } else {
                for (int hy = dy0; hy <= dy1; ++hy) {
                    const uint8_t* lr = mask_lbl_.data() + static_cast<size_t>(hy) * hw;
                    uint8_t* dr = dist_map_.data() + static_cast<size_t>(hy) * hw;
                    const uint8_t* dup = dr - hw;
                    uint8_t lf = dr[dx0 - 1];
                    for (int hx = dx0; hx <= dx1; ++hx) {
                        const uint8_t l = lr[hx];
                        if (l != 0 && (l == l1 || l == l2)) {
                            const uint8_t up = dup[hx];
                            const int v = (up < lf ? up : lf) + 1;
                            lf = static_cast<uint8_t>(v > 250 ? 250 : v);
                            dr[hx] = lf;
                        } else {
                            lf = 0;
                        }
                    }
                }
            }
            for (int hy = dy1; hy >= dy0; --hy) {
                uint8_t* dr = dist_map_.data() + static_cast<size_t>(hy) * hw;
                const uint8_t* ddn = dr + hw;
                uint8_t rt = dr[dx1 + 1];
                for (int hx = dx1; hx >= dx0; --hx) {
                    const uint8_t cur = dr[hx];
                    if (cur == 0) { rt = 0; continue; }
                    const uint8_t dn = ddn[hx];
                    const uint8_t v = static_cast<uint8_t>((dn < rt ? dn : rt) + 1);
                    rt = cur < v ? cur : v;
                    dr[hx] = rt;
                }
            }
        };

        const bool separate = eye_l.valid && eye_r.valid &&
                              (((eye_l.x1 >> 1) + 2 < (eye_r.x0 >> 1)) ||
                               ((eye_r.x1 >> 1) + 2 < (eye_l.x0 >> 1)));
        if (separate) {
            compute_chamfer_box(eye_l.x0 >> 1, eye_l.y0 >> 1, eye_l.x1 >> 1, eye_l.y1 >> 1, eye_l.label, 0);
            compute_chamfer_box(eye_r.x0 >> 1, eye_r.y0 >> 1, eye_r.x1 >> 1, eye_r.y1 >> 1, eye_r.label, 0);
        } else {
            int ux0 = hw - 1, uy0 = hh - 1, ux1 = 0, uy1 = 0;
            auto expand_box = [&](const EyeBlob& e) {
                if (!e.valid) return;
                ux0 = std::min(ux0, e.x0 >> 1);
                uy0 = std::min(uy0, e.y0 >> 1);
                ux1 = std::max(ux1, e.x1 >> 1);
                uy1 = std::max(uy1, e.y1 >> 1);
            };
            expand_box(eye_l);
            expand_box(eye_r);
            const uint8_t l1 = eye_l.valid ? eye_l.label : 0;
            const uint8_t l2 = eye_r.valid ? eye_r.label : 0;
            compute_chamfer_box(ux0, uy0, ux1, uy1, l1, l2);
        }
    }

    EyeRunCtx run_ctx;
    run_ctx.frame_h = frame_h;
    run_ctx.safe_y0 = safe_y0;
    run_ctx.hw = hw;
    run_ctx.hh = hh;
    run_ctx.safe_hy0 = safe_hy0;
    run_ctx.tracker_fallback = tracker_fallback;
    run_ctx.recolor = recolor;
    run_ctx.en_scanlines = en_scanlines;
    run_ctx.core_y = core_y;
    run_ctx.now_s = now_s;
    run_ctx.pack_dt = pack_dt;

    // 7. Process each eye: Shape carve + LUT Recolor + Inner FX + Overlays
    auto process_eye = [&](const EyeBlob& eye, bool is_right, float& morph_ema) {
        if (!eye.valid) return;
        const float aspect = static_cast<float>(eye.h) / static_cast<float>(std::max(1, eye.w));
        const bool closed = eye.h < 22;
        const bool is_arc = !closed && std::fabs(eye.curve) > 0.14f && eye.thick_ratio < 0.72f;
        const float m_raw = (tracker_fallback || closed || is_arc || eff.pack == FacePack::Classic)
            ? 0.0f
            : smoothstep(0.42f, 0.68f, aspect) * smoothstep(0.58f, 0.78f, eye.fill_ratio);
        morph_ema += 0.55f * (m_raw - morph_ema);
        const float morph = (eff.pack == FacePack::Classic || tracker_fallback) ? 0.0f : morph_ema;

        switch (eff.pack) {
            case FacePack::Classic:     process_eye_pixels<FacePack::Classic>(eye, is_right, morph, eff, run_ctx); break;
            case FacePack::CyberVisor:  process_eye_pixels<FacePack::CyberVisor>(eye, is_right, morph, eff, run_ctx); break;
            case FacePack::KawaiiStar:  process_eye_pixels<FacePack::KawaiiStar>(eye, is_right, morph, eff, run_ctx); break;
            case FacePack::NeonFox:     process_eye_pixels<FacePack::NeonFox>(eye, is_right, morph, eff, run_ctx); break;
            case FacePack::PixelArcade: process_eye_pixels<FacePack::PixelArcade>(eye, is_right, morph, eff, run_ctx); break;
            case FacePack::SuperKitty:  process_eye_pixels<FacePack::SuperKitty>(eye, is_right, morph, eff, run_ctx); break;
            case FacePack::SpiderHero:  process_eye_pixels<FacePack::SpiderHero>(eye, is_right, morph, eff, run_ctx); break;
        }

        const float mid_x = 0.5f * (eye.x0 + eye.x1);
        const float mid_y = 0.5f * (eye.y0 + eye.y1);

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
                    const size_t py_off = static_cast<size_t>((uy0 + j) * 2) * kW + static_cast<size_t>(ux0) * 2;
                    const uint8_t* wyr = work_y_.data() + py_off;
                    const uint8_t* oyr = orig_y_.data() + py_off;
                    uint8_t* odr = od + j * aw;
                    int i = 0;
#if defined(__aarch64__)
                    const uint8x16_t v_0 = vdupq_n_u8(0);
                    const uint8x16_t v_25 = vdupq_n_u8(25);
                    const uint8x16_t v_32 = vdupq_n_u8(32);
                    const uint8x16_t v_20 = vdupq_n_u8(20);
                    for (; i + 16 <= aw; i += 16) {
                        const uint8x16x2_t wy = vld2q_u8(wyr + i * 2);
                        const uint8x16x2_t oy = vld2q_u8(oyr + i * 2);
                        const uint8x16_t inside = vandq_u8(vcgtq_u8(wy.val[0], v_32), vcgtq_u8(oy.val[0], v_20));
                        vst1q_u8(odr + i, vbslq_u8(inside, v_0, v_25));
                    }
#endif
                    for (; i < aw; ++i) {
                        odr[i] = (wyr[i * 2] > 32 && oyr[i * 2] > 20) ? 0 : 25;
                    }
                }
                for (int j = 1; j < ah; ++j) {
                    uint8_t* odr = od + j * aw;
                    const uint8_t* odp = odr - aw;
                    for (int i = 1; i < aw; ++i) {
                        const uint8_t d = odr[i];
                        if (d == 0) continue;
                        const uint8_t a = odp[i] + 2;
                        const uint8_t b = odr[i - 1] + 2;
                        const uint8_t c = odp[i - 1] + 3;
                        uint8_t mn = a < b ? a : b;
                        if (c < mn) mn = c;
                        if (mn < d) odr[i] = mn;
                    }
                }
                for (int j = ah - 2; j >= 0; --j) {
                    uint8_t* odr = od + j * aw;
                    const uint8_t* odn = odr + aw;
                    for (int i = aw - 2; i >= 0; --i) {
                        const uint8_t d = odr[i];
                        if (d == 0) continue;
                        const uint8_t a = odn[i] + 2;
                        const uint8_t b = odr[i + 1] + 2;
                        const uint8_t c = odn[i + 1] + 3;
                        uint8_t mn = a < b ? a : b;
                        if (c < mn) mn = c;
                        if (mn < d) odr[i] = mn;
                    }
                }
                constexpr int kMaxD = kHalo * 2 + 1;
                // Exact precomputed static_cast<int>((1.0f - d / 10.0f)^2 * 86.0f) for d = 1..9
                static constexpr uint8_t kAuraA[kMaxD + 1] = {
                    0, 69, 55, 42, 30, 21, 13, 7, 3, 0
                };
                const int mid_y_m16 = static_cast<int>(mid_y) - 16;
                for (int j = 0; j < ah; ++j) {
                    const int hy = uy0 + j;
                    const int py = hy * 2;
                    const uint8_t* odr = od + j * aw;
                    const uint8_t* oyr0 = orig_y_.data() + static_cast<size_t>(py) * kW;
                    const uint8_t* oyr1 = oyr0 + kW;
                    uint8_t* wyr0 = work_y_.data() + static_cast<size_t>(py) * kW;
                    uint8_t* wyr1 = wyr0 + kW;
                    uint8_t* wur = work_u_.data() + static_cast<size_t>(hy) * hw;
                    uint8_t* wvr = work_v_.data() + static_cast<size_t>(hy) * hw;
                    for (int i = 0; i < aw; ++i) {
                        const unsigned dm1 = static_cast<unsigned>(odr[i]) - 1U;
                        if (dm1 >= static_cast<unsigned>(kMaxD - 1)) continue; // skips d==0 and d>=9 (kAuraA[9]==0)
                        const int a = kAuraA[dm1 + 1U];
                        const int hx = ux0 + i;
                        const int px = hx * 2;
                        if (oyr0[px] > 24) continue;

                        const int add_y = (mid_y_m16 * a) >> 8;
                        const int inv = 256 - a;
                        const int mu_a = static_cast<int>(mid_u) * a;
                        const int mv_a = static_cast<int>(mid_v) * a;
                        int u_val = wur[hx];
                        int v_val = wvr[hx];

                        // Pixel (px, py) already verified oyr0[px] <= 24
                        {
                            const int ny = static_cast<int>(wyr0[px]) + add_y;
                            wyr0[px] = static_cast<uint8_t>(ny > 235 ? 235 : ny);
                            u_val = (u_val * inv + mu_a) >> 8;
                            v_val = (v_val * inv + mv_a) >> 8;
                        }
                        if (oyr0[px + 1] <= 24) {
                            const int ny = static_cast<int>(wyr0[px + 1]) + add_y;
                            wyr0[px + 1] = static_cast<uint8_t>(ny > 235 ? 235 : ny);
                            u_val = (u_val * inv + mu_a) >> 8;
                            v_val = (v_val * inv + mv_a) >> 8;
                        }
                        if (oyr1[px] <= 24) {
                            const int ny = static_cast<int>(wyr1[px]) + add_y;
                            wyr1[px] = static_cast<uint8_t>(ny > 235 ? 235 : ny);
                            u_val = (u_val * inv + mu_a) >> 8;
                            v_val = (v_val * inv + mv_a) >> 8;
                        }
                        if (oyr1[px + 1] <= 24) {
                            const int ny = static_cast<int>(wyr1[px + 1]) + add_y;
                            wyr1[px + 1] = static_cast<uint8_t>(ny > 235 ? 235 : ny);
                            u_val = (u_val * inv + mu_a) >> 8;
                            v_val = (v_val * inv + mv_a) >> 8;
                        }
                        wur[hx] = static_cast<uint8_t>(u_val);
                        wvr[hx] = static_cast<uint8_t>(v_val);
                    }
                }
            }
        }
    };

    process_eye(eye_l, false, morph_ema_l_);
    process_eye(eye_r, true,  morph_ema_r_);

    // 8f. Face-wide kids pack overlays (strictly background-only so props stay untouched!)
    if (eff.pack == FacePack::SuperKitty && eye_l.valid && eye_r.valid) {
        uint8_t ny, nu, nv;
        rgb_to_bt601(255.0f * eff.global_gain, 118.0f * eff.global_gain, 178.0f * eff.global_gain, ny, nu, nv);
        const int ncx = static_cast<int>(0.5f * (eye_l.cx + eye_r.cx));
        const int ncy = std::min(frame_h - 14, std::max(eye_l.y1, eye_r.y1) - 4);
        draw_kitty_nose_bg(work_y_.data(), work_u_.data(), work_v_.data(), orig_y_.data(),
                           kW, frame_h, safe_y0, ncx, ncy, 10, 6, ny, nu, nv);
    }
    if (eff.pack == FacePack::SpiderHero && (eye_l.valid || eye_r.valid)) {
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
        const int body_y_ref = std::max(56, static_cast<int>(body_y_ema_) - 16);
        const uint8_t* py_last = pal_y_[kBands - 1];
        const uint8_t* pu_last = pal_u_[kBands - 1];
        const uint8_t* pv_last = pal_v_[kBands - 1];
        for (const auto& frag : cands) {
            if (!frag.valid || frag.label == eye_l.label || frag.label == eye_r.label || frag.is_blue) continue;
            auto overlaps_eye = [&](const EyeBlob& main_eye) {
                if (!main_eye.valid) return false;
                const bool x_ov = (frag.x0 <= main_eye.x1 + 8) && (frag.x1 >= main_eye.x0 - 8);
                const bool y_near = (frag.y0 <= main_eye.y1 + 65) && (frag.y1 >= main_eye.y0 - 40);
                return x_ov && y_near;
            };
            if (!overlaps_eye(eye_l) && !overlaps_eye(eye_r)) continue;
            const int fy0 = std::max(safe_y0, frag.y0);
            const int fy1 = std::min(frame_h - 1, frag.y1);
            const int fx0 = std::max(0, frag.x0);
            const int fx1 = std::min(kW - 1, frag.x1);
            for (int y = fy0; y <= fy1; ++y) {
                const int hy = y >> 1;
                const uint8_t* oy_r = orig_y_.data() + static_cast<size_t>(y) * kW;
                uint8_t* wy_r = work_y_.data() + static_cast<size_t>(y) * kW;
                const uint8_t* lr = mask_lbl_.data() + static_cast<size_t>(hy) * hw;
                uint8_t* wur = work_u_.data() + static_cast<size_t>(hy) * hw;
                uint8_t* wvr = work_v_.data() + static_cast<size_t>(hy) * hw;
                for (int x = fx0; x <= fx1; ++x) {
                    const int hx = x >> 1;
                    if (lr[hx] != frag.label) continue;
                    const int sy = oy_r[x];
                    const int yn = clamp_i(16 + (sy - 16) * 166 / body_y_ref, 16, 235);
                    wy_r[x] = py_last[yn];
                    wur[hx] = pu_last[yn];
                    wvr[hx] = pv_last[yn];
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
    if (y_stride == kW) {
        std::memcpy(work_y_.data(), src_y, static_cast<size_t>(kW) * kH256);
    } else {
        for (int y = 0; y < kH256; ++y) {
            std::memcpy(work_y_.data() + static_cast<size_t>(y) * kW,
                        src_y + static_cast<ptrdiff_t>(y) * y_stride, kW);
        }
    }
    if (u_stride == kW / 2 && v_stride == kW / 2) {
        std::memcpy(work_u_.data(), src_u, static_cast<size_t>(kW / 2) * (kH256 / 2));
        std::memcpy(work_v_.data(), src_v, static_cast<size_t>(kW / 2) * (kH256 / 2));
    } else {
        for (int hy = 0; hy < kH256 / 2; ++hy) {
            std::memcpy(work_u_.data() + static_cast<size_t>(hy) * (kW / 2),
                        src_u + static_cast<ptrdiff_t>(hy) * u_stride, kW / 2);
            std::memcpy(work_v_.data() + static_cast<size_t>(hy) * (kW / 2),
                        src_v + static_cast<ptrdiff_t>(hy) * v_stride, kW / 2);
        }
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
