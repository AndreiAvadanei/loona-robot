#include "loona_hal/alg_registry.hpp"
#include "loona_hal/behavior_engine.hpp"
#include "loona_hal/hw_backend.hpp"
#include "loona_hal/material_db.hpp"
#include "loona_hal/perception_runtime.hpp"
#include "loona_hal/robot_config.hpp"
#include "loona_hal/sensor_filters.hpp"
#include "loona_hal/spi_protocol.hpp"
#include "loona_hal/status_ui.hpp"
#include "loona_hal/th1520_client.hpp"
#include "loona_hal/txt_script.hpp"
#include "rootfs.hpp"

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <limits>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <sys/stat.h>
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

void test_sensor_filters() {
    // 1. Exact TouchFlagFilter (500ms TOUCH, 1000ms STOP_TOUCH, double-tap PAT_HEAD, 1000ms STOP_PAT_HEAD)
    TouchFlagFilter tf;
    std::vector<SensorEvent> evs;
    tf.update(1, 0, evs);       // init idle
    tf.update(0, 100, evs);     // press down
    tf.tick(599, evs);          // 499 ms -> not yet
    check(evs.empty(), "TouchFlagFilter does not fire TOUCH at 499 ms");
    tf.tick(600, evs);          // 500 ms -> TOUCH (10004)
    check(evs.size() == 1 && !evs[0].is_inner && evs[0].code == EventCode::TOUCH,
          "TouchFlagFilter emits 10004 (TOUCH) at exact 500 ms");
    evs.clear();

    // Brief lift of 800 ms during petting must NOT emit STOP_TOUCH
    tf.update(1, 700, evs);
    tf.tick(1500, evs);
    tf.update(0, 1550, evs);
    check(evs.empty() && tf.is_touch_confirmed(),
          "TouchFlagFilter debounces brief <1000 ms lift during petting");

    // Sustained lift of 1000 ms emits STOP_TOUCH (11004)
    tf.update(1, 2000, evs);
    tf.tick(2999, evs);
    check(evs.empty(), "TouchFlagFilter waits full 1000 ms before STOP_TOUCH");
    tf.tick(3000, evs);
    check(evs.size() == 1 && evs[0].code == EventCode::STOP_TOUCH,
          "TouchFlagFilter emits 11004 (STOP_TOUCH) at exact 1000 ms release");
    evs.clear();

    // Double-tap PAT_HEAD (12004): 2 taps of 100 ms, 2nd release 350 ms after 1st release
    tf.update(0, 4000, evs);
    tf.update(1, 4100, evs); // tap 1 (dur=100ms in 1..299)
    check(evs.empty(), "TouchFlagFilter emits no single-tap event (matches 1.2.82.MII_app)");
    tf.update(0, 4350, evs);
    tf.update(1, 4450, evs); // tap 2 (dur=100ms, gap=350ms in 1..999)
    check(evs.size() == 1 && evs[0].code == EventCode::PAT_HEAD && tf.is_patting(),
          "TouchFlagFilter emits 12004 (PAT_HEAD) on double-tap");
    evs.clear();
    // Another tap resets 1000 ms STOP_PAT_HEAD timer
    tf.update(0, 5000, evs);
    tf.update(1, 5100, evs);
    tf.tick(6099, evs);
    check(evs.empty() && tf.is_patting(), "TouchFlagFilter resets PAT_HEAD stop timer on continued patting");
    tf.tick(6100, evs);
    check(evs.size() == 1 && evs[0].code == EventCode::STOP_PAT_HEAD && !tf.is_patting(),
          "TouchFlagFilter emits 13004 (STOP_PAT_HEAD) after 1000 ms quiet");

    // Regression M4 + W4: booting with GPIO27 already low (0) at t<300 ms must NOT spuriously
    // arm 500 ms TOUCH timer OR count releasing that initial touch as a phantom first tap!
    {
        TouchFlagFilter tf_boot0;
        std::vector<SensorEvent> bevs;
        tf_boot0.update(0, 50, bevs);
        tf_boot0.update(1, 100, bevs); // release of boot-0 state (no prior 1->0 edge!)
        tf_boot0.update(0, 200, bevs);
        tf_boot0.update(1, 300, bevs); // first real tap -> must NOT trigger PAT_HEAD!
        tf_boot0.tick(700, bevs);
        check(bevs.empty() && !tf_boot0.is_touch_confirmed() && !tf_boot0.is_patting(),
              "TouchFlagFilter boot-0 initial sample does not emit TOUCH or phantom first tap (W4)");
    }

    // 2. LightShakeEarFilter
    LightShakeEarFilter lsef(EventCode::LITTLE_LEFT_EAR_TWO, EventCode::STOP_LITTLE_LEFT_EAR);
    evs.clear();
    lsef.on_sample(1, 100, evs);
    lsef.tick(1100, evs); // single shake expires after 1000 ms
    check(evs.empty() && !lsef.is_active(), "LightShakeEarFilter discards single shake after 1000 ms");
    lsef.on_sample(1, 2000, evs);
    lsef.on_sample(1, 2600, evs); // 2nd within 1000 ms -> 10018
    check(evs.size() == 1 && evs[0].code == EventCode::LITTLE_LEFT_EAR_TWO,
          "LightShakeEarFilter emits 10018 on 2 shakes within 1000 ms");
    evs.clear();
    lsef.tick(4599, evs);
    check(evs.empty(), "LightShakeEarFilter holds active for 2000 ms");
    lsef.tick(4600, evs);
    check(evs.size() == 1 && evs[0].code == EventCode::STOP_LITTLE_LEFT_EAR,
          "LightShakeEarFilter emits 10024 after 2000 ms quiet");

    // 3. PowerKeyFilter (76 down, 77 @ 3000 ms, 78 @ 7000 ms, 10000 on release)
    PowerKeyFilter pkf;
    evs.clear();
    pkf.on_key_event(true, 1000, evs);
    check(evs.size() == 1 && evs[0].is_inner && evs[0].code == EventCode::INNER_POWERKEY_DOWN,
          "PowerKeyFilter emits Inner(76) on press");
    evs.clear();
    // Regression: duplicate pressed=true (evdev autorepeat) must NOT reset hold timer or re-emit Down
    pkf.on_key_event(true, 2500, evs);
    check(evs.empty(), "PowerKeyFilter ignores duplicate pressed=true autorepeat");
    pkf.tick(4000, evs);
    check(evs.size() == 1 && evs[0].is_inner && evs[0].code == EventCode::INNER_POWERKEY_3S,
          "PowerKeyFilter emits Inner(77) at 3000 ms hold (unaffected by autorepeat)");
    evs.clear();
    pkf.tick(8000, evs);
    check(evs.size() == 1 && evs[0].is_inner && evs[0].code == EventCode::INNER_POWERKEY_7S,
          "PowerKeyFilter emits Inner(78) at 7000 ms hold");
    evs.clear();
    pkf.on_key_event(false, 8500, evs);
    check(evs.size() == 1 && !evs[0].is_inner && evs[0].code == EventCode::KEY_POWER_TRIGGER &&
              evs[0].param.size() == 4 && read_le32(evs[0].param.data()) == 7U,
          "PowerKeyFilter emits Response(10000) with hold_secs=7 on release");
    // Regression M2: release past 3s without intervening tick cancels hold timers first (NO 77!)
    {
        PowerKeyFilter pkf2;
        std::vector<SensorEvent> pevs;
        pkf2.on_key_event(true, 100, pevs);
        pevs.clear();
        pkf2.on_key_event(false, 3200, pevs);
        check(pevs.size() == 1 && !pevs[0].is_inner && pevs[0].code == EventCode::KEY_POWER_TRIGGER,
              "PowerKeyFilter release cancels 3s/7s timers before firing (M2)");
    }

    // 4. BatteryChargerFilter (W5 exact 0xeb1100 / sensors_input.clean.c parity):
    //    - initial sample emits INNER_BATTERY_CHANGED (111, LE16)
    //    - <2% not charging -> 0-byte INNER_LOW_BATT_OFF (80); <2% charging -> INNER_REBOOT_CHARGE (81)
    //    - LOW_BATTERY_20 suppressed in CHARGE_FG via set_current_mode(18000), NOT !is_charging()
    BatteryChargerFilter bcf;
    evs.clear();
    bcf.update_charge_type(0, evs); // init
    bcf.update_battery_raw(85, evs); // init ~84% -> emits INNER_BATTERY_CHANGED (111, {84, 0}), no alerts
    check(evs.size() == 1 && evs[0].is_inner && evs[0].code == EventCode::INNER_BATTERY_CHANGED &&
              evs[0].param.size() == 2 && evs[0].param[0] == 84U && evs[0].param[1] == 0U,
          "BatteryChargerFilter emits initial Inner(111) LE16 battery level without false low-batt alerts");
    evs.clear();
    bcf.update_battery_raw(25, evs); // calibrated ~18% <= 20%
    bool got_low20 = false;
    for (const auto& e : evs) if (!e.is_inner && e.code == EventCode::LOW_BATTERY_20) got_low20 = true;
    check(got_low20, "BatteryChargerFilter emits 10014 (LOW_BATTERY_20) at <= 20%");
    evs.clear();
    bcf.update_battery_raw(9, evs); // calibrated 1% (<2%, not charging) -> 0-byte Inner(80)
    bool got_off = false;
    for (const auto& e : evs) {
        if (e.is_inner && e.code == EventCode::INNER_LOW_BATT_OFF && e.param.empty()) got_off = true;
    }
    check(got_off, "BatteryChargerFilter emits 0-byte Inner(80) critical low-batt shutdown at 1% (W5)");
    evs.clear();
    bcf.update_charge_type(2, evs); // Dock charge at 1% -> 10011 + immediate INNER_REBOOT_CHARGE (81)
    check(evs.size() == 2 && !evs[0].is_inner && evs[0].code == EventCode::BASE_CHARGE &&
              evs[1].is_inner && evs[1].code == EventCode::INNER_REBOOT_CHARGE,
          "BatteryChargerFilter emits 10011 (BASE_CHARGE) + INNER_REBOOT_CHARGE when docking at 1%");
    evs.clear();
    // Exact stock charging suppression: cur_mode == CHARGE_FG (!= 1) suppresses LOW_BATTERY_20,
    // and <2% while charging emits INNER_REBOOT_CHARGE (81) -> system("reboot charge")!
    bcf.set_current_mode(ModeId::CHARGE_FG);
    bcf.update_battery_raw(25, evs);
    bool spurious_low20 = false;
    for (const auto& e : evs) if (!e.is_inner && e.code == EventCode::LOW_BATTERY_20) spurious_low20 = true;
    check(!spurious_low20, "BatteryChargerFilter suppresses LOW_BATTERY_20 when mode != GROUND (CHARGE_FG)");
    evs.clear();
    bcf.update_battery_raw(9, evs);
    bool got_reboot_chg = false;
    for (const auto& e : evs) {
        if (e.is_inner && e.code == EventCode::INNER_REBOOT_CHARGE && e.param.empty()) got_reboot_chg = true;
    }
    check(got_reboot_chg, "BatteryChargerFilter emits Inner(81) INNER_REBOOT_CHARGE for <2% while charging (W5)");
    bcf.set_current_mode(ModeId::GROUND);
    evs.clear();
    bcf.update_charge_type(0, evs); // Unplug dock -> 11010 (END_LINE, NOT 11011!)
    check(evs.size() == 1 && evs[0].code == EventCode::END_LINE,
          "BatteryChargerFilter emits 11010 (END_LINE) on dock unplug (matches 1.2.82.MII_app)");
    evs.clear();
    bcf.update_battery_raw(55, evs); // 1% -> 51% rising across 50% -> 10013
    bool got_hi50 = false;
    for (const auto& e : evs) if (!e.is_inner && e.code == EventCode::HIGH_BATTERY_50) got_hi50 = true;
    check(got_hi50, "BatteryChargerFilter emits 10013 (HIGH_BATTERY_50) on <=49% -> >=50% edge");

    // 5. McuEventDecoder (0x0031 + 0x0038 + H4 regressions)
    McuEventDecoder md;
    evs.clear();
    SpiFrame f31;
    f31.cmd_id = static_cast<uint16_t>(McuCmd::ReportRobotStatus);
    // Regression H4: initial upright idle frame (b1=0, b8=0) must emit ZERO spurious events
    f31.payload = {0x00, 0, 0, 0, 0, 0, 0, 0, 0};
    md.decode_frame(f31, 900, evs);
    check(evs.empty(), "McuEventDecoder emits zero events on initial upright idle 0x0031 (H4)");
    // Regression H4: steady held b4=1 (no 0->1 rising edge) must NOT count as 2 light shakes
    f31.payload = {0x00, 0, 0, 0, 1, 0, 0, 0, 0};
    md.decode_frame(f31, 920, evs);
    md.decode_frame(f31, 940, evs);
    check(evs.empty(), "McuEventDecoder edge-gates b4==1 light shake (no false trigger on steady 1)");
    f31.payload = {0x00, 3, 1, 0, 2, 0, 1, 0, 1}; // PICK_UP(3), fist-bump(1->31010+10031), L large ear, rot done, small10
    md.decode_frame(f31, 1000, evs);
    auto has_code = [&](int32_t c) {
        for (const auto& e : evs) if (!e.is_inner && e.code == c) return true;
        return false;
    };
    check(has_code(EventCode::PICK_UP) && has_code(EventCode::SUCCESSFUL_GIVE_FIVE) &&
              has_code(EventCode::PUSH_LEAVE) && has_code(EventCode::LARGE_LEFT_EAR) &&
              has_code(EventCode::SUCCESS_ROTATE) && has_code(EventCode::SMALL_ANGLE_10),
          "McuEventDecoder decodes 0x0031 PICK_UP, GIVE_FIVE+PUSH_LEAVE, EAR, ROTATE, WAIST_10");
    evs.clear();
    f31.payload = {0x00, 2, 0, 0, 3, 0, 0, 0, 0}; // FALL(2), stop large ear, larger10
    md.decode_frame(f31, 1100, evs);
    check(has_code(EventCode::FALL) && has_code(EventCode::STOP_LARGE_LEFT_EAR) &&
              has_code(EventCode::LARGER_ANGLE_10),
          "McuEventDecoder decodes 0x0031 FALL (val=2) and edge resets");

    evs.clear();
    SpiFrame f38;
    f38.cmd_id = static_cast<uint16_t>(McuCmd::ReportEarCycles);
    f38.payload = {static_cast<uint8_t>(static_cast<int8_t>(-2)), 0, 0, 0, 1, 0, 0, 0};
    md.decode_frame(f38, 1200, evs);
    check(has_code(EventCode::EAR_ABNORMAL) && has_code(EventCode::L_EAR_CCW_2) &&
              has_code(EventCode::R_EAR_CW_1),
          "McuEventDecoder decodes 0x0038 multi-turn ear abnormal cycles");
    // Regression H4: repeated non-zero 0x0038 re-emits EAR_ABNORMAL (matches 0xebd9d0)
    evs.clear();
    md.decode_frame(f38, 1300, evs);
    check(has_code(EventCode::EAR_ABNORMAL),
          "McuEventDecoder re-emits 0x0038 EAR_ABNORMAL on repeated non-zero report (H4)");

    // Regression W5: 0x0031 b0 checks bit 1 (BREAK_RIGHT_EAR) before bit 0 (BREAK_LEFT_EAR),
    // 0x0039 empty payload emits INNER_HEAD_LOWEST_OFF (411014), 0x0033 emits INNER_IMU_HW_ERROR ({7, 0})
    evs.clear();
    f31.payload = {0x03, 2, 0, 0, 3, 0, 0, 0, 0};
    md.decode_frame(f31, 1350, evs);
    check(evs.size() >= 2 && evs[0].code == EventCode::BREAK_RIGHT_EAR &&
              evs[1].code == EventCode::BREAK_LEFT_EAR,
          "McuEventDecoder 0x0031 b0 emits BREAK_RIGHT_EAR (bit1) before BREAK_LEFT_EAR (bit0) (W5)");
    evs.clear();
    SpiFrame f39;
    f39.cmd_id = static_cast<uint16_t>(McuCmd::ReportHeadDownLowest);
    md.decode_frame(f39, 1360, evs);
    check(evs.size() == 1 && evs[0].is_inner && evs[0].code == EventCode::INNER_HEAD_LOWEST_OFF,
          "McuEventDecoder 0x0039 empty payload emits INNER_HEAD_LOWEST_OFF (411014) (W5)");
    evs.clear();
    SpiFrame f33;
    f33.cmd_id = static_cast<uint16_t>(McuCmd::ReportImuError);
    md.decode_frame(f33, 1370, evs);
    check(evs.size() == 1 && evs[0].is_inner && evs[0].code == EventCode::INNER_IMU_HW_ERROR &&
              evs[0].param.size() == 2 && evs[0].param[0] == 7U && evs[0].param[1] == 0U,
          "McuEventDecoder 0x0033 emits INNER_IMU_HW_ERROR (400033, {7,0}) (W5)");
}

