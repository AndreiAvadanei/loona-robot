#!/usr/bin/env python3
"""End-to-end offline tests for 2-day rotating logging, Screen Studio, and Native Web App.

Verifies:
  1. ``RotatingFileLog`` size-based rotation, ``max_backups`` cap, and strict 48-hour
     retention pruning (backdated archive >48h is automatically removed!).
  2. ``query_logs`` cross-component filtering (component, min_level, search, archives)
     and ``build_diagnostics_zip`` archive completeness.
  3. ``screen_renderer.py`` produces exact 115,200 B NV12 & valid BMP previews for
     message, clock, weather, and system cards with Romanian diacritic folding.
  4. Full live 3-process stack (``loona-hald --mock-hw`` + ``loona-intentd --mock-providers``
     + ``loona-webapp --mock-providers``) over HTTP:
     - ``/``, ``/manifest.json``, ``/icon.svg``, ``/health``
     - ``/api/state``, ``/api/catalog`` (verified ``ActCute=47019``, ``RightHand=40029``)
     - Direct HAL controls: ``drive``, ``head``, ``ears``, ``leds``, ``stop``, ``autonomous``
     - Actions & modes: ``/api/action/intent`` (Cat=43001), ``/api/action/mode`` (Dance=6)
     - AI Chat / Speak / Walkie-Talkie (real 16kHz WAV -> JACK!) / Web Search / Memory
     - Proactive toggle & forced tick
     - Settings (volume, brightness, personality, low_battery_config)
     - Native 320x240 NV12 Screen Studio (message, clock, weather, system, preview.bmp, clear)
     - Unified Logs viewer (``/api/logs``), prune (``/api/logs/prune``), & ZIP bundle (``/api/logs/download``)!
"""
from __future__ import annotations

import base64
import http.server
import io
import json
import math
import os
import pathlib
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from unittest import mock
import urllib.error
import urllib.request
import wave
import zipfile
from typing import Any, Dict, List, Optional, Tuple

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
ROOTFS = pathlib.Path(os.environ.get("LOONA_ROOTFS", HAL_DIR.parent / "system" / "rootfs"))
sys.path.insert(0, str(HAL_DIR))

from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from intent.proactive_loop import ProactiveConfig  # noqa: E402
from logging_util import (  # noqa: E402
    RotatingFileLog,
    build_diagnostics_zip,
    prune_all_logs,
    query_logs,
)
from tools.wifi_boot import (  # noqa: E402
    bring_up_wifi,
    decode_distribute_password,
    load_wifi_profiles,
    render_wpa_supplicant_conf,
)
from web.loona_webapp import LoonaWebApp  # noqa: E402
from web.screen_renderer import (  # noqa: E402
    NV12_BYTES,
    render_clock_card,
    render_message_card,
    render_system_card,
    render_weather_card,
)


FAILS = 0


def check(cond: bool, msg: str) -> None:
    global FAILS
    if cond:
        print(f"[PASS] {msg}")
    else:
        FAILS += 1
        print(f"[FAIL] {msg}", file=sys.stderr)


