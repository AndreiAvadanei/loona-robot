#include "loona_hal/alg_registry.hpp"
#include "loona_hal/ipc_server.hpp"
#include "loona_hal/spi_protocol.hpp"
#include "rootfs.hpp"

#include <chrono>
#include <cmath>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <string>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
#include <vector>

using namespace loona_hal;

namespace {

int g_fail = 0;

void check(bool cond, const char* msg) {
    if (!cond) {
        std::fprintf(stderr, "[FAIL] %s\n", msg);
        ++g_fail;
    } else {
        std::printf("[PASS] %s\n", msg);
    }
}

pid_t spawn_proc(const std::vector<std::string>& args) {
    pid_t pid = ::fork();
    if (pid == 0) {
        std::vector<char*> argv;
        argv.reserve(args.size() + 1);
        for (const auto& s : args) argv.push_back(const_cast<char*>(s.c_str()));
        argv.push_back(nullptr);
        ::execv(argv[0], argv.data());
        std::perror("execv");
        _exit(127);
    }
    return pid;
}

void stop_proc(pid_t pid) {
    if (pid <= 0) return;
    ::kill(pid, SIGTERM);
    int status = 0;
    for (int i = 0; i < 40; ++i) {
        if (::waitpid(pid, &status, WNOHANG) == pid) return;
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    ::kill(pid, SIGKILL);
    ::waitpid(pid, &status, 0);
}

} // namespace

int main(int argc, char** argv) {
    if (argc < 3) {
        std::fprintf(stderr, "Usage: %s <loona-hald> <loona-perceptiond> [material.db] [materials_dir]\n", argv[0]);
        return 2;
    }
    const std::string hald_bin = argv[1];
    const std::string perc_bin = argv[2];
    const std::string db_path = (argc >= 4)
        ? argv[3]
        : robot_materials() + "/material.db";
    const std::string mat_dir = (argc >= 5)
        ? argv[4]
        : robot_materials();
    if (!have_robot_file(db_path, "both daemons together")) return 0;

    const int pid_tag = static_cast<int>(::getpid());
    const std::string hald_sock = "/tmp/test_loona_hald_" + std::to_string(pid_tag) + ".sock";
    const std::string perc_sock = "/tmp/test_loona_perc_" + std::to_string(pid_tag) + ".sock";
    const std::string shm_vivid = "/tmp/test_loona_vivid_" + std::to_string(pid_tag) + ".bin";

    pid_t hald_pid = spawn_proc({
        hald_bin, "--mock-hw", "--socket", hald_sock,
        "--db", db_path, "--materials", mat_dir,
        "--playback-scale", "0.02", "--seed", "7"
    });
    check(hald_pid > 0, "Spawned loona-hald --mock-hw");

    IpcClient hald_cli;
    check(hald_cli.connect(hald_sock, 4000), "Connected IPC client to loona-hald Unix socket");

    pid_t perc_pid = spawn_proc({
        perc_bin, "--mock-perception",
        "--hald-socket", hald_sock,
        "--ctl-socket", perc_sock,
        "--shm-vivid", shm_vivid
    });
    check(perc_pid > 0, "Spawned loona-perceptiond --mock-perception");

    IpcClient perc_cli;
    check(perc_cli.connect(perc_sock, 4000), "Connected IPC client to loona-perceptiond Unix socket");

    // 1. Verify boot + automatic mock playback progression (121 -> idle)
    std::string reply;
    check(hald_cli.request("{\"id\":1,\"cmd\":\"get_state\"}", reply, 1000), "hald get_state RPC");
    bool ok = false;
    int64_t mode_id = 0, play_cnt = 0;
    check(json_mini::get_bool(reply, "ok", ok) && ok &&
              json_mini::get_int64(reply, "mode_id", mode_id) && mode_id == 1,
          "loona-hald booted cleanly in mode 1 (Ground)");

    // Wait briefly for fast mock playback (0.005x) to finish 1211 -> 1212 -> idle
    std::this_thread::sleep_for(std::chrono::milliseconds(200));
    bool pf_en = false;
    check(hald_cli.request("{\"id\":2,\"cmd\":\"get_state\"}", reply, 1000) &&
              json_mini::get_int64(reply, "playback_count", play_cnt) && play_cnt >= 2 &&
              json_mini::get_bool(reply, "pick_fall_enabled", pf_en) && pf_en,
          "Mock playback chains 99999 completions and MCU pick/fall detection is enabled in Ground");

    // 2. Verify end-to-end loona-perceptiond -> loona-hald NavigationWrite actuator RPC
    //    Re-enter Ground natural idle (111..119, all handle 20008 cliff) and pause mock playback
    //    so test assertions are 100% deterministic regardless of host scheduling speed.
    hald_cli.request("{\"id\":8,\"cmd\":\"switch_mode\",\"mode_id\":60}", reply, 1000);
    hald_cli.request("{\"id\":9,\"cmd\":\"switch_mode\",\"mode_id\":1}", reply, 1000);
    hald_cli.request("{\"id\":10,\"cmd\":\"stop\"}", reply, 1000);
    check(perc_cli.request("{\"id\":11,\"cmd\":\"inject_nav_write\",\"write_cmd\":1,\"data_hex\":\"c800\"}",
                           reply, 1000),
          "perceptiond inject_nav_write(WheelLeft=200) succeeded");
    int64_t wheel_l = 0;
    check(hald_cli.request("{\"id\":12,\"cmd\":\"get_state\"}", reply, 1000) &&
              json_mini::get_int64(reply, "wheel_l", wheel_l) && wheel_l == 200,
          "NavigationWrite wheel speed bridged perceptiond -> hald (wheel_l == 200)");

    // 3. Verify end-to-end NavigationWrite event (WRITE_CMD 8 = EDGE cliff -> 20008 -> state 1901..1903)
    int64_t handled_before = 0, handled_after = 0;
    hald_cli.request("{\"id\":13,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_int64(reply, "events_handled", handled_before);
    check(perc_cli.request("{\"id\":14,\"cmd\":\"inject_nav_write\",\"write_cmd\":8,\"data_hex\":\"0100\"}",
                           reply, 1000),
          "perceptiond inject_nav_write(CLIFF=1 -> 20008) succeeded");
    // inject_nav_write -> on_event -> hald inject_event is synchronous; verify immediately
    int64_t cliff_state = 0;
    hald_cli.request("{\"id\":15,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_int64(reply, "events_handled", handled_after);
    json_mini::get_int64(reply, "state_id", cliff_state);
    check(handled_after > handled_before && (cliff_state == 1901 || cliff_state == 1902 || cliff_state == 1903),
          "Cliff event 20008 bridged perceptiond -> hald BehaviorEngine -> edge state 1901..1903");

    // 4. Verify VividEyes (alg_id=7 via real material.db rsp_id=912311) zero-copy SHM 320x240 NV12 pipeline!
    check(hald_cli.request("{\"id\":18,\"cmd\":\"play_rsp\",\"rsp_id\":912311}", reply, 1000),
          "hald play_rsp(912311, alg_id=7 VividEyes) succeeded");
    std::this_thread::sleep_for(std::chrono::milliseconds(160));
    int64_t vivid_frames = 0;
    hald_cli.request("{\"id\":19,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_int64(reply, "vivideyes_frames", vivid_frames);
    check(vivid_frames >= 2,
          "VividEyes (alg_id=7) streamed 320x240 NV12 frames via SHM from perceptiond -> hald");

    // 5. Verify KWS + DOA via hald inject_inner. The wheels of step 2 may have turned the body a little.
    int64_t yaw_before = 0, yaw = 0;
    hald_cli.request("{\"id\":17,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_int64(reply, "imu_yaw", yaw_before);
    check(hald_cli.request("{\"id\":20,\"cmd\":\"inject_inner\",\"inner_code\":400110,\"score\":0.96,\"doa_raw\":135}",
                           reply, 1000),
          "hald inject_inner KWS(0.96, doa=135) succeeded");
    hald_cli.request("{\"id\":21,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_int64(reply, "mode_id", mode_id);
    json_mini::get_int64(reply, "imu_yaw", yaw);
    check(mode_id == 4 && (yaw - yaw_before + 720) % 360 == 90,
          "KWS(0.96) + DOA(135) switched hald to Voice mode 4 and turned body +90 deg");

    // 5. Verify perceptiond status & safe stop + audit regression tests
    // 5a. Regression M6.7 + H13: json_mini string escapes, nesting depth, strict number/bool/NaN guards
    {
        std::string fake = R"({"path":"/tmp/\"cmd\":\"evil\"","nested":{"cmd":"inner","id":999},"cmd":"real_cmd","id":77})";
        std::string parsed_cmd;
        int64_t parsed_id = 0;
        check(json_mini::get_string(fake, "cmd", parsed_cmd) && parsed_cmd == "real_cmd" &&
                  json_mini::get_int64(fake, "id", parsed_id) && parsed_id == 77,
              "json_mini ignores embedded string keys AND nested-object key shadowing (M6.7+H13)");

        double dv = 0.0;
        int64_t iv = 0;
        bool bv = false;
        check(!json_mini::get_double(R"({"x":NaN})", "x", dv) &&
                  !json_mini::get_double(R"({"x":Infinity})", "x", dv) &&
                  !json_mini::get_double(R"({"x":0x1p4})", "x", dv) &&
                  !json_mini::get_int64(R"({"x":12.5})", "x", iv) &&
                  !json_mini::get_int64(R"({"x":12abc})", "x", iv) &&
                  !json_mini::get_bool(R"({"x":truex})", "x", bv),
              "json_mini rejects NaN/Infinity/hex floats, float-as-int, and trailing token junk (H13)");

        std::string ctrl_orig = std::string("a\x07") + "b\tc\nd";
        std::string ctrl_json = "{\"s\":\"" + json_mini::escape(ctrl_orig) + "\"}";
        std::string ctrl_dec;
        check(json_mini::get_string(ctrl_json, "s", ctrl_dec) && ctrl_dec == ctrl_orig &&
                  json_mini::to_hex(nullptr, 4).empty(),
              "json_mini round-trips \\u00XX control chars and guards to_hex(nullptr) (H13)");
    }

    // 5a2. Regression H11 + M4 + H6: IpcServer refuses hijacking live socket; negative IDs rejected; READ_CMD 5 works
    {
        IpcServer hijack;
        check(!hijack.start(hald_sock, [](const std::string&, bool&) { return std::string("{}"); }),
              "IpcServer::start refuses to hijack/unlink a live running daemon socket (H11)");
        std::string neg_rep;
        bool neg_ok = true;
        check(hald_cli.request("{\"id\":19,\"cmd\":\"switch_mode\",\"mode_id\":-5}", neg_rep, 1000) &&
                  json_mini::get_bool(neg_rep, "ok", neg_ok) && !neg_ok,
              "hald switch_mode rejects negative mode_id (M4)");
        std::string r5_rep;
        bool r5_ok = false;
        std::string r5_hex;
        check(hald_cli.request("{\"id\":21,\"cmd\":\"mcu_read\",\"read_cmd\":5}", r5_rep, 1000) &&
                  json_mini::get_bool(r5_rep, "ok", r5_ok) && r5_ok &&
                  json_mini::get_string(r5_rep, "data_hex", r5_hex) && r5_hex.size() == 24,
              "hald mcu_read(5) returns 12-byte teleop click payload (H6)");

        // Regression W5: mcu_write wcmd 29, 30, 0x1047 succeed; stray alias wcmd 48 returns ok=false
        std::string w_rep;
        bool w_ok = false;
        check(hald_cli.request("{\"id\":211,\"cmd\":\"mcu_write\",\"write_cmd\":29,\"data_hex\":\"0100\"}", w_rep, 1000) &&
                  json_mini::get_bool(w_rep, "ok", w_ok) && w_ok &&
                  hald_cli.request("{\"id\":212,\"cmd\":\"mcu_write\",\"write_cmd\":30,\"data_hex\":\"0100\"}", w_rep, 1000) &&
                  json_mini::get_bool(w_rep, "ok", w_ok) && w_ok &&
                  hald_cli.request("{\"id\":213,\"cmd\":\"mcu_write\",\"write_cmd\":4167,\"data_hex\":\"01\"}", w_rep, 1000) &&
                  json_mini::get_bool(w_rep, "ok", w_ok) && w_ok,
              "hald mcu_write accepts wcmd 29, 30 (SPI 0x01 22B), and 0x1047 (FollowMode) (W5)");
        w_ok = true;
        check(hald_cli.request("{\"id\":214,\"cmd\":\"mcu_write\",\"write_cmd\":48,\"data_hex\":\"01\"}", w_rep, 1000) &&
                  json_mini::get_bool(w_rep, "ok", w_ok) && !w_ok,
              "hald mcu_write rejects removed stray alias wcmd 48 (collision with WRITE_CMD 48) (W5)");

        // Regression W6: settings/volume/low_battery_config IPC + game/IMUCorrection mcu_read/mcu_write bridges
        std::string cfg_rep;
        bool cfg_ok = false;
        int64_t got_br = 0, got_vol = 0;
        check(hald_cli.request("{\"id\":215,\"cmd\":\"set_brightness\",\"brightness\":75}", cfg_rep, 1000) &&
                  json_mini::get_bool(cfg_rep, "ok", cfg_ok) && cfg_ok &&
                  hald_cli.request("{\"id\":216,\"cmd\":\"get_brightness\"}", cfg_rep, 1000) &&
                  json_mini::get_int64(cfg_rep, "brightness", got_br) && got_br == 75 &&
                  hald_cli.request("{\"id\":217,\"cmd\":\"set_volume\",\"volume\":42}", cfg_rep, 1000) &&
                  json_mini::get_bool(cfg_rep, "ok", cfg_ok) && cfg_ok &&
                  hald_cli.request("{\"id\":218,\"cmd\":\"get_volume\"}", cfg_rep, 1000) &&
                  json_mini::get_int64(cfg_rep, "volume", got_vol) && got_vol == 42 &&
                  hald_cli.request("{\"id\":219,\"cmd\":\"set_low_battery_config\",\"recharge_battery\":25,\"is_auto_drive_out\":1}", cfg_rep, 1000) &&
                  json_mini::get_bool(cfg_rep, "ok", cfg_ok) && cfg_ok &&
                  hald_cli.request("{\"id\":220,\"cmd\":\"get_low_battery_config\"}", cfg_rep, 1000) &&
                  cfg_rep.find("\"recharge_battery\":25") != std::string::npos,
              "hald set/get brightness, volume, and low_battery_config IPC commands work cleanly (W6)");
        std::string im_rep, im_hex;
        bool im_ok = false;
        check(hald_cli.request("{\"id\":221,\"cmd\":\"mcu_read\",\"read_cmd\":4150}", im_rep, 1000) &&
                  json_mini::get_bool(im_rep, "ok", im_ok) && im_ok &&
                  json_mini::get_string(im_rep, "data_hex", im_hex) && im_hex.size() == 8 &&
                  hald_cli.request("{\"id\":222,\"cmd\":\"mcu_write\",\"write_cmd\":4105,\"data_hex\":\"1e000000\"}", im_rep, 1000) &&
                  json_mini::get_bool(im_rep, "ok", im_ok) && im_ok &&
                  hald_cli.request("{\"id\":223,\"cmd\":\"mcu_write\",\"write_cmd\":4117,\"data_hex\":\"0000\"}", im_rep, 1000) &&
                  json_mini::get_bool(im_rep, "ok", im_ok) && im_ok &&
                  hald_cli.request("{\"id\":224,\"cmd\":\"mcu_write\",\"write_cmd\":4138,\"data_hex\":\"2c012c01\"}", im_rep, 1000) &&
                  json_mini::get_bool(im_rep, "ok", im_ok) && im_ok,
              "hald mcu_read(0x1036) & mcu_write(0x1009, 0x1015, 0x102a) for Game/IMUCorrection succeed (W6)");

        // Regression A15: exact payload length checks + 0x102a routes through clamped set_waist_angles
        int64_t wst_l = 0, wst_r = 0;
        hald_cli.request("{\"id\":225,\"cmd\":\"get_state\"}", im_rep, 1000);
        json_mini::get_int64(im_rep, "waist_l", wst_l);
        json_mini::get_int64(im_rep, "waist_r", wst_r);
        bool bad1 = true, bad2 = true, bad3 = true, bad4 = true;
        hald_cli.request("{\"id\":226,\"cmd\":\"mcu_write\",\"write_cmd\":4097,\"data_hex\":\"0102\"}", im_rep, 1000);
        json_mini::get_bool(im_rep, "ok", bad1);
        hald_cli.request("{\"id\":227,\"cmd\":\"mcu_write\",\"write_cmd\":4105,\"data_hex\":\"010203040506\"}", im_rep, 1000);
        json_mini::get_bool(im_rep, "ok", bad2);
        hald_cli.request("{\"id\":228,\"cmd\":\"mcu_write\",\"write_cmd\":4117,\"data_hex\":\"01\"}", im_rep, 1000);
        json_mini::get_bool(im_rep, "ok", bad3);
        hald_cli.request("{\"id\":229,\"cmd\":\"mcu_write\",\"write_cmd\":4138,\"data_hex\":\"2c012c010000\"}", im_rep, 1000);
        json_mini::get_bool(im_rep, "ok", bad4);
        check(wst_l == 300 && wst_r == 300 && !bad1 && !bad2 && !bad3 && !bad4,
              "hald mcu_write enforces exact payload lengths & routes 0x102a through clamped set_waist_angles (A15)");

        // Regression A20: set_low_battery_config accepts nested {"config": {...}} payload
        std::string nl_rep;
        bool nl_ok = false;
        int64_t nl_rb = 0;
        check(hald_cli.request("{\"id\":230,\"cmd\":\"set_low_battery_config\",\"config\":{\"recharge_battery\":27}}",
                               nl_rep, 1000) &&
                  json_mini::get_bool(nl_rep, "ok", nl_ok) && nl_ok &&
                  nl_rep.find("\"recharge_battery\":27") != std::string::npos &&
                  hald_cli.request("{\"id\":231,\"cmd\":\"get_low_battery_config\"}", nl_rep, 1000) &&
                  nl_rep.find("\"recharge_battery\":27") != std::string::npos,
              "hald set_low_battery_config supports nested {\"config\":{...}} JSON payload (A20)");
        (void)nl_rb;

        // Regression A15 + A20 + B9: CHARGE_FG does NOT inflate vivideyes_frames, broadcasts charge_status ok=true,
        // and set_brightness while display is blanked in SLEEP does NOT un-blank LCD!
        IpcClient chg_sub;
        std::string csub_rep;
        check(chg_sub.connect(hald_sock, 1000) &&
                  chg_sub.request("{\"id\":232,\"cmd\":\"subscribe\"}", csub_rep, 1000),
              "Connected charge_status subscriber to hald");
        int64_t vf_before = 0, vf_after = 0;
        hald_cli.request("{\"id\":233,\"cmd\":\"get_state\"}", im_rep, 1000);
        json_mini::get_int64(im_rep, "vivideyes_frames", vf_before);
        hald_cli.request("{\"id\":234,\"cmd\":\"switch_mode\",\"mode_id\":18000,\"param_hex\":\"00\"}", im_rep, 1000);
        bool saw_charge_status_ok = false;
        for (int k = 0; k < 8; ++k) {
            std::string evl;
            if (!chg_sub.recv_line(evl, 200)) break;
            if (evl.find("\"event\":\"charge_status\"") != std::string::npos &&
                evl.find("\"ok\":true") != std::string::npos) {
                saw_charge_status_ok = true;
                break;
            }
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(60));
        bool chg_lpm = false;
        hald_cli.request("{\"id\":235,\"cmd\":\"get_state\"}", im_rep, 1000);
        json_mini::get_int64(im_rep, "vivideyes_frames", vf_after);
        json_mini::get_bool(im_rep, "low_power_mode", chg_lpm);
        check(saw_charge_status_ok && vf_after == vf_before && chg_lpm,
              "CHARGE_FG broadcasts charge_status(ok=true), enables low_power_mode & does NOT inflate vivideyes_frames (A15+B9)");
        {
            std::string pstat_chg, snap_chg;
            bool cam_sl_chg = false;
            bool snap_ok = true;
            std::string snap_err;
            check(perc_cli.request("{\"id\":2351,\"cmd\":\"status\"}", pstat_chg, 1000) &&
                      json_mini::get_bool(pstat_chg, "camera_sleeping", cam_sl_chg) && cam_sl_chg &&
                      perc_cli.request("{\"id\":2352,\"cmd\":\"capture_snapshot\",\"path\":\"/tmp/test_chg_snap.jpg\"}",
                                       snap_chg, 1000) &&
                      json_mini::get_bool(snap_chg, "ok", snap_ok) && !snap_ok &&
                      json_mini::get_string(snap_chg, "err", snap_err) && snap_err == "camera_suspended",
                  "CHARGE_FG powers down camera in loona-perceptiond (camera_sleeping=true, snapshot blocked)");
        }
        chg_sub.close();

        // Enter SLEEP (display blanked -> lcd_brightness=0), then set_brightness(55) must keep lcd_brightness=0
        // while get_brightness still returns logical saved brightness==55 & display_powered==false!
        // Also verify perceptiond received tof_sleep(sleeping=true) during SLEEP and false on wake!
        hald_cli.request("{\"id\":236,\"cmd\":\"switch_mode\",\"mode_id\":16000}", im_rep, 1000);
        std::this_thread::sleep_for(std::chrono::milliseconds(60));
        bool tof_sl = false;
        bool cam_sl = false;
        std::string pstat;
        check(perc_cli.request("{\"id\":2361,\"cmd\":\"status\"}", pstat, 1000) &&
                  json_mini::get_bool(pstat, "tof_sleeping", tof_sl) && tof_sl &&
                  json_mini::get_bool(pstat, "camera_sleeping", cam_sl) && cam_sl,
              "Entering SLEEP keeps tof_sleep=true and camera_sleeping=true in loona-perceptiond");
        bool sb_ok = false;
        bool dp_on = true;
        int64_t sleep_br = -1, saved_br = -1;
        check(hald_cli.request("{\"id\":237,\"cmd\":\"set_brightness\",\"brightness\":55}", im_rep, 1000) &&
                  json_mini::get_bool(im_rep, "ok", sb_ok) && sb_ok &&
                  hald_cli.request("{\"id\":238,\"cmd\":\"get_state\"}", im_rep, 1000) &&
                  json_mini::get_int64(im_rep, "lcd_brightness", sleep_br) && sleep_br == 0 &&
                  hald_cli.request("{\"id\":2381,\"cmd\":\"get_brightness\"}", im_rep, 1000) &&
                  json_mini::get_int64(im_rep, "brightness", saved_br) && saved_br == 55 &&
                  json_mini::get_bool(im_rep, "display_powered", dp_on) && !dp_on,
              "set_brightness during SLEEP keeps blanked LCD at 0 while get_brightness returns saved 55 (A20+Pass-2 M6)");
        hald_cli.request("{\"id\":239,\"cmd\":\"switch_mode\",\"mode_id\":1}", im_rep, 1000);
        std::this_thread::sleep_for(std::chrono::milliseconds(60));
        int64_t woke_br = -1;
        bool woke_lpm = true;
        tof_sl = true;
        cam_sl = true;
        check(hald_cli.request("{\"id\":240,\"cmd\":\"get_state\"}", im_rep, 1000) &&
                  json_mini::get_int64(im_rep, "lcd_brightness", woke_br) && woke_br == 55 &&
                  json_mini::get_bool(im_rep, "low_power_mode", woke_lpm) && !woke_lpm &&
                  perc_cli.request("{\"id\":2401,\"cmd\":\"status\"}", pstat, 1000) &&
                  json_mini::get_bool(pstat, "tof_sleeping", tof_sl) && !tof_sl &&
                  json_mini::get_bool(pstat, "camera_sleeping", cam_sl) && !cam_sl,
              "Waking from SLEEP restores brightness==55, disables low_power_mode & wakes ToF+camera in perceptiond");

        // Pass-2 Regression H-HALD4: truncated SHM file must return ok=false with ZERO SIGBUS crash!
        {
            const std::string trunc_shm = "/tmp/test_loona_trunc_" + std::to_string(static_cast<long>(::getpid())) + ".bin";
            int tfd = ::open(trunc_shm.c_str(), O_RDWR | O_CREAT | O_TRUNC, 0660);
            bool trunc_handled = false;
            if (tfd >= 0) {
                (void)::ftruncate(tfd, 320 * 240 * 3 / 2);
                std::string trep;
                bool tok1 = false, tok2 = true;
                hald_cli.request("{\"id\":241,\"cmd\":\"vivideyes_shm\",\"path\":\"" + trunc_shm + "\",\"slot\":0,\"gen\":99}",
                                 trep, 1000);
                json_mini::get_bool(trep, "ok", tok1);
                // Now truncate cached SHM to 0 bytes and request again -> MUST NOT SIGBUS!
                (void)::ftruncate(tfd, 0);
                hald_cli.request("{\"id\":242,\"cmd\":\"vivideyes_shm\",\"path\":\"" + trunc_shm + "\",\"slot\":0,\"gen\":99}",
                                 trep, 1000);
                json_mini::get_bool(trep, "ok", tok2);
                ::close(tfd);
                ::unlink(trunc_shm.c_str());
                trunc_handled = (tok1 && !tok2);
            }
            check(trunc_handled,
                  "VividShmCache handles truncated SHM file cleanly via pread without SIGBUS crash (Pass-2 H4)");
        }

        // Pass-2 Regression L-HALD5 + L-IPC5: set_personality preserves omitted version_flag & clamps behavior;
        // json_mini rejects embedded NUL delimiter bypass and '+1' bool!
        {
            std::string prep;
            int64_t tb = -1;
            hald_cli.request("{\"id\":243,\"cmd\":\"set_personality\",\"behavior\":1,\"version_flag\":1}", prep, 1000);
            hald_cli.request("{\"id\":244,\"cmd\":\"set_personality\",\"behavior\":999}", prep, 1000);
            hald_cli.request("{\"id\":245,\"cmd\":\"get_state\"}", prep, 1000);
            json_mini::get_int64(prep, "target_behavior", tb);
            check(tb == 12,
                  "set_personality clamps behavior=999->2 and preserves omitted version_flag=1 -> target_behavior=12 (Pass-2 L5)");
            hald_cli.request("{\"id\":246,\"cmd\":\"set_personality\",\"behavior\":0,\"version_flag\":0}", prep, 1000);

            bool bplus = false;
            int64_t nul_v = 0;
            const std::string nul_json = std::string("{\"id\":1") + '\0' + "junk}";
            check(!json_mini::get_bool("{\"ok\":+1}", "ok", bplus) &&
                      !json_mini::get_int64(nul_json, "id", nul_v),
                  "json_mini rejects '+1' bool and embedded NUL delimiter bypass (Pass-2 L5)");
        }
    }

    // 5b. Regression: independent wheel_l / wheel_r lock via WRITE_CMD 13 / 14
    check(perc_cli.request("{\"id\":22,\"cmd\":\"inject_nav_write\",\"write_cmd\":13,\"data_hex\":\"01\"}",
                           reply, 1000) &&
              perc_cli.request("{\"id\":23,\"cmd\":\"inject_nav_write\",\"write_cmd\":14,\"data_hex\":\"01\"}",
                               reply, 1000),
          "perceptiond WRITE_CMD 13 & 14 lock left and right wheels independently");
    bool wl_lk = false, wr_lk = false;
    hald_cli.request("{\"id\":24,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_bool(reply, "wheel_l_locked", wl_lk);
    json_mini::get_bool(reply, "wheel_r_locked", wr_lk);
    check(wl_lk && wr_lk, "Both wheel_l_locked and wheel_r_locked remain true independently");
    perc_cli.request("{\"id\":25,\"cmd\":\"inject_nav_write\",\"write_cmd\":13,\"data_hex\":\"00\"}", reply, 1000);
    hald_cli.request("{\"id\":26,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_bool(reply, "wheel_l_locked", wl_lk);
    json_mini::get_bool(reply, "wheel_r_locked", wr_lk);
    check(!wl_lk && wr_lk, "Unlocking left wheel does NOT clobber right wheel lock");
    perc_cli.request("{\"id\":27,\"cmd\":\"inject_nav_write\",\"write_cmd\":14,\"data_hex\":\"00\"}", reply, 1000);

    // 5c. Regression C5: set_motors clamps 64-bit values before int16 cast (40000 -> +1023, NOT negative!)
    check(hald_cli.request("{\"id\":28,\"cmd\":\"set_motors\",\"wheel_l\":40000,\"wheel_r\":-40000}",
                           reply, 1000),
          "hald set_motors accepts out-of-range int64 and clamps safely");
    int64_t wheel_r = 0;
    hald_cli.request("{\"id\":29,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_int64(reply, "wheel_l", wheel_l);
    json_mini::get_int64(reply, "wheel_r", wheel_r);
    check(wheel_l == kWheelDevMax && wheel_r == kWheelDevMin,
          "set_motors clamped 40000/-40000 to +1023/-1024 without int16 wraparound (C5)");

    // 5d. Regression: IpcServer multi-client simultaneous disconnect must not skip/corrupt survivor pfd index
    {
        IpcClient c0, c1, c2, c3;
        check(c0.connect(hald_sock, 1000) && c1.connect(hald_sock, 1000) &&
                  c2.connect(hald_sock, 1000) && c3.connect(hald_sock, 1000),
              "Connected 4 concurrent IPC clients to hald");
        std::string sub_rep;
        check(c3.request("{\"id\":100,\"cmd\":\"subscribe\"}", sub_rep, 1000),
              "Survivor subscriber c3 subscribed to hald events");
        // Drop c0 and c1 simultaneously while RPC survivor c2 and subscriber c3 stay connected
        c0.close();
        c1.close();
        std::this_thread::sleep_for(std::chrono::milliseconds(30));
        std::string c2_rep;
        check(c2.request("{\"id\":101,\"cmd\":\"ping\"}", c2_rep, 1000) &&
                  json_mini::get_bool(c2_rep, "ok", ok) && ok,
              "Survivor RPC client c2 responds cleanly after simultaneous multi-client disconnect");
        // Trigger a mode broadcast and verify survivor subscriber c3 receives it
        hald_cli.request("{\"id\":102,\"cmd\":\"switch_mode\",\"mode_id\":1}", reply, 1000);
        std::string ev_line;
        check(c3.recv_line(ev_line, 1000) && ev_line.find("\"event\"") != std::string::npos,
              "Survivor subscriber c3 still receives live broadcasts after multi-client disconnect");
        c2.close();
        c3.close();
    }

    // 5d2. Regression W4: half-closed (shutdown SHUT_WR) client drains pipelined replies cleanly without spin
    {
        int sfd = ::socket(AF_UNIX, SOCK_STREAM, 0);
        struct sockaddr_un addr {};
        addr.sun_family = AF_UNIX;
        std::strncpy(addr.sun_path, hald_sock.c_str(), sizeof(addr.sun_path) - 1);
        bool hc_ok = false;
        if (sfd >= 0 && ::connect(sfd, reinterpret_cast<struct sockaddr*>(&addr), sizeof(addr)) == 0) {
            const char* reqs = "{\"id\":301,\"cmd\":\"ping\"}\n{\"id\":302,\"cmd\":\"ping\"}\n";
            ssize_t wr = ::write(sfd, reqs, std::strlen(reqs));
            ::shutdown(sfd, SHUT_WR);
            std::string got;
            char buf[512];
            auto dl = std::chrono::steady_clock::now() + std::chrono::milliseconds(1000);
            while (wr > 0 && std::chrono::steady_clock::now() < dl) {
                struct pollfd pfd { sfd, POLLIN, 0 };
                if (::poll(&pfd, 1, 100) <= 0) break;
                ssize_t n = ::read(sfd, buf, sizeof(buf));
                if (n <= 0) break;
                got.append(buf, static_cast<size_t>(n));
            }
            hc_ok = (got.find("\"id\":301") != std::string::npos &&
                     got.find("\"id\":302") != std::string::npos);
        }
        if (sfd >= 0) ::close(sfd);
        check(hc_ok, "IpcServer drains pipelined replies on half-closed (SHUT_WR) client cleanly (W4)");
    }

    // 5d3. Regression W4: rapid back-to-back play_rsp followed immediately by stop coalesces cleanly
    {
        std::string r_tmp;
        hald_cli.request("{\"id\":303,\"cmd\":\"play_rsp\",\"rsp_id\":1211}", r_tmp, 1000);
        hald_cli.request("{\"id\":304,\"cmd\":\"play_rsp\",\"rsp_id\":1212}", r_tmp, 1000);
        bool st_ok = false;
        check(hald_cli.request("{\"id\":305,\"cmd\":\"stop\"}", reply, 1500) &&
                  json_mini::get_bool(reply, "ok", st_ok) && st_ok,
              "hald stop coalesces queued PlayRsp actions cleanly with ok=true (W4)");
    }

    // 5d4. Duplex Voice/GPT Audio + Capture + Broadcast IPC Tests (Step 4)
    {
        IpcClient sub;
        check(sub.connect(hald_sock, 1000), "Intent subscriber connects to hald");
        check(sub.request("{\"id\":400,\"cmd\":\"subscribe\"}", reply, 1000) &&
                  reply.find("\"subscribed\":true") != std::string::npos,
              "Intent subscriber subscribes cleanly");

        // Native Mode 200 (GPT) full state machine transitions via switch_state + inject_event
        int64_t gpt_mode = 0, gpt_state = 0;
        check(hald_cli.request("{\"id\":401,\"cmd\":\"switch_state\",\"state_id\":20041}", reply, 1000) &&
                  json_mini::get_int64(reply, "mode_id", gpt_mode) && gpt_mode == 200 &&
                  json_mini::get_int64(reply, "state_id", gpt_state) && gpt_state == 20041,
              "switch_state(20041) enters native Mode 200 GPT_listen");
        check(hald_cli.request("{\"id\":402,\"cmd\":\"inject_event\",\"event_code\":40100}", reply, 1000) &&
                  json_mini::get_int64(reply, "state_id", gpt_state) && gpt_state == 20051,
              "GPT_listen (20041) + END (40100) -> GPT_analysis (20051)");
        check(hald_cli.request("{\"id\":403,\"cmd\":\"inject_event\",\"event_code\":88891}", reply, 1000) &&
                  json_mini::get_int64(reply, "state_id", gpt_state) && gpt_state == 20061,
              "GPT_analysis (20051) + GPT_VOICE_REPLY (88891) -> GPT_reply (20061)");

        // Play PCM audio via base64 -> audio_status -> audio_done broadcast with matching seq
        // 16000 samples (1.0s @ 16kHz -> ~20ms in mock scale 0.02) of simple non-zero PCM
        std::string b64_pcm(2400, 'A'); // 1800 bytes = 900 samples (valid even base64)
        int64_t tts_seq = 0;
        bool play_ok = false;
        check(hald_cli.request("{\"id\":404,\"cmd\":\"play_audio\",\"pcm_b64\":\"" + b64_pcm +
                                   "\",\"sample_rate\":16000,\"clear\":true}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", play_ok) && play_ok &&
                  json_mini::get_int64(reply, "seq", tts_seq) && tts_seq >= 1,
              "play_audio (pcm_b64) succeeds and returns monotonic seq");

        bool has_mic = false;
        int64_t sr_val = 0;
        check(hald_cli.request("{\"id\":405,\"cmd\":\"audio_status\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "has_mic", has_mic) && has_mic &&
                  json_mini::get_int64(reply, "sample_rate", sr_val) && sr_val == 16000,
              "audio_status reports has_mic=true and sample_rate=16000");

        // Wait for audio_done broadcast with matching seq
        bool saw_audio_done = false;
        std::string ev;
        for (int i = 0; i < 40 && !saw_audio_done; ++i) {
            if (!sub.recv_line(ev, 50)) continue;
            int64_t ev_seq = 0;
            if (ev.find("\"event\":\"audio_done\"") != std::string::npos &&
                json_mini::get_int64(ev, "seq", ev_seq) && ev_seq == tts_seq) {
                saw_audio_done = true;
            }
        }
        check(saw_audio_done, "Subscriber receives audio_done broadcast with matching seq");

        // Wait briefly for 200611 (GPT_got_it intro) -> 200612 (GPT_reply_you_2 loop), where 88895 is gated in material.db
        int64_t cur_rsp = 0;
        for (int i = 0; i < 40; ++i) {
            if (hald_cli.request("{\"id\":4055,\"cmd\":\"get_state\"}", reply, 1000) &&
                json_mini::get_int64(reply, "rsp_id", cur_rsp) && cur_rsp == 200612) {
                break;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(25));
        }
        // GPT reply complete -> GPT_listen (20041) -> quit (49002) -> GPT_out (200401)
        check(hald_cli.request("{\"id\":406,\"cmd\":\"inject_event\",\"event_code\":88895}", reply, 1000) &&
                  json_mini::get_int64(reply, "state_id", gpt_state) && gpt_state == 20041,
              "GPT_reply (20061/200612) + GPT_VOICE_COMPLETE_1 (88895) -> GPT_listen (20041)");
        check(hald_cli.request("{\"id\":407,\"cmd\":\"inject_event\",\"event_code\":49002}", reply, 1000) &&
                  json_mini::get_int64(reply, "state_id", gpt_state) && gpt_state == 200401,
              "GPT_listen (20041) + VC_GPT_QUIT (49002) -> GPT_out (200401)");

        // Mock mic speech -> start_capture -> capture_done + valid WAV file + play_audio(path)
        const std::string wav_path = "/tmp/loona_ipc_test_utt_" + std::to_string(::getpid()) + ".wav";
        ::unlink(wav_path.c_str());
        check(hald_cli.request("{\"id\":408,\"cmd\":\"mock_mic_speech\",\"speech_ms\":360,\"silence_ms\":320,\"amp\":7000}",
                               reply, 1000) &&
                  reply.find("\"ok\":true") != std::string::npos,
              "mock_mic_speech injects synthetic speech + silence");
        int64_t cap_seq = 0;
        check(hald_cli.request("{\"id\":409,\"cmd\":\"start_capture\",\"path\":\"" + wav_path +
                                   "\",\"max_ms\":2500,\"silence_ms\":220,\"min_speech_ms\":180,\"echo_tail_ms\":0}",
                               reply, 1000) &&
                  json_mini::get_int64(reply, "seq", cap_seq) && cap_seq >= 1,
              "start_capture accepts safe /tmp WAV path");

        bool saw_cap_done = false;
        for (int i = 0; i < 60 && !saw_cap_done; ++i) {
            if (!sub.recv_line(ev, 50)) continue;
            int64_t ev_seq = 0;
            bool sp = false;
            if (ev.find("\"event\":\"capture_done\"") != std::string::npos &&
                json_mini::get_int64(ev, "seq", ev_seq) && ev_seq == cap_seq &&
                json_mini::get_bool(ev, "speech_detected", sp) && sp) {
                saw_cap_done = true;
            }
        }
        check(saw_cap_done, "MicCaptureWorker detects speech, ends on VAD silence, and broadcasts capture_done");

        // Verify captured WAV file is readable by play_audio(path) (full capture->playback roundtrip!)
        bool wav_play_ok = false;
        check(hald_cli.request("{\"id\":410,\"cmd\":\"play_audio\",\"path\":\"" + wav_path + "\",\"clear\":true}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", wav_play_ok) && wav_play_ok,
              "play_audio(path) parses and plays the atomically written capture WAV");
        hald_cli.request("{\"id\":411,\"cmd\":\"stop_audio\"}", reply, 1000);
        // Second stop_audio while idle must NOT emit duplicate audio_done!
        hald_cli.request("{\"id\":4111,\"cmd\":\"stop_audio\"}", reply, 1000);
        int audio_done_cnt = 0;
        for (int i = 0; i < 15; ++i) {
            if (!sub.recv_line(ev, 20)) break;
            if (ev.find("\"event\":\"audio_done\"") != std::string::npos) ++audio_done_cnt;
        }
        check(audio_done_cnt <= 1, "stop_audio while idle does not emit duplicate audio_done");
        ::unlink(wav_path.c_str());

        // Verify MicCaptureWorker rejects short 40ms transient click (voiced_ms < 220ms)
        const std::string click_wav = "/tmp/loona_test_click_" + std::to_string(static_cast<long>(::getpid())) + ".wav";
        ::unlink(click_wav.c_str());
        check(hald_cli.request("{\"id\":4112,\"cmd\":\"mock_mic_speech\",\"speech_ms\":40,\"silence_ms\":600,\"amp\":6000}",
                               reply, 1000),
              "mock_mic_speech feeds 40ms transient click + silence");
        bool click_start_ok = false;
        check(hald_cli.request("{\"id\":4113,\"cmd\":\"start_capture\",\"path\":\"" + click_wav +
                               "\",\"max_ms\":600,\"start_timeout_ms\":450,\"silence_ms\":300,"
                               "\"min_speech_ms\":220,\"rms_thresh\":650,\"echo_tail_ms\":0}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", click_start_ok) && click_start_ok,
              "start_capture started for transient click rejection test");
        bool saw_click_done = false, click_detected = true;
        const auto click_deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(3000);
        while (!saw_click_done && std::chrono::steady_clock::now() < click_deadline) {
            if (!sub.recv_line(ev, 50)) continue;
            if (ev.find("\"event\":\"capture_done\"") != std::string::npos &&
                ev.find(click_wav) != std::string::npos) {
                saw_click_done = true;
                (void)json_mini::get_bool(ev, "speech_detected", click_detected);
            }
        }
        check(saw_click_done && !click_detected,
              "MicCaptureWorker rejects 40ms transient click (preroll excluded from voiced_ms)");
        ::unlink(click_wav.c_str());

        // Verify show_screen_nv12 RPC accepts valid 320x240 /tmp NV12 file and rejects path traversal
        const std::string nv12_path = "/tmp/loona_test_screen_" + std::to_string(static_cast<long>(::getpid())) + ".nv12";
        {
            std::vector<uint8_t> nv12(320U * 240U * 3U / 2U, 128);
            FILE* nf = std::fopen(nv12_path.c_str(), "wb");
            check(nf != nullptr && std::fwrite(nv12.data(), 1, nv12.size(), nf) == nv12.size(),
                  "Created 320x240 test NV12 file in /tmp");
            if (nf) std::fclose(nf);
        }
        bool scr_ok = false;
        check(hald_cli.request("{\"id\":4114,\"cmd\":\"show_screen_nv12\",\"path\":\"" + nv12_path + "\"}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", scr_ok) && scr_ok,
              "show_screen_nv12 presents valid 320x240 /tmp NV12 frame");
        scr_ok = true;
        check(hald_cli.request("{\"id\":4115,\"cmd\":\"show_screen_nv12\",\"path\":\"/tmp/../etc/passwd\"}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", scr_ok) && !scr_ok,
              "show_screen_nv12 rejects path traversal outside /tmp");
        ::unlink(nv12_path.c_str());

        // Verify kws_wakeup + sensor_event broadcasts reach subscriber
        hald_cli.request("{\"id\":412,\"cmd\":\"switch_mode\",\"mode_id\":1}", reply, 1000);
        hald_cli.request("{\"id\":413,\"cmd\":\"inject_event\",\"event_code\":12004}", reply, 1000);
        hald_cli.request("{\"id\":414,\"cmd\":\"inject_inner\",\"inner_code\":400110,\"score\":0.92,\"doa_raw\":45}",
                         reply, 1000);
        bool saw_sensor = false, saw_kws = false;
        for (int i = 0; i < 40 && !(saw_sensor && saw_kws); ++i) {
            if (!sub.recv_line(ev, 50)) continue;
            if (ev.find("\"event\":\"sensor_event\"") != std::string::npos &&
                ev.find("\"code\":12004") != std::string::npos) saw_sensor = true;
            if (ev.find("\"event\":\"kws_wakeup\"") != std::string::npos) saw_kws = true;
        }
        check(saw_sensor, "Subscriber receives sensor_event broadcast for PAT_HEAD (12004)");
        check(saw_kws, "Subscriber receives kws_wakeup broadcast for INNER_WAKEUP_CON");
        sub.close();
    }

    // 5d-2. Camera snapshot/stream, Face Enrollment, Prepare Suspend, Pin Alg, Deep Sleep RPC & Mic Stream!
    {
        const std::string snap_jpg = "/tmp/test_loona_snap_" + std::to_string(static_cast<long>(::getpid())) + ".jpg";
        ::unlink(snap_jpg.c_str());
        bool ok_val = false;
        check(perc_cli.request("{\"id\":501,\"cmd\":\"capture_snapshot\",\"path\":\"" + snap_jpg + "\",\"quality\":80}",
                               reply, 2000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "perceptiond capture_snapshot succeeds");
        // Verify written file starts with valid JPEG SOI (0xFF 0xD8) and ends with EOI (0xFF 0xD9)
        {
            FILE* fp = std::fopen(snap_jpg.c_str(), "rb");
            std::vector<uint8_t> jbytes;
            if (fp) {
                uint8_t tmp[512];
                size_t n = 0;
                while ((n = std::fread(tmp, 1, sizeof(tmp), fp)) > 0) {
                    jbytes.insert(jbytes.end(), tmp, tmp + n);
                }
                std::fclose(fp);
            }
            check(jbytes.size() >= 100 && jbytes[0] == 0xFF && jbytes[1] == 0xD8 &&
                      jbytes[jbytes.size() - 2] == 0xFF && jbytes[jbytes.size() - 1] == 0xD9,
                  "capture_snapshot writes valid atomic JPEG (SOI..EOI)");
        }
        ::unlink(snap_jpg.c_str());

        const std::string stream_jpg = "/tmp/test_loona_stream_" + std::to_string(static_cast<long>(::getpid())) + ".jpg";
        ::unlink(stream_jpg.c_str());
        check(perc_cli.request("{\"id\":502,\"cmd\":\"camera_stream\",\"enable\":true,\"path\":\"" + stream_jpg + "\",\"fps\":10,\"quality\":70}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "perceptiond camera_stream start succeeds");
        check(perc_cli.request("{\"id\":503,\"cmd\":\"camera_stream\",\"enable\":false}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "perceptiond camera_stream stop succeeds");
        ::unlink(stream_jpg.c_str());

        int64_t fcode = -99, fcnt = -1;
        check(perc_cli.request("{\"id\":504,\"cmd\":\"face_register\",\"uid\":\"0\",\"timeout_ms\":2000}",
                               reply, 2000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                  json_mini::get_int64(reply, "code", fcode) && fcode == 0,
              "perceptiond face_register succeeds (code==0)");
        check(perc_cli.request("{\"id\":505,\"cmd\":\"face_status\"}", reply, 1000) &&
                  json_mini::get_int64(reply, "facedb_size", fcnt) && fcnt >= 1,
              "perceptiond face_status reports facedb_size >= 1");
        check(perc_cli.request("{\"id\":506,\"cmd\":\"reload_face_roles\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "perceptiond reload_face_roles succeeds");
        check(perc_cli.request("{\"id\":507,\"cmd\":\"face_delete\",\"uid\":\"0\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "perceptiond face_delete succeeds");

        check(perc_cli.request("{\"id\":508,\"cmd\":\"prepare_suspend\",\"suspend\":true}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "perceptiond prepare_suspend(true) succeeds");
        bool cam_sl_keep = false;
        check(perc_cli.request("{\"id\":5081,\"cmd\":\"prepare_suspend\",\"suspend\":false,\"keep_camera_sleep\":true}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                  json_mini::get_bool(reply, "camera_sleeping", cam_sl_keep) && cam_sl_keep,
              "perceptiond prepare_suspend(false, keep_camera_sleep=true) keeps camera asleep");
        check(perc_cli.request("{\"id\":509,\"cmd\":\"prepare_suspend\",\"suspend\":false}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                  json_mini::get_bool(reply, "camera_sleeping", cam_sl_keep) && !cam_sl_keep,
              "perceptiond prepare_suspend(false) wakes camera cleanly");

        // Verify hald pin_alg keeps alg 3 alive & visual gesture 30010 broadcasts as sensor_event
        IpcClient ev_sub;
        check(ev_sub.connect(hald_sock, 1000) &&
                  ev_sub.request("{\"id\":510,\"cmd\":\"subscribe\"}", reply, 1000),
              "Event subscriber connected for pin_alg & mic isolation check");
        check(hald_cli.request("{\"id\":511,\"cmd\":\"pin_alg\",\"alg_id\":3,\"enable\":true}", reply, 1000) &&
                  reply.find("\"alg_id\":3") != std::string::npos,
              "hald pin_alg(3, true) pins Gesture Recognition");
        hald_cli.request("{\"id\":512,\"cmd\":\"inject_event\",\"event_code\":30010}", reply, 1000);
        bool saw_gest = false;
        std::string evline;
        for (int i = 0; i < 20 && !saw_gest; ++i) {
            if (ev_sub.recv_line(evline, 40) &&
                evline.find("\"event\":\"sensor_event\"") != std::string::npos &&
                evline.find("\"code\":30010") != std::string::npos) {
                saw_gest = true;
            }
        }
        check(saw_gest, "hald broadcasts visual gesture 30010 (fist) as observable sensor_event");
        check(hald_cli.request("{\"id\":513,\"cmd\":\"pin_alg\",\"alg_id\":3,\"enable\":false}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "hald pin_alg(3, false) unpins Gesture Recognition");

        // Verify hald set_deep_sleep / get_deep_sleep (incl. charge_deep_sleep) + TOUCH wakeup from SLEEP (Mode 16000)
        bool ds_en = false;
        bool chg_ds = false;
        check(hald_cli.request("{\"id\":514,\"cmd\":\"set_deep_sleep\",\"enable\":true}", reply, 1000) &&
                  json_mini::get_bool(reply, "enabled", ds_en) && ds_en &&
                  json_mini::get_bool(reply, "charge_deep_sleep", chg_ds) && chg_ds,
              "hald set_deep_sleep(true) succeeds with charge_deep_sleep=true");
        check(hald_cli.request("{\"id\":515,\"cmd\":\"get_deep_sleep\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "enabled", ds_en) && ds_en &&
                  json_mini::get_bool(reply, "charge_deep_sleep", chg_ds) && chg_ds,
              "hald get_deep_sleep returns enabled=true & charge_deep_sleep=true");
        check(hald_cli.request("{\"id\":5151,\"cmd\":\"set_deep_sleep\",\"charge_deep_sleep\":false}", reply, 1000) &&
                  json_mini::get_bool(reply, "charge_deep_sleep", chg_ds) && !chg_ds,
              "hald set_deep_sleep toggles charge_deep_sleep=false independently");
        hald_cli.request("{\"id\":5152,\"cmd\":\"set_deep_sleep\",\"charge_deep_sleep\":true}", reply, 1000);
        hald_cli.request("{\"id\":516,\"cmd\":\"set_deep_sleep\",\"enable\":false}", reply, 1000);
        hald_cli.request("{\"id\":517,\"cmd\":\"switch_mode\",\"mode_id\":16000}", reply, 1000);
        hald_cli.request("{\"id\":518,\"cmd\":\"inject_event\",\"event_code\":10004}", reply, 1000);
        int64_t woke_mode = 0;
        hald_cli.request("{\"id\":519,\"cmd\":\"get_state\"}", reply, 1000);
        json_mini::get_int64(reply, "mode_id", woke_mode);
        check(woke_mode == 1, "TOUCH (10004) wakes SLEEP (16000) back to GROUND (1)");

        // Verify hald mic_stream delivers mic_pcm ONLY to kSubMic client (NEVER leaks to normal ev_sub!)
        IpcClient mic_sub;
        check(mic_sub.connect(hald_sock, 1000) &&
                  mic_sub.request("{\"id\":520,\"cmd\":\"mic_stream\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "mic_stream subscription succeeds");
        hald_cli.request("{\"id\":521,\"cmd\":\"mock_mic_speech\",\"speech_ms\":160,\"silence_ms\":120,\"amp\":5000}",
                         reply, 1000);
        bool saw_mic_pcm = false;
        int64_t mic_rms = 0;
        for (int i = 0; i < 30 && !saw_mic_pcm; ++i) {
            if (mic_sub.recv_line(evline, 60) &&
                evline.find("\"event\":\"mic_pcm\"") != std::string::npos &&
                evline.find("\"pcm_b64\":\"") != std::string::npos) {
                json_mini::get_int64(evline, "rms", mic_rms);
                if (mic_rms > 1000) saw_mic_pcm = true;
            }
        }
        check(saw_mic_pcm, "mic_stream delivers 40ms PCM frames with non-zero RMS to mic subscriber");
        bool leaked_to_ev = false;
        while (ev_sub.recv_line(evline, 30)) {
            if (evline.find("\"event\":\"mic_pcm\"") != std::string::npos) leaked_to_ev = true;
        }
        check(!leaked_to_ev, "mic_pcm frames NEVER flood normal event subscribers (channel isolation)");
        check(mic_sub.request("{\"id\":522,\"cmd\":\"stop_mic_stream\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "stop_mic_stream succeeds");
        mic_sub.close();
        ev_sub.close();
    }

    // 5d-3. Native Spatial SLAM RPCs (ToF 8x8 + FastDDS dock in perceptiond; 50 Hz closed-loop motion,
    //       hardware-IMU discrete turns, deadman watchdog, cliff safety interlock, and KWS preemption in hald!)
    {
        bool ok_val = false;
        bool valid_val = false;
        bool dock_vis = false;
        double dock_x = 0.0, dock_y = 0.0;
        int64_t sc_val = 0;

        check(perc_cli.request("{\"id\":601,\"cmd\":\"get_tof\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                  json_mini::get_bool(reply, "valid", valid_val) && valid_val,
              "perceptiond get_tof returns valid default mock 8x8 frame");

        check(perc_cli.request("{\"id\":602,\"cmd\":\"inject_tof\",\"valid\":true,\"sc\":42,"
                               "\"dock_visible\":true,\"dock_x\":0.85,\"dock_y\":-0.18,"
                               "\"fill_d\":1234,\"fill_s\":5}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "perceptiond inject_tof accepts synthetic 8x8 ToF + dock payload");

        check(perc_cli.request("{\"id\":603,\"cmd\":\"get_tof\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                  json_mini::get_int64(reply, "sc", sc_val) && sc_val == 42 &&
                  json_mini::get_bool(reply, "dock_visible", dock_vis) && dock_vis &&
                  json_mini::get_double(reply, "dock_x", dock_x) && dock_x > 0.80 && dock_x < 0.90 &&
                  json_mini::get_double(reply, "dock_y", dock_y) && dock_y < -0.15 && dock_y > -0.21 &&
                  reply.find("1234,1234") != std::string::npos,
              "perceptiond get_tof roundtrips exact injected 8x8 distances & dock pose");

        // Regression test (Bug #5): real FastDDS "charge" schema from SmartPlugin::SendChargeStationResult
        // {"charge_station":{"box":{"x1":...,"x2":...},"distance":<cm>,"angle":<face_deg>},"charge_signA":{...}}
        {
            double rx = 0.0, ry = 0.0;
            // Center box (x_mid=800 -> bearing=0 deg), distance=80 cm -> dist_m = 0.80 + 0.20 = 1.00 m
            const std::string c_center =
                "{\"frame_id\":10,\"charge_signA\":{\"box\":{\"x1\":100,\"x2\":200},\"distance\":40},"
                "\"charge_station\":{\"box\":{\"x1\":600,\"y1\":300,\"x2\":1000,\"y2\":700,\"score\":0.95},"
                "\"distance\":80.0,\"angle\":25.0}}";
            check(parse_charge_json(c_center, rx, ry) &&
                      std::fabs(rx - 1.00) < 1e-3 && std::fabs(ry) < 1e-3,
                  "parse_charge_json decodes native charge_station center box (1.00 m, 0.00 m) & ignores dock face angle/signA");

            // Left-of-robot dock (raw camera mirrored: x_mid=1200 -> x_rot=400 -> +19.325 deg CCW -> +Y)
            const std::string c_left =
                "{\"charge_station\":{\"box\":{\"x1\":1100,\"x2\":1300,\"y1\":200,\"y2\":600},\"distance\":80.0}}";
            check(parse_charge_json(c_left, rx, ry) &&
                      std::fabs(rx - 0.9437) < 0.01 && std::fabs(ry - 0.3309) < 0.01,
                  "parse_charge_json decodes left-side dock to +Y (+CCW) with exact 1600px / 77.3 deg HFOV");

            // Right-of-robot dock (x_mid=400 -> -19.325 deg -> -Y)
            const std::string c_right =
                "{\"charge_station\":{\"box\":{\"x1\":300,\"x2\":500,\"y1\":200,\"y2\":600},\"distance\":80.0}}";
            check(parse_charge_json(c_right, rx, ry) &&
                      std::fabs(rx - 0.9437) < 0.01 && std::fabs(ry + 0.3309) < 0.01,
                  "parse_charge_json decodes right-side dock to -Y (-CCW)");

            // charge_signA alone (without charge_station) must NOT produce a false dock lock
            const std::string c_sign_only =
                "{\"charge_signA\":{\"box\":{\"x1\":600,\"x2\":1000},\"distance\":80.0}}";
            check(!parse_charge_json(c_sign_only, rx, ry),
                  "parse_charge_json rejects charge_signA-only payload without charge_station");

            // Verify end-to-end IPC inject_vision(topic="charge") -> get_tof returns decoded dock pose
            check(perc_cli.request("{\"id\":6031,\"cmd\":\"inject_vision\",\"topic\":\"charge\","
                                   "\"charge_station\":{\"box\":{\"x1\":1100,\"x2\":1300,\"y1\":200,\"y2\":600},\"distance\":80.0}}",
                                   reply, 1000) &&
                      json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                      perc_cli.request("{\"id\":6032,\"cmd\":\"get_tof\"}", reply, 1000) &&
                      json_mini::get_bool(reply, "dock_visible", dock_vis) && dock_vis &&
                      json_mini::get_double(reply, "dock_x", dock_x) && std::fabs(dock_x - 0.9437) < 0.01 &&
                      json_mini::get_double(reply, "dock_y", dock_y) && std::fabs(dock_y - 0.3309) < 0.01,
                  "perceptiond IPC inject_vision(charge) decodes real charge_station JSON into get_tof dock_x/dock_y");
        }

        // Subscribe to hald events for spatial_preempt & kws_wakeup verification
        IpcClient sp_sub;
        check(sp_sub.connect(hald_sock, 1000) &&
                  sp_sub.request("{\"id\":604,\"cmd\":\"subscribe\"}", reply, 1000),
              "Event subscriber connected for spatial SLAM IPC tests");

        bool sp_active = false;
        int64_t sp_mode = 0, sp_waist = 0;
        check(hald_cli.request("{\"id\":605,\"cmd\":\"spatial_acquire\",\"waist_deg\":30}", reply, 2000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                  json_mini::get_bool(reply, "active", sp_active) && sp_active,
              "hald spatial_acquire enters 50 Hz spatial motion control");
        check(hald_cli.request("{\"id\":606,\"cmd\":\"get_state\"}", reply, 1000) &&
                  json_mini::get_int64(reply, "mode_id", sp_mode) && sp_mode == 1000 &&
                  json_mini::get_bool(reply, "spatial_active", sp_active) && sp_active &&
                  json_mini::get_int64(reply, "waist_l", sp_waist) && sp_waist == 300,
              "spatial_acquire switches to Mode 1000 (LAN_CONTROL) with waist_l==300 & spatial_active==true");

        // Wait briefly for perceptiond to receive alg_diff pinning cliff (101), dock (5), VividEyes (7)
        auto has_alg_in_status = [](const std::string& rep, const std::string& id) {
            const size_t pos = rep.find("\"active_algs\":[");
            if (pos == std::string::npos) return false;
            const size_t rb = rep.find(']', pos);
            if (rb == std::string::npos) return false;
            const std::string arr = "," + rep.substr(pos + 15, rb - (pos + 15)) + ",";
            return arr.find("," + id + ",") != std::string::npos;
        };
        bool pins_synced = false;
        for (int i = 0; i < 30 && !pins_synced; ++i) {
            if (perc_cli.request("{\"id\":607,\"cmd\":\"status\"}", reply, 1000) &&
                has_alg_in_status(reply, "101") &&
                has_alg_in_status(reply, "5") &&
                has_alg_in_status(reply, "7")) {
                pins_synced = true;
            } else {
                std::this_thread::sleep_for(std::chrono::milliseconds(20));
            }
        }
        check(pins_synced, "spatial_acquire pins cliff (101), dock (5), and VividEyes (7) on perceptiond");

        // Drive forward at 0.20 m/s with 260 ms deadman TTL -> verify odom ds_m > 0.01 & deadman stop
        check(hald_cli.request("{\"id\":608,\"cmd\":\"spatial_drive\",\"v_mps\":0.20,\"w_radps\":0.0,\"ttl_ms\":260}",
                               reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "hald spatial_drive accepts forward velocity command");
        std::this_thread::sleep_for(std::chrono::milliseconds(160));
        double ds_m = 0.0;
        check(hald_cli.request("{\"id\":609,\"cmd\":\"spatial_odom\"}", reply, 1000) &&
                  json_mini::get_double(reply, "ds_m", ds_m) && ds_m > 0.01,
              "hald spatial_odom integrates 50 Hz forward encoder travel (ds_m > 0.01m)");
        std::this_thread::sleep_for(std::chrono::milliseconds(280));
        int64_t wl_dev = -1, wr_dev = -1;
        check(hald_cli.request("{\"id\":610,\"cmd\":\"spatial_odom\"}", reply, 1000) &&
                  json_mini::get_int64(reply, "wheel_l_dev", wl_dev) && wl_dev == 0 &&
                  json_mini::get_int64(reply, "wheel_r_dev", wr_dev) && wr_dev == 0,
              "spatial_drive deadman watchdog zeroes wheel speeds automatically after ttl_ms");

        // Closed-loop hardware-IMU discrete turn (+45 deg CCW)
        int64_t tseq = 0;
        check(hald_cli.request("{\"id\":611,\"cmd\":\"spatial_turn\",\"angle_deg\":45.0}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                  json_mini::get_int64(reply, "turn_seq", tseq) && tseq >= 1,
              "hald spatial_turn(+45 deg) starts closed-loop IMU turn");
        bool turn_done = false, turn_stalled = true;
        double turn_actual = 0.0, dth_sum = 0.0;
        for (int i = 0; i < 100 && !turn_done; ++i) {
            std::this_thread::sleep_for(std::chrono::milliseconds(25));
            if (hald_cli.request("{\"id\":612,\"cmd\":\"spatial_odom\"}", reply, 1000)) {
                double dth = 0.0;
                if (json_mini::get_double(reply, "imu_dtheta_rad", dth)) dth_sum += dth;
                bool td = false;
                if (json_mini::get_bool(reply, "turn_done", td) && td) {
                    turn_done = true;
                    (void)json_mini::get_bool(reply, "turn_stalled", turn_stalled);
                    (void)json_mini::get_double(reply, "turn_actual_deg", turn_actual);
                }
            }
        }
        check(turn_done && !turn_stalled && turn_actual > 38.0 && turn_actual < 52.0 && dth_sum > 0.60,
              "hald closed-loop hardware-IMU turn converges cleanly to +45 deg CCW without stall");

        // Hardware cliff safety interlock (EV_EDGE_CLIFF = 20008) must preempt immediately
        std::string evline;
        while (sp_sub.recv_line(evline, 10)) {} // drain prior broadcasts
        check(hald_cli.request("{\"id\":613,\"cmd\":\"inject_event\",\"event_code\":20008}", reply, 1000),
              "Injected EV_EDGE_CLIFF (20008) during active Spatial session");
        bool saw_cliff_preempt = false;
        for (int i = 0; i < 30 && !saw_cliff_preempt; ++i) {
            if (sp_sub.recv_line(evline, 40) &&
                evline.find("\"event\":\"spatial_preempt\"") != std::string::npos &&
                evline.find("\"reason\":\"edge_cliff\"") != std::string::npos) {
                saw_cliff_preempt = true;
            }
        }
        bool cliff_flag = false;
        sp_active = true;
        check(saw_cliff_preempt &&
                  hald_cli.request("{\"id\":614,\"cmd\":\"spatial_odom\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "active", sp_active) && !sp_active &&
                  json_mini::get_bool(reply, "cliff_active", cliff_flag) && cliff_flag,
              "EV_EDGE_CLIFF immediately preempts Spatial controller & broadcasts spatial_preempt");

        // KWS wakeup pass-through during Spatial: preempts Spatial -> GROUND -> enters MODE_VOICE (4)!
        check(hald_cli.request("{\"id\":615,\"cmd\":\"spatial_acquire\",\"waist_deg\":30}", reply, 2000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "Re-acquired Spatial session for KWS wakeup preemption test");
        while (sp_sub.recv_line(evline, 10)) {}
        check(hald_cli.request("{\"id\":616,\"cmd\":\"inject_inner\",\"inner_code\":400110,\"score\":0.95,\"doa_raw\":0}",
                               reply, 1000),
              "Injected INNER_WAKEUP_CON (400110) during active Spatial session");
        bool saw_kws_preempt = false, saw_kws_passed = false;
        for (int i = 0; i < 35 && !(saw_kws_preempt && saw_kws_passed); ++i) {
            if (!sp_sub.recv_line(evline, 40)) continue;
            if (evline.find("\"event\":\"spatial_preempt\"") != std::string::npos &&
                evline.find("\"reason\":\"kws_wakeup\"") != std::string::npos) {
                saw_kws_preempt = true;
            }
            if (evline.find("\"event\":\"kws_wakeup\"") != std::string::npos &&
                evline.find("\"passed\":true") != std::string::npos) {
                saw_kws_passed = true;
            }
        }
        sp_mode = 0;
        hald_cli.request("{\"id\":617,\"cmd\":\"get_state\"}", reply, 1000);
        json_mini::get_int64(reply, "mode_id", sp_mode);
        check(saw_kws_preempt && saw_kws_passed && sp_mode == 4,
              "KWS wakeup during Spatial cleanly preempts Spatial and enters MODE_VOICE (4)");

        // Re-acquire & clean spatial_release(return_mode=1) -> MODE_GROUND (1)
        check(hald_cli.request("{\"id\":618,\"cmd\":\"spatial_acquire\",\"waist_deg\":30}", reply, 2000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "Re-acquired Spatial session for clean release check");
        sp_mode = 0;
        check(hald_cli.request("{\"id\":619,\"cmd\":\"spatial_release\",\"return_mode\":1}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val &&
                  json_mini::get_int64(reply, "mode_id", sp_mode) && sp_mode == 1,
              "hald spatial_release(return_mode=1) cleanly restores MODE_GROUND (1)");
        sp_active = true;
        check(hald_cli.request("{\"id\":620,\"cmd\":\"get_state\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "spatial_active", sp_active) && !sp_active,
              "get_state reports spatial_active==false after spatial_release");

        // The joystick must win over mapping, and only when it is really moved
        check(hald_cli.request("{\"id\":6201,\"cmd\":\"spatial_acquire\",\"waist_deg\":30}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "spatial_acquire before the joystick test");
        check(hald_cli.request("{\"id\":6202,\"cmd\":\"set_motors\",\"wheel_l\":0,\"wheel_r\":0}", reply, 1000) &&
                  hald_cli.request("{\"id\":6203,\"cmd\":\"get_state\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "spatial_active", sp_active) && sp_active,
              "a released joystick (0, 0) does not interrupt mapping");
        check(hald_cli.request("{\"id\":6204,\"cmd\":\"set_motors\",\"wheel_l\":120,\"wheel_r\":120}", reply, 1000) &&
                  hald_cli.request("{\"id\":6205,\"cmd\":\"get_state\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "spatial_active", sp_active) && !sp_active,
              "a moved joystick takes the wheels from mapping");
        hald_cli.request("{\"id\":6206,\"cmd\":\"set_motors\",\"wheel_l\":0,\"wheel_r\":0}", reply, 1000);
        hald_cli.request("{\"id\":6207,\"cmd\":\"switch_mode\",\"mode_id\":1}", reply, 1000);

        // Regression test (Bug #12 & #13): idle spatial_odom surfaces live imu_valid==true,
        // and spatial_acquire MUST refuse upfront while docked (charge_type==2) without changing mode!
        bool idle_imu_ok = false;
        check(hald_cli.request("{\"id\":621,\"cmd\":\"spatial_odom\"}", reply, 1000) &&
                  json_mini::get_bool(reply, "imu_valid", idle_imu_ok) && idle_imu_ok,
              "Bug #13 fix: idle spatial_odom surfaces live imu_valid==true from sensor_state");

        check(hald_cli.request("{\"id\":622,\"cmd\":\"mock_sensor\",\"charge_type\":2}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", ok_val) && ok_val,
              "Mocked dock charging (charge_type=2) for safety interlock test");
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        bool acq_ok = true;
        std::string acq_err;
        check(hald_cli.request("{\"id\":623,\"cmd\":\"spatial_acquire\",\"waist_deg\":30}", reply, 1000) &&
                  json_mini::get_bool(reply, "ok", acq_ok) && !acq_ok &&
                  json_mini::get_string(reply, "err", acq_err) && acq_err == "charging_interlock",
              "Bug #12 fix: spatial_acquire refuses upfront while docked (err=charging_interlock)");
        sp_mode = 0;
        hald_cli.request("{\"id\":624,\"cmd\":\"get_state\"}", reply, 1000);
        json_mini::get_int64(reply, "mode_id", sp_mode);
        check(sp_mode != 1000, "Bug #12 fix: refused spatial_acquire on dock did NOT switch into Mode 1000");
        // Unplug dock cleanly so subsequent tests proceed normally
        (void)hald_cli.request("{\"id\":625,\"cmd\":\"mock_sensor\",\"charge_type\":0}", reply, 1000);
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        sp_sub.close();
    }

    int64_t ev_sent = 0;
    check(perc_cli.request("{\"id\":30,\"cmd\":\"status\"}", reply, 1000) &&
              json_mini::get_int64(reply, "events_sent", ev_sent) && ev_sent >= 1,
          "perceptiond status confirms events forwarded to hald");
    check(hald_cli.request("{\"id\":31,\"cmd\":\"stop\"}", reply, 1000),
          "hald stop command succeeds");
    hald_cli.request("{\"id\":32,\"cmd\":\"get_state\"}", reply, 1000);
    json_mini::get_int64(reply, "wheel_l", wheel_l);
    check(wheel_l == 0, "hald stop zeroes wheel speeds safely");

    // 5e. Regression C2 + C4: kill & restart loona-hald -> verify IpcClient clean EOF AND
    //     loona-perceptiond automatically reconnects, resyncs active_algs, and bridges RPCs again!
    stop_proc(hald_pid);
    hald_pid = -1;

    std::string eof_line;
    bool got_after_exit = hald_cli.recv_line(eof_line, 300);
    check(!got_after_exit && !hald_cli.is_connected(),
          "IpcClient cleanly closes fd on hald EOF/exit (prevents 100% CPU spin, C4)");
    hald_cli.close();

    // Restart loona-hald on the same socket and confirm loona-perceptiond auto-reconnects!
    hald_pid = spawn_proc({
        hald_bin, "--mock-hw", "--socket", hald_sock,
        "--db", db_path, "--materials", mat_dir,
        "--playback-scale", "0.02", "--seed", "7"
    });
    check(hald_pid > 0 && hald_cli.connect(hald_sock, 4000), "Restarted loona-hald on same socket");
    int64_t reconn = 0;
    for (int i = 0; i < 40; ++i) {
        if (perc_cli.request("{\"id\":200,\"cmd\":\"status\"}", reply, 1000) &&
            json_mini::get_int64(reply, "reconnects", reconn) && reconn >= 1) {
            break;
        }
        std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
    check(reconn >= 1, "loona-perceptiond automatically reconnected & resynced after hald restart (C2)");
    check(perc_cli.request("{\"id\":201,\"cmd\":\"inject_nav_write\",\"write_cmd\":1,\"data_hex\":\"9600\"}",
                           reply, 1000),
          "perceptiond bridges nav_write RPC cleanly after reconnect");
    wheel_l = 0;
    check(hald_cli.request("{\"id\":202,\"cmd\":\"get_state\"}", reply, 1000) &&
              json_mini::get_int64(reply, "wheel_l", wheel_l) && wheel_l == 150,
          "Restarted hald received wheel_l==150 from reconnected perceptiond (C2)");

    // 5f. The wheels must not outlive the program that drives them
    auto wait_field = [&](const char* key, int64_t want) {
        int64_t v = want + 1;
        for (int i = 0; i < 40; ++i) {
            if (hald_cli.request("{\"id\":300,\"cmd\":\"get_state\"}", reply, 1000) &&
                json_mini::get_int64(reply, key, v) && v == want) {
                return true;
            }
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        }
        return false;
    };
    // In remote control no animation touches the wheels, so only the driver leaving can stop them
    hald_cli.request("{\"id\":299,\"cmd\":\"switch_mode\",\"mode_id\":1000}", reply, 1000);
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    {
        IpcClient joystick;
        check(joystick.connect(hald_sock, 1000) &&
                  joystick.request("{\"id\":301,\"cmd\":\"set_motors\",\"wheel_l\":120,\"wheel_r\":120}", reply, 1000) &&
                  wait_field("wheel_r", 120),
              "A client drives");
        { IpcClient other; check(other.connect(hald_sock, 1000) && other.request("{\"id\":1,\"cmd\":\"ping\"}", reply, 1000), "Another client asks something and leaves"); }
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        check(wait_field("wheel_r", 120), "Somebody else leaving does not stop the wheels");
    }
    check(wait_field("wheel_l", 0) && wait_field("wheel_r", 0), "The driver leaving stops the wheels");

    hald_cli.request("{\"id\":302,\"cmd\":\"switch_mode\",\"mode_id\":1}", reply, 1000);

    // 5g. ... nor may the robot stay in remote control when the mapping program dies
    {
        IpcClient mapper;
        check(mapper.connect(hald_sock, 1000) && mapper.request("{\"id\":310,\"cmd\":\"spatial_acquire\"}", reply, 2000) &&
                  json_mini::get_bool(reply, "ok", ok) && ok && wait_field("mode_id", 1000),
              "Mapping takes control");
    }
    check(wait_field("mode_id", 1), "Mapping leaving gives the robot back");

    // 5h. A live microphone started over a recording must still hear
    {
        IpcClient mic;
        check(mic.connect(hald_sock, 1000) && mic.request("{\"id\":320,\"cmd\":\"start_capture\"}", reply, 1000), "Recording starts");
        std::this_thread::sleep_for(std::chrono::milliseconds(60));
        check(mic.request("{\"id\":321,\"cmd\":\"mic_stream\"}", reply, 1000), "Live microphone starts over it");
        auto hears = [&]() {
            std::string ev;
            while (mic.recv_line(ev, 50)) {} // what was already on its way
            for (int i = 0; i < 30; ++i) {
                hald_cli.request("{\"id\":322,\"cmd\":\"mock_mic_speech\",\"speech_ms\":100,\"silence_ms\":100}", reply, 1000);
                while (mic.recv_line(ev, 50)) {
                    if (ev.find("\"mic_pcm\"") != std::string::npos) return true;
                }
            }
            return false;
        };
        check(hears(), "Live microphone hears after a cancelled recording");
        hald_cli.request("{\"id\":323,\"cmd\":\"stop\"}", reply, 2000);
        check(hears(), "Saying stop in a conversation does not make it deaf");
    }

    // 5i. A second hald on the same socket gives up before touching the hardware
    {
        pid_t second = spawn_proc({hald_bin, "--mock-hw", "--socket", hald_sock, "--db", db_path, "--materials", mat_dir});
        int st = 0;
        pid_t done = 0;
        for (int i = 0; i < 100 && done == 0; ++i) {
            done = ::waitpid(second, &st, WNOHANG);
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        }
        check(done == second && WIFEXITED(st) && WEXITSTATUS(st) == 1, "A second hald exits with an error");
        if (done != second) stop_proc(second);
        check(hald_cli.request("{\"id\":330,\"cmd\":\"ping\"}", reply, 1000), "The first one keeps running");
    }

    // 5j. Hardware H.264 VENC stream RPC & AF_UNIX Annex-B packet broadcaster (--mock-perception)
    {
        const std::string h264_sock = "/tmp/test_loona_h264_" + std::to_string(static_cast<long>(::getpid())) + ".sock";
        std::string hrep;
        bool hok = true;
        // Unsafe path outside /tmp must be rejected
        check(perc_cli.request("{\"id\":340,\"cmd\":\"h264_stream\",\"enable\":true,\"socket\":\"/etc/evil.sock\"}",
                               hrep, 1000) &&
                  json_mini::get_bool(hrep, "ok", hok) && !hok,
              "h264_stream rejects unsafe socket path outside /tmp");

        hok = false;
        bool hact = false;
        check(perc_cli.request("{\"id\":341,\"cmd\":\"h264_stream\",\"enable\":true,\"socket\":\"" + h264_sock +
                                   "\",\"resolution\":\"800x600\",\"fps\":20}",
                               hrep, 1000) &&
                  json_mini::get_bool(hrep, "ok", hok) && hok &&
                  json_mini::get_bool(hrep, "active", hact) && hact,
              "h264_stream starts mock 800x600 H.264 broadcaster");

        bool got_idr_pkt = false;
        int cfd = ::socket(AF_UNIX, SOCK_STREAM, 0);
        if (cfd >= 0) {
            sockaddr_un addr{};
            addr.sun_family = AF_UNIX;
            std::strncpy(addr.sun_path, h264_sock.c_str(), sizeof(addr.sun_path) - 1);
            timeval tv{2, 0};
            ::setsockopt(cfd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
            if (::connect(cfd, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) == 0) {
                uint8_t hdr[13]{};
                ssize_t got = 0;
                while (got < 13) {
                    ssize_t r = ::recv(cfd, hdr + got, 13 - got, 0);
                    if (r <= 0) break;
                    got += r;
                }
                if (got == 13) {
                    uint32_t plen = static_cast<uint32_t>(hdr[0]) |
                                    (static_cast<uint32_t>(hdr[1]) << 8) |
                                    (static_cast<uint32_t>(hdr[2]) << 16) |
                                    (static_cast<uint32_t>(hdr[3]) << 24);
                    uint8_t flags = hdr[12];
                    if (plen >= 32 && plen < 65536 && (flags & 1U)) {
                        std::vector<uint8_t> pay(plen);
                        size_t pgot = 0;
                        while (pgot < plen) {
                            ssize_t r = ::recv(cfd, pay.data() + pgot, plen - pgot, 0);
                            if (r <= 0) break;
                            pgot += static_cast<size_t>(r);
                        }
                        if (pgot == plen && pay[0] == 0x00 && pay[1] == 0x00 &&
                            pay[2] == 0x00 && pay[3] == 0x01 && (pay[4] & 0x1F) == 7) {
                            got_idr_pkt = true;
                        }
                    }
                }
            }
            ::close(cfd);
        }
        check(got_idr_pkt, "H.264 AF_UNIX client receives framed Annex-B SPS+PPS+IDR keyframe packet");

        hok = false;
        hact = true;
        check(perc_cli.request("{\"id\":342,\"cmd\":\"h264_stream\",\"enable\":false,\"socket\":\"" + h264_sock + "\"}",
                               hrep, 1000) &&
                  json_mini::get_bool(hrep, "ok", hok) && hok &&
                  json_mini::get_bool(hrep, "active", hact) && !hact,
              "h264_stream stops cleanly and cleans up broadcaster");
        ::unlink(h264_sock.c_str());
    }

    // One press of the power button wakes her once, although it arrives twice: as a key and as the reason for waking
    {
        int64_t mode = 0;
        auto mode_now = [&]() {
            hald_cli.request("{\"id\":720,\"cmd\":\"get_state\"}", reply, 1000);
            json_mini::get_int64(reply, "mode_id", mode);
            return mode;
        };
        hald_cli.request("{\"id\":721,\"cmd\":\"set_deep_sleep\",\"enable\":true}", reply, 1000);
        hald_cli.request("{\"id\":722,\"cmd\":\"switch_mode\",\"mode_id\":16000}", reply, 1000);
        std::this_thread::sleep_for(std::chrono::milliseconds(3350)); // suspended 3.0 to 3.7 s after falling asleep
        hald_cli.request("{\"id\":723,\"cmd\":\"inject_event\",\"event_code\":10000,\"param_hex\":\"00000000\"}", reply, 1000);
        std::this_thread::sleep_for(std::chrono::milliseconds(150));
        check(mode_now() == 1, "the power button wakes her");
        std::this_thread::sleep_for(std::chrono::milliseconds(1200));
        check(mode_now() == 1, "the same press does not send her back to sleep");
        hald_cli.request("{\"id\":724,\"cmd\":\"set_deep_sleep\",\"enable\":false}", reply, 1000);
    }

    // Joystick: animations stop while somebody drives, an edge blocks the way forward, then normal life goes on
    {
        int64_t mode = 0, wl = 0;
        auto state = [&]() {
            hald_cli.request("{\"id\":700,\"cmd\":\"get_state\"}", reply, 1000);
            json_mini::get_int64(reply, "mode_id", mode);
            json_mini::get_int64(reply, "wheel_l", wl);
        };
        auto joy = [&](int l, int r) {
            bool ok = false;
            hald_cli.request("{\"id\":701,\"cmd\":\"set_motors\",\"manual\":true,\"wheel_l\":" + std::to_string(l) +
                             ",\"wheel_r\":" + std::to_string(r) + "}", reply, 2000);
            return json_mini::get_bool(reply, "ok", ok) && ok;
        };
        hald_cli.request("{\"id\":702,\"cmd\":\"switch_mode\",\"mode_id\":1}", reply, 1000);
        check(joy(200, 200), "joystick accepted");
        state();
        check(mode == 1000 && wl == 200, "joystick pauses animations and drives");
        perc_cli.request("{\"id\":703,\"cmd\":\"inject_nav_write\",\"write_cmd\":8,\"data_hex\":\"0100\"}", reply, 1000);
        state();
        check(wl == 0, "an edge stops the joystick's wheels");
        check(!joy(200, 200), "no way forward at the edge");
        check(joy(-150, -150), "backwards is allowed at the edge");
        check(joy(0, 0) && joy(150, 150), "letting go of the joystick clears the edge");
        std::this_thread::sleep_for(std::chrono::milliseconds(1900));
        state();
        check(mode == 1000 && wl == 0, "wheels stop when the joystick falls silent");
        std::this_thread::sleep_for(std::chrono::milliseconds(1600));
        state();
        check(mode == 1, "animations come back a few seconds later");
    }

    // The same by speed and turn rate, which is what the page sends
    {
        int64_t mode = 0, wl = 0, wr = 0;
        auto state = [&]() {
            hald_cli.request("{\"id\":740,\"cmd\":\"get_state\"}", reply, 1000);
            json_mini::get_int64(reply, "mode_id", mode);
            json_mini::get_int64(reply, "wheel_l", wl);
            json_mini::get_int64(reply, "wheel_r", wr);
        };
        auto go = [&](const char* v, const char* w) {
            bool ok = false;
            hald_cli.request(std::string("{\"id\":741,\"cmd\":\"manual_drive\",\"v_mps\":") + v + ",\"w_radps\":" + w + "}", reply, 2000);
            return json_mini::get_bool(reply, "ok", ok) && ok;
        };
        auto wait_ms = [](int ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); };
        check(go("0.28", "0"), "forward accepted");
        wait_ms(300);
        state();
        check(mode == 1000 && wl > 20 && wr > 20, "forward turns both wheels forward");
        check(go("0", "1.5"), "left accepted");
        wait_ms(400);
        state();
        check(wl < 0 && wr > 0, "left turns her to the left");
        check(go("0.28", "0"), "forward again");
        perc_cli.request("{\"id\":742,\"cmd\":\"inject_nav_write\",\"write_cmd\":8,\"data_hex\":\"0100\"}", reply, 1000);
        wait_ms(100);
        state();
        check(wl == 0 && wr == 0, "an edge stops her and she does not roll on");
        check(!go("0.28", "0") && go("-0.2", "0"), "at the edge only backwards");
        check(go("0", "0") && go("0.28", "0"), "letting go clears the edge");
        hald_cli.request("{\"id\":743,\"cmd\":\"stop\"}", reply, 2000);
        wait_ms(100);
        state();
        check(wl == 0 && wr == 0, "the stop button beats the joystick");
        check(go("0.28", "0"), "driving again");
        hald_cli.request("{\"id\":744,\"cmd\":\"switch_mode\",\"mode_id\":1}", reply, 1000);
        wait_ms(150);
        state();
        check(mode == 1 && wl == 0, "sent to roam she no longer obeys the joystick");
        check(go("0.28", "0") && go("0", "0"), "a short push");
        hald_cli.request("{\"id\":745,\"cmd\":\"inject_inner\",\"inner_code\":400110,\"score\":0.95,\"doa_raw\":0}", reply, 1000);
        state();
        check(mode == 4, "she hears her name as soon as the joystick is let go");
        hald_cli.request("{\"id\":746,\"cmd\":\"switch_mode\",\"mode_id\":1}", reply, 1000);
        wait_ms(300);
    }

    // Told to stay she never starts wandering by herself, whatever happens in between; dancing moves nothing meanwhile
    {
        int64_t mode = 0, wl = 0;
        bool stay = false;
        auto ask = [&](const std::string& body) {
            bool ok = false;
            hald_cli.request("{\"id\":730," + body + "}", reply, 2000);
            return json_mini::get_bool(reply, "ok", ok) && ok;
        };
        auto state = [&]() {
            hald_cli.request("{\"id\":731,\"cmd\":\"get_state\"}", reply, 1000);
            json_mini::get_int64(reply, "mode_id", mode);
            json_mini::get_int64(reply, "wheel_l", wl);
            json_mini::get_bool(reply, "stay", stay);
        };
        auto wait_ms = [](int ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); };
        const std::string dance = "\"cmd\":\"set_motors\",\"background\":true,\"wheel_l\":260,\"wheel_r\":-260";
        check(ask(dance) && ask("\"cmd\":\"set_motors\",\"background\":true,\"wheel_l\":0,\"wheel_r\":0"),
              "she may dance while nobody else moves her");

        check(ask("\"cmd\":\"stop\",\"stay\":true"), "stop and stay");
        wait_ms(1500);
        state();
        check(mode == 1000 && stay && wl == 0, "after the stop button she does not start again");
        check(!ask(dance), "music does not move her while she stays");
        state();
        check(wl == 0, "the refused dance step turned no wheel");

        check(ask("\"cmd\":\"set_motors\",\"manual\":true,\"wheel_l\":200,\"wheel_r\":200"), "the joystick still drives her");
        check(!ask(dance), "music does not steer against the joystick");
        state();
        check(wl == 200, "the joystick's speed is kept");
        wait_ms(1900);
        state();
        check(wl == 0, "a silent joystick is stopped while staying too");
        wait_ms(1600);
        state();
        check(mode == 1000 && stay, "driven to a new place she stays there");

        check(ask("\"cmd\":\"inject_inner\",\"inner_code\":400110,\"score\":0.95,\"doa_raw\":0"), "she still hears her name");
        state();
        check(mode == 4, "and listens");
        check(ask("\"cmd\":\"switch_mode\",\"mode_id\":1"), "the conversation ends");
        wait_ms(300);
        state();
        check(mode == 1000 && stay, "after talking she stays again");

        check(ask("\"cmd\":\"switch_state\",\"state_id\":161"), "a trick on request");
        wait_ms(50); // the simulated animation is over after about 0.2 s
        state();
        check(mode == 1 && stay, "is not cut off");
        check(ask("\"cmd\":\"switch_mode\",\"mode_id\":4") && ask("\"cmd\":\"switch_mode\",\"mode_id\":1"), "the trick is over");
        wait_ms(300);
        state();
        check(mode == 1000, "then she stays again");

        check(ask("\"cmd\":\"spatial_acquire\",\"waist_deg\":30"), "mapping can start");
        check(!ask(dance), "music does not move her while she maps");
        state();
        check(mode == 1000 && ask("\"cmd\":\"spatial_release\",\"return_mode\":1"), "mapping ends");
        wait_ms(300);
        state();
        check(mode == 1000 && stay, "after mapping she stays again");

        check(ask("\"cmd\":\"stay\",\"enable\":false"), "let go");
        wait_ms(300);
        state();
        check(mode == 1 && !stay, "she lives her own life again");
        check(ask("\"cmd\":\"stay\"") && ask("\"cmd\":\"mock_sensor\",\"battery_raw\":10"), "an empty battery");
        wait_ms(400);
        state();
        check(!stay && mode != 1000, "lets her look for the charger");
        ask("\"cmd\":\"mock_sensor\",\"battery_raw\":80");
        ask("\"cmd\":\"switch_mode\",\"mode_id\":16000");
        check(!ask("\"cmd\":\"stay\""), "asleep there is nothing to hold");
    }

    perc_cli.close();
    hald_cli.close();
    stop_proc(perc_pid);
    stop_proc(hald_pid);

    ::unlink(hald_sock.c_str());
    ::unlink(perc_sock.c_str());
    ::unlink(shm_vivid.c_str());
    ::unlink((hald_sock + ".lock").c_str());

    // Regression: set_kws_threshold persists <config_dir>/kws_threshold.json and reloads across restart
    {
        const std::string cfg_dir = "/tmp/test_loona_kws_cfg_" + std::to_string(pid_tag);
        const std::string kws_sock = "/tmp/test_loona_kws_" + std::to_string(pid_tag) + ".sock";
        const std::string kws_file = cfg_dir + "/kws_threshold.json";
        ::mkdir(cfg_dir.c_str(), 0755);
        ::unlink(kws_file.c_str());
        ::unlink(kws_sock.c_str());

        pid_t p1 = spawn_proc({
            hald_bin, "--mock-hw", "--socket", kws_sock,
            "--db", db_path, "--materials", mat_dir,
            "--config-dir", cfg_dir, "--playback-scale", "0.02", "--seed", "7"
        });
        IpcClient c1;
        bool c1_ok = (p1 > 0) && c1.connect(kws_sock, 4000);
        double cap1 = 0.0;
        if (c1_ok) {
            c1.request("{\"id\":901,\"cmd\":\"set_kws_threshold\",\"threshold\":0.85}", reply, 1000);
            json_mini::get_double(reply, "cap", cap1);
            c1.close();
        }
        stop_proc(p1);
        ::unlink(kws_sock.c_str());
        ::unlink((kws_sock + ".lock").c_str());
        check(c1_ok && std::fabs(cap1 - 0.85) < 1e-3, "set_kws_threshold applies and persists 0.85 to config_dir");

        pid_t p2 = spawn_proc({
            hald_bin, "--mock-hw", "--socket", kws_sock,
            "--db", db_path, "--materials", mat_dir,
            "--config-dir", cfg_dir, "--playback-scale", "0.02", "--seed", "7"
        });
        IpcClient c2;
        bool c2_ok = (p2 > 0) && c2.connect(kws_sock, 4000);
        double cap2 = 0.0, eff2 = 0.0;
        if (c2_ok) {
            c2.request("{\"id\":902,\"cmd\":\"get_kws_threshold\"}", reply, 1000);
            json_mini::get_double(reply, "cap", cap2);
            json_mini::get_double(reply, "effective", eff2);
            c2.close();
        }
        stop_proc(p2);
        ::unlink(kws_sock.c_str());
        ::unlink((kws_sock + ".lock").c_str());
        ::unlink(kws_file.c_str());
        ::rmdir(cfg_dir.c_str());
        check(c2_ok && std::fabs(cap2 - 0.85) < 1e-3 && std::fabs(eff2 - 0.85) < 1e-3,
              "Persisted kws_threshold.json reloads 0.85 cleanly after loona-hald restart");
    }

    if (g_fail == 0) {
        std::printf("\nALL TWO-DAEMON IPC INTEGRATION TESTS PASSED.\n");
        return 0;
    }
    std::fprintf(stderr, "\n%d IPC TEST(S) FAILED.\n", g_fail);
    return 1;
}