void test_vision_json_parsers() {
    // Regression C2: is_simlar == 0 is KNOWN (30005 + 4B LE uid + role), is_simlar != 0 is STRANGER (31005);
    // multi-face face_info[] prefers largest-bbox known face over larger stranger; face_disappear==1 ignored.
    std::vector<SensorEvent> evs;
    parse_facerec_json(
        R"({"face_disappear":0,"face_info":[{"x1":0.0,"y1":0.0,"x2":100.5,"y2":100.5,"is_simlar":1,"uid":0},{"x1":0.5,"y1":0.5,"x2":40.5,"y2":40.5,"is_simlar":0,"uid":12345},{"x1":0.25,"y1":0.25,"x2":70.75,"y2":70.75,"is_simlar":0,"uid":67890}]})",
        /*known_face_role=*/2, evs);
    bool got_known = false, got_stranger = false, got_role = false;
    uint32_t got_uid = 0;
    for (const auto& e : evs) {
        if (e.code == 30005) { // FACE_RECOGNITION_SUCCESS
            got_known = true;
            if (e.param.size() == 4) got_uid = read_le32(e.param.data());
        }
        if (e.code == 31005) got_stranger = true; // STRANGE_FACE_RECOGNITION
        if (e.code == 34005) got_role = true;     // role 2 -> 32005 + 2*1000
    }
    check(got_known && !got_stranger && got_uid == 67890U && got_role,
          "parse_facerec_json C2: is_simlar==0 selects largest known face (uid=67890, role=34005) over stranger");

    // Regression W4: real robot nested face_info[i]["box"]["x1"|"y1"|"x2"|"y2"] selects largest known face,
    // and "face_info": null does NOT jump into a trailing unrelated array!
    evs.clear();
    parse_facerec_json(
        R"({"face_disappear":0,"face_info":[{"box":{"x1":0,"y1":0,"x2":20,"y2":20},"is_simlar":0,"uid":111},{"box":{"x1":0,"y1":0,"x2":80,"y2":80},"is_simlar":0,"uid":222}]})",
        -1, evs);
    check(evs.size() == 1 && evs[0].code == 30005 && evs[0].param.size() == 4 &&
              read_le32(evs[0].param.data()) == 222U,
          "parse_facerec_json W4: nested box{x1,y1,x2,y2} picks largest known face (uid=222)");
    evs.clear();
    parse_facerec_json(R"({"face_disappear":0,"face_info":null,"extra":[{"is_simlar":1,"uid":0}]})", -1, evs);
    check(evs.empty(), "parse_facerec_json W4: face_info:null ignores trailing unrelated arrays");

    // Stranger only (is_simlar != 0)
    evs.clear();
    parse_facerec_json(R"({"face_disappear":0,"face_info":[{"bbox":[0,0,50,50],"is_simlar":1,"uid":0}]})", 0, evs);
    check(evs.size() == 1 && evs[0].code == 31005,
          "parse_facerec_json C2: is_simlar==1 emits STRANGE_FACE_RECOGNITION (31005)");

    // Cached stranger-* row in LoonaFaceID_v0.0.1.db matching with is_simlar==0 must emit 31005 (NOT 30005 uid=-1)
    // and must NEVER shadow real family members (0, 1, 2) present in the same frame!
    evs.clear();
    std::vector<int32_t> extra_uids;
    parse_facerec_json(
        R"({"face_disappear":0,"face_info":[{"uid":"stranger-20261231104543","is_simlar":0,"box":{"x1":0,"y1":0,"x2":200,"y2":200}}]})",
        -1, evs, &extra_uids);
    check(evs.size() == 1 && evs[0].code == 31005 && extra_uids.empty(),
          "parse_facerec_json treats auto-cached stranger-* DB match (is_simlar==0) as UNRECOGNIZED (31005)");

    evs.clear();
    extra_uids.clear();
    parse_facerec_json(
        R"({"face_disappear":0,"face_info":[)"
        R"({"uid":"stranger-20261231104543","is_simlar":0,"box":{"x1":0,"y1":0,"x2":300,"y2":300}},)"
        R"({"uid":"0","is_simlar":0,"box":{"x1":0,"y1":0,"x2":40,"y2":40}},)"
        R"({"uid":"2","is_simlar":0,"box":{"x1":0,"y1":0,"x2":70,"y2":70}},)"
        R"({"uid":"1","is_simlar":0,"box":{"x1":0,"y1":0,"x2":100,"y2":100}}]})",
        -1, evs, &extra_uids);
    check(evs.size() == 1 && evs[0].code == 30005 && read_le32(evs[0].param.data()) == 1U &&
              extra_uids.size() == 2 && extra_uids[0] == 0 && extra_uids[1] == 2,
          "parse_facerec_json extracts all 3 known family UIDs (primary=1, extras=0,2) ignoring larger cached stranger-*");

    // face_disappear == 1 ignored; == 2 emits 31000
    evs.clear();
    parse_facerec_json(R"({"face_disappear":1,"face_info":[]})", -1, evs);
    check(evs.empty(), "parse_facerec_json C2: face_disappear==1 is ignored");
    parse_facerec_json(R"({"face_disappear":2,"face_info":[]})", -1, evs);
    check(evs.size() == 1 && evs[0].code == 31000,
          "parse_facerec_json C2: face_disappear==2 emits FACE_DISAPPEAR (31000)");

    // Regression H7: parse_objdet_json edge-triggers STUCK (20012) ONLY on false -> true
    bool prev_stuck = false;
    evs.clear();
    parse_objdet_json(R"({"stuck":true})", evs, &prev_stuck);
    check(evs.size() == 1 && evs[0].code == EventCode::STUCK && prev_stuck,
          "parse_objdet_json H7: emits STUCK (20012) on false->true transition");
    evs.clear();
    parse_objdet_json(R"({"stuck":true})", evs, &prev_stuck);
    check(evs.empty() && prev_stuck,
          "parse_objdet_json H7: suppresses duplicate STUCK while remaining true");
    parse_objdet_json(R"({"stuck":false})", evs, &prev_stuck);
    check(evs.empty() && !prev_stuck,
          "parse_objdet_json H7: re-arms prev_stuck on false");
    parse_objdet_json(R"({"stuck":true})", evs, &prev_stuck);
    check(evs.size() == 1 && evs[0].code == EventCode::STUCK,
          "parse_objdet_json H7: emits STUCK again after re-arm");

    // Regression W5: parse_objdet_json inspects top-level "stuck" only (ignores nested objects)
    evs.clear();
    prev_stuck = false;
    parse_objdet_json(R"({"nested":{"stuck":true},"stuck":false})", evs, &prev_stuck);
    check(evs.empty() && !prev_stuck,
          "parse_objdet_json W5: ignores nested 'stuck':true when top-level is false");

    // Regression W5: exact NavigationWrite::write_entry (0xfa5f10) ground-truth mappings
    // - WRITE_CMD 58: 0 -> none; 1 -> 30000+31001; 2 -> 30000+32001; 3 -> 30000+30001
    evs.clear();
    map_nav_write_to_events(58, {0, 0}, evs);
    check(evs.empty(), "map_nav_write_to_events(58, param=0) emits no spurious FACE_DETECTED");
    map_nav_write_to_events(58, {1, 0}, evs);
    check(evs.size() == 2 && evs[0].code == 30000 && evs[1].code == 31001,
          "map_nav_write_to_events(58, param=1) emits FACE_DETECTED + 31001 (W5)");
    evs.clear();
    map_nav_write_to_events(58, {2, 0}, evs);
    check(evs.size() == 2 && evs[0].code == 30000 && evs[1].code == 32001,
          "map_nav_write_to_events(58, param=2) emits FACE_DETECTED + 32001 (W5)");
    evs.clear();
    map_nav_write_to_events(58, {3, 0}, evs);
    check(evs.size() == 2 && evs[0].code == 30000 && evs[1].code == 30001,
          "map_nav_write_to_events(58, param=3) emits FACE_DETECTED + 30001 (W5)");

    // - WRITE_CMD 29 & 30 are synchronous SPI cmd_id=0x01 motor writes (no fake 411001/411002 events)
    evs.clear();
    map_nav_write_to_events(29, {1, 0}, evs);
    map_nav_write_to_events(30, {1, 0}, evs);
    check(is_nav_sync_motor_cmd(29) && is_nav_sync_motor_cmd(30) && evs.empty(),
          "WRITE_CMD 29 & 30 routed as sync SPI motor commands without fake InnerEvents (W5)");

    // - WRITE_CMD 50: param > 0 emits 31050; param == 0 ignored
    evs.clear();
    map_nav_write_to_events(50, {0, 0}, evs);
    check(evs.empty(), "WRITE_CMD 50 param=0 emits nothing (W5)");
    map_nav_write_to_events(50, {1, 0}, evs);
    check(evs.size() == 1 && evs[0].code == 31050, "WRITE_CMD 50 param=1 emits 31050 (W5)");

    // - WRITE_CMD 82 & 83: attach UTF-8 {"path_id":42} when param==1 & len>=4
    evs.clear();
    map_nav_write_to_events(82, {1, 0, 42, 0}, evs);
    map_nav_write_to_events(83, {1, 0, 42, 0}, evs);
    check(evs.size() == 2 && evs[0].code == 20011 &&
              std::string(evs[0].param.begin(), evs[0].param.end()) == "{\"path_id\":42}" &&
              evs[1].code == 20014 &&
              std::string(evs[1].param.begin(), evs[1].param.end()) == "{\"path_id\":42}",
          "WRITE_CMD 82 & 83 attach UTF-8 {\"path_id\":42} payload (W5)");

    // - WRITE_CMD 84: 1 -> Inner(120), 0 -> Inner(124); WRITE_CMD 85: >0 -> Inner(121) + 2B LE
    evs.clear();
    map_nav_write_to_events(84, {1, 0}, evs);
    map_nav_write_to_events(84, {0, 0}, evs);
    map_nav_write_to_events(85, {0, 0}, evs);
    map_nav_write_to_events(85, {50, 0}, evs);
    check(evs.size() == 3 &&
              evs[0].is_inner && evs[0].code == EventCode::INNER_TELEOP_OK &&
              evs[1].is_inner && evs[1].code == EventCode::INNER_TELEOP_FAIL &&
              evs[2].is_inner && evs[2].code == EventCode::INNER_TELEOP_DIST &&
              evs[2].param.size() == 2 && read_le16(evs[2].param.data()) == 50,
          "WRITE_CMD 84 (120/124) & WRITE_CMD 85 (>0 -> 121 + LE16) match 0xfa7704/0xfa782c (W5)");
}

void test_th1520_kws_doa() {
    // Exact DOA angle conversion (0xf27b44: raw - 45, wrap >180 via raw - 405)
    check(th1520_doa_raw_to_body_deg(45) == 0,     "TH1520 DOA raw=45 -> 0 deg (front)");
    check(th1520_doa_raw_to_body_deg(0) == -45,    "TH1520 DOA raw=0 -> -45 deg");
    check(th1520_doa_raw_to_body_deg(135) == 90,   "TH1520 DOA raw=135 -> +90 deg");
    check(th1520_doa_raw_to_body_deg(225) == 180,  "TH1520 DOA raw=225 -> +180 deg");
    check(th1520_doa_raw_to_body_deg(226) == -179, "TH1520 DOA raw=226 -> -179 deg");
    check(th1520_doa_raw_to_body_deg(359) == -46,  "TH1520 DOA raw=359 -> -46 deg");

    // Exact 4-decimal quantized stage-2 threshold check (0xc79810)
    check(!th1520_kws_passes_threshold(0.89994f, 0.9), "TH1520 KWS 0.89994 < 0.9 rejected");
    check(th1520_kws_passes_threshold(0.89996f, 0.9),  "TH1520 KWS 0.89996 rounds to 9000 >= 9000");
    check(th1520_kws_passes_threshold(0.92f, 0.9),     "TH1520 KWS 0.92 >= 0.9 passes");

    auto wp = th1520_build_work_param_payload(0.60f);
    std::string wps(wp.begin(), wp.end());
    check(wps == "words=hh ah l ow l uw n ah;thresh=0.600000;major=1;\n",
          "TH1520 SetWorkParam ASCII payload matches 0x1096300 verbatim");

    // Multi-phrase EN + RO SetWorkParam payload (preserves RO phrases + crisp RO 'a' variants instead of single EN word)
    auto ro_phrases = th1520_default_wake_phrases();
    auto mwp = th1520_build_multi_work_param_payload(0.60f, ro_phrases);
    std::string mwps(mwp.begin(), mwp.end());
    check(ro_phrases.size() == 9 && mwp.size() < 480U &&
              mwps.find("hh ah l ow l uw n ah") != std::string::npos &&
              mwps.find("hh eh l ow l uw n ah") != std::string::npos &&
              mwps.find("hh ey l uw n ah") != std::string::npos &&
              mwps.find("b uw n ah l uw n ah") != std::string::npos &&
              mwps.find("b uw n ah l uw n aa") != std::string::npos &&
              mwps.find("b uw n aa l uw n aa") != std::string::npos &&
              mwps.find("b uh n ah l uw n aa") != std::string::npos &&
              mwps.find("s aa l uw t l uw n ah") != std::string::npos &&
              mwps.find("s aa l uw t l uw n aa") != std::string::npos &&
              mwps.find("thresh=0.600,0.600,0.550,0.550,0.550,0.550,0.550,0.550,0.550;major=1,1,1,1,1,1,1,1,1;\n") != std::string::npos,
          "TH1520 multi-phrase EN+RO SetWorkParam payload packs all 9 phrases & thresholds under 480 B");
    auto ro4_mwp = th1520_build_multi_work_param_payload(0.78f, th1520_ro4_wake_phrases());
    std::string ro4_s(ro4_mwp.begin(), ro4_mwp.end());
    check(ro4_s.find("thresh=0.780,0.780,0.730,0.730;major=1,1,1,1;\n") != std::string::npos,
          "TH1520 RO4 fallback oneway payload applies -0.05 offset to non-xcheck phrases");

    // Unsolicited 0x0220 -> 0x0221 -> 0x0222 parsing & dispatch
    Th1520Client cli;
    bool got_kws = false;
    Th1520KwsEvent captured{};
    // Inject frames directly via process_unsolicited_frame after constructing RX wire frames
    std::vector<uint8_t> stream;
    auto f220 = th1520_build_frame(0x0220, 0, {}, /*include_crc=*/true);
    auto f221 = th1520_build_frame(0x0221, 0, {135, 0}, /*include_crc=*/true); // raw 135 -> +90 deg
    float sc = 0.94f;
    std::vector<uint8_t> sc_pl(4);
    std::memcpy(sc_pl.data(), &sc, 4);
    auto f222 = th1520_build_frame(0x0222, 0, sc_pl, /*include_crc=*/true);
    stream.insert(stream.end(), f220.begin(), f220.end());
    stream.insert(stream.end(), f221.begin(), f221.end());
    stream.insert(stream.end(), f222.begin(), f222.end());

    Th1520Frame parsed;
    int count = 0;
    uint16_t raw_doa = 0;
    float got_sc = 0.0f;
    while (th1520_try_parse_frame(stream, parsed)) {
        ++count;
        if (parsed.cmd == 0x0221 && parsed.payload.size() >= 2) {
            raw_doa = static_cast<uint16_t>(parsed.payload[0] | (parsed.payload[1] << 8));
        } else if (parsed.cmd == 0x0222 && parsed.payload.size() >= 4) {
            std::memcpy(&got_sc, parsed.payload.data(), 4);
            got_kws = true;
            captured.confidence = got_sc;
            captured.doa_body_deg = th1520_doa_raw_to_body_deg(raw_doa);
        }
    }
    check(count == 3 && got_kws && std::fabs(captured.confidence - 0.94f) < 1e-5f &&
              captured.doa_body_deg == 90,
          "TH1520 unsolicited 0x0220 -> 0x0221(135->+90deg) -> 0x0222(0.94) parses cleanly");
}

