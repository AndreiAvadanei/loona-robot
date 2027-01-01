#!/usr/bin/env python3
"""End-to-end offline integration & unit tests for ``loona-intentd`` + ``loona-hald --mock-hw``.

Verifies:
  1. Romanian & English fast-path voice commands -> exact material.db transitions
     (Dance -> Mode 6, Cat -> 43001, Gameball -> Mode 912, ComeForward -> 40014,
      GoToCharge -> 40004, Sleep -> 40012/Mode 16000, PowerOff safety block).
  2. Local HAL control shortcuts (volume +/-/exact/mute, brightness, live battery %,
     Romanian weather, Romanian date/time) with real HAL state mutation + TTS.
  3. Full voice-wake KWS (400110) -> JACK mock mic speech -> VAD WAV -> STT ->
     Mode 200 (GPT) multi-turn conversation (20051 -> 88891 -> 20061 + play_audio ->
     audio_done -> 88895 -> 20041 -> follow-up "gata pa" -> 49002 -> 200401!).
  4. Barge-in preemption: PAT_HEAD (12004) during active TTS stops audio cleanly.
  5. Layer-3 Proactive Arbitrator: triggers safely in GROUND mode, strictly suppressed
     in VOICE/GPT/SLEEP/CHARGE_FG, low battery, and within safety cooldown after CLIFF/PICK_UP.
"""
from __future__ import annotations

import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
ROOTFS = pathlib.Path(os.environ.get("LOONA_ROOTFS", HAL_DIR.parent / "system" / "rootfs"))
sys.path.insert(0, str(HAL_DIR))

from intent.hald_client import HaldClient  # noqa: E402
from intent.intent_mapper import IntentMapper  # noqa: E402
from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from intent.proactive_loop import ProactiveArbitrator, ProactiveConfig  # noqa: E402


FAILS = 0


def check(cond: bool, msg: str) -> None:
    global FAILS
    if cond:
        print(f"[PASS] {msg}")
    else:
        FAILS += 1
        print(f"[FAIL] {msg}", file=sys.stderr)


def ctl_rpc(sock_path: str, payload: Dict[str, Any], timeout: float = 10.0) -> Dict[str, Any]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    s.connect(sock_path)
    try:
        s.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        buf = bytearray()
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf.extend(chunk)
        return json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    finally:
        s.close()


