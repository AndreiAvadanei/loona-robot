#pragma once

#include <array>
#include <cstdint>
#include <string>
#include <vector>

namespace loona_hal {

// One 10 ms (100 Hz) line of a Loona material .txt animation script
// Exact format verified from SendScriptTool::send_script_by_line @ 0xf0a670:
//   cols[0]     -> Left Ear LED brightness (clamped 0..100)
//   cols[1]     -> Right Ear LED brightness (clamped 0..100)
//   cols[2..12] -> 11 x int16 LE (22 bytes) sent via SPI cmd_id = 0x0001
//                  [2..3] wheels L/R, [4..5] waist L/R, [6..7] ears L/R, [8] mode (99=stop)
struct TxtScriptFrame {
    uint8_t left_led  = 0;
    uint8_t right_led = 0;
    std::array<int16_t, 11> motor_words{};
    std::array<uint8_t, 22> spi_payload{}; // pre-packed LE16 payload for zero-alloc 100 Hz TX

    std::vector<uint8_t> to_spi_payload() const {
        return std::vector<uint8_t>(spi_payload.begin(), spi_payload.end());
    }
};

struct TxtScript {
    std::string path;
    std::vector<TxtScriptFrame> frames;

    double duration_sec() const { return static_cast<double>(frames.size()) * 0.01; }
};

bool load_txt_script(const std::string& path, TxtScript& out, std::string& err);

// Exact match to SendScriptTool::send_script_by_line @ 0xf0a490 when is_adjust_waist == 1:
// Skips TransitionGenerator, computes delta = cur_waist_l - script[0].waist_l, and adds delta
// to BOTH waist_l (col[4]) and waist_r (col[5]) on frames [0 .. total-2] (all except last frame).
bool apply_waist_adjust_offset(TxtScript& script, int16_t cur_waist_l);

// Smooth in-place waist/head angle transition matching libtransition_generator.so
// (TransitionGenerator::getTransitionScript @ 0x1ef0 + initRetvec @ 0x1d60 + calculateData @ 0x1b70):
//   - Used when is_adjust_waist != 1 (N = 50 in mode 80 Accompany, N = 20 in all other modes).
//   - If cur_waist_l/r > 1300 (invalid MCU reading), falls back to first non-zero frame of
//     prev_script (if provided) whose waist != 300, else (300, 300).
//   - If exact_vendor_sdiv == true, reproduces libtransition_generator.so integer truncation step
//     bit-for-bit; otherwise uses smooth rounded linear interpolation (zero final-frame snap).
bool apply_waist_transition(TxtScript& script,
                            int16_t cur_waist_l,
                            int16_t cur_waist_r,
                            size_t transition_frames = 20,
                            const TxtScript* prev_script = nullptr,
                            bool exact_vendor_sdiv = false);

} // namespace loona_hal