void test_alg_diff_and_os_timeline() {
    // alg_attr bit 0 (1,3)=continuous, bit 1 (2,3)=high-priority
    std::vector<AlgSpec> prev = {{2, 0}, {101, 0}, {317, 1}, {501, 3}, {9, 2}};
    std::vector<AlgSpec> next = {{4, 0}, {106, 0}, {317, 1}, {501, 3}, {8, 2}};
    auto to_stop  = compute_alg_stop_order(prev, next);
    auto to_start = compute_alg_start_order(next, prev);

    // 317 (attr=1) and 501 (attr=3) MUST stay running (neither stopped nor restarted!)
    // to_stop order: normal desc [101, 2] ++ high desc [9]
    check(to_stop.size() == 3 && to_stop[0].alg_id == 101 && to_stop[1].alg_id == 2 &&
              to_stop[2].alg_id == 9,
          "AlgCaller stop order: keeps continuous (317,501), stops normal desc [101,2] then high desc [9]");
    // to_start order: high asc [8] ++ normal asc [4, 106]
    check(to_start.size() == 3 && to_start[0].alg_id == 8 && to_start[1].alg_id == 4 &&
              to_start[2].alg_id == 106,
          "AlgCaller start order: keeps continuous (317,501), starts high asc [8] then normal asc [4,106]");

    // Regression W5: exact std::set_difference by alg_id (0x01012bc0 / 0x01011cd0)
    {
        // call_alg_stop(cur, next) keeps {a in next | (a.attr & 1) != 0}
        // call_alg_start(cur, prev) skips {a in prev | (a.attr & 1) != 0}
        std::vector<AlgSpec> a_cont = {{10, 1}};
        std::vector<AlgSpec> a_nonc = {{10, 0}};
        auto st1 = compute_alg_stop_order(a_cont, a_nonc); // next lacks bit0 -> stopped (size 1)
        auto sr1 = compute_alg_start_order(a_nonc, a_cont); // prev has bit0   -> skipped (empty)
        auto st2 = compute_alg_stop_order(a_nonc, a_cont); // next has bit0   -> kept    (empty)
        auto sr2 = compute_alg_start_order(a_cont, a_nonc); // prev lacks bit0 -> started (size 1)
        check(st1.size() == 1 && sr1.empty() && st2.empty() && sr2.size() == 1,
              "AlgCaller exact std::set_difference by alg_id (0x01012bc0/0x01011cd0 parity, W5)");

        std::vector<uint32_t> sids = {1, 501, 11, 101, 430};
        sort_algs_stop_order(sids);
        check(sids.size() == 5 && sids[0] == 11 && sids[1] == 430 && sids[2] == 101 &&
                  sids[3] == 1 && sids[4] == 501,
              "sort_algs_stop_order stops superfeat (11) first, then normal desc [430,101,1], then high [501] (W4)");
    }

    // Regression W5: exact AlgDescriptor flags against 1.2.82.MII_app AlgFactory
    {
        const auto* d6   = find_alg_descriptor(6);
        const auto* d7   = find_alg_descriptor(7);
        const auto* d405 = find_alg_descriptor(405);
        const auto* d410 = find_alg_descriptor(410);
        const auto* d411 = find_alg_descriptor(411);
        const auto* d412 = find_alg_descriptor(412);
        const auto* d413 = find_alg_descriptor(413);
        const auto* d315 = find_alg_descriptor(315);
        check(d6 && !d6->toggle_foot &&
                  d7 && std::strcmp(d7->param_str, "") == 0 &&
                  d405 && d405->toggle_follow_0x47 && d405->invert_foot_toggle &&
                  d410 && d410->toggle_follow_0x47 && !d410->invert_foot_toggle &&
                  d413 && d413->toggle_follow_0x47 &&
                  d411 && !d411->needs_pattern && d412 && !d412->needs_pattern &&
                  d315 && d315->sub_type == 1000,
              "AlgRegistry exact flags: alg 6/7/315/405/410/411/412/413 match AlgFactory (W5)");
    }

    // SendOs timeline overlap suppression (0xf2d370)
    std::vector<OsPair> pairs = {
        {10, 0, 1, 5}, // stop=5 covered by os_id=20 (3..8) -> STOP@5 suppressed!
        {20, 0, 3, 8}, // STOP@8 emitted
    };
    auto tl = MaterialDb::build_os_timeline(pairs);
    check(tl.size() == 3 && tl[0].op == 0 && tl[0].time_sec == 1 &&
              tl[1].op == 0 && tl[1].time_sec == 3 &&
              tl[2].op == 1 && tl[2].time_sec == 8,
          "SendOs::build_os_timeline suppresses covered STOP and sorts chronologically");

    // block_info parser (exact DBControl::extract_timepoint @ 35123: srt_ms, end_ms, event_code)
    auto ivs = MaterialDb::parse_block_info("[0, 500, 10004], [100, 1200, 20008]");
    check(ivs.size() == 2 && ivs[0].srt_ms == 0 && ivs[0].end_ms == 500 && ivs[0].event_code == 10004 &&
              ivs[1].srt_ms == 100 && ivs[1].end_ms == 1200 && ivs[1].event_code == 20008,
          "MaterialDb::parse_block_info parses (srt_ms, end_ms, event_code) triplets (C4)");
    auto bad_ivs = MaterialDb::parse_block_info("0, 500, 10004, 999");
    check(bad_ivs.empty(), "MaterialDb::parse_block_info rejects non-multiple-of-3 counts (C4)");
}

void test_transition_and_waist_adjust() {
    TxtScript sc;
    sc.frames.resize(25);
    for (size_t i = 0; i < 25; ++i) {
        sc.frames[i].motor_words[2] = 500; // waist L
        sc.frames[i].motor_words[3] = 520; // waist R
    }
    // 1. is_adjust_waist == 1: delta = cur_l (400) - line1.col4 (500) = -100 on frames 0..23, frame 24 untouched!
    TxtScript adj = sc;
    check(apply_waist_adjust_offset(adj, 400) &&
              adj.frames[0].motor_words[2] == 400 && adj.frames[0].motor_words[3] == 420 &&
              adj.frames[23].motor_words[2] == 400 && adj.frames[24].motor_words[2] == 500,
          "apply_waist_adjust_offset (is_adjust_waist==1) shifts frames 0..N-2 and leaves last frame");

    // 2. Exact vendor sdiv TransitionGenerator mode
    TxtScript sdiv_sc = sc;
    sdiv_sc.frames[19].motor_words[2] = 680;
    sdiv_sc.frames[19].motor_words[3] = 680;
    check(apply_waist_transition(sdiv_sc, 300, 300, 20, nullptr, /*exact_vendor_sdiv=*/true) &&
              sdiv_sc.frames[0].motor_words[2] == 300 &&
              sdiv_sc.frames[1].motor_words[2] == 321 && // (680-300)/(20-2) = 380/18 = 21
              sdiv_sc.frames[19].motor_words[2] == 680,
          "apply_waist_transition exact_vendor_sdiv matches libtransition_generator.so step=21");

    // 3. Invalid cur_waist (>1300) falls back to prev_script
    TxtScript prev;
    prev.frames.resize(2);
    prev.frames[1].motor_words[2] = 450;
    prev.frames[1].motor_words[3] = 460;
    TxtScript fb = sc;
    check(apply_waist_transition(fb, 2000, 2000, 20, &prev, false) &&
              fb.frames[0].motor_words[2] == 450 && fb.frames[0].motor_words[3] == 460,
          "apply_waist_transition (>1300) falls back to prev_script non-zero pose");
}

