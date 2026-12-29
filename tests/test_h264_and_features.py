#!/usr/bin/env python3
"""Integration tests for Hardware H.264 fMP4 streaming, Offline/Vacation Mode, OOM unload, Wi-Fi API & Choreography Studio."""

from __future__ import annotations

import http.client
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any, Dict, Tuple

_HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(_HAL_DIR) not in sys.path:
    sys.path.insert(0, str(_HAL_DIR))

from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from intent.proactive_loop import ProactiveConfig  # noqa: E402
from loona_core.choreography import ChoreographyStore, validate_macro  # noqa: E402
from loona_core.fmp4_muxer import Fmp4Muxer, parse_sps, split_annexb_nals  # noqa: E402
from web.loona_webapp import LoonaWebApp  # noqa: E402


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _wait_sock(path: str, timeout: float = 5.0) -> None:
    dl = time.monotonic() + timeout
    while time.monotonic() < dl:
        if os.path.exists(path):
            return
        time.sleep(0.05)
    raise TimeoutError(f"socket not ready: {path}")


def _http_json(port: int, method: str, path: str, body: Any = None, headers: Dict[str, str] = None) -> Tuple[int, Dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
    hdrs = dict(headers or {})
    raw = None
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    conn.request(method, path, body=raw, headers=hdrs)
    r = conn.getresponse()
    data = r.read().decode("utf-8", "replace")
    conn.close()
    return r.status, (json.loads(data) if data else {})


def _find_bin(name: str) -> pathlib.Path:
    cand = _HAL_DIR / "build" / "host" / name
    if cand.is_file():
        return cand
    raise unittest.SkipTest(f"Host binary {cand} not built; run `make daemons` first")


class TestFmp4MuxerAndChoreographyUnit(unittest.TestCase):
    def test_fmp4_muxer_boxes_and_sps_dimensions(self) -> None:
        prefix = bytes([
            0x00, 0x00, 0x00, 0x01, 0x67, 0x42, 0xC0, 0x1F, 0xD9, 0x00, 0xC8, 0x13, 0x7E, 0x5C, 0x04, 0x40,
            0x00, 0x00, 0x03, 0x00, 0x40, 0x00, 0x00, 0x0A, 0x03, 0xC6, 0x0C, 0x92, 0x00, 0x00, 0x00, 0x01,
            0x68, 0xCB, 0x80, 0x51, 0x2C, 0x80, 0x00, 0x00, 0x00, 0x01, 0x65, 0x88, 0x84, 0x3F, 0x11, 0x8A,
            0x00, 0x07, 0x63, 0xFC,
        ])
        frame = prefix + bytes([0x9C]) * 48 + b"\x9d" + b"\x75\xd7\x5d" * 462 + b"\x75\xe0"
        nals = split_annexb_nals(frame)
        self.assertEqual([n[0] & 0x1F for n in nals], [7, 8, 5])
        sps_info = parse_sps(nals[0])
        self.assertEqual(sps_info["width"], 800)
        self.assertEqual(sps_info["height"], 600)

        mux = Fmp4Muxer(default_fps=20)
        segs = mux.feed_annexb(frame, pts_us=0)
        self.assertEqual(len(segs), 2)
        self.assertIn(b"ftyp", segs[0])
        self.assertIn(b"moov", segs[0])
        self.assertIn(b"avcC", segs[0])
        self.assertIn(b"moof", segs[1])
        self.assertIn(b"mdat", segs[1])

    def test_choreography_store_validation_and_voice_match(self) -> None:
        with tempfile.TemporaryDirectory(prefix="loona_mac_t_") as td:
            store = ChoreographyStore(pathlib.Path(td) / "choreographies.json")
            items = store.list_macros()
            self.assertGreaterEqual(len(items), 3)
            self.assertIsNotNone(store.match_voice_command("La mulți ani, Loona!"))
            self.assertIsNotNone(store.match_voice_command("Rulează coregrafia bună dimineața"))

            self.assertIsNone(store.match_voice_command("Ieri a fost la multi ani pentru bunica si am mancat tort cu totii"))
            m = validate_macro({"name": "Spin", "steps": [{"type": "turn", "degrees": 9999, "speed": "warp"}]})
            self.assertEqual((m["steps"][0]["degrees"], m["steps"][0]["speed"]), (720, "normal"))


class TestFullStackNewFeatures(unittest.TestCase):
    def setUp(self) -> None:
        self.hald_bin = _find_bin("loona-hald")
        self.perc_bin = _find_bin("loona-perceptiond")
        rootfs = pathlib.Path(os.environ.get("LOONA_ROOTFS", _HAL_DIR.parent / "system" / "rootfs"))
        db_path = rootfs / "app" / "MII" / "resource" / "material" / "1.2.70.MII.material" / "material.db"
        if not db_path.is_file():
            raise unittest.SkipTest(f"material.db not present at {db_path} (set LOONA_ROOTFS)")

        self.td = tempfile.TemporaryDirectory(prefix="loona_feat_e2e_")
        tdp = pathlib.Path(self.td.name)
        tag = f"{os.getpid()}_{int(time.time() * 1000) % 100000}"
        self.hald_sock = f"/tmp/loona_ft_hald_{tag}.sock"
        self.perc_sock = f"/tmp/loona_ft_perc_{tag}.sock"
        self.intent_sock = f"/tmp/loona_ft_int_{tag}.sock"
        self.h264_sock = f"/tmp/loona_ft_h264_{tag}.sock"
        self.vivid_shm = f"/tmp/loona_ft_vivid_{tag}.shm"
        self.port = _free_port()

        hald_cmd = [
            str(self.hald_bin),
            "--mock-hw",
            "--socket",
            self.hald_sock,
            "--db",
            str(db_path),
            "--materials",
            str(db_path.parent),
            "--acts",
            str(_HAL_DIR / "loona_core" / "data" / "acts"),
            "--log-dir",
            str(tdp / "logs"),
        ]
        self.hald_proc = subprocess.Popen(hald_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _wait_sock(self.hald_sock, 6.0)

        self.perc_proc = subprocess.Popen(
            [
                str(self.perc_bin),
                "--mock-perception",
                "--hald-socket",
                self.hald_sock,
                "--ctl-socket",
                self.perc_sock,
                "--shm-vivid",
                self.vivid_shm,
                "--log-dir",
                str(tdp / "logs"),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        _wait_sock(self.perc_sock, 6.0)

        self.intentd = LoonaIntentDaemon(
            hald_socket=self.hald_sock,
            perc_socket=self.perc_sock,
            ctl_socket=self.intent_sock,
            state_dir=str(tdp / "state"),
            log_dir=str(tdp / "logs"),
            mock_providers=True,
            proactive_cfg=ProactiveConfig(enabled=False),
        )
        self.intentd.start()
        _wait_sock(self.intent_sock, 5.0)

        self.webapp = LoonaWebApp(
            host="127.0.0.1",
            port=self.port,
            hald_socket=self.hald_sock,
            perc_socket=self.perc_sock,
            intent_socket=self.intent_sock,
            log_dir=tdp / "logs",
            mock_providers=True,
        )
        self.webapp._h264_sock_path = self.h264_sock
        self.webapp.start()

    def tearDown(self) -> None:
        self.webapp.stop()
        self.intentd.stop()
        for p in (self.perc_proc, self.hald_proc):
            try:
                p.terminate()
                p.wait(timeout=3.0)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        for sp in (self.hald_sock, self.hald_sock + ".lock", self.perc_sock, self.intent_sock, self.h264_sock, self.vivid_shm):
            try:
                os.unlink(sp)
            except OSError:
                pass
        self.td.cleanup()

    def test_h264_fmp4_and_raw_endpoints_and_csrf_guard(self) -> None:
        # Cross-site fetch must be refused with 403
        st403, _ = _http_json(
            self.port, "GET", "/api/camera/stream.mp4", headers={"Sec-Fetch-Site": "cross-site"}
        )
        self.assertEqual(st403, 403)

        # Stream live fMP4 chunks from perceptiond --mock-perception -> webapp
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6.0)
        conn.request("GET", "/api/camera/stream.mp4?res=800x600&fps=20")
        resp = conn.getresponse()
        self.assertEqual(resp.status, 200)
        self.assertIn("video/mp4", resp.getheader("Content-Type") or "")
        self.assertEqual(resp.getheader("X-Loona-Codec"), "avc1.42c01f")
        buf = bytearray()
        dl = time.monotonic() + 4.0
        while len(buf) < 2500 and time.monotonic() < dl:
            chunk = resp.read(2048)
            if not chunk:
                break
            buf.extend(chunk)
        conn.close()
        self.assertIn(b"ftyp", buf)
        self.assertIn(b"moov", buf)
        self.assertIn(b"moof", buf)
        self.assertIn(b"mdat", buf)

        # Raw Annex-B H.264 stream also works
        conn2 = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6.0)
        conn2.request("GET", "/api/camera/stream.h264?res=800x600&fps=20")
        resp2 = conn2.getresponse()
        self.assertEqual(resp2.status, 200)
        raw_h264 = resp2.read(2048)
        conn2.close()
        self.assertIn(b"\x00\x00\x00\x01\x67", raw_h264)

    def test_offline_vacation_mode_and_oom_unload(self) -> None:
        # Preload mock Supertonic TTS, then trigger OOM unload endpoint
        st_pre, _ = _http_json(self.port, "POST", "/api/tts/preload", {})
        self.assertEqual(st_pre, 200)
        st_ul, ul = _http_json(self.port, "POST", "/api/system/unload_models", {"force": True})
        self.assertEqual(st_ul, 200)
        self.assertTrue(ul["ok"])
        self.assertIn("supertonic", ul["unloaded"])

        # Enable 100% Offline / Vacation Mode
        st, d = _http_json(self.port, "POST", "/api/offline", {"enabled": True})
        self.assertEqual(st, 200)
        self.assertTrue(d["offline_mode"])

        # Cloud-only endpoints must fail immediately with offline_mode_active (zero timeouts!)
        st_lv, d_lv = _http_json(self.port, "POST", "/api/live/start", {})
        self.assertEqual(st_lv, 400)
        self.assertEqual(d_lv.get("err"), "offline_mode_active")

        st_rd, d_rd = _http_json(self.port, "POST", "/api/radio/play", {"station": "Radio ZU"})
        self.assertFalse(d_rd.get("ok"))
        self.assertEqual(d_rd.get("err"), "offline_mode_active")

        st_ws, d_ws = _http_json(self.port, "POST", "/api/web/search", {"query": "test"})
        self.assertEqual(st_ws, 400)
        self.assertEqual(d_ws.get("reason"), "offline_mode_active")

        # Chat returns friendly instant local offline response instead of calling cloud LLM
        st_ch, d_ch = _http_json(self.port, "POST", "/api/chat", {"text": "Spune-mi despre Saturn", "speak": False})
        self.assertEqual(st_ch, 200)
        self.assertIn("Offline", d_ch.get("reply", ""))

        # Voice toggle turns Offline Mode back OFF cleanly
        st_v, d_v = _http_json(self.port, "POST", "/api/chat", {"text": "Dezactivează modul offline", "speak": False})
        self.assertEqual(st_v, 200)
        self.assertEqual(d_v.get("action_kind"), "local_offline_mode")
        self.assertFalse(d_v.get("offline_mode"))

    def test_wifi_api_and_captive_portal_redirect(self) -> None:
        st, d = _http_json(self.port, "POST", "/api/wifi/save", {"ssid": "HomeFiber", "password": "password123"})
        self.assertEqual(st, 200)
        self.assertTrue(d["ok"])
        st, d = _http_json(self.port, "POST", "/api/wifi/save", {"ssid": "VacationHouse", "password": "vacation123"})
        self.assertEqual(st, 200)
        self.assertEqual([p["ssid"] for p in d["profiles"]], ["VacationHouse", "HomeFiber"])

        # Switch to AP mode -> captive portal probe /generate_204 returns 302 -> /#wifi!
        st_ap, d_ap = _http_json(self.port, "POST", "/api/wifi/ap", {"active": True})
        self.assertEqual(st_ap, 200)
        self.assertEqual(d_ap.get("mode"), "ap")

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=3.0)
        conn.request("GET", "/generate_204", headers={"Host": "connectivitycheck.gstatic.com"})
        r = conn.getresponse()
        r.read()
        conn.close()
        self.assertEqual(r.status, 302)
        self.assertIn("/#wifi", r.getheader("Location") or "")

        # Connect back to HomeFiber & delete VacationHouse
        st_c, d_c = _http_json(self.port, "POST", "/api/wifi/connect", {"ssid": "HomeFiber"})
        self.assertEqual(st_c, 200)
        self.assertEqual(d_c["status"]["mode"], "sta")
        st_del, d_del = _http_json(self.port, "POST", "/api/wifi/delete", {"ssid": "VacationHouse"})
        self.assertEqual(st_del, 200)
        self.assertEqual([p["ssid"] for p in d_del["profiles"]], ["HomeFiber"])

    def test_choreography_crud_execution_and_voice_trigger(self) -> None:
        st, d = _http_json(self.port, "GET", "/api/macros")
        self.assertEqual(st, 200)
        self.assertGreaterEqual(len(d["macros"]), 3)
        self.assertEqual({"limits", "speeds", "busy", "examples", "tricks", "max_steps"} - set(d), set())

        # The film of a trick, whole and in the pieces a player asks for; nothing but the listed films
        clip = next(c for t in d["tricks"] for c in t["clips"] if c.startswith("LX_"))
        sizes = {}
        for ask in (None, "bytes=0-99", "bytes=100-", "bytes=-50", "bytes=999999999-"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10.0)
            conn.request("GET", f"/api/tricks/{clip}.mp4", headers={"Range": ask} if ask else {})
            r = conn.getresponse()
            sizes[ask] = (r.status, len(r.read()))
            conn.close()
        whole = sizes[None][1]
        self.assertEqual(sizes, {None: (200, whole), "bytes=0-99": (206, 100), "bytes=100-": (206, whole - 100),
                                 "bytes=-50": (206, 50), "bytes=999999999-": (416, 0)})
        for name in ("nope", "..%2Facts.tsv", f"{clip}%2F..%2F{clip}"):
            self.assertEqual(_http_json(self.port, "GET", f"/api/tricks/{name}.mp4")[0], 404)

        # Written from a description: comes back checked, is not saved; a bad answer is explained
        idea = {"idea": "Se învârte", "name": "Vârtej", "steps": [{"type": "turn", "degrees": 5000}]}
        self.intentd._complete_chat_with_fallback = lambda req: {"choices": [{"message": {"content": json.dumps(idea)}}]}
        st_c, d_c = _http_json(self.port, "POST", "/api/macros/compose", {"prompt": "să se învârtă", "lang": "ro"})
        self.assertEqual((st_c, d_c["macro"]["steps"][0]["degrees"], len(d_c["notes"])), (200, 720, 1))
        self.assertEqual(_http_json(self.port, "POST", "/api/macros/compose", {"prompt": ""})[0], 400)
        self.intentd._complete_chat_with_fallback = lambda req: {"choices": [{"message": {"content": "nu pot"}}]}
        st_c, d_c = _http_json(self.port, "POST", "/api/macros/compose", {"prompt": "să se învârtă"})
        self.assertEqual((st_c, d_c["reason"]), (503, "ai_bad_answer"))
        self.assertEqual(len(_http_json(self.port, "GET", "/api/macros")[1]["macros"]), len(d["macros"]))

        # Create custom macro
        custom = {
            "name": "Test Show",
            "icon": "🌟",
            "voice_trigger": "show special",
            "steps": [
                {"type": "leds", "left": 90, "right": 90, "duration_ms": 60},
                {"type": "move", "wheel_l": 180, "wheel_r": -180, "duration_ms": 120},
                {"type": "wait", "duration_ms": 60},
            ],
        }
        st_s, d_s = _http_json(self.port, "POST", "/api/macros/save", custom)
        self.assertEqual(st_s, 200)
        mid = d_s["macro"]["id"]

        # Trigger via voice phrase
        st_v, d_v = _http_json(self.port, "POST", "/api/chat", {"text": "Show special!", "speak": False})
        self.assertEqual(st_v, 200)
        self.assertEqual(d_v.get("action_kind"), "local_macro")
        self.assertEqual(d_v["macro"]["id"], mid)

        # Wait briefly and also test explicit run + stop
        time.sleep(0.35)
        st_r, _ = _http_json(self.port, "POST", "/api/macros/run", {"macro_id": mid})
        self.assertEqual(st_r, 200)
        self.assertTrue(_http_json(self.port, "GET", "/api/macros/status")[1]["runner"]["running"])
        st_stop, d_stop = _http_json(self.port, "POST", "/api/macros/stop", {})
        self.assertEqual(st_stop, 200)
        self.assertFalse(d_stop["runner"]["running"])

        # Delete custom macro
        st_del, _ = _http_json(self.port, "POST", "/api/macros/delete", {"macro_id": mid})
        self.assertEqual(st_del, 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