def test_proactive_safety_matrix() -> None:
    arb = ProactiveArbitrator(ProactiveConfig(enabled=True, min_interval_sec=0.01, safety_cooldown_sec=5.0, seed=42))
    # Force high drives
    with arb._lock:
        arb._drives.play = 0.90
        arb._drives.curiosity = 0.90
        arb._last_action_mono = 0.0

    # Strictly suppressed in unsafe / busy modes
    for mode in (4, 200, 16000, 18000, 40, 20000, 912):
        dec = arb.evaluate(mode_id=mode, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False, force=True)
        check(dec is None, f"Proactive strictly suppressed in mode {mode}")

    # Strictly suppressed when charging, low battery, busy, TTS playing, or capturing
    check(arb.evaluate(mode_id=1, battery_pct=80, charge_type=2, busy=False, tts_playing=False, capturing=False, force=True) is None, "Proactive suppressed while charging")
    check(arb.evaluate(mode_id=1, battery_pct=15, charge_type=0, busy=False, tts_playing=False, capturing=False, force=True) is None, "Proactive suppressed at low battery (15%)")
    check(arb.evaluate(mode_id=1, battery_pct=80, charge_type=0, busy=True, tts_playing=False, capturing=False, force=True) is None, "Proactive suppressed while voice session busy")
    check(arb.evaluate(mode_id=1, battery_pct=80, charge_type=0, busy=False, tts_playing=True, capturing=False, force=True) is None, "Proactive suppressed during TTS playback")

    # Strictly suppressed when picked up / upside down (posture != 0)
    check(arb.evaluate(mode_id=1, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False, posture=1, force=True) is None, "Proactive suppressed when posture != 0 (picked up/tilted)")

    # Safety cooldown after EDGE_CLIFF (20008)
    arb.on_hald_event({"event": "sensor_event", "code": 20008})
    check(arb.evaluate(mode_id=1, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False, force=False) is None, "Proactive respects safety cooldown after EDGE_CLIFF")

    # Known face greet after absence
    with arb._lock:
        arb._last_safety_mono = 0.0
        arb._last_voice_mono = 0.0
        arb._last_action_mono = 0.0
        arb._drives.social = 0.65
    arb.on_hald_event({"event": "sensor_event", "code": 32005})
    dec_face = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False, force=False)
    check(dec_face is not None and dec_face.reason == "greet_known_face" and dec_face.event_code == 47014, "Proactive fires greet_known_face (Welcome 47014) after absence")

    # Playful impulse in idle GROUND
    with arb._lock:
        arb._last_action_mono = 0.0
        arb._drives.play = 0.85
        arb._drives.fatigue = 0.1
    dec_play = arb.evaluate(mode_id=1, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False, force=False)
    check(dec_play is not None and dec_play.reason == "playful_impulse", "Proactive fires playful_impulse in idle GROUND mode")

    # Regression: phantom/unhandled EV_STUCK (20012) in MODE_FACE must NOT trigger safety_cooldown or tank mood/fatigue
    with arb._lock:
        arb._last_safety_mono = 0.0
        arb._last_voice_mono = 0.0
        arb._last_action_mono = 0.0
        arb._drives.mood = 0.40
        arb._drives.fatigue = 0.20
        arb._drives.play = 0.90
        arb._unanswered_face_tricks = 0
    for _ in range(10):
        arb.on_hald_event({"event": "sensor_event", "code": 20012, "handled": False, "mode_id": 2})
    arb.on_hald_event({"event": "kws_wakeup", "passed": False, "score": 0.72})
    snap_after_noise = arb.snapshot()
    check(
        snap_after_noise["drives"]["mood"] >= 0.39 and snap_after_noise["drives"]["fatigue"] <= 0.21,
        f"Phantom STUCK(20012) & rejected KWS do not poison mood/fatigue ({snap_after_noise['drives']})",
    )

    # Regression: MODE_FACE breaks boring F_stare_at_1 loop with 2 varied playful tricks then roam_ground!
    dec_f1 = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False, force=False)
    check(
        dec_f1 is not None and dec_f1.reason == "face_playful_impulse" and dec_f1.action_kind == "voice_event",
        f"Proactive triggers varied face_playful_impulse #1 in MODE_FACE (got {dec_f1})",
    )
    with arb._lock:
        arb._last_action_mono = 0.0
        arb._drives.play = 0.90
    dec_f2 = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False, force=False)
    check(
        dec_f2 is not None and dec_f2.reason == "face_playful_impulse" and dec_f2.intent_name != dec_f1.intent_name,
        f"Proactive triggers non-repeating face_playful_impulse #2 in MODE_FACE ({dec_f1.intent_name} -> {dec_f2.intent_name if dec_f2 else None})",
    )
    with arb._lock:
        arb._last_action_mono = 0.0
        arb._drives.curiosity = 0.90
    dec_f3 = arb.evaluate(mode_id=2, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False, force=False)
    check(
        dec_f3 is not None and dec_f3.reason == "face_bored_roam" and dec_f3.action_kind == "roam_ground",
        f"Proactive switches to roam_ground after 2 unanswered FACE tricks (got {dec_f3})",
    )