void test_real_material_db_and_lifecycle(const std::string& db_path) {
    MaterialDb db;
    std::string err;
    check(db.load(db_path, err), ("MaterialDb::load(" + db_path + ")").c_str());
    if (!db.is_loaded()) {
        std::fprintf(stderr, "  err: %s\n", err.c_str());
        return;
    }

    const auto& st = db.stats();
    std::printf("[info] Preloaded real material.db in %.2f ms (modes=%zu states=%zu rsps=%zu "
                "rsp_state=%zu rsp_mode=%zu rsp_rsp=%zu rsp_alg=%zu osg_os=%zu algs=%zu)\n",
                st.load_ms, st.modes, st.states, st.rsps,
                st.rsp_state_edges, st.rsp_mode_edges, st.rsp_rsp_edges,
                st.rsp_alg_rows, st.osg_os_rows, st.algorithms);

    check(st.modes == 52 && st.states == 1052 && st.rsps == 8681 && st.algorithms == 99,
          "Real material.db exact row counts (52 modes, 1052 states, 8681 rsps, 99 algorithms)");

    // Verify ALL 99 material.db algorithms are registered in alg_registry!
    int missing_algs = 0;
    for (uint32_t id = 1; id <= 1000; ++id) {
        if (db.get_algorithm(id) && !find_alg_descriptor(id)) {
            std::fprintf(stderr, "  Missing alg_id in alg_registry: %u\n", id);
            ++missing_algs;
        }
    }
    check(missing_algs == 0 && all_alg_descriptors().size() == 100,
          "100% of material.db 99 algorithms (+ binary-only 316) mapped in alg_registry");

    // 2-tier personality resolution + empty-string rsp_max_range default (-1, not 0!)
    // + DBControl::get_algs_by_mode 3-way JOIN (W5)
    ResolvedRsp r0, r10;
    ResolvedRsp r12;
    check(db.resolve_rsp(1211, 10, r10) && db.resolve_rsp(1211, 12, r12) && r12.info.rsp_name == r10.info.rsp_name,
          "an affectionate astronaut is still an astronaut");
    check(db.resolve_rsp(1211, 0, r0) && db.resolve_rsp(1211, 10, r10) && r0.info.rsp_max_range == -1,
          "MaterialDb 2-tier resolution + empty-string rsp_max_range == -1 default (W4)");
    const auto* ground_init_algs = db.get_mode_init_algs(ModeId::GROUND);
    check(ground_init_algs && !ground_init_algs->empty(),
          "MaterialDb::get_mode_init_algs(GROUND) populated from 3-way JOIN (W5)");

    // Full autonomous lifecycle replay with deterministic RNG seed
    BehaviorEngine eng(db, /*rng_seed=*/42);
    eng.set_local_sec_of_day(12 * 3600); // deterministic noon (outside 21:00..09:00 DND)
    bool saw_th1520_oneway = false;
    bool saw_th1520_full   = false;
    int16_t last_doa_deg   = 999;
    int stop_rsp_calls     = 0;
    int last_poweroff_rsn  = -1;
    int reboot_charge_cnt  = 0;
    std::vector<uint8_t> last_mode_param;
    std::vector<uint32_t> mode_history;

    EngineCallbacks cb;
    cb.on_mode_changed = [&](uint32_t, uint32_t nm, const std::vector<uint8_t>& param) {
        mode_history.push_back(nm);
        last_mode_param = param;
    };
    cb.on_stop_rsp = [&](const ResolvedRsp&, const ResolvedRsp*) {
        ++stop_rsp_calls;
    };
    cb.on_th1520_mode = [&](bool fs, float) {
        if (fs) saw_th1520_full = true;
        else saw_th1520_oneway = true;
    };
    cb.on_doa_turn = [&](int16_t deg) { last_doa_deg = deg; };
    cb.on_poweroff = [&](int reason) { last_poweroff_rsn = reason; };
    cb.on_reboot_charge = [&]() { ++reboot_charge_cnt; };
    eng.set_callbacks(std::move(cb));

    int64_t t = 1000;
    check(eng.start(ModeId::GROUND, t), "BehaviorEngine::start(GROUND=1)");
    auto s = eng.snapshot();
    check(s.mode_id == 1 && s.state_id == 121 && s.state_type == 3 && s.rsp_id == 1211,
          "Boot Ground enters state 121 (state_type=3 boot-once) -> rsp 1211");

    // Stale 99999 with wrong rsp_id MUST be dropped
    check(!eng.notify_txt_finished(999999, t + 100) && eng.snapshot().rsp_id == 1211,
          "Stale 99999 with mismatched rsp_id is dropped");

    // Real 99999 (1211) -> 1212
    check(eng.notify_txt_finished(1211, t + 500) && eng.snapshot().rsp_id == 1212,
          "1211 TXT_FINISHED (99999) advances to rsp 1212");

    // Real 99999 (1212) -> end_state_id=0 -> random Ground natural idle (state_type=1)
    check(eng.notify_txt_finished(1212, t + 1000) && eng.snapshot().state_type == 1 &&
              eng.snapshot().mode_id == 1,
          "1212 TXT_FINISHED transitions via end_state_id=0 to Ground natural idle (state_type=1)");

    // Touch petting (10004) -> petting state (161) -> Stop Touch (11004)
    check(eng.handle_response_event(EventCode::TOUCH, {}, t + 2000) && eng.snapshot().state_id == 161,
          "TOUCH (10004) enters Ground petting state 161");
    check(eng.handle_response_event(EventCode::STOP_TOUCH, {}, t + 4000),
          "STOP_TOUCH (11004) handled cleanly from petting state");

    // Pick up (10002) -> Put down (11002)
    check(eng.handle_response_event(EventCode::PICK_UP, {}, t + 5000) && eng.snapshot().state_id == 181,
          "PICK_UP (10002) enters lifted state 181");
    check(eng.handle_response_event(EventCode::RIGHT_POSE, {}, t + 6000),
          "RIGHT_POSE (11002) returns from lifted state");

    // Stage-2 KWS threshold check: score=0.70 rejected vs score=0.95 accepted + DOA turn
    std::vector<uint8_t> sc_low(4), sc_hi(4);
    float f_low = 0.70f, f_hi = 0.95f;
    std::memcpy(sc_low.data(), &f_low, 4);
    std::memcpy(sc_hi.data(), &f_hi, 4);
    check(!eng.handle_inner_event(EventCode::INNER_WAKEUP_CON, sc_low, t + 7000, true, 90),
          "Stage-2 KWS rejects score=0.70 below wake_up_threshold");
    check(eng.handle_inner_event(EventCode::INNER_WAKEUP_CON, sc_hi, t + 7500, true, 90) &&
              eng.snapshot().mode_id == ModeId::VOICE && last_doa_deg == 90,
          "Stage-2 KWS accepts score=0.95 -> switches to Voice mode 4 + emits DOA turn +90 deg");

    // Return to Ground -> trigger Low Battery -> Dock -> ChargeFg -> Unplug -> Sleep -> PowerKey Wake
    check(eng.switch_mode(ModeId::GROUND, {}, t + 8000) && eng.snapshot().state_id != 121,
          "Re-entering Ground does NOT repeat boot-once state 121 (m_startup_done_modes)");

    // Regression H5.1 + M1.1: INNER_POWERKEY_DOWN stops active rsp, blocks events, & drops stale 99999
    const int stops_before_pk = stop_rsp_calls;
    const uint64_t stopped_rid = eng.snapshot().rsp_id;
    check(eng.handle_inner_event(EventCode::INNER_POWERKEY_DOWN, {}, t + 8200) &&
              stop_rsp_calls > stops_before_pk,
          "INNER_POWERKEY_DOWN stops active playback via on_stop_rsp (H5.1)");
    check(!eng.handle_response_event(EventCode::TOUCH, {}, t + 8250),
          "Events are suppressed while power key is held (special_pre_process_powerkey)");
    // Release power key (short press -> clears powerkey_held_ and enters Sleep)
    eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, t + 8300);
    check(eng.switch_mode(ModeId::GROUND, {}, t + 8350), "Return to Ground after power key release");
    eng.stop_active_rsp();
    check(!eng.notify_txt_finished(stopped_rid ? stopped_rid : 1211, t + 8360),
          "Stale TXT_FINISHED (99999) is dropped when !has_rsp_ after stop_active_rsp (M1.1)");
    check(eng.switch_mode(ModeId::GROUND, {0, 0, 0, 0}, t + 8370), "Re-enter Ground rsp cleanly");

    // Regression: late INNER_DELAYED_DOA arriving <=150 ms after KWS triggers body turn
    last_doa_deg = 999;
    check(eng.handle_inner_event(EventCode::INNER_WAKEUP_CON, sc_hi, t + 8400, /*has_doa=*/false, 0) &&
              last_doa_deg == 999,
          "KWS without DOA switches mode without bogus turn");
    check(eng.handle_inner_event(EventCode::INNER_DELAYED_DOA, {}, t + 8480, /*has_doa=*/true, -45) &&
              last_doa_deg == -45,
          "INNER_DELAYED_DOA within 150 ms of passing KWS emits DOA turn -45 deg");
    check(eng.switch_mode(ModeId::GROUND, {}, t + 8600), "Return to Ground after DOA test");

    // Regression: global 40000 exclusion bitmask (Accompany mode 80 must NOT force-switch to VOICE=4)
    check(eng.switch_mode(ModeId::ACCOMPANY, {}, t + 8700), "Switch to Accompany mode 80");
    eng.handle_response_event(EventCode::VC_AROUSAL, {}, t + 8800);
    check(eng.snapshot().mode_id != ModeId::VOICE,
          "Global VC_AROUSAL (40000) excluded in Accompany mode 80 (0xc68b90 parity)");
    check(eng.switch_mode(ModeId::GROUND, {}, t + 8900), "Return to Ground");

    // Regression: Stage-2 KWS baseline threshold (0.85 default, Strict 0.90 honored on 0.85 idle state)
    // and own-audio KWS protection floor (rejects self-triggers up to 0.966, passes 0.99 human wake).
    {
        eng.switch_mode(ModeId::GROUND, {}, t + 9000);
        eng.set_kws_threshold_cap(0.85);
        check(std::fabs(eng.effective_kws_threshold() - 0.85) < 1e-6,
              "Quiet-room KWS threshold honors configured baseline 0.85");
        eng.set_kws_threshold_cap(0.90);
        check(std::fabs(eng.effective_kws_threshold() - 0.90) < 1e-6,
              "Strict KWS threshold 0.90 is honored even on 0.85 idle states");
        eng.set_kws_threshold_cap(0.85);
        check(std::fabs(eng.effective_kws_threshold(0.968) - 0.968) < 1e-6,
              "Own-audio KWS protection raises effective threshold to active speaker floor 0.968");
        std::vector<uint8_t> sc_self(4), sc_human(4);
        float f_self = 0.966f, f_human = 0.990f;
        std::memcpy(sc_self.data(), &f_self, 4);
        std::memcpy(sc_human.data(), &f_human, 4);
        check(!eng.handle_inner_event(EventCode::INNER_WAKEUP_CON, sc_self, t + 9100, false, 0, 0.968) &&
                  eng.snapshot().mode_id == ModeId::GROUND,
              "Own-audio KWS floor rejects 0.966 self-trigger during boosted speaker playback");
        check(eng.handle_inner_event(EventCode::INNER_WAKEUP_CON, sc_human, t + 9200, false, 0, 0.968) &&
                  eng.snapshot().mode_id == ModeId::VOICE,
              "Own-audio KWS floor still accepts strong 0.990 human wakeup");
        // Moderate own-audio floor (0.81) must NOT be overridden back up to 0.90+ by rsp_t
        eng.set_kws_threshold_cap(0.76);
        check(std::fabs(eng.effective_kws_threshold(0.81) - 0.81) < 1e-6,
              "Moderate own-audio floor 0.81 is respected without clamping up to rsp_t");
        eng.set_kws_threshold_cap(0.0);
        eng.switch_mode(ModeId::GROUND, {}, t + 9300);

        // Regression: CHARGE_FG 100% deep-sleep check respects is_auto_drive_out & DND (prevents 37s wake thrash!)
        auto prev_lbc = eng.low_battery_config();
        LowBatteryConfig lbc_no_exit = prev_lbc;
        lbc_no_exit.is_auto_drive_out = false;
        lbc_no_exit.auto_exit_charge_max_battery = 100;
        eng.set_low_battery_config(lbc_no_exit);
        check(!eng.should_wake_for_dock_full(100),
              "CHARGE_FG deep sleep stays asleep at 100% when is_auto_drive_out=0");
        lbc_no_exit.is_auto_drive_out = true;
        lbc_no_exit.not_disturb_start_sec = 22 * 3600;
        lbc_no_exit.not_disturb_end_sec = 8 * 3600;
        eng.set_low_battery_config(lbc_no_exit);
        eng.set_local_sec_of_day(23 * 3600);
        check(!eng.should_wake_for_dock_full(100),
              "CHARGE_FG deep sleep stays asleep at 100% inside DND window");
        eng.set_local_sec_of_day(12 * 3600);
        check(eng.should_wake_for_dock_full(100) && !eng.should_wake_for_dock_full(95),
              "CHARGE_FG deep sleep wakes at >=auto_exit_charge_max_battery outside DND");
        eng.set_local_sec_of_day(-1);
        eng.set_low_battery_config(prev_lbc);
    }

    // Regression H5.4 + H1: BASE_CHARGE passes {0}, CHARGE_FG KEY_POWER_TRIGGER stays in-place while charging,
    // SLEEP -> BASE_CHARGE syncs charge_type_=2 & INNER_BATTERY_CHANGED(111) updates battery_pct_ for auto-drive-out!
    last_mode_param.clear();
    check(eng.handle_response_event(EventCode::BASE_CHARGE, {}, t + 9000) &&
              eng.snapshot().mode_id == ModeId::CHARGE_FG && saw_th1520_oneway &&
              last_mode_param.size() == 1 && last_mode_param[0] == 0,
          "BASE_CHARGE (10011) switches to ChargeFg (18000) with param {0} & TH1520 oneway");
    check(eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, t + 9500) &&
              eng.snapshot().mode_id == ModeId::CHARGE_FG,
          "KEY_POWER_TRIGGER in ChargeFg while docked handles in-place without bouncing WAKEUP (H1)");
    check(eng.handle_response_event(EventCode::END_LINE, {}, t + 10000) &&
              eng.snapshot().mode_id == ModeId::SLEEP,
          "END_LINE (11010) from ChargeFg enters Sleep (16000)");
    // Dock while in SLEEP -> WAKEUP -> CHARGE_FG with {0} + charge_type_=2 + INNER_BATTERY_CHANGED(90%) -> hello drive-out
    last_mode_param.clear();
    check(eng.handle_response_event(EventCode::BASE_CHARGE, {}, t + 10200) &&
              eng.snapshot().mode_id == ModeId::CHARGE_FG &&
              last_mode_param.size() == 1 && last_mode_param[0] == 0,
          "BASE_CHARGE in Sleep routes via Wakeup -> ChargeFg with Dock param {0} & charge_type_=2 (H1)");
    LowBatteryConfig lbc = eng.low_battery_config();
    lbc.is_hello_auto_drive_out = true;
    lbc.hello_exit_charge_max_battery = 70;
    eng.set_low_battery_config(lbc);
    check(eng.handle_inner_event(EventCode::INNER_BATTERY_CHANGED, {50, 0}, t + 10300),
          "INNER_BATTERY_CHANGED (111) updates battery_pct_ to 50% (H1)");
    check(!eng.handle_response_event(EventCode::VC_AROUSAL, {}, t + 10400) &&
              eng.snapshot().mode_id == ModeId::CHARGE_FG,
          "VC_AROUSAL blocked at 50% (<70% hello_exit_charge_max_battery)");
    // Regression W5: Do-Not-Disturb window (21:00..09:00) blocks VC_AROUSAL hello drive-out at 22:30!
    eng.set_local_sec_of_day(22 * 3600 + 30 * 60);
    check(eng.in_not_disturb_time() &&
              !eng.should_wake_for_charge_voice(2, 85) &&
              !eng.should_wake_for_charge_voice(1, 85),
          "should_wake_for_charge_voice suppresses TH1520 wake during DND (22:30) and on USB");
    check(eng.handle_inner_event(EventCode::INNER_BATTERY_CHANGED, {85, 0}, t + 10500) &&
              !eng.handle_response_event(EventCode::VC_AROUSAL, {}, t + 10550) &&
              eng.snapshot().mode_id == ModeId::CHARGE_FG,
          "CHARGE_FG Do-Not-Disturb (22:30) blocks VC_AROUSAL auto-drive-out (W5)");
    eng.set_local_sec_of_day(12 * 3600); // noon -> allowed!
    check(!eng.in_not_disturb_time() &&
              eng.should_wake_for_charge_voice(2, 85) &&
              !eng.should_wake_for_charge_voice(2, 50) &&
              !eng.should_wake_for_charge_voice(1, 85),
          "should_wake_for_charge_voice allows dock voice wake at noon >= threshold, blocks USB/low batt");
    check(eng.handle_response_event(EventCode::VC_AROUSAL, {}, t + 10600) &&
              eng.snapshot().mode_id == ModeId::GROUND,
          "INNER_BATTERY_CHANGED (85%) at noon enables VC_AROUSAL hello auto-drive-out -> Ground (H1+W5)");
    // Regression W5: is_auto_drive_out @ 100% triggers automatic dock exit when DND ends
    eng.handle_response_event(EventCode::BASE_CHARGE, {}, t + 10620);
    lbc.is_auto_drive_out = true;
    lbc.auto_exit_charge_max_battery = 100;
    eng.set_low_battery_config(lbc);
    eng.set_local_sec_of_day(23 * 3600); // DND -> stays docked even at 100%
    eng.handle_inner_event(EventCode::INNER_BATTERY_CHANGED, {100, 0}, t + 10630);
    check(eng.snapshot().mode_id == ModeId::CHARGE_FG,
          "CHARGE_FG is_auto_drive_out waits during DND (23:00) at 100% (W5)");
    eng.set_local_sec_of_day(10 * 3600); // 10:00 -> tick() drives out!
    eng.tick(t + 10640);
    check(eng.snapshot().mode_id == ModeId::GROUND,
          "CHARGE_FG is_auto_drive_out exits dock to Ground when DND ends at 10:00 (W5)");
    lbc.is_auto_drive_out = false;
    eng.set_low_battery_config(lbc);
    eng.handle_response_event(EventCode::END_LINE, {}, t + 10700);
    check(eng.snapshot().charge_type == 0, "Unplug dock in Ground clears charge_type_ to 0");
    check(eng.switch_mode(ModeId::SLEEP, {}, t + 10800), "Enter Sleep cleanly after END_LINE");
    // SLEEP during Do-Not-Disturb (23:30) drops VC_AROUSAL (voice wake), while PowerKey still wakes!
    eng.set_local_sec_of_day(23 * 3600 + 30 * 60);
    check(!eng.handle_response_event(EventCode::VC_AROUSAL, {}, t + 10850) &&
              eng.snapshot().mode_id == ModeId::SLEEP,
          "SLEEP Do-Not-Disturb (23:30) suppresses VC_AROUSAL voice wake");
    eng.set_local_sec_of_day(12 * 3600);
    saw_th1520_full = false;
    check(eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, t + 11000) &&
              eng.snapshot().mode_id == ModeId::GROUND && saw_th1520_full,
          "KEY_POWER_TRIGGER from Sleep wakes via Wakeup (17000) -> Ground (1) & restores TH1520 fullspeed");

    // Regression W4: nonexistent mode_id rejected without clobbering active mode
    check(!eng.switch_mode(999999, {}, t + 11100) && eng.snapshot().mode_id == ModeId::GROUND,
          "BehaviorEngine rejects nonexistent mode_id 999999 without clobbering state (W4)");

    // Regression W4: MP4-only rsp (915311, is_mp4=1, is_txt=0) drops stale 99998 & advances on matching EOF
    {
        const uint32_t s91531 = 91531;
        std::vector<uint8_t> p915 = {
            static_cast<uint8_t>(s91531 & 0xFF), static_cast<uint8_t>((s91531 >> 8) & 0xFF),
            static_cast<uint8_t>((s91531 >> 16) & 0xFF), static_cast<uint8_t>((s91531 >> 24) & 0xFF)
        };
        check(eng.switch_mode(915, p915, t + 11200) && eng.snapshot().rsp_id == 915311 &&
                  eng.snapshot().is_mp4 && !eng.snapshot().is_txt,
              "Enter MP4-only state 91531 -> rsp 915311 (is_mp4=1, is_txt=0)");
        const uint64_t tr_before = eng.snapshot().transitions;
        check(!eng.notify_mp4_finished(t + 11250, 123456) && eng.snapshot().transitions == tr_before,
              "Stale MP4_FINISHED (99998) with wrong rsp_id is dropped (W4)");
        check(eng.notify_mp4_finished(t + 11300, 915311) && eng.snapshot().transitions > tr_before,
              "MP4-only rsp 915311 advances cleanly via notify_mp4_finished -> 99999 bridge (W4)");
    }

    // Regression W4 + W5: comm_id == 99999 in LOW_BATTERY (40 -> POWEROFF 2) AND QUIET (60 -> POWEROFF 4)
    {
        const uint32_t s4071 = 4071;
        std::vector<uint8_t> p4071 = {
            static_cast<uint8_t>(s4071 & 0xFF), static_cast<uint8_t>((s4071 >> 8) & 0xFF),
            static_cast<uint8_t>((s4071 >> 16) & 0xFF), static_cast<uint8_t>((s4071 >> 24) & 0xFF)
        };
        last_poweroff_rsn = -1;
        check(eng.switch_mode(ModeId::LOW_BATTERY, p4071, t + 11400) &&
                  eng.force_play_rsp(40712, t + 11410),
              "Enter LOW_BATTERY state 4071 -> rsp 40712");
        eng.notify_txt_finished(40712, t + 11450);
        check(eng.snapshot().mode_id == ModeId::POWEROFF && last_poweroff_rsn == 2,
              "comm_id 99999 in LOW_BATTERY 4071 triggers POWEROFF reason=2 (W4)");

        const uint32_t s6061 = 6061;
        std::vector<uint8_t> p6061 = {
            static_cast<uint8_t>(s6061 & 0xFF), static_cast<uint8_t>((s6061 >> 8) & 0xFF),
            static_cast<uint8_t>((s6061 >> 16) & 0xFF), static_cast<uint8_t>((s6061 >> 24) & 0xFF)
        };
        last_poweroff_rsn = -1;
        check(eng.switch_mode(ModeId::QUIET, p6061, t + 11460) &&
                  eng.force_play_rsp(60612, t + 11470),
              "Enter QUIET state 6061 -> rsp 60612");
        eng.notify_txt_finished(60612, t + 11480);
        check(eng.snapshot().mode_id == ModeId::POWEROFF && last_poweroff_rsn == 4,
              "comm_id 99999 in QUIET 6061 triggers POWEROFF reason=4 (W5)");
        check(eng.switch_mode(ModeId::GROUND, {}, t + 11500), "Return to Ground after poweroff test");
    }

    // Regression W5: PowerKey 3s waits in POWEROFF until release (on_poweroff(0)) OR 7s -> RESET_WIFI (15000);
    // INNER_REBOOT_CHARGE (81) -> on_reboot_charge; INNER_IMU_HW_ERROR -> ERROR_MODE (93000);
    // 91007/91012 safety guards; EAR_ABNORMAL (700) JSON {mode_id,state_id} param!
    {
        last_poweroff_rsn = -1;
        check(eng.handle_inner_event(EventCode::INNER_POWERKEY_3S, {}, t + 11600) &&
                  eng.snapshot().mode_id == ModeId::POWEROFF && last_poweroff_rsn == -1,
              "INNER_POWERKEY_3S enters POWEROFF and waits for release before on_poweroff(0) (W5)");
        check(eng.handle_inner_event(EventCode::INNER_POWERKEY_7S, {}, t + 11610) &&
                  eng.snapshot().mode_id == ModeId::RESET_WIFI && last_poweroff_rsn == -1,
              "INNER_POWERKEY_7S during POWEROFF switches to RESET_WIFI (15000) (W5)");
        check(eng.switch_mode(ModeId::GROUND, {}, t + 11620), "Return to Ground after RESET_WIFI");
        check(eng.handle_inner_event(EventCode::INNER_POWERKEY_3S, {}, t + 11630) &&
                  eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {3, 0, 0, 0}, t + 11640) &&
                  last_poweroff_rsn == 0,
              "KEY_POWER_TRIGGER release in POWEROFF fires on_poweroff(0) (W5)");

        const int rc_before = reboot_charge_cnt;
        check(eng.handle_inner_event(EventCode::INNER_REBOOT_CHARGE, {}, t + 11650) &&
                  reboot_charge_cnt == rc_before + 1,
              "INNER_REBOOT_CHARGE (81) triggers on_reboot_charge callback (W5)");

        check(eng.switch_mode(ModeId::GROUND, {}, t + 11655) &&
                  eng.handle_inner_event(EventCode::INNER_IMU_HW_ERROR, {7, 0}, t + 11660) &&
                  eng.snapshot().mode_id == ModeId::ERROR_MODE,
              "INNER_IMU_HW_ERROR switches to ERROR_MODE (93000) (W5)");
        // Exact ControllerError::is_enable_switch() lock + short powerkey -> POWEROFF(1)
        last_poweroff_rsn = -1;
        check(!eng.switch_mode(ModeId::GROUND, {}, t + 11662) &&
                  eng.snapshot().mode_id == ModeId::ERROR_MODE,
              "ERROR_MODE (93000) blocks direct switch_mode(GROUND) (ControllerError::is_enable_switch)");
        check(eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, t + 11665) &&
                  eng.snapshot().mode_id == ModeId::POWEROFF && last_poweroff_rsn == 1,
              "ERROR_MODE (93000) short KEY_POWER_TRIGGER triggers POWEROFF(1) (0xd1c650)");

        // 91007 / 91012 battery < 30% safety guard
        check(eng.switch_mode(ModeId::GROUND, {}, t + 11670), "Return to Ground for 91007/91012 guard test");
        eng.set_battery_state(20, 0);
        check(!eng.handle_response_event(91007, {}, t + 11680) &&
                  !eng.handle_response_event(91012, {}, t + 11690) &&
                  eng.snapshot().mode_id == ModeId::GROUND,
              "Global 91007 & 91012 blocked when battery < 30% (W5)");
        eng.set_battery_state(80, 1); // USB charging blocks 91007
        check(!eng.handle_response_event(91007, {}, t + 11700) &&
                  eng.snapshot().mode_id == ModeId::GROUND,
              "Global 91007 blocked while USB charging (charge_type==1) (W5)");
        eng.set_battery_state(80, 0);

        // EAR_ABNORMAL (10060) in Ground state 111 -> mode 700 with {"mode_id":1,"state_id":111}
        const uint32_t s111 = 111;
        std::vector<uint8_t> p111 = {
            static_cast<uint8_t>(s111 & 0xFF), static_cast<uint8_t>((s111 >> 8) & 0xFF),
            static_cast<uint8_t>((s111 >> 16) & 0xFF), static_cast<uint8_t>((s111 >> 24) & 0xFF)
        };
        last_mode_param.clear();
        check(eng.switch_mode(ModeId::GROUND, p111, t + 11710) &&
                  eng.handle_response_event(EventCode::EAR_ABNORMAL, {}, t + 11720) &&
                  eng.snapshot().mode_id == ModeId::EAR_ABNORMAL &&
                  std::string(last_mode_param.begin(), last_mode_param.end()) ==
                      "{\"mode_id\":1,\"state_id\":111}",
              "EAR_ABNORMAL (700) passes JSON {\"mode_id\":1,\"state_id\":111} param (W5)");
        check(eng.switch_mode(ModeId::GROUND, {}, t + 11730), "Return to Ground before benchmark");
    }

    // Regression W6: SLEEP 2h auto-poweroff, CHARGE_FG 3s blank/toggle, EAR_ABNORMAL auto-exit -> FACE,
    // IMU_CALIB hw hooks, DIR_CALIB suppression, and LAN_CONTROL C++ exits (10001/89/113/114/115)
    {
        bool last_disp_on = true;
        bool last_sleep_st = false;
        int imu_hw_enters = 0;
        int imu_hw_exits = 0;
        int lan_enters = 0;
        int lan_exits = 0;
        int charge_ui_calls = 0;
        int poweroff_ui_calls = 0;
        int ear_hint_calls = 0;
        int sleep_wake_calls = 0;
        int sleep_enter_calls = 0;
        int doa_turn_calls = 0;
        bool last_charge_is_base = false;
        std::vector<std::string> ui_order;
        last_poweroff_rsn = -1;

        EngineCallbacks cb2;
        cb2.on_poweroff = [&](int r) { last_poweroff_rsn = r; };
        cb2.on_display_power = [&](bool on) {
            last_disp_on = on;
            if (on) ui_order.push_back("disp_on");
        };
        cb2.on_sleep_state = [&](bool sl) {
            last_sleep_st = sl;
            if (sl) ++sleep_enter_calls;
            else ++sleep_wake_calls;
        };
        cb2.on_charge_ui = [&](int, bool is_base, bool awake) {
            ++charge_ui_calls;
            last_charge_is_base = is_base;
            if (awake) ui_order.push_back("charge_ui");
        };
        cb2.on_poweroff_ui = [&](bool) {
            ++poweroff_ui_calls;
            ui_order.push_back("poweroff_ui");
        };
        cb2.on_imu_calib_hw = [&](bool en) { if (en) ++imu_hw_enters; else ++imu_hw_exits; };
        cb2.on_lan_enter = [&]() { ++lan_enters; };
        cb2.on_lan_exit = [&]() { ++lan_exits; };
        cb2.on_ear_hint = [&](int32_t, const std::string&) { ++ear_hint_calls; };
        cb2.on_doa_turn = [&](int16_t) { ++doa_turn_calls; };
        eng.set_callbacks(std::move(cb2));

        // SLEEP 2-hour auto-poweroff (reason 5) + display/sleep hooks (A7: must NOT wake MCU on SLEEP->POWEROFF!)
        eng.set_battery_state(80, 0);
        sleep_wake_calls = 0;
        ui_order.clear();
        check(eng.switch_mode(ModeId::SLEEP, {}, t + 12000) && last_sleep_st && !last_disp_on,
              "SLEEP enter fires on_sleep_state(true) & on_display_power(false)");
        eng.tick(t + 12000 + 7199000LL);
        check(eng.snapshot().mode_id == ModeId::SLEEP && last_poweroff_rsn == -1,
              "SLEEP holds before 2h (7,200,000 ms) auto-poweroff");
        eng.tick(t + 12000 + 7200000LL);
        check(eng.snapshot().mode_id == ModeId::POWEROFF && last_poweroff_rsn == 5 &&
                  poweroff_ui_calls > 0 && sleep_wake_calls == 0 &&
                  ui_order.size() >= 2 && ui_order[0] == "poweroff_ui" && ui_order[1] == "disp_on",
              "SLEEP 2h timer triggers POWEROFF(5) without waking MCU & draws UI before backlight (A7)");

        // Regression A8: Active POWEROFF(5) ignores INNER_POWERKEY_3S, 7S, duplicate LOW_BATT_OFF, COMM_POWEROFF
        last_poweroff_rsn = -1;
        check(!eng.handle_inner_event(EventCode::INNER_POWERKEY_3S, {}, t + 7212010LL) &&
                  !eng.handle_inner_event(EventCode::INNER_POWERKEY_7S, {}, t + 7212020LL) &&
                  !eng.handle_inner_event(EventCode::INNER_LOW_BATT_OFF, {}, t + 7212030LL) &&
                  !eng.handle_inner_event(EventCode::INNER_COMM_POWEROFF, {}, t + 7212040LL) &&
                  eng.snapshot().mode_id == ModeId::POWEROFF && last_poweroff_rsn == -1,
              "Active POWEROFF ignores 3s/7s/duplicate low-batt/comm poweroff re-entry (A8)");

        // Regression A7: SLEEP -> WAKEUP(3) -> CHARGE_FG does NOT spuriously wake MCU
        eng.set_battery_state(60, 0);
        check(eng.switch_mode(ModeId::SLEEP, {}, t + 7250000LL), "Enter SLEEP for dock wake test");
        sleep_wake_calls = 0;
        ui_order.clear();
        check(eng.handle_response_event(EventCode::BASE_CHARGE, {}, t + 7251000LL) &&
                  eng.snapshot().mode_id == ModeId::CHARGE_FG && sleep_wake_calls == 0 &&
                  ui_order.size() >= 2 && ui_order[0] == "charge_ui" && ui_order[1] == "disp_on",
              "SLEEP -> BASE_CHARGE -> WAKEUP -> CHARGE_FG never wakes MCU & draws UI before disp_on (A7)");

        // Regression A19: CHARGE_FG USB <-> Dock swap updates charge_fg_is_base_ & refreshes UI
        charge_ui_calls = 0;
        check(eng.handle_response_event(EventCode::LINE_CHARGE, {}, t + 7252000LL) &&
                  eng.snapshot().mode_id == ModeId::CHARGE_FG && !last_charge_is_base && charge_ui_calls == 1,
              "CHARGE_FG LINE_CHARGE switches UI to USB charging cleanly (A19)");
        check(eng.handle_response_event(EventCode::BASE_CHARGE, {}, t + 7253000LL) &&
                  eng.snapshot().mode_id == ModeId::CHARGE_FG && last_charge_is_base && charge_ui_calls == 2,
              "CHARGE_FG BASE_CHARGE switches UI back to Dock charging cleanly (A19)");

        // CHARGE_FG 3000 ms blank timer + KEY_POWER_TRIGGER wake/blank toggle
        eng.set_battery_state(60, 2);
        charge_ui_calls = 0;
        ui_order.clear();
        check(eng.switch_mode(ModeId::CHARGE_FG, {0}, t + 7300000LL) && last_disp_on && charge_ui_calls == 1,
              "CHARGE_FG enter turns on display & renders battery UI");
        eng.tick(t + 7300000LL + 3000LL);
        check(!last_disp_on, "CHARGE_FG blanks display after exact 3000 ms timeout");
        ui_order.clear();
        eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, t + 7304000LL);
        check(last_disp_on && ui_order.size() >= 2 && ui_order[0] == "charge_ui" && ui_order[1] == "disp_on",
              "CHARGE_FG KEY_POWER_TRIGGER renders charge UI BEFORE waking backlight");
        eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, t + 7304500LL);
        check(!last_disp_on, "CHARGE_FG KEY_POWER_TRIGGER blanks awake display immediately");

        // Regression A7: GROUND -> CHARGE_FG with auto-drive-out @ 100% must NOT sleep MCU first!
        eng.set_battery_state(100, 0);
        check(eng.switch_mode(ModeId::GROUND, {}, t + 7305000LL) && !last_sleep_st,
              "Return to GROUND & wake MCU before auto-drive-out test");
        {
            LowBatteryConfig lbc_ad = eng.low_battery_config();
            lbc_ad.is_auto_drive_out = true;
            lbc_ad.auto_exit_charge_max_battery = 100;
            eng.set_low_battery_config(lbc_ad);
            eng.set_local_sec_of_day(12 * 3600);
            sleep_enter_calls = 0;
            eng.handle_response_event(EventCode::BASE_CHARGE, {}, t + 7305100LL);
            check(eng.snapshot().mode_id == ModeId::GROUND && sleep_enter_calls == 0 && !last_sleep_st,
                  "CHARGE_FG immediate auto-drive-out skips MCU sleep completely (A7)");
            lbc_ad.is_auto_drive_out = false;
            eng.set_low_battery_config(lbc_ad);
        }
        eng.set_battery_state(80, 0);

        // Regression A3: PowerKey 3s -> POWEROFF -> 7s -> RESET_WIFI -> release KEY_POWER_TRIGGER(7) stays in RESET_WIFI!
        check(eng.handle_inner_event(EventCode::INNER_POWERKEY_3S, {}, t + 7305200LL) &&
                  eng.snapshot().mode_id == ModeId::POWEROFF &&
                  eng.handle_inner_event(EventCode::INNER_POWERKEY_7S, {}, t + 7305210LL) &&
                  eng.snapshot().mode_id == ModeId::RESET_WIFI &&
                  !eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {7, 0, 0, 0}, t + 7305220LL) &&
                  eng.snapshot().mode_id == ModeId::RESET_WIFI &&
                  !eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, t + 7305230LL) &&
                  eng.snapshot().mode_id == ModeId::RESET_WIFI,
              "RESET_WIFI ignores 7s release & short KEY_POWER_TRIGGER without entering SLEEP (A3)");
        check(eng.switch_mode(ModeId::GROUND, {}, t + 7305240LL) &&
                  !eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {4, 0, 0, 0}, t + 7305250LL) &&
                  eng.snapshot().mode_id == ModeId::GROUND,
              "Long-press (>=3s) KEY_POWER_TRIGGER release in GROUND does not trigger SLEEP (A3)");

        // Regression A6: EAR_ABNORMAL comm_id 700001 with nonzero ear_l_cycles_ pushes synthetic L_EAR_* (no stall!),
        // and exits to FACE (2) once both ear cycle counts return to 0!
        const uint32_t s70011 = 70011;
        std::vector<uint8_t> p70011 = {
            static_cast<uint8_t>(s70011 & 0xFF), static_cast<uint8_t>((s70011 >> 8) & 0xFF),
            static_cast<uint8_t>((s70011 >> 16) & 0xFF), static_cast<uint8_t>((s70011 >> 24) & 0xFF)
        };
        check(eng.switch_mode(ModeId::EAR_ABNORMAL, p70011, t + 7306000LL) &&
                  eng.handle_inner_event(EventCode::INNER_EAR_HINT_TTS, {'a'}, t + 7306010LL) &&
                  ear_hint_calls == 1,
              "EAR_ABNORMAL dispatches INNER_EAR_HINT_TTS via on_ear_hint");
        eng.handle_response_event(EventCode::L_EAR_CW_2, {}, t + 7306015LL);
        eng.force_play_rsp(700111, t + 7306016LL);
        eng.notify_txt_finished(700111, t + 7306018LL);
        check(eng.snapshot().mode_id == ModeId::EAR_ABNORMAL && eng.snapshot().rsp_id != 700112,
              "EAR_ABNORMAL comm_id 700001 with ear_l_cycles==2 injects synthetic L_EAR_CW_2 instead of stalling (A6)");
        check(eng.switch_mode(ModeId::EAR_ABNORMAL, p70011, t + 7306019LL), "Re-enter EAR_ABNORMAL state 70011");
        eng.handle_response_event(EventCode::L_EAR_NORMAL, {}, t + 7306020LL);
        eng.handle_response_event(EventCode::R_EAR_NORMAL, {}, t + 7306030LL);
        eng.force_play_rsp(700111, t + 7306035LL);
        eng.notify_txt_finished(700111, t + 7306040LL);
        check(eng.snapshot().mode_id == ModeId::FACE,
              "EAR_ABNORMAL comm_id 700001 (on 700111 EOF) with 0 ear cycles auto-exits to FACE (2) (0xd63850)");

        // Regression A21: Global 91012 (DIR_CALIB) blocked while USB charging (charge_type==1)
        eng.set_battery_state(80, 1);
        check(!eng.handle_response_event(91012, {}, t + 7306080LL) &&
                  eng.snapshot().mode_id == ModeId::FACE,
              "Global 91012 blocked while USB charging (charge_type==1) (A21)");
        eng.set_battery_state(80, 0);

        // IMU_CALIB hw hooks + DIR_CALIB 10000/40000/POWERKEY_DOWN/DOA suppression (A14 + A18)
        check(eng.switch_mode(ModeId::IMU_CALIB, {}, t + 7306100LL) && imu_hw_enters == 1,
              "IMU_CALIB enter fires on_imu_calib_hw(true)");
        doa_turn_calls = 0;
        {
            float hi = 0.99f;
            std::vector<uint8_t> sp(4);
            std::memcpy(sp.data(), &hi, 4);
            eng.handle_inner_event(EventCode::INNER_WAKEUP_CON, sp, t + 7306150LL, true, 45);
            check(doa_turn_calls == 0, "IMU_CALIB suppresses DOA body turn during calibration (A14)");
        }
        check(eng.switch_mode(ModeId::DIR_CALIB, {}, t + 7306200LL) && imu_hw_exits == 1,
              "IMU_CALIB exit fires on_imu_calib_hw(false)");
        eng.handle_inner_event(EventCode::INNER_POWERKEY_DOWN, {}, t + 7306205LL);
        check(!eng.snapshot().powerkey_held,
              "DIR_CALIB ignores INNER_POWERKEY_DOWN without latching powerkey_held_ (A18)");
        {
            float hi = 0.99f;
            std::vector<uint8_t> sp(4);
            std::memcpy(sp.data(), &hi, 4);
            eng.handle_inner_event(EventCode::INNER_WAKEUP_CON, sp, t + 7306208LL, true, -60);
            check(doa_turn_calls == 0 && eng.snapshot().mode_id == ModeId::DIR_CALIB,
                  "DIR_CALIB suppresses DOA turn and VC_AROUSAL (A14)");
        }
        check(!eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {0, 0, 0, 0}, t + 7306210LL) &&
                  !eng.handle_response_event(EventCode::VC_AROUSAL, {}, t + 7306220LL) &&
                  eng.snapshot().mode_id == ModeId::DIR_CALIB,
              "DIR_CALIB (5000) suppresses KEY_POWER_TRIGGER (10000) and VC_AROUSAL (40000) (0xd35970)");

        // LAN_CONTROL (1000) enter/exit hooks (A9) + exact C++ exits (10001, 89, 113, 114, 115)
        check(eng.switch_mode(ModeId::LAN_CONTROL, {}, t + 7306300LL) && lan_enters == 1 &&
                  eng.handle_response_event(EventCode::APP_BREAK_LINK, {}, t + 7306310LL) &&
                  eng.snapshot().mode_id == ModeId::GROUND && lan_exits == 1,
              "LAN_CONTROL APP_BREAK_LINK (10001) fires on_lan_exit & exits cleanly to GROUND (A9)");
        check(eng.switch_mode(ModeId::LAN_CONTROL, {}, t + 7306320LL) &&
                  eng.handle_inner_event(EventCode::INNER_LAN_EXIT_1, {}, t + 7306330LL) &&
                  eng.snapshot().mode_id == ModeId::GROUND && lan_exits == 2 &&
                  eng.switch_mode(ModeId::LAN_CONTROL, {}, t + 7306340LL) &&
                  eng.handle_inner_event(EventCode::INNER_LAN_TO_SLEEP, {}, t + 7306350LL) &&
                  eng.snapshot().mode_id == ModeId::SLEEP && lan_exits == 3 &&
                  eng.switch_mode(ModeId::LAN_CONTROL, {}, t + 7306360LL) &&
                  eng.handle_inner_event(EventCode::INNER_LAN_TO_CHARGE, {}, t + 7306370LL) &&
                  eng.snapshot().mode_id == ModeId::CHARGE_FG && lan_exits == 4,
              "LAN_CONTROL inner exits (89->GROUND, 115->SLEEP, 114->CHARGE_FG) fire on_lan_exit (A9)");

        // Pass-2 Regression H-BE2: Stale TXT_FINISHED MUST NOT fire current rsp's snap_comms (99999 -> POWEROFF / 700001 -> FACE)!
        {
            const uint32_t s4071 = 4071;
            std::vector<uint8_t> p4071 = {
                static_cast<uint8_t>(s4071 & 0xFF), static_cast<uint8_t>((s4071 >> 8) & 0xFF),
                static_cast<uint8_t>((s4071 >> 16) & 0xFF), static_cast<uint8_t>((s4071 >> 24) & 0xFF)
            };
            last_poweroff_rsn = -1;
            check(eng.switch_mode(ModeId::LOW_BATTERY, p4071, t + 7306375LL) &&
                      eng.force_play_rsp(40712, t + 7306376LL) &&
                      !eng.notify_txt_finished(999999ULL, t + 7306377LL) &&
                      eng.snapshot().mode_id == ModeId::LOW_BATTERY && last_poweroff_rsn == -1,
                  "Stale TXT_FINISHED on LOW_BATTERY 40712 does NOT trigger comm_id 99999 POWEROFF (Pass-2 H2)");
            check(eng.switch_mode(ModeId::EAR_ABNORMAL, p70011, t + 7306378LL) &&
                      eng.force_play_rsp(700111, t + 7306379LL) &&
                      !eng.notify_txt_finished(111111ULL, t + 7306380LL) &&
                      eng.snapshot().mode_id == ModeId::EAR_ABNORMAL,
                  "Stale TXT_FINISHED on EAR_ABNORMAL 700111 does NOT trigger comm_id 700001 exit (Pass-2 H2)");
        }

        // Pass-2 Regression C-BE1 + H-BE3: INNER_WAKEUP_START & global overrides cannot stall/escape system/calib modes!
        {
            check(eng.switch_mode(ModeId::IMU_CALIB, {}, t + 7306381LL) &&
                      !eng.handle_inner_event(EventCode::INNER_WAKEUP_START, {}, t + 7306382LL) &&
                      !eng.handle_response_event(EventCode::VC_AROUSAL, {}, t + 7306383LL) &&
                      eng.snapshot().mode_id == ModeId::IMU_CALIB,
                  "IMU_CALIB blocks INNER_WAKEUP_START & global VC_AROUSAL escape (Pass-2 C1+H3)");
            check(eng.switch_mode(ModeId::UPGRADE, {}, t + 7306384LL) &&
                      !eng.handle_response_event(EventCode::VC_AROUSAL, {}, t + 7306385LL) &&
                      !eng.handle_response_event(EventCode::BASE_CHARGE, {}, t + 7306386LL) &&
                      !eng.handle_response_event(91007, {}, t + 7306387LL) &&
                      eng.snapshot().mode_id == ModeId::UPGRADE,
                  "UPGRADE blocks VC_AROUSAL, BASE_CHARGE, and 91007 global overrides (Pass-2 H3)");
            check(eng.switch_mode(ModeId::POWEROFF, {2}, t + 7306388LL) &&
                      !eng.handle_inner_event(EventCode::INNER_IMU_HW_ERROR, {7, 0}, t + 7306389LL) &&
                      !eng.handle_inner_event(EventCode::INNER_TEST_MODE, {}, t + 7306390LL) &&
                      eng.snapshot().mode_id == ModeId::POWEROFF,
                  "Active POWEROFF(2) blocks INNER_IMU_HW_ERROR & INNER_TEST_MODE hijack (Pass-2 H3)");
        }

        // Pass-2 Regression M-BE5: handle_accumulate cool_down_time == 0 allows consecutive same-ms triggers (mode 4 / ev 42006)
        {
            eng.set_battery_state(80, 0);
            check(eng.switch_mode(ModeId::VOICE, {}, t + 7306391LL), "Enter VOICE for 0-ms cooldown accu test");
            const uint64_t tr0 = eng.snapshot().transitions;
            const bool h1 = eng.handle_response_event(42006, {}, t + 7306392LL);
            const uint64_t tr1 = eng.snapshot().transitions;
            const bool h2 = eng.handle_response_event(42006, {}, t + 7306392LL); // SAME ms!
            const uint64_t tr2 = eng.snapshot().transitions;
            check(h1 && h2 && tr1 > tr0 && tr2 > tr1,
                  "handle_accumulate cool_down_time==0 triggers consecutively on same-ms timestamp (Pass-2 M5)");
        }

        check(eng.switch_mode(ModeId::GROUND, {}, t + 7306400LL), "Return to Ground before benchmark");
    }

    // Performance benchmark: 50,000 live BehaviorEngine events on real material.db!
    eng.set_callbacks(EngineCallbacks{});
    const auto b0 = std::chrono::steady_clock::now();
    constexpr int kN = 50000;
    for (int i = 0; i < kN; ++i) {
        const auto cur_id = eng.snapshot().rsp_id;
        if (i % 5 == 0) eng.handle_response_event(EventCode::TOUCH, {}, t + 20000 + i);
        else if (i % 5 == 1) eng.handle_response_event(EventCode::STOP_TOUCH, {}, t + 20000 + i);
        else eng.notify_txt_finished(cur_id, t + 20000 + i);
    }
    const auto b1 = std::chrono::steady_clock::now();
    const double total_us = std::chrono::duration<double, std::micro>(b1 - b0).count();
    const double us_per_ev = total_us / static_cast<double>(kN);
    std::printf("[bench] BehaviorEngine throughput: %d events in %.2f ms = %.3f us/event (%.0f ev/sec)\n",
                kN, total_us / 1000.0, us_per_ev, 1e6 / us_per_ev);
    check(us_per_ev < 50.0, "BehaviorEngine average latency < 50 us/event (vs ~2-5 ms stock SQLite)");
}

