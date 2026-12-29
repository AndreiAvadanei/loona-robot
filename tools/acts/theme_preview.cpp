// Runs raw 320x256 YUV420P frames from stdin through the real face theme engine and writes them to stdout:
//   ffmpeg -i act.mp4 -f rawvideo -pix_fmt yuv420p - | theme_preview super_kitty rainbow [clip_name] | ffmpeg -f rawvideo ...
#include "loona_hal/face_theme_engine.hpp"
#include <cstdio>
#include <iostream>
#include <vector>
using namespace loona_hal;

int main(int argc, char** argv) {
    FaceThemeConfig cfg;
    cfg.mode = FaceThemeMode::Fixed;
    if (argc < 3 || !face_pack_from_str(argv[1], cfg.pack) || !face_palette_from_str(argv[2], cfg.palette)) {
        std::cerr << "usage: theme_preview <pack> <palette> [clip_name] < in.yuv > out.yuv\n";
        return 2;
    }
    FaceThemeEngine eng;
    eng.set_config(cfg);
    if (argc > 3) eng.on_clip_started(argv[3]);
    std::vector<uint8_t> in(320 * 256 * 3 / 2);
    double t = 2.0;
    while (std::fread(in.data(), 1, in.size(), stdin) == in.size()) {
        const uint8_t *y = in.data(), *u = y + 320 * 256, *v = u + 160 * 128, *oy = y, *ou = u, *ov = v;
        if (!eng.process_yuv420p_320x256(y, 320, u, 160, v, 160, oy, ou, ov, t)) { oy = y; ou = u; ov = v; }
        std::fwrite(oy, 1, 320 * 256, stdout);
        std::fwrite(ou, 1, 160 * 128, stdout);
        std::fwrite(ov, 1, 160 * 128, stdout);
        t += 1.0 / 24;
    }
    const auto st = eng.get_status();
    std::cerr << argv[1] << '/' << argv[2] << ": " << st.frames_themed << " themed, " << st.frames_passthrough << " untouched, trigger '"
              << st.active_trigger << "'\n";
}
