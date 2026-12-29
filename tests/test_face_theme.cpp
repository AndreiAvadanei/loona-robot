// Face themes. Without arguments: triggers and saved settings. With <yuv_dir> <out_bmp_dir>: also renders every theme
// to BMP files from raw YUV420P 320x256 frames of the real animations, and checks that full scenes stay untouched.
#include "loona_hal/face_theme_engine.hpp"

#include <unistd.h>

#include <chrono>
#include <cstdio>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

using namespace loona_hal;

static bool load_raw_yuv420p(const std::string& path, std::vector<uint8_t>& buf) {
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs.is_open()) return false;
    buf.assign(std::istreambuf_iterator<char>(ifs), std::istreambuf_iterator<char>());
    return buf.size() == 320U * 256U * 3U / 2U;
}

static bool save_bytes(const std::string& path, const std::vector<uint8_t>& data) {
    std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
    if (!ofs.is_open()) return false;
    ofs.write(reinterpret_cast<const char*>(data.data()), static_cast<std::streamsize>(data.size()));
    return static_cast<bool>(ofs);
}

int main(int argc, char** argv) {
    if (argc != 1 && argc != 3) {
        std::cerr << "Usage: test_face_theme [<yuv_dir> <out_bmp_dir>]\n";
        return 1;
    }
    const bool render = argc == 3;
    const std::string yuv_dir = render ? argv[1] : "";
    const std::string out_dir = render ? argv[2] : "/tmp";

    const char* clips[] = {
        "AST_F_heart_1",      // Open stock eyes
        "F_give_me_five_6_1", // Happy curved squint arcs
        "AST_ufo",            // Eyes + cyan/green UFO prop!
        "L_cowboy_3s",        // Full-scene brown hat (must passthrough!)
        "G_seek_2_1",         // Asymmetric wink/squint
    };
    const FacePack packs[] = {
        FacePack::CyberVisor,
        FacePack::KawaiiStar,
        FacePack::NeonFox,
        FacePack::PixelArcade,
        FacePack::Classic,
    };
    const FacePalette pals[] = {
        FacePalette::Turquoise,
        FacePalette::Violet,
        FacePalette::Sakura,
        FacePalette::Emerald,
        FacePalette::Solar,
        FacePalette::Rainbow,
    };

    // 1. Render all 4 themed packs in signature Turquoise + pack-paired hero colors on every real clip
    double total_us = 0.0;
    int total_runs = 0;

    for (const char* cname : clips) {
        if (!render) break;
        std::vector<uint8_t> raw;
        if (!load_raw_yuv420p(yuv_dir + "/" + cname + ".yuv", raw)) {
            std::cerr << "SKIP missing " << cname << ".yuv\n";
            continue;
        }
        const uint8_t* sy = raw.data();
        const uint8_t* su = sy + 320 * 256;
        const uint8_t* sv = su + 160 * 128;

        // Also save untouched original BMP for side-by-side comparison
        {
            FaceThemeEngine eng;
            FaceThemeConfig cfg;
            cfg.pack = FacePack::Classic;
            cfg.palette = FacePalette::Original;
            cfg.mode = FaceThemeMode::Fixed;
            eng.set_config(cfg);
            const uint8_t *oy, *ou, *ov;
            eng.process_yuv420p_320x256(sy, 320, su, 160, sv, 160, oy, ou, ov, 1.5);
            std::vector<uint8_t> bmp;
            eng.get_preview_bmp(bmp);
            save_bytes(out_dir + "/" + cname + "_original.bmp", bmp);
        }

        for (FacePack pk : packs) {
            FacePalette pal = FacePalette::Turquoise;
            if (pk == FacePack::KawaiiStar) pal = FacePalette::Sakura;
            if (pk == FacePack::NeonFox)    pal = FacePalette::Violet;
            if (pk == FacePack::PixelArcade) pal = FacePalette::Emerald;
            if (pk == FacePack::Classic)    pal = FacePalette::Turquoise;

            FaceThemeEngine eng;
            FaceThemeConfig cfg;
            cfg.pack = pk;
            cfg.palette = pal;
            cfg.mode = FaceThemeMode::Fixed;
            eng.set_config(cfg);

            // Warm 3 frames so EMA morph settles just like live 24fps playback
            const uint8_t *oy = nullptr, *ou = nullptr, *ov = nullptr;
            auto t0 = std::chrono::steady_clock::now();
            for (int f = 0; f < 5; ++f) {
                eng.process_yuv420p_320x256(sy, 320, su, 160, sv, 160, oy, ou, ov, 2.0 + f * 0.042);
            }
            auto t1 = std::chrono::steady_clock::now();
            double per_frame_us = std::chrono::duration<double, std::micro>(t1 - t0).count() / 5.0;
            total_us += per_frame_us;
            ++total_runs;

            std::vector<uint8_t> bmp;
            eng.get_preview_bmp(bmp);
            save_bytes(out_dir + "/" + cname + "_" + face_pack_to_str(pk) + ".bmp", bmp);

            // Verify Cowboy full-scene stayed untouched passthrough!
            if (std::string(cname) == "L_cowboy_3s") {
                const auto st = eng.get_status();
                if (st.frames_passthrough != 5) {
                    std::cerr << "FAIL: L_cowboy_3s was NOT protected by full-scene guard!\n";
                    return 2;
                }
            }
        }
    }

    // 2. Render all 6 palettes on AST_F_heart_1 with CyberVisor so we verify Turquoise + all colors visually!
    {
        std::vector<uint8_t> raw;
        if (render && load_raw_yuv420p(yuv_dir + "/AST_F_heart_1.yuv", raw)) {
            const uint8_t* sy = raw.data();
            const uint8_t* su = sy + 320 * 256;
            const uint8_t* sv = su + 160 * 128;
            for (FacePalette pal : pals) {
                FaceThemeEngine eng;
                FaceThemeConfig cfg;
                cfg.pack = FacePack::CyberVisor;
                cfg.palette = pal;
                cfg.mode = FaceThemeMode::Fixed;
                eng.set_config(cfg);
                const uint8_t *oy = nullptr, *ou = nullptr, *ov = nullptr;
                for (int f = 0; f < 5; ++f)
                    eng.process_yuv420p_320x256(sy, 320, su, 160, sv, 160, oy, ou, ov, 2.5 + f * 0.042);
                std::vector<uint8_t> bmp;
                eng.get_preview_bmp(bmp);
                save_bytes(out_dir + "/palette_" + face_palette_to_str(pal) + ".bmp", bmp);
            }
        }
    }

    // 3. Test trigger resolution + persistence + randomize_now
    {
        FaceThemeEngine eng;
        FaceRuntimeContext ctx;
        ctx.battery_pct = 80;
        eng.update_runtime_context(ctx);
        // Petting alternates between the two cute packs
        for (FacePack want : {FacePack::SuperKitty, FacePack::KawaiiStar}) {
            eng.notify_petting();
            const auto st = eng.get_status();
            if (st.active_trigger != "petting" || st.effective_pack != want || st.effective_palette != FacePalette::Sakura) {
                std::cerr << "FAIL: petting trigger mismatch: " << eng.status_to_json() << "\n";
                return 3;
            }
        }
        FaceThemeConfig cfg;
        cfg.pack = FacePack::PixelArcade;
        cfg.palette = FacePalette::Emerald;
        cfg.mode = FaceThemeMode::Fixed;
        eng.set_config(cfg);
        const std::string saved = out_dir + "/test_theme_" + std::to_string(::getpid()) + ".json";
        FaceThemeEngine eng2;
        const bool restored = eng.save_json_file(saved) && eng2.load_json_file(saved);
        ::unlink(saved.c_str());
        if (!restored || eng2.get_config().pack != cfg.pack || eng2.get_config().palette != cfg.palette) {
            std::cerr << "FAIL: saved theme did not come back: " << eng2.status_to_json() << "\n";
            return 4;
        }
        auto r = eng2.randomize_now();
        std::cout << "[PASS] Trigger & JSON persistence & randomize_now -> "
                  << face_pack_to_str(r.pack) << " / " << face_palette_to_str(r.palette) << "\n";
    }

    std::cout << "[PASS] Rendered " << total_runs << " pack/clip tests, host avg = "
              << (total_us / std::max(1, total_runs)) << " us/frame\n";
    return 0;
}