void test_robot_config_status_ui_and_games() {
    // 1. robot_config persistence (settings.ini, low_battery_cfg, personality, face_call_cfg)
    const std::string dir = "/tmp/test_loona_cfg_" + std::to_string(static_cast<long>(::getpid()));
    ::mkdir(dir.c_str(), 0755);

    const std::string ini_p = dir + "/settings.ini";
    RobotSettings s_in{72, 45};
    RobotSettings s_out{};
    check(save_settings_ini(ini_p, s_in) && load_settings_ini(ini_p, s_out) &&
              s_out.brightness == 72 && s_out.volume == 45,
          "robot_config round-trips [SETTING] brightness & volume in settings.ini");

    const std::string lbc_p = dir + "/low_battery_cfg";
    LowBatteryConfig c_in;
    c_in.recharge_battery = 25;
    c_in.is_auto_drive_out = true;
    c_in.not_disturb_start_sec = 72000;
    c_in.not_disturb_end_sec = 28800;
    LowBatteryConfig c_out;
    check(save_low_battery_cfg(lbc_p, c_in) && load_low_battery_cfg(lbc_p, c_out) &&
              c_out.recharge_battery == 25 && c_out.is_auto_drive_out &&
              c_out.not_disturb_start_sec == 72000 && c_out.not_disturb_end_sec == 28800,
          "robot_config round-trips all 11 LowBatteryConfig keys");

    {
        std::ofstream(dir + "/behavior_settings_cfg") << "{\"behavior_settings\":2}\n";
        std::ofstream(dir + "/version_flag") << "1\n";
    }
    int beh = 0, vf = 0;
    check(load_personality_cfg(dir, beh, vf) && beh == 2 && vf == 1,
          "robot_config loads behavior_settings_cfg & version_flag");
    {
        std::ofstream(dir + "/version_flag") << "9\n"; // invalid > 1 must be ignored
    }
    vf = 0;
    load_personality_cfg(dir, beh, vf);
    check(vf == 0, "robot_config rejects version_flag > 1 (0xfa3080 parity)");

    const std::string fc_p = dir + "/face_call_cfg";
    {
        std::ofstream(fc_p) << R"([{"index":101,"callingName":"Papa","callingNameIndex":0},{"index":202,"callingNameIndex":3},{"index":3000000000,"callingNameIndex":1}])";
    }
    std::unordered_map<int32_t, int> roles;
    roles[999] = 4; // stale entry must be cleared on valid parse (B11)
    check(load_face_call_cfg(fc_p, roles) && roles.size() == 2 && roles[101] == 0 && roles[202] == 3 &&
              roles.count(999) == 0,
          "robot_config parses face_call_cfg, rejects uid>INT32_MAX, and clears stale roles (B11)");

    // Regression B11: legacy {"face_call": 1/2/3} mapping (1->1, 2->2, else->0)
    {
        std::ofstream(fc_p) << R"({"face_call":2})";
        check(load_face_call_cfg(fc_p, roles) && roles.size() == 1 && roles[0] == 2,
              "robot_config maps legacy face_call=2 -> role 2 (B11)");
        std::ofstream(fc_p) << R"({"face_call":3})";
        check(load_face_call_cfg(fc_p, roles) && roles.size() == 1 && roles[0] == 0,
              "robot_config maps legacy face_call=3 -> role 0 (B11)");
        std::ofstream(fc_p) << R"([])";
        check(load_face_call_cfg(fc_p, roles) && roles.empty(),
              "robot_config empty [] face_call_cfg clears stale roles cleanly");
    }

    // Regression A10 + A17: nested mkdir_p, UTF-8 BOM, ERANGE overflow rejection, recharge_priority clamp
    {
        const std::string nested_ini = dir + "/nested/sub/settings.ini";
        RobotSettings ns_out{};
        check(save_settings_ini(nested_ini, RobotSettings{64, 52}) &&
                  load_settings_ini(nested_ini, ns_out) &&
                  ns_out.brightness == 64 && ns_out.volume == 52,
              "robot_config atomic save creates missing parent directories via mkdir_p (A10)");
        {
            std::ofstream ofs(nested_ini, std::ios::binary);
            ofs << "\xEF\xBB\xBF[SETTING]\nbrightness = 67\nvolume = 999999999999999999999999\n";
        }
        RobotSettings bom_out{80, 60};
        check(load_settings_ini(nested_ini, bom_out) &&
                  bom_out.brightness == 67 && bom_out.volume == 60,
              "robot_config strips UTF-8 BOM and rejects ERANGE integer overflow (A17)");
        LowBatteryConfig clamp_lbc;
        check(update_low_battery_cfg_from_json(R"({"recharge_priority":9})", clamp_lbc) &&
                  clamp_lbc.recharge_priority == 1,
              "robot_config clamps recharge_priority strictly to [0,1] (A17)");
        ::unlink(nested_ini.c_str());
        ::rmdir((dir + "/nested/sub").c_str());
        ::rmdir((dir + "/nested").c_str());

        // Pass-2 Regression L-HAL5: save_settings_ini must fail cleanly when parent component is a regular file
        const std::string reg_blocker = dir + "/not_a_dir";
        { std::ofstream(reg_blocker) << "file\n"; }
        check(!save_settings_ini(reg_blocker + "//settings.ini", RobotSettings{50, 50}),
              "robot_config mkdir_p rejects regular-file parent with trailing slash (Pass-2 L5)");
        ::unlink(reg_blocker.c_str());
    }

    ::unlink(ini_p.c_str());
    ::unlink(lbc_p.c_str());
    ::unlink((dir + "/behavior_settings_cfg").c_str());
    ::unlink((dir + "/version_flag").c_str());
    ::unlink(fc_p.c_str());
    ::rmdir(dir.c_str());

    // 2. Procedural NV12 Status UI renderers (CHARGE_FG & POWEROFF) + A23 non-mirrored '%' glyph check
    std::vector<uint8_t> ui1(kStatusUiBytes, 0), ui2(kStatusUiBytes, 0), ui0(kStatusUiBytes, 0);
    render_charge_screen_nv12(85, true, ui1.data());
    render_poweroff_screen_nv12(true, ui2.data());
    render_charge_screen_nv12(0, true, ui0.data());
    bool y_valid = true;
    for (size_t i = 0; i < kStatusUiW * kStatusUiH; ++i) {
        if (ui1[i] < 16 || ui1[i] > 235 || ui2[i] < 16 || ui2[i] > 235) { y_valid = false; break; }
    }
    // For "0%" (scale=4, cy=162 -> x0=138, '%' at x=162, y=148): top-left dot bright (235), top-right dark (<50)
    const uint8_t pct_tl = ui0[148U * kStatusUiW + 162U];
    const uint8_t pct_tr = ui0[148U * kStatusUiW + 178U];
    const uint8_t pct_bl = ui0[172U * kStatusUiW + 162U];
    const uint8_t pct_br = ui0[172U * kStatusUiW + 178U];
    check(y_valid && ui1 != ui2 && pct_tl == 235 && pct_tr < 50 && pct_bl < 50 && pct_br == 235,
          "status_ui renders valid BT.601 NV12 CHARGE_FG/POWEROFF & non-mirrored '%' glyph (A23)");

    // 3. Exact libloona_game.so (FightMer/Hacking/LaserTrack), libIMUCorrection.so, & EarPrompt dispatchers
    std::vector<SensorEvent> evs;
    std::vector<std::pair<int, std::vector<uint8_t>>> writes;
    PerceptionBridgeCallbacks pcb;
    pcb.on_event = [&](const SensorEvent& e) { evs.push_back(e); };
    pcb.on_mcu_write = [&](int wc, const std::vector<uint8_t>& d) -> bool {
        writes.push_back({wc, d});
        return true;
    };
    pcb.on_mcu_read = [&](int rc, std::vector<uint8_t>& out) -> bool {
        if (rc == 0x1036) {
            out.resize(4);
            write_le16(out.data() + 0, 123);
            write_le16(out.data() + 2, -45);
            return true;
        }
        return false;
    };

    // FightMer (0xf42210)
    dispatch_bullfight_cb(1, 20, 0, 0, pcb, false);
    dispatch_bullfight_cb(1, 45, 0, 0, pcb, false);
    dispatch_bullfight_cb(1, 80, 0, 0, pcb, false);
    dispatch_bullfight_cb(3, 0, 100, -100, pcb, false);
    check(evs.size() == 7 &&
              evs[0].code == 30020 && evs[1].is_inner && evs[1].code == EventCode::INNER_BULLFIGHT_DETECT &&
              evs[2].code == 30021 && evs[4].code == 30022 && evs[6].code == 31020 &&
              writes.size() == 2 && writes[0].first == 1 && writes[1].first == 2,
          "FightMer dispatcher maps distance bands (30020..30022+400132) & wheel/end events (31020)");

    // Hacking (0xd1b500)
    evs.clear(); writes.clear();
    dispatch_hacking_cb(1, 0, pcb);
    dispatch_hacking_cb(2, -30, pcb);
    dispatch_hacking_cb(3, 0, pcb);
    check(evs.size() == 2 && evs[0].code == 30030 && evs[1].code == 31030 &&
              writes.size() == 1 && writes[0].first == 0x1009 && writes[0].second.size() == 4,
          "Hacking dispatcher maps 30030/31030 & SPI 0x0009 4B int32_le angle");

    // LaserTrack (0xcbcaa0)
    evs.clear(); writes.clear();
    bool laser_armed = false;
    dispatch_laser_cb(1, 0, 20, laser_armed, pcb, false);
    dispatch_laser_cb(2, 15, 8, laser_armed, pcb, false);
    dispatch_laser_cb(4, 0, 50, laser_armed, pcb, false);
    check(evs.size() == 4 &&
              evs[0].code == 30042 && evs[1].is_inner && evs[1].code == EventCode::INNER_LASER_DETECT &&
              evs[2].code == 30041 && !laser_armed && evs[3].code == 30046 &&
              writes.size() == 2 && writes[0].first == 0x1001 && writes[0].second.size() == 22 &&
              read_le16(writes[0].second.data() + 12) == 100 && writes[1].first == 0x1009,
          "LaserTrack dispatcher maps 30041..30046, close_armed one-shot, & SPI 0x0001(col6=100)+0x0009");

    // libIMUCorrection.so (0xf4a410 / 0xf4a5e0)
    evs.clear(); writes.clear();
    float f1 = 0.0f, f2 = 0.0f;
    dispatch_imu_corr_read(0x36, f1, f2, pcb);
    dispatch_imu_corr_write(0x15, 0, 0, pcb);
    dispatch_imu_corr_write(0x19, 10, 20, pcb);
    dispatch_imu_corr_write(0x2a, 300, 300, pcb);
    dispatch_imu_corr_write(0x37, 1.0f, 1.0f, pcb);
    dispatch_imu_corr_write(0x40, 540.0f, 0.0f, pcb);
    dispatch_imu_corr_write(0x40, 180.0f, 250.0f, pcb);
    dispatch_imu_corr_write(0x44, 1.0f, 0.0f, pcb);
    check(std::fabs(f1 - 123.0f) < 1e-4f && std::fabs(f2 + 45.0f) < 1e-4f &&
              writes.size() == 3 && writes[0].first == 0x1015 && writes[1].first == 0x1019 && writes[2].first == 0x102a &&
              evs.size() == 4 &&
              evs[0].code == EventCode::VISUAL_CALIB_OK &&
              evs[1].is_inner && evs[1].code == EventCode::INNER_IMU_CORR_540 &&
              evs[2].is_inner && evs[2].code == EventCode::INNER_IMU_CORR_180 &&
              evs[2].param.size() == 4 && read_le32(evs[2].param.data()) == 25U &&
              evs[3].is_inner && evs[3].code == EventCode::INNER_IMU_CORR_NO_DATA,
          "IMUCorrection dispatcher maps 0x36 read & 0x15/0x19/0x2a/0x37/0x40/0x44 writes");

    // EarPrompt (320..327) + B6 traversal sanitization + B7 wheel/IMU NaN/overflow guards
    SensorEvent ep{};
    check(build_ear_prompt_event(320, "en", ep) && ep.is_inner &&
              ep.code == EventCode::INNER_EAR_HINT_TTS &&
              std::string(ep.param.begin(), ep.param.end()).find("ROTATE_L_CW_2") != std::string::npos,
          "EarPrompt (320..327) builds exact INNER_EAR_HINT_TTS JSON payload");
    SensorEvent ep_bad{};
    check(build_ear_prompt_event(320, "../../etc/passwd", ep_bad) &&
              std::string(ep_bad.param.begin(), ep_bad.param.end()).find("/tmp/ear_hint_audio/en_ROTATE_L_CW_2") != std::string::npos,
          "EarPrompt rejects path-traversal lang_code and falls back to 'en' (B6)");

    writes.clear(); evs.clear();
    dispatch_bullfight_cb(2, 0, 100000, -100000, pcb, false);
    check(writes.size() == 2 &&
              read_le16(writes[0].second.data()) == kWheelDevMax &&
              read_le16(writes[1].second.data()) == kWheelDevMin,
          "FightMer dispatcher clamps extreme wheel speeds to [-1024, +1023] without int16 wrap (B7)");

    writes.clear(); evs.clear();
    const float f_nan = std::numeric_limits<float>::quiet_NaN();
    const float f_inf = std::numeric_limits<float>::infinity();
    dispatch_imu_corr_write(0x19, f_nan, 10.0f, pcb);
    dispatch_imu_corr_write(0x40, 180.0f, f_inf, pcb);
    check(writes.empty() && evs.empty(),
          "IMUCorrection dispatcher safely ignores NaN/Inf floats (B7)");
    dispatch_imu_corr_write(0x19, 1e9f, -1e9f, pcb);
    check(writes.size() == 1 && writes[0].first == 0x1019 &&
              read_le16(writes[0].second.data() + 0) == 32767 &&
              read_le16(writes[0].second.data() + 2) == -32768,
          "IMUCorrection dispatcher clamps out-of-range floats safely to int16 bounds (B7)");

    // Pass-2 Regression L-PERC1 + L-PERC2: WRITE_CMD 5/7 require param > 0; parse_uid rejects trailing junk
    {
        std::vector<SensorEvent> nevs;
        std::vector<uint8_t> neg1(2);
        write_le16(neg1.data(), -1);
        map_nav_write_to_events(5, neg1, nevs);
        map_nav_write_to_events(7, neg1, nevs);
        check(nevs.empty(), "map_nav_write_to_events CMD 5 & 7 ignore negative params (param > 0 parity, Pass-2 L1)");
        std::vector<SensorEvent> fevs;
        parse_facerec_json(R"({"face_info":[{"uid":"12abc","is_simlar":0,"box":{"x1":0,"y1":0,"x2":50,"y2":50}}]})",
                           -1, fevs);
        check(fevs.size() == 1 && fevs[0].code == 30005 && fevs[0].param.size() == 4 &&
                  read_le32(fevs[0].param.data()) == 0U,
              "parse_facerec_json rejects trailing junk in uid string '12abc' (Pass-2 L2)");
    }
}

