#!/usr/bin/env python3
"""Unit & end-to-end integration tests for Parrot / Papagal Mode (squeaky high-pitched kids' repeat voice)."""
from __future__ import annotations

import array
import json
import math
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from typing import Any, Dict, Optional, Tuple

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
ROOTFS = pathlib.Path(os.environ.get("LOONA_ROOTFS", HAL_DIR.parent / "system" / "rootfs"))
sys.path.insert(0, str(HAL_DIR))

from intent.hald_client import HaldClient  # noqa: E402
from intent.intent_mapper import IntentMapper, MODE_SLEEP  # noqa: E402
from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from intent.parrot_mode import (  # noqa: E402
    PARROT_STYLES,
    build_parrot_chirp_pcm16,
    transform_squeaky_voice,
)
from web.loona_webapp import LoonaWebApp  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_socket(path: str, timeout: float = 5.0) -> bool:
    dl = time.monotonic() + timeout
    while time.monotonic() < dl:
        if os.path.exists(path):
            return True
        time.sleep(0.05)
    return False


def _http_json(
    url: str,
    *,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 10.0,
) -> Tuple[int, Dict[str, Any]]:
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"ok": False, "raw": raw}


def _http_text(url: str, timeout: float = 6.0) -> Tuple[int, str]:
    with urllib.request.urlopen(url, timeout=timeout) as resp:
        return resp.status, resp.read().decode("utf-8", "replace")


def _synth_tone(freq_hz: float, dur_s: float, amp: int = 8500, sr: int = 16000) -> bytes:
    n = int(sr * dur_s)
    arr = array.array("h", [int(amp * math.sin(2.0 * math.pi * freq_hz * i / sr)) for i in range(n)])
    return arr.tobytes()


def _estimate_freq_zcr(pcm: bytes, sr: int = 16000) -> float:
    a = array.array("h")
    a.frombytes(pcm)
    lo = len(a) // 5
    hi = (len(a) * 4) // 5
    if hi <= lo + 10:
        return 0.0
    crossings = sum(1 for i in range(lo + 1, hi) if a[i - 1] < 0 <= a[i])
    return crossings * sr / float(hi - lo)


class TestParrotVoiceDSP(unittest.TestCase):
    def test_all_presets_raise_pitch_accurately_and_keep_clear_tempo(self) -> None:
        sr = 16000
        f0 = 240.0
        dur = 1.0
        src = _synth_tone(f0, dur, amp=8000, sr=sr)

        for preset in PARROT_STYLES:
            sid = preset["id"]
            target_pitch = float(preset["pitch"])
            out = transform_squeaky_voice(src, sample_rate=sr, style=sid, trim=False)
            self.assertGreater(len(out), 4000, f"preset {sid} produced too little audio")
            self.assertEqual(len(out) % 2, 0)
            f_out = _estimate_freq_zcr(out, sr)
            ratio = f_out / f0
            self.assertAlmostEqual(
                ratio,
                target_pitch,
                delta=0.08,
                msg=f"preset {sid} pitch ratio {ratio:.2f}x != target {target_pitch:.2f}x",
            )
            out_dur = len(out) / float(sr * 2)
            # Clean varispeed duration matches ~dur / target_pitch (plus optional short chirp)
            expected_dur = dur / target_pitch + (0.09 if preset.get("chirp") else 0.0)
            self.assertAlmostEqual(
                out_dur,
                expected_dur,
                delta=0.12,
                msg=f"preset {sid} duration {out_dur:.2f}s != expected {expected_dur:.2f}s",
            )

    def test_silence_trimming_gain_boost_and_limiter_safety(self) -> None:
        sr = 16000
        silence = b"\x00" * (sr * 2)  # 1.0s silence
        quiet_voice = _synth_tone(260.0, 0.6, amp=600, sr=sr)
        padded = silence + quiet_voice + silence

        out = transform_squeaky_voice(padded, sample_rate=sr, style="squeaky", trim=True)
        out_dur = len(out) / float(sr * 2)
        # Should trim the 2s of dead air cleanly -> total output < 1.1s
        self.assertLess(out_dur, 1.1)
        self.assertGreater(out_dur, 0.35)

        # Quiet whisper gets auto-gained to a loud, clear level within frame peak limiter ceiling
        samples = array.array("h")
        samples.frombytes(out)
        peak = max(abs(x) for x in samples)
        self.assertGreater(peak, 3500)
        self.assertLessEqual(peak, 22500)

        # Full-scale hot signal stays cleanly limited without harsh clipping
        loud = _synth_tone(300.0, 0.5, amp=32000, sr=sr)
        out_loud = transform_squeaky_voice(loud, sample_rate=sr, style="helium", trim=False, audio_boost=1.6)
        s_loud = array.array("h")
        s_loud.frombytes(out_loud)
        self.assertLessEqual(max(abs(x) for x in s_loud), 22500)

    def test_edge_cases_and_chirps(self) -> None:
        self.assertEqual(transform_squeaky_voice(b""), b"")
        self.assertEqual(transform_squeaky_voice(b"\x01\x02"), b"")
        # Odd byte length does not crash
        odd = _synth_tone(250.0, 0.3) + b"\x00"
        out = transform_squeaky_voice(odd, style="squeaky")
        self.assertGreater(len(out), 1000)
        self.assertEqual(len(out) % 2, 0)

        c_up = build_parrot_chirp_pcm16(rising=True)
        c_dn = build_parrot_chirp_pcm16(rising=False)
        self.assertGreater(len(c_up), 2000)
        self.assertGreater(len(c_dn), 2000)