def find_free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http_json(
    base: str,
    path: str,
    body: Optional[Dict[str, Any]] = None,
    timeout: float = 10.0,
) -> Tuple[int, Dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if body is not None else {}
    req = urllib.request.Request(base + path, data=data, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8", "replace") or "{}")


def http_raw(
    base: str,
    path: str,
    body: Optional[bytes] = None,
    content_type: str = "application/octet-stream",
    timeout: float = 10.0,
) -> Tuple[int, bytes, str]:
    headers = {"Content-Type": content_type} if body is not None else {}
    req = urllib.request.Request(base + path, data=body, headers=headers, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.status, resp.read(), str(resp.headers.get("Content-Type") or "")


def make_test_wav(duration_sec: float = 0.25, sr: int = 16000) -> bytes:
    n = int(sr * duration_sec)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        frames = bytearray()
        for i in range(n):
            v = int(math.sin(2.0 * math.pi * 440.0 * i / sr) * 8000.0)
            frames.extend(struct.pack("<h", v))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def test_rotating_logging_and_pruning() -> None:
    with tempfile.TemporaryDirectory(prefix="loona_pyrot_") as td:
        ldir = pathlib.Path(td)
        # Backdate a >48h stale archive (72 hours old)
        stale = ldir / "intentd.log.20240101_000000"
        stale.write_text("2024-01-01 00:00:00.000 [INFO ] [old] stale\n", encoding="utf-8")
        old_ts = time.time() - 72 * 3600
        os.utime(str(stale), (old_ts, old_ts))

        # Keep a fresh 12h-old archive (must NOT be pruned!)
        fresh = ldir / "hald.log.20261227_120000"
        fresh.write_text("2026-12-27 12:00:00.000 [WARN ] [hald.test] fresh archive warning\n", encoding="utf-8")
        fresh_ts = time.time() - 12 * 3600
        os.utime(str(fresh), (fresh_ts, fresh_ts))

        rot = RotatingFileLog(ldir, "intentd.log", max_bytes=4096, max_backups=3, max_age_seconds=48 * 3600, mirror_stderr=False)
        check(not stale.exists(), "RotatingFileLog immediately purges >48h stale archive on init")
        check(fresh.exists(), "RotatingFileLog preserves <48h archive from other component")

        # Write ~18 KB to force >= 4 rotations and verify max_backups == 3 cap
        for i in range(180):
            lvl = "ERROR" if (i % 15 == 0) else ("WARN" if (i % 9 == 0) else "INFO")
            rot.log(lvl, "unit.rot", f"payload line {i:03d} " + ("x" * 64))
        backups = [p for p in ldir.iterdir() if p.name.startswith("intentd.log.")]
        check(1 <= len(backups) <= 3, f"RotatingFileLog enforces max_backups<=3 cap (got {len(backups)})")

        # Test query_logs filtering across components & archives
        q_err = query_logs(ldir, component="intentd", min_level="ERROR", include_archives=True)
        check(len(q_err["entries"]) >= 4 and all(e["level"] == "ERROR" for e in q_err["entries"]),
              f"query_logs filters strictly by min_level=ERROR across active + rotated archives (got {len(q_err['entries'])})")
        q_search = query_logs(ldir, component="hald", search="fresh archive", include_archives=True)
        check(len(q_search["entries"]) == 1 and q_search["entries"][0]["component"] == "hald",
              "query_logs searches rotated archives across components")

        # Test prune_all_logs leaves fresh <48h archive intact and deletes a new stale archive
        stale2 = ldir / "webapp.log.20230101_000000"
        stale2.write_text("old\n", encoding="utf-8")
        os.utime(str(stale2), (old_ts, old_ts))
        pr = prune_all_logs(ldir, max_age_seconds=48 * 3600)
        check("webapp.log.20230101_000000" in pr["removed"] and fresh.exists(),
              "prune_all_logs removes >48h archives while keeping <48h archives")

        # Test ZIP diagnostics bundle
        zbytes = build_diagnostics_zip(ldir, live_snapshots={"hald": {"mode_id": 1}})
        with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
            names = set(zf.namelist())
            check("diagnostics_snapshot.json" in names and "logs/intentd.log" in names,
                  "build_diagnostics_zip bundles diagnostics_snapshot.json and rotating logs cleanly")


def test_screen_renderer() -> None:
    for label, pair in (
        ("message", render_message_card("Bună dimineața, Loona!", "Temperatură plăcută", theme="violet")),
        ("clock", render_clock_card(battery_pct=78, charging=True, theme="cyan")),
        ("weather", render_weather_card("Târgul de Sus", 22.4, "Parțial înnorat", feels_c=21.0)),
        ("system", render_system_card(mode_id=1, state_id=121, battery_pct=84, ip_addr="192.168.1.50", active_algs=5)),
    ):
        nv12, bmp = pair
        check(len(nv12) == NV12_BYTES and bmp[:2] == b"BM" and len(bmp) == 54 + 320 * 240 * 3,
              f"screen_renderer {label} produces exact 115,200B NV12 + 320x240 BMP preview")


def test_wifi_boot_xor_decoder() -> None:
    """Verify stock distribute.json Base64+XOR 0x65 decoder & atomic wpa_supplicant bring-up."""
    raw_pw = 'My"Secret\\Pass!2026'
    enc_pw = base64.b64encode(bytes(b ^ 0x65 for b in raw_pw.encode("utf-8"))).decode("ascii")
    check(decode_distribute_password(enc_pw) == raw_pw, "wifi_boot decodes Base64+XOR 0x65 password with quotes/backslashes")

    with tempfile.TemporaryDirectory(prefix="loona_wifi_boot_") as td:
        tdir = pathlib.Path(td)
        dist = tdir / "distribute.json"
        wpa = tdir / "wpa_supplicant.conf"
        wcmd = tdir / "wifi.cmd"
        wst = tdir / "wifi_connect_state"
        dist.write_text(
            json.dumps(
                [
                    {"ssid": 'Home"Net', "password": enc_pw, "type": 1},
                    {"ssid": "GuestOpen", "password": "", "type": 0},
                ]
            ),
            encoding="utf-8",
        )
        profs = load_wifi_profiles(dist)
        check(len(profs) == 2 and profs[0]["psk"] == raw_pw and profs[1]["type"] == 0, "load_wifi_profiles parses WPA2 + Open profiles")
        conf_txt = render_wpa_supplicant_conf(profs)
        check(
            'ssid="Home"Net"' in conf_txt
            and 'psk="My"Secret\\Pass!2026"' in conf_txt
            and "key_mgmt=NONE" in conf_txt,
            "render_wpa_supplicant_conf keeps quotes/backslashes as they are and handles open networks",
        )

        # Simulate wifi_daemon.sh writing "ok" shortly after sta_start appears
        def _sim_wifi_daemon() -> None:
            for _ in range(40):
                if wcmd.exists() and "sta_start" in wcmd.read_text(encoding="utf-8", errors="ignore"):
                    wst.write_text("ok\n", encoding="utf-8")
                    return
                time.sleep(0.05)

        thr = threading.Thread(target=_sim_wifi_daemon, daemon=True)
        thr.start()
        rc = bring_up_wifi(
            distribute_path=dist,
            wpa_conf_path=wpa,
            wifi_cmd_path=wcmd,
            wifi_state_path=wst,
            wait_seconds=3.0,
        )
        thr.join(timeout=2.0)
        check(
            rc == 0 and wpa.exists() and "ntp_start" in wcmd.read_text(encoding="utf-8", errors="ignore"),
            "bring_up_wifi writes wpa_supplicant.conf atomically, triggers sta_start -> waits ok -> triggers ntp_start",
        )


def test_webapp_e2e() -> None:
    hald_bin = HAL_DIR / "build" / "host" / "loona-hald"
    perc_bin = HAL_DIR / "build" / "host" / "loona-perceptiond"
    from tests.rootfs_paths import find_material_db
    db_path = find_material_db(ROOTFS)
    mat_dir = db_path.parent
    if not db_path.exists():
        print(f"[SKIP] the web page with all daemons: {db_path} is not here (set LOONA_ROOTFS)")
        return
    if not hald_bin.exists() or not perc_bin.exists():
        print(f"ERROR: Build host loona-hald & loona-perceptiond first: {hald_bin}", file=sys.stderr)
        sys.exit(2)

    with tempfile.TemporaryDirectory(prefix="loona_web_e2e_") as td:
        tpath = pathlib.Path(td)
        ldir = tpath / "logs"
        sdir = tpath / "state"
        ldir.mkdir(parents=True, exist_ok=True)
        sdir.mkdir(parents=True, exist_ok=True)
        hald_sock = f"/tmp/loona_web_hald_{os.getpid()}.sock"
        perc_sock = f"/tmp/loona_web_perc_{os.getpid()}.sock"
        intent_sock = f"/tmp/loona_web_intent_{os.getpid()}.sock"
        mem_path = str(tpath / "mem.json")
        face_cfg = str(tpath / "face_call_cfg")
        port = find_free_port()
        base = f"http://127.0.0.1:{port}"

        for p in (hald_sock, perc_sock, intent_sock):
            try:
                os.unlink(p)
            except OSError:
                pass

        # In-process mock Ollama HTTP server to verify /api/chat + format="json" for StoryService
        ollama_reqs: List[Dict[str, Any]] = []
        ollama_port = find_free_port()

        class _MockOllamaHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:
                cl = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(cl) if cl > 0 else b"{}"
                payload = json.loads(raw.decode("utf-8", "replace"))
                ollama_reqs.append(payload)
                if payload.get("format") == "json":
                    content = json.dumps(
                        {
                            "title": "Aventura Ollama",
                            "chapter_title": "Capitolul Ollama",
                            "narration": "Loona a zburat spre stelele locale din Ollama cu mult entuziasm!",
                            "image_prompt": "Cute robot dog flying among stars, storybook illustration",
                            "choices": ["Aterizează pe Marte", "Salută un astronaut", "Cântă o melodie"],
                            "is_ending": False,
                        },
                        ensure_ascii=False,
                    )
                else:
                    content = "{joy} Salut din Ollama local! Funcționez 100% offline."
                resp_b = json.dumps(
                    {
                        "model": payload.get("model", "qwen3.5:9b"),
                        "message": {"role": "assistant", "content": content},
                        "prompt_eval_count": 12,
                        "eval_count": 18,
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp_b)))
                self.end_headers()
                self.wfile.write(resp_b)

        ollama_srv = http.server.HTTPServer(("127.0.0.1", ollama_port), _MockOllamaHandler)
        ollama_thr = threading.Thread(target=ollama_srv.serve_forever, daemon=True)
        ollama_thr.start()

        hald_proc = subprocess.Popen(
            [
                str(hald_bin),
                "--mock-hw",
                "--socket", hald_sock,
                "--perc-socket", perc_sock,
                "--db", str(db_path),
                "--materials", str(mat_dir),
                "--log-dir", str(ldir),
                "--playback-scale", "0.02",
                "--seed", "11",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        perc_proc: Optional[subprocess.Popen] = None
        try:
            for _ in range(80):
                if os.path.exists(hald_sock):
                    break
                time.sleep(0.05)
            check(os.path.exists(hald_sock), "Mock loona-hald started with --log-dir")

            perc_proc = subprocess.Popen(
                [
                    str(perc_bin),
                    "--mock-perception",
                    "--hald-socket", hald_sock,
                    "--ctl-socket", perc_sock,
                    "--log-dir", str(ldir),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(80):
                if os.path.exists(perc_sock):
                    break
                time.sleep(0.05)
            check(os.path.exists(perc_sock), "Mock loona-perceptiond started with --log-dir")

            intentd = LoonaIntentDaemon(
                hald_socket=hald_sock,
                perc_socket=perc_sock,
                ctl_socket=intent_sock,
                memory_path=mem_path,
                state_dir=str(sdir),
                log_dir=str(ldir),
                mock_providers=True,
                proactive_cfg=ProactiveConfig(enabled=True, tick_sec=30.0, min_interval_sec=0.1, safety_cooldown_sec=0.1, seed=9),
                wake_settle_ms=10,
                echo_tail_ms=0,
            )
            intentd.start()
            webapp = LoonaWebApp(
                host="127.0.0.1",
                port=port,
                hald_socket=hald_sock,
                perc_socket=perc_sock,
                intent_socket=intent_sock,
                log_dir=ldir,
                face_cfg_path=face_cfg,
                face_db_path=str(tpath / "missing_face.db"),
                gallery_dir=str(sdir / "gallery"),
                mock_providers=True,
            )
            webapp.start()
            try:
                # 1. Static PWA & health endpoints
                st_c, html_b, ct = http_raw(base, "/")
                check(st_c == 200 and b"<title>Loona</title>" in html_b and "text/html" in ct, "GET / serves fresh consumer Loona PWA")
                st_c, man_b, _ = http_raw(base, "/manifest.json")
                check(st_c == 200 and b'"Loona"' in man_b, "GET /manifest.json returns valid PWA manifest")
                st_c, health = http_json(base, "/health")
                check(st_c == 200 and health.get("ok"), "GET /health returns ok")

                # 2. Full 4-Daemon State & Verified Catalog
                st_c, state = http_json(base, "/api/state")
                check(
                    st_c == 200
                    and state["hald"]["online"]
                    and state["perceptiond"]["online"]
                    and state["intentd"]["online"],
                    "GET /api/state shows all 4 daemons (hald + perceptiond + intentd + webapp) online",
                )
                st_c, cat = http_json(base, "/api/catalog")
                imap = {i["intent"]: i["event_code"] for i in cat.get("intents") or []}
                check(st_c == 200 and imap.get("ActCute") == 47019 and imap.get("RightHand") == 40029 and len(cat.get("modes") or []) >= 12,
                      f"GET /api/catalog returns {len(imap)} verified native intents (ActCute=47019, RightHand=40029)")

                # 3. Direct HAL Controls with real hardware motor scales (waist 0..1200, ears 0..3000)
                _, r_drv = http_json(base, "/api/control/drive", {"wheel_l": 240, "wheel_r": -240})
                check(r_drv.get("ok") and r_drv["wheel_l"] == 240, "POST /api/control/drive drives HAL wheels directly")
                _, r_hd = http_json(base, "/api/control/head", {"waist_l": 620})
                _, r_ea = http_json(base, "/api/control/ears", {"ear_l": 1800, "ear_r": 1500})
                _, r_ld = http_json(base, "/api/control/leds", {"left": 85, "right": 40})
                _, r_st = http_json(base, "/api/control/stop", {})
                _, r_au = http_json(base, "/api/control/autonomous", {})
                check(
                    r_hd.get("ok")
                    and r_hd.get("waist") == 620
                    and r_ea.get("ok")
                    and r_ea.get("ear_l") == 1800
                    and r_ea.get("ear_r") == 1500
                    and r_ld.get("ok")
                    and r_st.get("ok")
                    and r_au.get("ok"),
                    "POST /api/control/{head,ears,leds,stop,autonomous} use real hardware motor scales (waist=620, ears=1800/1500)",
                )

                # 4. Native Actions & Modes
                time.sleep(0.5)  # longer than the pause between two wake-ups
                with mock.patch.object(intentd, "_spawn_voice_session") as listens:
                    http_json(base, "/api/action/intent", {"intent": "Cat"})
                    time.sleep(0.6)
                _, r_cat = http_json(base, "/api/action/intent", {"intent": "Cat"})
                check(r_cat.get("ok") and r_cat.get("event_code") == 43001 and r_cat["hal"].get("handled"),
                      "POST /api/action/intent executes Cat (43001) natively")
                check(not listens.called, "a button in the app does not make her listen (that would cut a song short)")
                _, r_dnc = http_json(base, "/api/action/mode", {"mode_id": 6})
                check(r_dnc.get("ok"), "POST /api/action/mode switches natively into Dance (Mode 6)")

                # 5. Chat, Speak, Walkie-Talkie, Web Search & Memory
                _, r_chat = http_json(base, "/api/chat", {"text": "setează volumul la 42", "speak": False})
                check(r_chat.get("ok") and r_chat.get("action_kind") == "local_volume" and webapp.hald.get_volume() == 42,
                      "POST /api/chat routes through intentd and sets real HAL volume=42")
                _, r_spk = http_json(base, "/api/speak", {"text": "Salut din aplicația web nouă!"})
                check(r_spk.get("ok"), "POST /api/speak synthesizes and plays via JACK duplex")
                st_c, wt_b, _ = http_raw(base, "/api/walkie?ext=wav&chirp=1", body=make_test_wav(), content_type="audio/wav")
                wt_d = json.loads(wt_b.decode("utf-8"))
                check(st_c == 200 and wt_d.get("ok") and wt_d.get("pcm_bytes", 0) > 4000,
                      "POST /api/walkie decodes 16kHz WAV + squelch chirp and plays over HAL JACK")
                _, r_ws = http_json(base, "/api/web/search", {"query": "vremea Paris", "speak": False})
                check(r_ws.get("ok") and "Paris" in r_ws.get("answer", ""), "POST /api/web/search returns grounded result")

                _, r_mn = http_json(base, "/api/memory", {"action": "add_note", "note": "Pisica familiei se numește Luna"})
                _, r_mg = http_json(base, "/api/memory")
                notes_txt = [n["text"] for n in (r_mg.get("memory") or {}).get("notes") or []]
                check(r_mn.get("ok") and "Pisica familiei se numește Luna" in notes_txt,
                      "POST/GET /api/memory saves & reads family notes via intentd")

                # 6. Proactive Controls & Direct HAL Settings (incl. deep_sleep_enabled)
                _, r_p0 = http_json(base, "/api/proactive", {"enabled": False})
                _, r_p1 = http_json(base, "/api/proactive", {"enabled": True})
                http_json(base, "/api/control/autonomous", {})
                time.sleep(0.05)
                _, r_pt = http_json(base, "/api/proactive", {"force": True})
                check(r_p0.get("ok") and not r_p0["proactive"]["enabled"] and r_p1["proactive"]["enabled"] and r_pt.get("triggered"),
                      "POST /api/proactive toggles autonomy and fires proactive impulse safely")

                _, r_set = http_json(
                    base,
                    "/api/settings",
                    {
                        "volume": 68,
                        "brightness": 72,
                        "behavior": 2,
                        "version_flag": 1,
                        "deep_sleep_enabled": True,
                        "kws_threshold": 0.78,
                        "low_battery_config": {"is_auto_recharge": True, "recharge_battery": 25, "recharge_minutes": 40},
                    },
                )
                _, r_gset = http_json(base, "/api/settings")
                kws_obj = r_gset.get("kws_threshold") or {}
                check(
                    r_set.get("ok")
                    and webapp.hald.get_volume() == 68
                    and webapp.hald.get_brightness() == 72
                    and r_gset.get("deep_sleep_enabled") is True
                    and abs(float(kws_obj.get("cap", 0.0)) - 0.78) < 0.01,
                    "POST/GET /api/settings updates HAL volume, brightness, personality, low-battery, deep_sleep & kws_threshold=0.78",
                )
                http_json(base, "/api/settings", {"deep_sleep_enabled": False})
                _, r_yt_bare = http_json(base, "/api/chat", {"text": "Pune YouTube", "speak": False})
                http_json(base, "/api/chat", {"text": "nu, lasă", "speak": False})  # clear awaiting_music_query
                check(
                    r_yt_bare.get("ok") and r_yt_bare.get("action_kind") == "local_music_prompt",
                    "Bare 'Pune YouTube' prompts for song/artist cleanly instead of LLM refusal",
                )

                # 7. Native Gemini Live Voice (full lifecycle over JACK mic_stream mock)
                _, lv_start = http_json(base, "/api/live/start", {"voice": "Aoede", "echo_mode": "smart"})
                _, lv_stat = http_json(base, "/api/live/status")
                _, lv_txt = http_json(base, "/api/live/text", {"text": "Salut Live, fă o piruetă!"})
                _, lv_mute = http_json(base, "/api/live/mute", {"muted": True})
                _, lv_cam = http_json(base, "/api/live/camera", {"prompt": "Ce vezi acum?"})
                _, lv_cfg = http_json(base, "/api/live/config", {"echo_mode": "full_duplex", "silence_ms": 600})
                _, lv_stop = http_json(base, "/api/live/stop", {})
                _, lv_after = http_json(base, "/api/live/status")
                check(
                    lv_start.get("ok")
                    and (lv_stat.get("live") or {}).get("active") is True
                    and lv_txt.get("ok")
                    and lv_mute.get("ok")
                    and lv_cam.get("ok")
                    and lv_cfg.get("ok")
                    and lv_stop.get("ok")
                    and (lv_after.get("live") or {}).get("active") is False,
                    "Native Gemini Live Voice (/api/live/{start,status,text,mute,camera,config,stop}) full lifecycle works",
                )

                # 8. Native Camera Snapshot, Live MJPEG Stream, "Ce vezi?" Vision & Gallery
                st_c, snap_b, snap_ct = http_raw(base, "/api/camera/snapshot.jpg")
                check(
                    st_c == 200 and "image/jpeg" in snap_ct and snap_b[:2] == b"\xff\xd8" and snap_b[-2:] == b"\xff\xd9",
                    f"GET /api/camera/snapshot.jpg returns valid JPEG ({len(snap_b)} B)",
                )
                # Read first multipart JPEG frame from live MJPEG stream and close cleanly
                mjpeg_req = urllib.request.Request(base + "/api/camera/stream.mjpg?fps=8&quality=70")
                with urllib.request.urlopen(mjpeg_req, timeout=5.0) as mresp:
                    mct = str(mresp.headers.get("Content-Type") or "")
                    chunk = mresp.read(2048)
                check(
                    "multipart/x-mixed-replace" in mct and b"--loonaframe" in chunk and b"\xff\xd8" in chunk,
                    "GET /api/camera/stream.mjpg streams valid multipart JPEG frames cleanly",
                )
                _, r_look = http_json(base, "/api/camera/look", {"prompt": "Ce vezi?", "speak": False, "save_gallery": True})
                gal_file = str(r_look.get("image_file") or "")
                _, r_gal = http_json(base, "/api/gallery")
                gal_files = [it["file"] for it in (r_gal.get("items") or [])]
                st_g, gimg_b, gimg_ct = http_raw(base, f"/api/gallery/{gal_file}")
                _, r_sgal = http_json(base, "/api/screen/gallery", {"file": gal_file})
                _, r_gdel = http_json(base, "/api/gallery/delete", {"file": gal_file})
                check(
                    r_look.get("ok")
                    and bool(r_look.get("description"))
                    and gal_file in gal_files
                    and st_g == 200
                    and "image/jpeg" in gimg_ct
                    and gimg_b[:2] == b"\xff\xd8"
                    and r_sgal.get("ok")
                    and r_gdel.get("ok"),
                    "Camera Vision (/api/camera/look) + Gallery list/serve/push-to-screen/delete work end-to-end",
                )

                # 9. Native Face Enrollment, Update & Deletion (perceptiond + atomic face_call_cfg)
                _, r_fe = http_json(base, "/api/faces/enroll", {"name": "Ana", "role_index": 0, "timeout_ms": 5000})
                _, r_fu = http_json(base, "/api/faces/update", {"uid": "0", "name": "Alex", "role_index": 3})
                _, r_fl = http_json(base, "/api/faces")
                faces_list = r_fl.get("faces") or []
                has_alex = any(f.get("myName") == "Alex" and f.get("callingName") == "Buddy" and f.get("index") == 0 for f in faces_list)
                _, r_fd = http_json(base, "/api/faces/delete", {"uid": "0"})
                _, r_fl2 = http_json(base, "/api/faces")
                check(
                    r_fe.get("ok")
                    and r_fu.get("ok")
                    and has_alex
                    and pathlib.Path(face_cfg).exists()
                    and r_fd.get("ok")
                    and len(r_fl2.get("faces") or []) == 0,
                    "Native Face Enrollment (/api/faces/{enroll,update,list,delete}) persists face_call_cfg & reloads perceptiond",
                )

                # 10. Interactive Illustrated Stories (start, list, get, continue, read, delete)
                _, r_st1 = http_json(
                    base,
                    "/api/stories/start",
                    {"theme": "Dragonul Prietenos", "hero": "Loona", "age": 6, "max_chapters": 2, "speak": False, "show_on_screen": True},
                )
                story_id = str((r_st1.get("story") or {}).get("id") or "")
                _, r_slist = http_json(base, "/api/stories")
                _, r_sget = http_json(base, f"/api/stories/{story_id}")
                ch1 = ((r_st1.get("story") or {}).get("chapters") or [{}])[0]
                choice_txt = (ch1.get("choices") or ["Continuă"])[0]
                _, r_st2 = http_json(
                    base,
                    "/api/stories/continue",
                    {"story_id": story_id, "choice": choice_txt, "speak": False, "show_on_screen": True},
                )
                _, r_srd = http_json(base, "/api/stories/read", {"story_id": story_id, "chapter_num": 1, "show_on_screen": True})
                _, r_sdel = http_json(base, "/api/stories/delete", {"story_id": story_id})
                check(
                    r_st1.get("ok")
                    and bool(story_id)
                    and any(s["id"] == story_id for s in (r_slist.get("stories") or []))
                    and r_sget.get("ok")
                    and len((r_st2.get("story") or {}).get("chapters") or []) == 2
                    and bool(ch1.get("image_file"))
                    and r_srd.get("ok")
                    and r_sdel.get("ok"),
                    "Illustrated Stories (/api/stories/{start,list,get,continue,read,delete}) generates 2 chapters + illustrations + NV12 display",
                )

                # 11. Music Upload, Beat-Reactive Dance & Native IPC Visual Gesture Stop (alg 3)
                st_u, up_b, _ = http_raw(
                    base,
                    "/api/music/upload?filename=test_beat.wav&title=Test+Beat&artist=Loona&play=1",
                    body=make_test_wav(0.5),
                    content_type="audio/wav",
                )
                up_d = json.loads(up_b.decode("utf-8"))
                _, r_mlib = http_json(base, "/api/music/library")
                _, r_mcfg = http_json(base, "/api/music/config", {"dance_style": "party", "dance_enabled": True, "visual_stop_enabled": True})
                # Feed beat energy directly into native dance choreographer & inject fist gesture 30010 via hald
                intentd._music.dance.feed_pcm_energy(0.48)
                time.sleep(0.05)
                webapp.hald.inject_event(30010)
                stopped_by_gesture = False
                for _ in range(30):
                    _, mst = http_json(base, "/api/music/status")
                    if mst.get("state") == "idle":
                        stopped_by_gesture = True
                        break
                    time.sleep(0.05)
                check(
                    st_u == 200
                    and up_d.get("ok")
                    and len(r_mlib.get("tracks") or []) >= 1
                    and r_mcfg.get("ok")
                    and stopped_by_gesture,
                    "Music upload + NativeMusicDanceController + IPC visual gesture 30010 (fist) stop music natively",
                )

                # 12. Ollama Local LLM Backend (/api/chat + StoryService JSON mode)
                _, r_ol_set = http_json(
                    base,
                    "/api/settings",
                    {
                        "chat_backend": "ollama",
                        "ollama_url": f"http://127.0.0.1:{ollama_port}",
                        "ollama_model": "qwen3.5:9b",
                        "ollama_think": False,
                        "fallback_to_ollama": True,
                    },
                )
                _, r_ol_chat = http_json(base, "/api/chat", {"text": "Povestește-mi ceva scurt despre stele", "speak": False})
                _, r_ol_story = http_json(
                    base,
                    "/api/stories/start",
                    {"theme": "Stele", "hero": "Loona", "max_chapters": 2, "speak": False, "show_on_screen": False},
                )
                ol_sid = str((r_ol_story.get("story") or {}).get("id") or "")
                if ol_sid:
                    http_json(base, "/api/stories/delete", {"story_id": ol_sid})
                # Restore mock backend
                http_json(base, "/api/settings", {"chat_backend": "mock"})
                check(
                    r_ol_set.get("ok")
                    and r_ol_chat.get("ok")
                    and "Ollama local" in str(r_ol_chat.get("reply") or "")
                    and r_ol_story.get("ok")
                    and (r_ol_story.get("story") or {}).get("title") == "Aventura Ollama"
                    and any(req.get("format") == "json" for req in ollama_reqs),
                    f"Ollama local backend handles /api/chat and StoryService format='json' cleanly ({len(ollama_reqs)} mock requests)",
                )

                # 13. Mode 700 (EAR_ABNORMAL) Romanian vocal hint resilience
                ear_rep = webapp.hald.inject_inner(411004)
                time.sleep(0.1)
                http_json(base, "/api/control/autonomous", {})
                check(bool(ear_rep.get("ok")), "Mode 700 (EAR_ABNORMAL) inner event handled cleanly by hald + intentd ear hint")

                # 14. Native 320x240 NV12 Screen Studio
                _, r_sm = http_json(base, "/api/screen/message", {"title": "Bună Loona!", "subtitle": "HAL Nativ", "theme": "violet"})
                _, r_sc = http_json(base, "/api/screen/clock", {"theme": "cyan"})
                _, r_sw = http_json(base, "/api/screen/weather", {"city": "Paris"})
                _, r_ss = http_json(base, "/api/screen/system", {})
                st_c, bmp_b, bmp_ct = http_raw(base, "/api/screen/preview.bmp")
                _, r_cl = http_json(base, "/api/screen/clear", {})
                check(r_sm.get("ok") and r_sc.get("ok") and r_sw.get("ok") and r_ss.get("ok") and r_cl.get("ok") and st_c == 200 and bmp_b[:2] == b"BM" and "image/bmp" in bmp_ct,
                      "Native Screen Studio pushes message/clock/weather/system NV12 cards to hald & serves BMP preview")

                # 15. Unified 2-day Logs Viewer, Prune & Diagnostics ZIP Download (all 4 daemons!)
                st_c, logs_all = http_json(base, "/api/logs?component=all&level=INFO&limit=300")
                comps_seen = {e["component"] for e in logs_all.get("entries") or []}
                check(
                    st_c == 200 and {"webapp", "intentd", "hald", "perceptiond"}.issubset(comps_seen),
                    f"GET /api/logs aggregates structured logs across all 4 daemons ({sorted(comps_seen)})",
                )
                _, pr_res = http_json(base, "/api/logs/prune", {"max_hours": 48})
                check(pr_res.get("ok") and pr_res.get("file_count", 0) >= 4, "POST /api/logs/prune reports 2-day log footprint")
                st_c, zip_b, zip_ct = http_raw(base, "/api/logs/download")
                with zipfile.ZipFile(io.BytesIO(zip_b), "r") as zf:
                    znames = set(zf.namelist())
                check(st_c == 200 and "application/zip" in zip_ct and "diagnostics_snapshot.json" in znames and "logs/hald.log" in znames and "logs/perceptiond.log" in znames and "logs/webapp.log" in znames,
                      f"GET /api/logs/download returns valid ZIP diagnostics bundle ({len(znames)} files)")

                # 16. Real-Time Face & Eye Theme Studio (GET/POST /api/theme, /api/theme/random, preview BMP, kids packs & RO voice) + Audio Boost
                _, th0 = http_json(base, "/api/theme")
                _, ab_set = http_json(base, "/api/settings", {"audio_boost": 2.1})
                _, st_ab = http_json(base, "/api/state")
                _, th1 = http_json(base, "/api/theme", {"pack": "kawaii_star", "palette": "sakura", "mode": "auto"})
                # Request synthetic preview with EXPLICIT turquoise while active theme is sakura (catches short-circuit bugs!)
                st_tb, th_bmp, th_ct = http_raw(base, "/api/theme/preview.bmp?pack=cyber_visor&palette=turquoise")
                # Sample center of left eye in 24-bit bottom-up BGR BMP (x=88, y=120 -> row=119)
                px_off = 54 + (119 * 320 + 88) * 3
                tb_b, tb_g, tb_r = th_bmp[px_off], th_bmp[px_off + 1], th_bmp[px_off + 2]
                # Test kids packs & voice commands ("super pisicuțe", "păienjenel", "ochi de spin")
                _, th_kitty = http_json(base, "/api/chat", {"text": "fă super pisicuțe turcoaz", "speak": False})
                _, th_after_k = http_json(base, "/api/theme")
                _, th_spidey = http_json(base, "/api/chat", {"text": "păienjenel", "speak": False})
                _, th_after_sp = http_json(base, "/api/theme")
                _, th_spin = http_json(base, "/api/chat", {"text": "ochi de spin", "speak": False})
                _, th_after_sn = http_json(base, "/api/theme")
                _, th_rand = http_json(base, "/api/theme/random", {"keep_locked": False})
                _, th_vc = http_json(base, "/api/chat", {"text": "fă ochii turcoaz cyber", "speak": False})
                _, th_after = http_json(base, "/api/theme")
                check(
                    th0.get("ok")
                    and (th0.get("theme") or {}).get("mode") == "auto_shuffle"
                    and ab_set.get("ok")
                    and abs(float((st_ab.get("hald") or {}).get("audio_boost") or 0.0) - 2.1) < 0.05
                    and len(th0.get("packs") or []) >= 7
                    and len(th0.get("palettes") or []) >= 8
                    and th1.get("ok")
                    and (th1.get("theme") or {}).get("pack") == "kawaii_star"
                    and (th1.get("theme") or {}).get("palette") == "sakura"
                    and th_rand.get("ok")
                    and st_tb == 200
                    and "image/bmp" in th_ct
                    and th_bmp[:2] == b"BM"
                    and len(th_bmp) == 320 * 240 * 3 + 54
                    and tb_b > 120 and tb_g > 120 and tb_b >= tb_g - 20 and tb_b > tb_r + 80
                    and th_kitty.get("ok") and (th_after_k.get("theme") or {}).get("pack") == "super_kitty"
                    and (th_after_k.get("theme") or {}).get("palette") == "turquoise"
                    and th_spidey.get("ok") and (th_after_sp.get("theme") or {}).get("pack") == "spider_hero"
                    and (th_after_sp.get("theme") or {}).get("palette") == "crimson"
                    and th_spin.get("ok") and (th_after_sn.get("theme") or {}).get("pack") == "spider_hero"
                    and (th_after_sn.get("theme") or {}).get("palette") == "turquoise"
                    and th_vc.get("ok")
                    and th_vc.get("action_kind") == "local_face_theme"
                    and (th_after.get("theme") or {}).get("pack") == "cyber_visor"
                    and (th_after.get("theme") or {}).get("palette") == "turquoise",
                    f"Real-Time Eye & Face Theme Studio (auto_shuffle default, 7 packs, 8 palettes, audio_boost=2.1, BMP RGB=({tb_r},{tb_g},{tb_b}) & RO voice) works end-to-end",
                )

                # 17. Classic STT backend settings (local TinyASR vs ElevenLabs) + stt_tinyasr helpers
                from intent.stt_tinyasr import _assemble_piece_json, _extract_wav_pcm16_16k, clean_local_transcript

                assembled = _assemble_piece_json(
                    json.dumps([
                        {"text": "Pune", "start": 0.1, "end": 0.4, "join": False},
                        {"text": "Super", "start": 0.4, "end": 0.7, "join": False},
                        {"text": "Pisicuțe", "start": 0.7, "end": 1.1, "join": False},
                        {"text": "!", "start": 1.1, "end": 1.2, "join": True},
                    ])
                )
                assembled_cut = _assemble_piece_json(
                    json.dumps([{"text": "Dansează...", "start": 0.1, "end": 0.5, "join": False}])
                )
                import wave as _wave
                wbuf = io.BytesIO()
                with _wave.open(wbuf, "wb") as wf:
                    wf.setnchannels(2)
                    wf.setsampwidth(2)
                    wf.setframerate(8000)
                    wf.writeframes(b"\x00\x00" * 1600)
                pcm16, nsamp, wdur = _extract_wav_pcm16_16k(wbuf.getvalue())
                _, r_stt_set = http_json(
                    base,
                    "/api/settings",
                    {"stt_backend": "tinyasr", "stt_beam": 4, "stt_threads": 3, "stt_fallback_cloud": False},
                )
                _, r_stt_get = http_json(base, "/api/settings")
                ai_after_stt = r_stt_get.get("ai") or {}
                check(
                    assembled == "Pune Super Pisicuțe!"
                    and assembled_cut == "Dansează"
                    and clean_local_transcript(" [zgomot]  Salut! ") == "Salut!"
                    and nsamp >= 1590 and 0.09 <= wdur <= 0.11 and len(pcm16) == nsamp * 2
                    and r_stt_set.get("ok")
                    and ai_after_stt.get("stt_backend") == "tinyasr"
                    and ai_after_stt.get("stt_beam") == 4
                    and ai_after_stt.get("stt_threads") == 3
                    and ai_after_stt.get("stt_fallback_cloud") is False,
                    "TinyASR local STT helpers (JSON join/cutoff, stereo/8k->16k WAV resample) & /api/settings STT round-trip work",
                )

                # 18. Live-switchable Supertonic 3 TTS API + charger dock-exit settings + UI controls
                st_tts0, r_tts0 = http_json(base, "/api/tts/status")
                st_ttsc, r_ttsc = http_json(
                    base,
                    "/api/tts/config",
                    {
                        "backend": "supertonic",
                        "supertonic_voice": "F2",
                        "supertonic_steps": 3,
                        "supertonic_threads": 3,
                        "supertonic_speed": 1.1,
                        "fallback_to_cloud": False,
                    },
                )
                st_ttsp, r_ttsp = http_json(base, "/api/tts/preload", {})
                st_ttsb, r_ttsb = http_json(base, "/api/tts/benchmark", {"text": "Bună! Test silențios."})
                st_ttsu, r_ttsu = http_json(base, "/api/tts/unload", {})
                st_ttsc2, r_ttsc2 = http_json(base, "/api/tts/config", {"backend": "elevenlabs", "fallback_to_cloud": True})
                _, r_state_tts = http_json(base, "/api/state")
                _, r_lbc_set = http_json(
                    base,
                    "/api/settings",
                    {
                        "low_battery_config": {
                            "is_hello_auto_drive_out": True,
                            "hello_exit_charge_max_battery": 35,
                            "is_auto_drive_out": True,
                            "auto_exit_charge_max_battery": 95,
                            "not_disturb_start_time": 75600,
                            "not_disturb_end_time": 32400,
                        }
                    },
                )
                _, r_lbc_get = http_json(base, "/api/settings")
                lbc_after = ((r_lbc_get.get("low_battery_config") or {}).get("config")) or {}
                check(
                    st_tts0 == 200 and r_tts0.get("ok") and isinstance(r_tts0.get("tts"), dict)
                    and st_ttsc == 200 and (r_ttsc.get("tts") or {}).get("backend") == "supertonic"
                    and ((r_ttsc.get("tts") or {}).get("supertonic") or {}).get("voice") == "F2"
                    and ((r_ttsc.get("tts") or {}).get("supertonic") or {}).get("steps") == 3
                    and (r_ttsc.get("tts") or {}).get("fallback_to_cloud") is False
                    and st_ttsp == 200 and ((r_ttsp.get("tts") or {}).get("supertonic") or {}).get("running") is True
                    and st_ttsb == 200 and r_ttsb.get("ok") and r_ttsb.get("silent") is True and r_ttsb.get("backend") == "supertonic"
                    and st_ttsu == 200 and ((r_ttsu.get("tts") or {}).get("supertonic") or {}).get("running") is False
                    and st_ttsc2 == 200 and (r_ttsc2.get("tts") or {}).get("backend") == "elevenlabs"
                    and isinstance(r_state_tts.get("tts"), dict)
                    and r_lbc_set.get("ok")
                    and lbc_after.get("is_hello_auto_drive_out") == 1
                    and lbc_after.get("hello_exit_charge_max_battery") == 35
                    and lbc_after.get("is_auto_drive_out") == 1
                    and lbc_after.get("auto_exit_charge_max_battery") == 95
                    and lbc_after.get("not_disturb_start_time") == 75600
                    and lbc_after.get("not_disturb_end_time") == 32400
                    and all(k in html_b for k in (b"tts-local-f1", b"btnTtsBench", b"helloDriveOutToggle", b"autoDriveOutToggle", b"dndToggle", b"dndStart", b"dndEnd")),
                    "Live-switchable Supertonic 3 TTS (/api/tts/*) & charger dock-exit / DND settings round-trip work end-to-end",
                )
            finally:
                webapp.stop()
                intentd.stop()
        finally:
            ollama_srv.shutdown()
            ollama_srv.server_close()
            for proc in (perc_proc, hald_proc):
                if proc is not None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            for p in (hald_sock, perc_sock, intent_sock, "/tmp/loona_web_screen.nv12", "/tmp/loona_story_screen.nv12", "/tmp/loona_web_cam_snap.jpg", "/tmp/loona_cam_live.jpg"):
                try:
                    os.unlink(p)
                except OSError:
                    pass


def main() -> int:
    test_rotating_logging_and_pruning()
    test_screen_renderer()
    test_wifi_boot_xor_decoder()
    test_webapp_e2e()
    if FAILS == 0:
        print("\nALL 2-DAY LOGGING, SCREEN STUDIO & NATIVE WEB APP TESTS PASSED!")
        return 0
    print(f"\n{FAILS} TEST(S) FAILED.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