static void test_low_batt_no_dock_timeout(const std::string& db_path) {
    MaterialDb db;
    std::string err;
    check(db.load(db_path, err), "Loaded material.db for LOW_BATTERY no-dock timeout tests");

    int last_poweroff_reason = -1;
    EngineCallbacks cb;
    cb.on_poweroff = [&](int r) { last_poweroff_reason = r; };

    BehaviorEngine eng(db, 42);
    eng.set_callbacks(cb);
    eng.set_low_batt_no_dock_timeout_ms(300000LL); // 5 min

    // Case 1: bat=10% in LOW_BATTERY (40) -> spotting dock (30050) resets timer; 5 min without dock -> POWEROFF(2)
    eng.set_battery_state(10, 0);
    eng.start(ModeId::LOW_BATTERY, 1000);
    eng.tick(250000); // 4m09s < 5m
    check(eng.snapshot().mode_id == ModeId::LOW_BATTERY,
          "LOW_BATTERY (40) stays searching before 5-min no-dock timeout");
    // Spot dock (30050) at t=250s -> resets 5-min search deadline to 550s
    eng.handle_response_event(30050, {}, 250000);
    eng.tick(500000); // 250s after spotting dock (< 300s)
    check(eng.snapshot().mode_id == ModeId::LOW_BATTERY,
          "Spotting charging dock (30050) resets 5-min LOW_BATTERY no-dock timer");
    eng.tick(550000); // 300s after spotting dock without docking -> clean POWEROFF(2)
    check(eng.snapshot().mode_id == ModeId::POWEROFF && last_poweroff_reason == 2,
          "LOW_BATTERY (40) at 10% enters clean POWEROFF(2) after 5 min without finding dock");

    // Case 2: bat=60% (manual voice GoToCharge with dock missing) -> 5 min without dock -> SLEEP (16000)
    last_poweroff_reason = -1;
    BehaviorEngine eng2(db, 42);
    eng2.set_callbacks(cb);
    eng2.set_low_batt_no_dock_timeout_ms(300000LL);
    eng2.set_battery_state(60, 0);
    eng2.start(ModeId::LOW_BATTERY, 1000);
    eng2.tick(301000);
    check(eng2.snapshot().mode_id == ModeId::SLEEP && last_poweroff_reason == -1,
          "LOW_BATTERY (40) at 60% enters SLEEP (not POWEROFF) after 5 min without finding dock");
}