class TestParrotVoiceIntents(unittest.TestCase):
    def test_ro_and_en_start_stop_and_guards(self) -> None:
        mapper = IntentMapper(languages=["ro", "en"])

        for phrase in (
            "mod papagal",
            "modul papagal",
            "pornește modul papagal",
            "activează modul papagal",
            "fii papagal",
            "repetă după mine",
            "papagal",
            "voce pițigăiată",
            "parrot mode",
            "start parrot mode",
            "turn on parrot mode",
            "be a parrot",
            "repeat after me",
            "copy me",
            "parrot",
            "squeaky voice mode",
        ):
            act = mapper.map_intent(phrase, "")
            self.assertEqual(act.kind, "local_parrot_start", f"Expected local_parrot_start for {phrase!r}, got {act}")

        # Optional style hints
        act_hel = mapper.map_intent("helium parrot mode", "")
        self.assertEqual(act_hel.kind, "local_parrot_start")
        self.assertEqual(act_hel.params.get("style"), "helium")

        act_hel_ro = mapper.map_intent("pornește modul papagal cu heliu", "")
        self.assertEqual(act_hel_ro.kind, "local_parrot_start")
        self.assertEqual(act_hel_ro.params.get("style"), "helium")

        for phrase in (
            "oprește modul papagal",
            "dezactivează modul papagal",
            "ieși din modul papagal",
            "gata cu papagalul",
            "nu mai repeta după mine",
            "stop parrot mode",
            "turn off parrot mode",
            "exit parrot mode",
            "stop copying me",
            "no more parrot",
            "don't copy me",
        ):
            act = mapper.map_intent(phrase, "")
            self.assertEqual(act.kind, "local_parrot_stop", f"Expected local_parrot_stop for {phrase!r}, got {act}")

        # Safety / false-positive guards -> must go to chat!
        for phrase in (
            "ce mănâncă un papagal",
            "what do parrots eat",
            "tell me about parrots",
            "nu vreau mod papagal",
            "don't start parrot mode",
        ):
            act = mapper.map_intent(phrase, "")
            self.assertEqual(act.kind, "chat", f"Expected chat guard for {phrase!r}, got {act}")

    def test_multilingual_parrot_shortcuts(self) -> None:
        cases = [
            ("fr", "lance le mode perroquet", "arrete le mode perroquet"),
            ("de", "starte papageienmodus", "stoppe papageienmodus"),
            ("es", "activa el modo loro", "deten modo loro"),
            ("pl", "włącz tryb papugi", "wyłącz tryb papugi"),
            ("ja", "オウムモード開始", "オウムモード終了"),
            ("ru", "включи режим попугая", "выключи режим попугая"),
            ("ar", "شغل وضع الببغاء", "اوقف وضع الببغاء"),
        ]
        for lang, start_u, stop_u in cases:
            mapper = IntentMapper(languages=[lang, "en", "ro"])
            a1 = mapper.map_intent(start_u, "")
            a2 = mapper.map_intent(stop_u, "")
            self.assertEqual(a1.kind, "local_parrot_start", f"[{lang}] {start_u!r} -> {a1}")
            self.assertEqual(a2.kind, "local_parrot_stop", f"[{lang}] {stop_u!r} -> {a2}")