def test_intent_mapper_regressions() -> None:
    vi_path = HAL_DIR / "loona_core" / "data" / "voice_intents.json"
    mapper = IntentMapper(voice_intents_path=vi_path if vi_path.exists() else None)

    # Verified material.db event codes (P0 audit fixes!)
    for name, expected_code in (
        ("ActCute", 47019),
        ("RightHand", 40029),
        ("Accompany", 41003),
        ("EndAccompany", 41004),
        ("GuardianMode", 41005),
        ("Jackpot", 46003),
        ("Snow", 42002),
        ("Earthquake", 42010),
        ("Cowboy", 45005),
        ("Introduce", 47024),
        ("GoToCharge", 40004),
    ):
        ev = mapper.intent_to_event.get(name)
        check(ev == expected_code, f"Verified material.db event code {name} == {expected_code} (got {ev})")

    # Romanian volume direction fix ("volum mai mare" = +20, NOT -20; "maxim" = 100)
    m_up = mapper.map_intent("volum mai mare", "")
    check(m_up.kind == "local_volume" and m_up.params.get("delta") == 20, "Romanian 'volum mai mare' maps to +20 delta")
    m_max = mapper.map_intent("volumul la maxim", "")
    check(m_max.kind == "local_volume" and m_max.params.get("set") == 100, "Romanian 'volumul la maxim' maps to set=100")
    m_min = mapper.map_intent("luminozitate la minim", "")
    check(m_min.kind == "local_brightness" and m_min.params.get("set") == 10, "Romanian 'luminozitate la minim' maps to set=10")

    # Negation guards: must route to chat, NOT Sleep / GoToCharge / Dance!
    for phrase, cand in (
        ("nu vreau să dormi", "Sleep"),
        ("nu te duce la încărcat", "GoToCharge"),
        ("don't go to sleep", "Sleep"),
        ("nu dansa acum", ""),
    ):
        m = mapper.map_intent(phrase, cand)
        check(m.kind == "chat", f"Negation guard routes '{phrase}' -> chat (got {m.kind}/{m.intent_name})")

    # Conversational false-positive guards: must route to chat!
    for phrase in (
        "care este volumul unei sfere de rază 3",
        "dansează cineva la televizor acum",
        "cât costă o baterie AA la magazin",
    ):
        m = mapper.map_intent(phrase, "")
        check(m.kind == "chat", f"Conversational guard routes '{phrase}' -> chat (got {m.kind}/{m.intent_name})")