void test_face_idle_loop_and_watchdogs(const std::string& db_path) {
    MaterialDb db;
    std::string err;
    if (!db.load(db_path, err)) return;

    int alg_diff_calls = 0;
    BehaviorEngine eng(db, 42);
    EngineCallbacks cb;
    cb.on_alg_diff = [&](const std::vector<AlgSpec>&, const std::vector<AlgSpec>&) {
        ++alg_diff_calls;
    };
    eng.set_callbacks(cb);
    // Boot in GROUND first (matches real robot startup so GROUND state_type=3 boot clip is consumed)
    eng.start(ModeId::GROUND, 500);
    eng.switch_mode(ModeId::FACE, {}, 1000);
    // Enter state 211 (F_stare_at_1) directly
    check(eng.switch_state_direct(211, 1000) && eng.snapshot().state_id == 211 &&
              eng.snapshot().rsp_id == 2111,
          "Enter Mode 2 state 211 (F_stare_at_1)");
    {
        const auto s211_algs = eng.snapshot().active_algs;
        const bool has_facerec = std::any_of(s211_algs.begin(), s211_algs.end(),
                                             [](const AlgSpec& a) { return a.alg_id == 1U; });
        check(has_facerec, "Mode 2 state 211 co-enables alg_id=1 (facerec) alongside persondet (alg_id=2)");
    }

    // 1. Replaying identical rsp 2111 on 99999 must NOT thrash algorithms (zero alg_diff!)
    alg_diff_calls = 0;
    check(eng.notify_txt_finished(2111, 31000) && eng.snapshot().state_id == 211 &&
              eng.snapshot().rsp_id == 2111,
          "State 211 self-loops on 99999 into rsp 2111");
    check(alg_diff_calls == 0,
          "Identical rsp 2111 self-loop skips redundant alg_diff stop/start thrash");

    // 2. Second 99999 self-loop at t=61s still preserves original state1_enter_ms_ (t=1000)
    check(eng.notify_txt_finished(2111, 61000) && eng.snapshot().state_id == 211,
          "State 211 second self-loop at 61s");
    eng.tick(90999); // 89.999s elapsed -> stays in FACE
    check(eng.snapshot().mode_id == ModeId::FACE,
          "FACE idle watchdog does not fire before 90s (at 89.999s)");
    eng.tick(91000); // exact 90s elapsed across self-loops -> exits to GROUND!
    check(eng.snapshot().mode_id == ModeId::GROUND && eng.snapshot().state_type == 1,
          "FACE idle watchdog exits boring F_stare_at_1 loop to GROUND natural walk at 90s despite 99999 self-loops");

    // 3. Anti-ping-pong 45s passive face cooldown in GROUND after FACE boredom exit
    check(!eng.handle_response_event(32005, {}, 100000) && eng.snapshot().mode_id == ModeId::GROUND,
          "Passive PAPA_RECOGNIZED (32005) suppressed during 45s FACE-boredom cooldown");
    check(!eng.handle_response_event(31005, {}, 135999) && eng.snapshot().mode_id == ModeId::GROUND,
          "Passive UNRECOGNIZED (31005) still suppressed at 44.999s of cooldown");
    // Explicit user interaction (TOUCH / VC_AROUSAL) is NEVER blocked!
    BehaviorEngine eng_touch(db, 42);
    eng_touch.start(ModeId::GROUND, 500);
    eng_touch.switch_mode(ModeId::FACE, {}, 1000);
    eng_touch.switch_state_direct(211, 1000);
    eng_touch.tick(91000);
    check(eng_touch.snapshot().mode_id == ModeId::GROUND, "eng_touch exited FACE -> GROUND");
    check(eng_touch.handle_response_event(EventCode::TOUCH, {}, 95000) &&
              eng_touch.snapshot().state_id == 161,
          "Explicit TOUCH (10004) in GROUND is NEVER blocked by passive face cooldown");

    // After 45s cooldown expires (t=91000+45000=136000), passive face recognition works again!
    check(eng.handle_response_event(32005, {}, 136000) && eng.snapshot().mode_id == ModeId::FACE,
          "Passive face recognition (32005) resumes normally after 45s cooldown");

    // 4. Real interaction in FACE (211 -> 241 touch -> back to 211) resets the 90s timer
    eng.switch_state_direct(211, 200000);
    eng.tick(260000); // 60s
    check(eng.handle_response_event(EventCode::TOUCH, {}, 260000) && eng.snapshot().state_id == 241,
          "TOUCH in FACE 211 enters petting state 241 (state_type=0)");
    eng.switch_state_direct(211, 270000); // returns to 211 at 270s -> new deadline 360s
    eng.tick(359999);
    check(eng.snapshot().mode_id == ModeId::FACE,
          "Interaction in FACE resets 90s idle stare deadline cleanly");
    eng.tick(360000);
    check(eng.snapshot().mode_id == ModeId::GROUND,
          "FACE exits to GROUND 90s after returning to idle 211 post-interaction");

    // 5. Photo/prop modes (913..917) exit standby self-loops cleanly to GROUND after 90s
    for (uint32_t pm : {913U, 914U, 915U, 916U, 917U}) {
        auto s1 = db.get_states_by_type(pm, 1);
        if (s1.empty()) continue;
        eng.start(pm, 500000);
        eng.switch_state_direct(s1[0], 500000);
        const uint64_t rid = eng.snapshot().rsp_id;
        eng.notify_txt_finished(rid, 530000); // self-loop at 30s must NOT reset timer!
        eng.tick(589999);
        check(eng.snapshot().mode_id == pm,
              ("Photo/prop mode " + std::to_string(pm) + " stays active before 90s").c_str());
        eng.tick(590000);
        check(eng.snapshot().mode_id == ModeId::GROUND,
              ("Photo/prop mode " + std::to_string(pm) + " exits standby loop to GROUND at 90s").c_str());
    }
}