class TestParrotEndToEnd(unittest.TestCase):
    def test_full_stack_button_voice_repeat_offline_and_preemption(self) -> None:
        hald_bin = HAL_DIR / "build" / "host" / "loona-hald"
        from tests.rootfs_paths import find_material_db

        db_path = find_material_db(ROOTFS)
        if not hald_bin.exists() or not db_path.exists():
            self.skipTest(f"Host loona-hald or material.db unavailable ({hald_bin}, {db_path})")

        with tempfile.TemporaryDirectory(prefix="loona_parrot_e2e_") as td:
            td_p = pathlib.Path(td)
            hald_sock = f"/tmp/loona_pr_hald_{os.getpid()}.sock"
            intent_sock = f"/tmp/loona_pr_int_{os.getpid()}.sock"
            perc_sock = f"/tmp/loona_pr_perc_{os.getpid()}.sock"
            for sp in (hald_sock, intent_sock, perc_sock):
                try:
                    os.unlink(sp)
                except OSError:
                    pass

            hald_proc = subprocess.Popen(
                [
                    str(hald_bin),
                    "--mock-hw",
                    "--socket", hald_sock,
                    "--db", str(db_path),
                    "--materials", str(db_path.parent),
                    "--acts", str(HAL_DIR / "loona_core" / "data" / "acts"),
                    "--playback-scale", "0.02",
                    "--seed", "42",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            intent_daemon: Optional[LoonaIntentDaemon] = None
            webapp: Optional[LoonaWebApp] = None
            hal_cli: Optional[HaldClient] = None
            try:
                self.assertTrue(_wait_socket(hald_sock), "Mock loona-hald did not start")
                intent_daemon = LoonaIntentDaemon(
                    hald_socket=hald_sock,
                    perc_socket=perc_sock,
                    ctl_socket=intent_sock,
                    state_dir=str(td_p / "state"),
                    log_dir=str(td_p / "logs"),
                    mock_providers=True,
                    wake_settle_ms=10,
                    echo_tail_ms=0,
                )
                intent_daemon.start()
                self.assertTrue(_wait_socket(intent_sock), "loona-intentd did not start")

                port = _free_port()
                webapp = LoonaWebApp(
                    host="127.0.0.1",
                    port=port,
                    hald_socket=hald_sock,
                    perc_socket=perc_sock,
                    intent_socket=intent_sock,
                    log_dir=str(td_p / "logs"),
                    mock_providers=True,
                )
                webapp.start()
                base = f"http://127.0.0.1:{port}"
                hal_cli = HaldClient(hald_sock)
                hal_cli.start()

                # 1. Home HTML renders the Parrot mode card & controls
                st_html, html = _http_text(f"{base}/")
                self.assertEqual(st_html, 200)
                self.assertIn('id="parrotCard"', html)
                self.assertIn('id="parrotToggleBtn"', html)
                self.assertIn('id="parrotStyle"', html)
                self.assertIn("toggleParrotMode()", html)

                # 2. Initial state exposes parrot inactive with default "squeaky" style
                st_s, state0 = _http_json(f"{base}/api/state")
                self.assertEqual(st_s, 200)
                self.assertFalse(state0["parrot"]["active"])
                self.assertEqual(state0["parrot"]["style"], "squeaky")

                # 3. Start Parrot Mode from Home button API + inject real speech over mock mic -> repeats!
                st_on, rep_on = _http_json(
                    f"{base}/api/parrot/start",
                    method="POST",
                    payload={"style": "squeaky", "play_chime": False},
                )
                self.assertEqual(st_on, 200)
                self.assertTrue(rep_on["ok"])
                self.assertTrue(rep_on["parrot"]["active"])
                self.assertEqual(rep_on["parrot"]["state"], "listening")
                # Parrot mode puts hald into quiet stationary stay (LAN_CONTROL=1000) so stock sounds/games can't interfere
                st_quiet = hal_cli.get_state()
                self.assertEqual(int(st_quiet.get("mode_id", 0)), 1000)
                self.assertTrue(bool(st_quiet.get("stay")))

                # Wait briefly for mic_stream to arm, then push synthetic child speech + trailing silence
                time.sleep(0.15)
                hal_cli.mock_mic_speech(speech_ms=520, silence_ms=760, amp=7500)

                repeated = False
                pr_after: Dict[str, Any] = {}
                for _ in range(50):
                    _, ps = _http_json(f"{base}/api/parrot/status")
                    pr_after = ps.get("parrot") or {}
                    if int(pr_after.get("repeats", 0)) >= 1 and pr_after.get("state") == "listening":
                        repeated = True
                        break
                    time.sleep(0.08)
                self.assertTrue(repeated, f"Parrot mode did not repeat speech over mic_stream: {pr_after}")
                self.assertGreater(float(pr_after.get("last_repeat_duration_s", 0.0)), 0.15)

                # Verify no runaway self-echo repeats occur during silence
                time.sleep(0.3)
                _, ps_quiet = _http_json(f"{base}/api/parrot/status")
                self.assertEqual(ps_quiet["parrot"]["repeats"], pr_after["repeats"])

                # 4. Change funny voice preset via /api/parrot/config and verify persistence
                st_cfg, rep_cfg = _http_json(
                    f"{base}/api/parrot/config",
                    method="POST",
                    payload={"style": "helium"},
                )
                self.assertEqual(st_cfg, 200)
                self.assertEqual(rep_cfg["parrot"]["style"], "helium")
                self.assertTrue((td_p / "state" / "parrot_prefs.json").is_file())

                # 5. Normal stop (/api/parrot/stop) releases the quiet stay-hold cleanly
                st_off_p, rep_off_p = _http_json(f"{base}/api/parrot/stop", method="POST", payload={})
                self.assertEqual(st_off_p, 200)
                self.assertFalse(rep_off_p["parrot"]["active"])
                self.assertFalse(bool(hal_cli.get_state().get("stay")))

                # 5b. Global emergency stop cleanly turns off Parrot Mode and leaves stay=True
                st_on2, _ = _http_json(
                    f"{base}/api/parrot/start",
                    method="POST",
                    payload={"style": "squeaky", "play_chime": False},
                )
                self.assertEqual(st_on2, 200)
                st_es, rep_es = _http_json(f"{base}/api/control/stop", method="POST", payload={})
                self.assertEqual(st_es, 200)
                self.assertTrue(rep_es["ok"])
                _, ps_stopped = _http_json(f"{base}/api/parrot/status")
                self.assertFalse(ps_stopped["parrot"]["active"])
                self.assertTrue(bool(hal_cli.get_state().get("stay")))
                # Release emergency-stop stay before voice activation test
                hal_cli.stay(False)

                # 6. Voice activation ("pornește modul papagal") works even in 100% Offline Mode!
                st_off, _ = _http_json(f"{base}/api/offline", method="POST", payload={"enabled": True})
                self.assertEqual(st_off, 200)
                st_v1, rep_v1 = _http_json(
                    f"{base}/api/chat",
                    method="POST",
                    payload={"text": "pornește modul papagal", "speak": True, "lang": "ro"},
                )
                self.assertEqual(st_v1, 200)
                self.assertTrue(rep_v1["ok"])
                self.assertEqual(rep_v1["action_kind"], "local_parrot_start")
                self.assertTrue(rep_v1["parrot"]["active"])

                # 7. Voice deactivation ("oprește modul papagal") cleanly turns off Parrot Mode and releases stay hold
                st_v2, rep_v2 = _http_json(
                    f"{base}/api/chat",
                    method="POST",
                    payload={"text": "oprește modul papagal", "speak": True, "lang": "ro"},
                )
                self.assertEqual(st_v2, 200)
                self.assertTrue(rep_v2["ok"])
                self.assertEqual(rep_v2["action_kind"], "local_parrot_stop")
                self.assertFalse(rep_v2["parrot"]["active"])
                self.assertFalse(bool(hal_cli.get_state().get("stay")))

                # 8. English voice activation + MODE_SLEEP preemption cleanly stops Parrot Mode
                st_v3, rep_v3 = _http_json(
                    f"{base}/api/chat",
                    method="POST",
                    payload={"text": "parrot mode", "speak": False, "lang": "en"},
                )
                self.assertEqual(st_v3, 200)
                self.assertTrue(rep_v3["parrot"]["active"])

                hal_cli.switch_mode(MODE_SLEEP)
                preempted = False
                for _ in range(30):
                    _, ps_sl = _http_json(f"{base}/api/parrot/status")
                    if not ps_sl["parrot"]["active"]:
                        preempted = True
                        break
                    time.sleep(0.05)
                self.assertTrue(preempted, "MODE_SLEEP did not preempt active Parrot Mode")

                # 9. KWS wakeup ("Hey Loona" 400110) cleanly yields Parrot Mode to normal voice command
                hal_cli.switch_mode(1)
                time.sleep(0.1)
                st_p2, rep_p2 = _http_json(
                    f"{base}/api/parrot/start",
                    method="POST",
                    payload={"style": "squeaky", "play_chime": False},
                )
                self.assertEqual(st_p2, 200)
                self.assertTrue(rep_p2["parrot"]["active"])
                hal_cli.inject_inner(400110, score=0.95, doa_raw=0)
                kws_stopped = False
                for _ in range(30):
                    _, ps_kws = _http_json(f"{base}/api/parrot/status")
                    if not ps_kws["parrot"]["active"]:
                        kws_stopped = True
                        break
                    time.sleep(0.05)
                self.assertTrue(kws_stopped, "KWS wakeup did not yield active Parrot Mode")

                # 10. Hands-free direct voice stop inside Parrot Mode (without wake word)
                hal_cli.switch_mode(1)
                time.sleep(0.08)
                stopped_cb_called = []
                intent_daemon._parrot._stop_phrase_checker = lambda _pcm, _sr: True
                intent_daemon._parrot._on_voice_stop = lambda: stopped_cb_called.append(True)
                st_p3, rep_p3 = _http_json(
                    f"{base}/api/parrot/start",
                    method="POST",
                    payload={"style": "squeaky", "play_chime": False},
                )
                self.assertEqual(st_p3, 200)
                self.assertTrue(rep_p3["parrot"]["active"])
                time.sleep(0.12)
                hal_cli.mock_mic_speech(speech_ms=480, silence_ms=650, amp=7500)
                direct_stopped = False
                for _ in range(40):
                    _, ps_ds = _http_json(f"{base}/api/parrot/status")
                    if not ps_ds["parrot"]["active"] and stopped_cb_called:
                        direct_stopped = True
                        break
                    time.sleep(0.06)
                self.assertTrue(direct_stopped, "Direct voice-stop checker did not exit Parrot Mode")
            finally:
                if hal_cli is not None:
                    hal_cli.stop()
                if webapp is not None:
                    webapp.stop()
                if intent_daemon is not None:
                    intent_daemon.stop()
                hald_proc.terminate()
                try:
                    hald_proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    hald_proc.kill()
                for sp in (hald_sock, intent_sock, perc_sock):
                    try:
                        os.unlink(sp)
                    except OSError:
                        pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