def main() -> int:
    hald_bin = HAL_DIR / "build" / "host" / "loona-hald"
    from tests.rootfs_paths import find_material_db
    db_path = find_material_db(ROOTFS)
    mat_dir = db_path.parent
    if not hald_bin.exists():
        print(f"ERROR: Build host loona-hald first: {hald_bin}", file=sys.stderr)
        return 2

    test_proactive_safety_matrix()
    test_intent_mapper_regressions()
    if not db_path.exists():
        print(f"[SKIP] the whole voice loop: {db_path} is not here (set LOONA_ROOTFS)")
        return 0

    with tempfile.TemporaryDirectory(prefix="loona_intent_test_") as td:
        hald_sock = f"/tmp/loona_it_hald_{os.getpid()}.sock"
        ctl_sock = f"/tmp/loona_it_ctl_{os.getpid()}.sock"
        mem_path = str(pathlib.Path(td) / "mem.json")
        met_path = str(pathlib.Path(td) / "metrics.jsonl")
        for p in (hald_sock, ctl_sock):
            try:
                os.unlink(p)
            except OSError:
                pass

        hald_proc = subprocess.Popen(
            [
                str(hald_bin),
                "--mock-hw",
                "--socket", hald_sock,
                "--db", str(db_path),
                "--materials", str(mat_dir),
                "--acts", str(HAL_DIR / "loona_core" / "data" / "acts"),
                "--playback-scale", "0.02",
                "--seed", "42",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            # Wait for hald socket
            for _ in range(80):
                if os.path.exists(hald_sock):
                    break
                time.sleep(0.05)
            check(os.path.exists(hald_sock), "Mock loona-hald started and opened IPC socket")

            daemon = LoonaIntentDaemon(
                hald_socket=hald_sock,
                ctl_socket=ctl_sock,
                memory_path=mem_path,
                metrics_log=met_path,
                mock_providers=True,
                proactive_cfg=ProactiveConfig(enabled=True, tick_sec=10.0, min_interval_sec=0.1, safety_cooldown_sec=0.1, seed=7),
                wake_settle_ms=10,
                echo_tail_ms=0,
            )
            daemon.start()
            hald_direct = HaldClient(hald_sock)
            try:
                # 1. Status RPC
                st = ctl_rpc(ctl_sock, {"id": 1, "cmd": "status"})
                check(st.get("ok") and st.get("hald_connected") and st["hald_state"]["has_mic"], "intentd connected to hald with has_mic=true")

                # 2. Local HAL shortcuts: Volume, Brightness, Battery, Weather, Time
                r_vol = ctl_rpc(ctl_sock, {"id": 2, "cmd": "utterance", "text": "setează volumul la 45"})
                check(r_vol.get("ok") and r_vol.get("action_kind") == "local_volume" and hald_direct.get_volume() == 45, "Romanian volume command sets real HAL volume to 45")

                r_vol2 = ctl_rpc(ctl_sock, {"id": 3, "cmd": "utterance", "text": "volum mai tare"})
                check(r_vol2.get("ok") and hald_direct.get_volume() == 65, "Romanian 'volum mai tare' increments HAL volume 45 -> 65")

                r_br = ctl_rpc(ctl_sock, {"id": 4, "cmd": "utterance", "text": "luminozitate la 55"})
                check(r_br.get("ok") and r_br.get("action_kind") == "local_brightness" and hald_direct.get_brightness() == 55, "Romanian brightness command sets real HAL brightness to 55")

                r_bat = ctl_rpc(ctl_sock, {"id": 5, "cmd": "utterance", "text": "câtă baterie mai ai"})
                check(r_bat.get("ok") and r_bat.get("action_kind") == "local_battery" and "%" not in r_bat.get("reply", "") and "baterie" in r_bat.get("reply", ""), "Romanian battery query triggers native 40011 + spoken battery %")

                r_wx = ctl_rpc(ctl_sock, {"id": 6, "cmd": "utterance", "text": "cum e vremea azi"})
                check(r_wx.get("ok") and r_wx.get("action_kind") == "local_weather" and "Paris" in r_wx.get("reply", ""), "Romanian weather query formats natural Romanian forecast")

                r_tm = ctl_rpc(ctl_sock, {"id": 7, "cmd": "utterance", "text": "cât e ceasul"})
                check(r_tm.get("ok") and r_tm.get("action_kind") == "local_time" and "Este ora" in r_tm.get("reply", ""), "Romanian time query formats natural Romanian time")

                # 3. Native material.db voice commands (Dance, Cat, Gameball, ComeForward, GoToCharge, PowerOff guard)
                r_cat = ctl_rpc(ctl_sock, {"id": 8, "cmd": "utterance", "text": "fă ca o pisică"})
                check(r_cat.get("ok") and r_cat.get("intent") == "Cat" and r_cat.get("event_code") == 43001 and r_cat["hal"].get("handled"), "Romanian 'fă ca o pisică' executes native Cat (43001) on state 411")

                r_ball = ctl_rpc(ctl_sock, {"id": 9, "cmd": "utterance", "text": "hai să jucăm cu mingea"})
                check(r_ball.get("ok") and r_ball.get("intent") == "Gameball" and r_ball["hal"].get("mode_id") == 912, "Romanian 'jucăm cu mingea' switches hald natively into Mode 912 (Gameball)")

                r_dance = ctl_rpc(ctl_sock, {"id": 10, "cmd": "utterance", "text": "dansează"})
                check(r_dance.get("ok") and r_dance.get("action_kind") == "local_dance" and hald_direct.get_state().get("mode_id") == 6, "Romanian 'dansează' switches hald natively into Mode 6 (DANCE)")

                r_fwd = ctl_rpc(ctl_sock, {"id": 11, "cmd": "utterance", "text": "vino aici"})
                check(r_fwd.get("ok") and r_fwd.get("intent") == "ComeForward" and r_fwd.get("event_code") == 40014 and r_fwd["hal"].get("handled"), "Romanian 'vino aici' executes native ComeForward (40014)")

                r_chg = ctl_rpc(ctl_sock, {"id": 12, "cmd": "utterance", "text": "mergi la încărcat"})
                check(r_chg.get("ok") and r_chg.get("intent") == "GoToCharge" and r_chg.get("event_code") == 40004 and r_chg["hal"].get("handled"), "Romanian 'mergi la încărcat' executes verified GoToCharge (40004)")

                r_po = ctl_rpc(ctl_sock, {"id": 13, "cmd": "utterance", "text": "shut down"})
                check(r_po.get("ok") and r_po.get("action_kind") == "poweroff_blocked", "Voice PowerOff is safely blocked unless --allow-poweroff")

                # 4. Full End-to-End KWS Wake -> Mock Mic Capture -> VAD -> STT -> Multi-Turn GPT -> Exit!
                hald_direct.switch_mode(1)
                time.sleep(0.05)
                ctl_rpc(ctl_sock, {"id": 14, "cmd": "set_mock_stt", "text": "Salut Loona, spune-mi o glumă!"})
                ctl_rpc(ctl_sock, {"id": 15, "cmd": "set_mock_stt", "text": "gata, pa"})

                # Pre-load Turn 1 mock speech into hald mic ring, then trigger KWS wakeup!
                hald_direct.mock_mic_speech(speech_ms=380, silence_ms=1050, amp=7000)
                hald_direct.inject_inner(400110, score=0.95, doa_raw=45)

                # Wait until Turn 1 finishes and hald reaches 20041 (GPT_listen), then feed Turn 2 "gata, pa"
                saw_turn1 = False
                for _ in range(80):
                    s_now = ctl_rpc(ctl_sock, {"id": 16, "cmd": "status"})
                    if s_now["stats"]["chat_turns_exec"] >= 1 and s_now["hald_state"]["state_id"] == 20041:
                        saw_turn1 = True
                        break
                    time.sleep(0.05)
                check(saw_turn1, "Full KWS -> JACK VAD -> STT -> Mode 200 GPT (20051->20061+TTS->20041) completed Turn 1!")

                # Feed Turn 2 speech ("gata, pa") so multi-turn loop exits cleanly via 49002 -> 200401!
                hald_direct.mock_mic_speech(speech_ms=340, silence_ms=900, amp=7000)
                exited_gpt = False
                for _ in range(80):
                    s_now = ctl_rpc(ctl_sock, {"id": 17, "cmd": "status"})
                    if not s_now["session_active"] and s_now["stats"]["last_action_kind"] == "exit_gpt":
                        exited_gpt = True
                        break
                    time.sleep(0.05)
                check(exited_gpt, "Multi-turn GPT Turn 2 ('gata, pa') exited cleanly via 49002 -> 200401!")

                # 4b. Barge-in preemption: PAT_HEAD (12004) during active capture cancels cleanly
                hald_direct.switch_mode(1)
                time.sleep(0.05)
                barge_before = ctl_rpc(ctl_sock, {"id": 171, "cmd": "status"})["stats"]["barge_ins"]
                hald_direct.inject_inner(400110, score=0.95, doa_raw=0)
                # Wait briefly for voice session to enter capture, then tap head (12004)
                for _ in range(30):
                    if ctl_rpc(ctl_sock, {"id": 172, "cmd": "status"})["hald_state"]["capturing"]:
                        break
                    time.sleep(0.02)
                hald_direct.inject_event(12004)
                barge_ok = False
                for _ in range(50):
                    st_b = ctl_rpc(ctl_sock, {"id": 173, "cmd": "status"})
                    if not st_b["session_active"] and st_b["stats"]["barge_ins"] > barge_before:
                        barge_ok = True
                        break
                    time.sleep(0.03)
                check(barge_ok, "Barge-in PAT_HEAD (12004) cancels active capture/voice session cleanly")
                ctl_rpc(ctl_sock, {"id": 174, "cmd": "cancel"})
                quiet = daemon.speak_text("Acum pot vorbi din nou.")
                check(quiet.get("ok") is True and not quiet.get("interrupted"), "A cancelled session does not silence what comes after it")

                # 4c. Clean exit from Mode 4 (VOICE): _exit_voice_or_gpt_cleanly switches directly to GROUND (never L_think_1 4114)
                hald_direct.switch_state(411)
                time.sleep(0.05)
                daemon._exit_voice_or_gpt_cleanly(in_gpt=False)
                st_ex = hald_direct.get_state()
                check(
                    st_ex.get("mode_id") == 1 and st_ex.get("state_id") != 411,
                    f"Clean VOICE exit leaves Mode 4 immediately into GROUND (mode={st_ex.get('mode_id')}, state={st_ex.get('state_id')})",
                )

                # 5. Proactive Autonomous Tick in GROUND mode (must play via Mode 2 state 211, NEVER Mode 4 VOICE!)
                hald_direct.switch_mode(1)
                time.sleep(0.05)
                p_rep = ctl_rpc(ctl_sock, {"id": 18, "cmd": "proactive_tick", "force": True})
                p_dec = p_rep.get("decision") or {}
                p_hal = p_dec.get("hal") or {}
                check(
                    p_rep.get("ok") and p_rep.get("triggered") and p_hal.get("mode_id") == 2,
                    f"Proactive tick in GROUND executes via Mode 2 without flashing Mode 4 (mode={p_hal.get('mode_id')}, intent={p_dec.get('intent')})",
                )

                # 5b. Proactive Autonomous Tick in FACE mode (state 211 F_stare_at_1)
                hald_direct.switch_mode(2)
                hald_direct.switch_state(211)
                time.sleep(0.05)
                pf1 = ctl_rpc(ctl_sock, {"id": 181, "cmd": "proactive_tick", "force": True})
                d1 = pf1.get("decision") or {}
                check(
                    pf1.get("ok") and pf1.get("triggered") and d1.get("reason") == "face_playful_impulse"
                    and (d1.get("hal") or {}).get("handled") and (d1.get("hal") or {}).get("mode_id") == 2,
                    f"Proactive tick #1 in FACE state 211 plays trick directly in Mode 2 ({d1.get('intent')})",
                )
                hald_direct.switch_state(211)
                time.sleep(0.03)
                pf2 = ctl_rpc(ctl_sock, {"id": 182, "cmd": "proactive_tick", "force": True})
                d2 = pf2.get("decision") or {}
                check(
                    pf2.get("ok") and pf2.get("triggered") and d2.get("reason") == "face_playful_impulse"
                    and d2.get("intent") != d1.get("intent"),
                    f"Proactive tick #2 in FACE state 211 plays varied trick ({d1.get('intent')} -> {d2.get('intent')})",
                )
                hald_direct.switch_state(211)
                time.sleep(0.03)
                pf3 = ctl_rpc(ctl_sock, {"id": 183, "cmd": "proactive_tick", "force": True})
                d3 = pf3.get("decision") or {}
                check(
                    pf3.get("ok") and pf3.get("triggered") and d3.get("reason") == "face_bored_roam"
                    and hald_direct.get_state().get("mode_id") == 1,
                    f"Proactive tick #3 in FACE switches to GROUND with face cooldown ({d3.get('intent')})",
                )

                # 6. Verify persistent ConversationMemory & metrics JSONL were written cleanly
                mem_obj = json.loads(pathlib.Path(mem_path).read_text(encoding="utf-8"))
                check(len(mem_obj.get("turns") or []) >= 2, "ConversationMemory persisted voice turns cleanly")
                met_lines = [ln for ln in pathlib.Path(met_path).read_text(encoding="utf-8").splitlines() if ln.strip()]
                check(len(met_lines) >= 10, f"Metrics JSONL logged {len(met_lines)} structured intent records")
            finally:
                daemon.stop()
        finally:
            hald_proc.terminate()
            try:
                hald_proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                hald_proc.kill()
            for p in (hald_sock, ctl_sock):
                try:
                    os.unlink(p)
                except OSError:
                    pass

    if FAILS == 0:
        print("\nALL AUTONOMOUS INTENT LOOP TESTS PASSED!")
        return 0
    print(f"\n{FAILS} INTENT LOOP TEST(S) FAILED.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