void test_pick_fall_detection_and_standup_lifecycle(const std::string& db_path) {
    // 1. Exact stock 24-mode pick_fall_opener mode table
    for (uint32_t m : {1U, 2U, 4U, 6U, 7U, 8U, 20U, 31U, 40U, 51U, 52U, 60U,
                       70U, 90U, 400U, 500U, 600U, 911U, 912U, 1000U, 2000U, 3000U, 5000U, 19000U}) {
        check(mode_enables_pick_fall(m), "mode_enables_pick_fall true for stock pick_fall_opener mode");
    }
    for (uint32_t m : {0U, 30U, 80U, 100U, 200U, 700U, 913U, 922U, 4000U, 10000U,
                       11000U, 15000U, 16000U, 17000U, 18000U, 20000U, 60000U, 93000U}) {
        check(!mode_enables_pick_fall(m), "mode_enables_pick_fall false for non-pick-fall mode");
    }

    MaterialDb db;
    std::string err;
    if (!db.load(db_path, err)) return;

    std::vector<std::string> trace;
    BehaviorEngine eng(db, 42);
    EngineCallbacks cb;
    cb.on_pick_fall_detect = [&](bool en) {
        trace.push_back(en ? "pf:1" : "pf:0");
    };
    cb.on_sleep_state = [&](bool sleeping) {
        trace.push_back(sleeping ? "sleep:1" : "sleep:0");
    };
    cb.on_play_rsp = [&](const ResolvedRsp&, const ResolvedRsp*, const std::vector<OsTimelineEvent>&) {
        trace.push_back("play");
    };
    eng.set_callbacks(cb);

    // 2. Boot into GROUND enables pick/fall BEFORE first play_rsp
    check(eng.start(ModeId::GROUND, 1000), "Boot into GROUND succeeds");
    auto idx_of = [&](const std::string& tok, size_t start = 0) -> size_t {
        for (size_t i = start; i < trace.size(); ++i) {
            if (trace[i] == tok) return i;
        }
        return trace.size();
    };
    check(idx_of("pf:1") < idx_of("play") && idx_of("play") < trace.size(),
          "GROUND boot enables MCU pick/fall detection strictly before first PlayRsp");

    // 3. Transitions between pick-fall-enabled modes keep detection active without redundant toggles
    trace.clear();
    check(eng.switch_mode(ModeId::FACE, {}, 2000), "GROUND -> FACE");
    check(eng.switch_mode(ModeId::LAN_CONTROL, {}, 3000), "FACE -> LAN_CONTROL");
    check(idx_of("pf:0") == trace.size() && idx_of("pf:1") == trace.size(),
          "No redundant pick/fall toggle between pick-fall-enabled modes");

    // 4. Entering IMU_CALIB disables pick/fall; returning to GROUND re-enables before PlayRsp
    trace.clear();
    check(eng.switch_mode(ModeId::IMU_CALIB, {}, 4000), "LAN_CONTROL -> IMU_CALIB");
    check(idx_of("pf:0") < trace.size(), "Entering IMU_CALIB disables MCU pick/fall detection");
    trace.clear();
    check(eng.switch_mode(ModeId::GROUND, {}, 5000), "IMU_CALIB -> GROUND");
    check(idx_of("pf:1") < idx_of("play") && idx_of("play") < trace.size(),
          "Returning from IMU_CALIB to GROUND re-enables pick/fall before PlayRsp");

    // 5. Entering SLEEP disables pick/fall strictly BEFORE sleep_mcu (sleep:1)
    trace.clear();
    check(eng.switch_mode(ModeId::SLEEP, {}, 6000), "GROUND -> SLEEP");
    check(idx_of("pf:0") < idx_of("sleep:1") && idx_of("sleep:1") < trace.size(),
          "Entering SLEEP closes MCU pick/fall detection before sleep_mcu()");

    // 6. Waking SLEEP -> WAKEUP -> GROUND wakes MCU strictly BEFORE pick/fall open, and open BEFORE PlayRsp
    trace.clear();
    check(eng.switch_mode(ModeId::WAKEUP, {}, 7000) && eng.snapshot().mode_id == ModeId::GROUND,
          "SLEEP -> WAKEUP -> GROUND");
    const size_t i_wake = idx_of("sleep:0");
    const size_t i_pf1  = idx_of("pf:1");
    const size_t i_play = idx_of("play");
    check(i_wake < i_pf1 && i_pf1 < i_play && i_play < trace.size(),
          "Wake ordering: wake_mcu -> pick_fall open -> PlayRsp");

    // 7. Booting on charger redirects GROUND -> CHARGE_FG without enabling pick/fall
    trace.clear();
    eng.set_battery_state(80, 1);
    check(eng.start(ModeId::GROUND, 8000) && eng.snapshot().mode_id == ModeId::CHARGE_FG,
          "Booting on USB charger redirects GROUND -> CHARGE_FG");
    check(idx_of("pf:1") == trace.size(),
          "Booting on charger does not spuriously enable pick/fall before CHARGE_FG sleep");
    // Unplugging charger (END_LINE) transitions CHARGE_FG -> SLEEP (pick/fall stays disabled);
    // then PowerKey wakes SLEEP -> WAKEUP -> GROUND and enables pick/fall before PlayRsp
    trace.clear();
    eng.set_battery_state(80, 0);
    check(eng.handle_response_event(EventCode::END_LINE, {}, 9000) &&
              eng.snapshot().mode_id == ModeId::SLEEP &&
              idx_of("pf:1") == trace.size(),
          "Unplugging charger (END_LINE) transitions CHARGE_FG -> SLEEP without enabling pick/fall");
    trace.clear();
    check(eng.handle_response_event(EventCode::KEY_POWER_TRIGGER, {}, 9500) &&
              eng.snapshot().mode_id == ModeId::GROUND,
          "PowerKey after unplug wakes SLEEP -> WAKEUP -> GROUND");
    check(idx_of("sleep:0") < idx_of("pf:1") && idx_of("pf:1") < idx_of("play"),
          "Post-charge wake orders wake_mcu -> pick_fall open -> GROUND PlayRsp");

    // 8. End-to-end FALL (10003) -> stand-up (191/281) -> RIGHT_POSE (11002) -> stand_up_again (192/282)
    check(eng.handle_response_event(EventCode::FALL, {}, 10000) &&
              eng.snapshot().state_id == 191 && eng.snapshot().rsp_name == "G_stand_1",
          "FALL (10003) in GROUND enters state 191 (G_stand_1)");
    check(eng.handle_response_event(EventCode::RIGHT_POSE, {}, 12000) &&
              eng.snapshot().state_id == 192,
          "RIGHT_POSE (11002) in GROUND state 191 enters state 192 (G_stand_up_again)");

    check(eng.switch_mode(ModeId::FACE, {}, 13000), "Switch to FACE");
    check(eng.handle_response_event(EventCode::FALL, {}, 14000) &&
              eng.snapshot().state_id == 281 && eng.snapshot().rsp_name == "G_stand_1",
          "FALL (10003) in FACE enters state 281 (G_stand_1)");
    check(eng.handle_response_event(EventCode::RIGHT_POSE, {}, 16000) &&
              eng.snapshot().state_id == 282,
          "RIGHT_POSE (11002) in FACE state 281 enters state 282 (F_stand_up_again)");

    // 9. Falling in LAN_CONTROL (e.g. spatial exploration) and returning to GROUND stands up immediately
    check(eng.switch_mode(ModeId::LAN_CONTROL, {}, 17000), "Enter LAN_CONTROL");
    (void)eng.handle_response_event(EventCode::FALL, {}, 18000);
    check(eng.switch_mode(ModeId::GROUND, {}, 19000) && eng.snapshot().state_id == 191,
          "Returning to GROUND after FALL in LAN_CONTROL immediately enters state 191 (G_stand_1)");
    // Entering SLEEP resets abnormal_state so post-sleep wake relies on fresh MCU posture
    check(eng.switch_mode(ModeId::SLEEP, {}, 20000), "Enter SLEEP while fallen");
    check(eng.switch_mode(ModeId::GROUND, {}, 21000) && eng.snapshot().state_id != 191,
          "Waking from SLEEP starts normal GROUND until MCU reports fresh FALL");

    // 10. MockHardwareBackend tracks pick_fall_enabled and resets mcu_decoder_ across sleep/wake
    MockHardwareBackend mock_hw(0.0);
    std::vector<int32_t> mock_ev_codes;
    check(mock_hw.start([&](const HaldEvent& ev) {
        if (!ev.is_inner) mock_ev_codes.push_back(ev.code);
    }), "MockHardwareBackend start");
    check(!mock_hw.sensor_state().pick_fall_enabled, "MockHardwareBackend boots with pick_fall_enabled=false");
    check(mock_hw.set_pick_fall_detection(true) && mock_hw.sensor_state().pick_fall_enabled,
          "MockHardwareBackend set_pick_fall_detection(true) succeeds");
    mock_hw.mock_set_posture(1);
    check(!mock_ev_codes.empty() && mock_ev_codes.back() == EventCode::FALL,
          "MockHardwareBackend emits FALL on posture 0 -> 1");
    check(mock_hw.sleep_mcu() && !mock_hw.sensor_state().pick_fall_enabled &&
              !mock_hw.set_pick_fall_detection(true),
          "MockHardwareBackend sleep_mcu clears pick_fall_enabled and rejects writes while asleep");
    check(mock_hw.wake_mcu() && mock_hw.sensor_state().posture_raw == 0,
          "MockHardwareBackend wake_mcu resets posture_raw and decoder");
    mock_ev_codes.clear();
    mock_hw.mock_set_posture(1);
    check(!mock_ev_codes.empty() && mock_ev_codes.back() == EventCode::FALL,
          "MockHardwareBackend re-emits FALL after sleep/wake even if still overturned (posture=1)");
    mock_hw.stop();
}

void test_extra_acts(const std::string& db_path) {
    MaterialDb db;
    std::string err;
    if (!db.load(db_path, err)) return;
    const std::string tsv = "loona_core/data/acts/acts.tsv";
    std::map<int32_t, std::set<std::string>> clips; // event -> the clips it may choose
    size_t lines = 0;
    std::ifstream in(tsv);
    for (std::string line; std::getline(in, line); ++lines) {
        const size_t tab = line.find('\t');
        std::istringstream events(line.substr(tab + 1));
        for (std::string e; std::getline(events, e, ',');) clips[std::atoi(e.c_str())].insert(line.substr(0, tab));
    }
    const size_t sing_before = db.get_state(411)->transitions.at(45002).size();
    check(lines >= 40 && db.load_extra_acts(tsv) == lines, "every performance of our own is added");
    check(db.load_extra_acts(tsv) == 0, "and only once");
    check(db.get_state(411)->transitions.at(45002).size() == sing_before + clips[45002].size(),
          "\"sing\" chooses among the factory songs and ours");
    check(db.is_extra_clip("LX_burp_1") && !db.is_extra_clip("L_singing_1"), "our clips are told from the factory ones");
    bool numbered = true; // loona_core/extra_acts.py counts them the same way
    std::ifstream again(tsv);
    uint32_t id = 97200000;
    for (std::string line; std::getline(again, line); ++id) {
        const auto* st = db.get_state(id);
        numbered = numbered && st && st->mode_id == 2 && st->describe == line.substr(0, line.find('\t'));
    }
    check(numbered, "the state of a performance is its line in acts.tsv");

    BehaviorEngine eng(db, 7);
    const auto go_to = [&](uint32_t state, int64_t now) {
        eng.switch_mode(db.get_state(state)->mode_id,
                        {uint8_t(state), uint8_t(state >> 8), uint8_t(state >> 16), uint8_t(state >> 24)}, now);
    };
    bool all_play = true, all_end = true;
    int64_t t = 1000;
    for (const auto& kv : clips) {
        if (kv.first < 45100) continue;
        for (const uint32_t from : {411u, 211u}) {
            std::set<std::string> seen;
            for (int i = 0; i < 4000 && seen.size() < kv.second.size(); ++i, t += 60000) {
                go_to(from, t);
                const bool ok = eng.handle_response_event(kv.first, {}, t + 100);
                const auto s = eng.snapshot();
                ResolvedRsp r;
                if (!ok || !db.resolve_rsp(s.rsp_id, 0, r) || !kv.second.count(r.info.rsp_name) || !r.info.is_mp4 || !r.info.is_txt) {
                    all_play = false;
                    break;
                }
                seen.insert(r.info.rsp_name);
                const uint32_t act = s.state_id;
                if (!eng.notify_txt_finished(s.rsp_id, t + 20000) || eng.snapshot().state_id == act) all_end = false;
            }
            if (seen != kv.second) {
                std::fprintf(stderr, "  event %d from %u: %zu of %zu clips\n", kv.first, from, seen.size(), kv.second.size());
                all_play = false;
            }
        }
    }
    check(all_play, "each of our events plays all its clips, and only those, from VOICE and from FACE");
    check(all_end, "after a performance she goes back to what she does after a factory song");
    go_to(80401, t);
    check(eng.handle_response_event(45121, {}, t + 100) && eng.snapshot().state_id == 80701,
          "while keeping company she turns our performances down like the factory songs");
}

} // namespace

int main(int argc, char** argv) {
    std::string db_path = robot_materials() + "/material.db";
    if (argc >= 2) db_path = argv[1];

    test_sensor_filters();
    test_vision_json_parsers();
    test_th1520_kws_doa();
    test_alg_diff_and_os_timeline();
    test_transition_and_waist_adjust();
    test_robot_config_status_ui_and_games();
    if (have_robot_file(db_path, "behavior with the real material.db")) {
        test_real_material_db_and_lifecycle(db_path);
        test_extra_acts(db_path);
        test_low_batt_no_dock_timeout(db_path);
        test_face_idle_loop_and_watchdogs(db_path);
        test_pick_fall_detection_and_standup_lifecycle(db_path);
    }

    if (g_fail == 0) {
        std::printf("\nALL BEHAVIOR ENGINE & SENSOR FILTER TESTS PASSED.\n");
        return 0;
    }
    std::fprintf(stderr, "\n%d TEST(S) FAILED.\n", g_fail);
    return 1;
}
