#include "loona_hal/status_ui.hpp"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <cstring>

namespace loona_hal {

namespace {

constexpr int kW = static_cast<int>(kStatusUiW);
constexpr int kH = static_cast<int>(kStatusUiH);

// BT.601 limited-range YUV helper (exact match for HB_VOT NV12)
struct YuvColor {
    uint8_t y;
    uint8_t u;
    uint8_t v;
};

constexpr YuvColor kBlack  { 16, 128, 128};
constexpr YuvColor kWhite  {235, 128, 128};
constexpr YuvColor kGray   {120, 128, 128};
constexpr YuvColor kDarkBg { 24, 132, 124};
constexpr YuvColor kGreen  {155,  72,  58};
constexpr YuvColor kAmber  {180,  48, 168};
constexpr YuvColor kRed    { 92,  94, 226};
constexpr YuvColor kCyan   {182, 174,  54};

void clear_nv12(uint8_t* dst, YuvColor c) {
    std::memset(dst, c.y, kStatusUiW * kStatusUiH);
    uint8_t* uv = dst + kStatusUiW * kStatusUiH;
    const size_t uv_pairs = (kStatusUiW / 2) * (kStatusUiH / 2);
    for (size_t i = 0; i < uv_pairs; ++i) {
        uv[i * 2]     = c.u;
        uv[i * 2 + 1] = c.v;
    }
}

void fill_rect(uint8_t* dst, int x0, int y0, int w, int h, YuvColor c) {
    const int x1 = std::min(kW, x0 + w);
    const int y1 = std::min(kH, y0 + h);
    x0 = std::max(0, x0);
    y0 = std::max(0, y0);
    if (x0 >= x1 || y0 >= y1) return;
    for (int y = y0; y < y1; ++y) {
        std::memset(dst + static_cast<size_t>(y * kW + x0), c.y, static_cast<size_t>(x1 - x0));
    }
    uint8_t* uv = dst + kStatusUiW * kStatusUiH;
    const int ux0 = x0 / 2;
    const int ux1 = (x1 + 1) / 2;
    const int uy0 = y0 / 2;
    const int uy1 = (y1 + 1) / 2;
    for (int uy = uy0; uy < uy1; ++uy) {
        uint8_t* row = uv + static_cast<size_t>(uy * kW);
        for (int ux = ux0; ux < ux1; ++ux) {
            row[ux * 2]     = c.u;
            row[ux * 2 + 1] = c.v;
        }
    }
}

void stroke_rect(uint8_t* dst, int x, int y, int w, int h, int t, YuvColor c) {
    fill_rect(dst, x, y, w, t, c);
    fill_rect(dst, x, y + h - t, w, t, c);
    fill_rect(dst, x, y, t, h, c);
    fill_rect(dst, x + w - t, y, t, h, c);
}

// Compact 5x7 uppercase + digits + symbols bitmap font (5 columns, LSB=top row)
const uint8_t* glyph_5x7(char ch) {
    static constexpr uint8_t kSpace[5] = {0x00, 0x00, 0x00, 0x00, 0x00};
    static constexpr uint8_t kPct[5]   = {0x23, 0x13, 0x08, 0x64, 0x62}; // top-left 'o', '/', bottom-right 'o'
    static constexpr uint8_t kDot[5]   = {0x00, 0x60, 0x60, 0x00, 0x00};
    static constexpr uint8_t kSlash[5] = {0x20, 0x10, 0x08, 0x04, 0x02};
    static constexpr uint8_t kDash[5]  = {0x08, 0x08, 0x08, 0x08, 0x08};
    static constexpr uint8_t kDigits[10][5] = {
        {0x3E, 0x51, 0x49, 0x45, 0x3E}, // 0
        {0x00, 0x42, 0x7F, 0x40, 0x00}, // 1
        {0x42, 0x61, 0x51, 0x49, 0x46}, // 2
        {0x21, 0x41, 0x45, 0x4B, 0x31}, // 3
        {0x18, 0x14, 0x12, 0x7F, 0x10}, // 4
        {0x27, 0x45, 0x45, 0x45, 0x39}, // 5
        {0x3C, 0x4A, 0x49, 0x49, 0x30}, // 6
        {0x01, 0x71, 0x09, 0x05, 0x03}, // 7
        {0x36, 0x49, 0x49, 0x49, 0x36}, // 8
        {0x06, 0x49, 0x49, 0x29, 0x1E}, // 9
    };
    static constexpr uint8_t kAlpha[26][5] = {
        {0x7E, 0x11, 0x11, 0x11, 0x7E}, // A
        {0x7F, 0x49, 0x49, 0x49, 0x36}, // B
        {0x3E, 0x41, 0x41, 0x41, 0x22}, // C
        {0x7F, 0x41, 0x41, 0x22, 0x1C}, // D
        {0x7F, 0x49, 0x49, 0x49, 0x41}, // E
        {0x7F, 0x09, 0x09, 0x09, 0x01}, // F
        {0x3E, 0x41, 0x49, 0x49, 0x7A}, // G
        {0x7F, 0x08, 0x08, 0x08, 0x7F}, // H
        {0x00, 0x41, 0x7F, 0x41, 0x00}, // I
        {0x20, 0x40, 0x41, 0x3F, 0x01}, // J
        {0x7F, 0x08, 0x14, 0x22, 0x41}, // K
        {0x7F, 0x40, 0x40, 0x40, 0x40}, // L
        {0x7F, 0x02, 0x0C, 0x02, 0x7F}, // M
        {0x7F, 0x04, 0x08, 0x10, 0x7F}, // N
        {0x3E, 0x41, 0x41, 0x41, 0x3E}, // O
        {0x7F, 0x09, 0x09, 0x09, 0x06}, // P
        {0x3E, 0x41, 0x51, 0x21, 0x5E}, // Q
        {0x7F, 0x09, 0x19, 0x29, 0x46}, // R
        {0x46, 0x49, 0x49, 0x49, 0x31}, // S
        {0x01, 0x01, 0x7F, 0x01, 0x01}, // T
        {0x3F, 0x40, 0x40, 0x40, 0x3F}, // U
        {0x1F, 0x20, 0x40, 0x20, 0x1F}, // V
        {0x3F, 0x40, 0x38, 0x40, 0x3F}, // W
        {0x63, 0x14, 0x08, 0x14, 0x63}, // X
        {0x07, 0x08, 0x70, 0x08, 0x07}, // Y
        {0x61, 0x51, 0x49, 0x45, 0x43}, // Z
    };
    const unsigned char u = static_cast<unsigned char>(std::toupper(static_cast<unsigned char>(ch)));
    if (u >= '0' && u <= '9') return kDigits[u - '0'];
    if (u >= 'A' && u <= 'Z') return kAlpha[u - 'A'];
    if (u == '%') return kPct;
    if (u == '.') return kDot;
    if (u == '/') return kSlash;
    if (u == '-') return kDash;
    return kSpace;
}

void draw_text_centered(uint8_t* dst, int cy, const char* text, int scale, YuvColor c) {
    if (!text || !*text || scale <= 0) return;
    const int len = static_cast<int>(std::strlen(text));
    const int char_adv = 6 * scale;
    const int total_w = len * char_adv - scale;
    int x = (kW - total_w) / 2;
    const int y0 = cy - (7 * scale) / 2;
    for (int i = 0; i < len; ++i) {
        const uint8_t* g = glyph_5x7(text[i]);
        for (int col = 0; col < 5; ++col) {
            const uint8_t bits = g[col];
            for (int row = 0; row < 7; ++row) {
                if ((bits >> row) & 1U) {
                    fill_rect(dst, x + col * scale, y0 + row * scale, scale, scale, c);
                }
            }
        }
        x += char_adv;
    }
}

} // namespace

void render_charge_screen_nv12(int battery_pct, bool is_base_dock, uint8_t* nv12_out) {
    if (!nv12_out) return;
    const int pct = std::max(0, std::min(100, battery_pct));
    clear_nv12(nv12_out, kDarkBg);

    // Battery shell centered at y=46..126, x=64..246 + terminal cap at x=246..258
    const int bx = 64, by = 46, bw = 182, bh = 80;
    stroke_rect(nv12_out, bx, by, bw, bh, 4, kWhite);
    fill_rect(nv12_out, bx + bw, by + 22, 12, 36, kWhite);

    // Fill gauge scaled to battery_pct
    const YuvColor bar_col = (pct >= 50) ? kGreen : ((pct >= 20) ? kAmber : kRed);
    const int inner_w = bw - 16;
    const int fill_w = (inner_w * pct) / 100;
    if (fill_w > 0) {
        fill_rect(nv12_out, bx + 8, by + 8, fill_w, bh - 16, bar_col);
    }

    char pct_buf[16];
    std::snprintf(pct_buf, sizeof(pct_buf), "%d%%", pct);
    draw_text_centered(nv12_out, 162, pct_buf, 4, kWhite);

    const char* status = (pct >= 100) ? "FULLY CHARGED"
                                      : (is_base_dock ? "DOCK CHARGING" : "USB CHARGING");
    draw_text_centered(nv12_out, 206, status, 2, (pct >= 100) ? kGreen : kCyan);
}

void render_poweroff_screen_nv12(bool awaiting_release, uint8_t* nv12_out) {
    if (!nv12_out) return;
    clear_nv12(nv12_out, kBlack);

    // Minimal power icon centered at top (ring + vertical stem)
    const int cx = kW / 2;
    stroke_rect(nv12_out, cx - 22, 36, 44, 44, 4, awaiting_release ? kAmber : kRed);
    fill_rect(nv12_out, cx - 6, 32, 12, 14, kBlack);
    fill_rect(nv12_out, cx - 2, 26, 4, 28, awaiting_release ? kAmber : kRed);

    if (awaiting_release) {
        draw_text_centered(nv12_out, 128, "RELEASE TO TURN OFF", 2, kWhite);
        draw_text_centered(nv12_out, 168, "HOLD 7S RESET WIFI", 2, kGray);
    } else {
        draw_text_centered(nv12_out, 138, "SHUTTING DOWN...", 3, kWhite);
    }
}

} // namespace loona_hal
