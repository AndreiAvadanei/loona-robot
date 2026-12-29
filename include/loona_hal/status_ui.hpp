#pragma once

#include <cstddef>
#include <cstdint>

namespace loona_hal {

// Zero-LVGL procedural 320x240 NV12 status screen renderers (for direct DisplayOutput::send_nv12_320x240_centered).
// Output buffer MUST hold at least 320 * 240 * 3 / 2 = 115,200 bytes.
inline constexpr size_t kStatusUiW     = 320;
inline constexpr size_t kStatusUiH     = 240;
inline constexpr size_t kStatusUiBytes = kStatusUiW * kStatusUiH * 3 / 2;

// Render CHARGE_FG battery percentage, dock/USB badge, and green/amber/red charging gauge.
void render_charge_screen_nv12(int battery_pct, bool is_base_dock, uint8_t* nv12_out);

// Render POWEROFF screen:
//   awaiting_release=true  -> "RELEASE TO POWER OFF / HOLD 7S RESET WIFI" (PowerKey 3s prompt)
//   awaiting_release=false -> "SHUTTING DOWN..." (reason 0 release or LowBatt/Quiet/Comm)
void render_poweroff_screen_nv12(bool awaiting_release, uint8_t* nv12_out);

} // namespace loona_hal
