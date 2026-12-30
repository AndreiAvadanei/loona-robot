#!/usr/bin/env python3
"""End-to-end TLS, contract, BotClient, provider, and shell tests for examples/stock_api_gateway."""
from __future__ import annotations

import base64
import http.client
import json
import pathlib
import socket
import sqlite3
import ssl
import struct
import subprocess
import sys
import tempfile
import unittest
from typing import Any, Dict, Optional, Tuple

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
POC_ROOT = REPO_ROOT / "examples" / "stock_api_gateway"
if str(POC_ROOT) not in sys.path:
    sys.path.insert(0, str(POC_ROOT))

from stock_api_gateway import providers as gw_providers
from stock_api_gateway.botclient import pack_frame, recv_exact
from stock_api_gateway.http_client import encode_multipart
from stock_api_gateway.server import StockAPIGatewayServer, main as cli_main


def _tls_request(
    port: int,
    method: str,
    path: str,
    *,
    sni: str,
    ca_cert: pathlib.Path,
    headers: Optional[Dict[str, str]] = None,
    body: Optional[bytes] = None,
) -> Tuple[int, Dict[str, str], bytes]:
    ctx = ssl.create_default_context(cafile=str(ca_cert))
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED

    raw_sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
    tls_sock = ctx.wrap_socket(raw_sock, server_hostname=sni)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    conn.sock = tls_sock
    req_hdrs = {"Host": sni}
    if headers:
        req_hdrs.update(headers)
    if body is not None:
        req_hdrs.setdefault("Content-Length", str(len(body)))
    try:
        conn.request(method, path, body=body, headers=req_hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_hdrs, data
    finally:
        conn.close()


class TestStockAPIGatewayUnits(unittest.TestCase):
    def test_ssml_extraction(self) -> None:
        ssml = (
            b'<speak version="1.0" xml:lang="en-US">'
            b'<voice name="en-US-AvaNeural"><mstts:express-as style="cheerful">'
            b"Hello   Loona! </mstts:express-as></voice></speak>"
        )
        text, voice = gw_providers.extract_ssml_text(ssml)
        self.assertEqual(text, "Hello Loona!")
        self.assertEqual(voice, "en-US-AvaNeural")

    def test_pcm_resample_24k_to_16k(self) -> None:
        # 2400 samples @ 24kHz (0.1s) -> ~1600 samples @ 16kHz (3200 bytes)
        pcm24 = struct.pack("<2400h", *[(i * 13) % 30000 for i in range(2400)])
        out = gw_providers.resample_pcm16_mono(pcm24, 24000, 16000)
        self.assertEqual(len(out) % 2, 0)
        self.assertAlmostEqual(len(out), 3200, delta=16)

        # Also exercise pure-Python fallback path explicitly
        orig_audioop = gw_providers._audioop
        try:
            gw_providers._audioop = None
            out_py = gw_providers.resample_pcm16_mono(pcm24, 24000, 16000)
            self.assertEqual(len(out_py), 3200)
        finally:
            gw_providers._audioop = orig_audioop

    def test_chat_payload_reasoning_effort_stripping(self) -> None:
        p4 = gw_providers.ChatProvider({"model": "gpt-4o-mini", "system_prompt_prefix": "Be brief."})
        out4 = p4._prepare_payload(
            {"model": "gpt-5-mini", "reasoning_effort": "minimal", "messages": [{"role": "user", "content": "hi"}]},
            stream=True,
        )
        self.assertEqual(out4["model"], "gpt-4o-mini")
        self.assertNotIn("reasoning_effort", out4)
        self.assertEqual(out4["messages"][0]["role"], "system")
        self.assertTrue(out4["stream"])

        p5 = gw_providers.ChatProvider({"model": "gpt-5-mini"})
        out5 = p5._prepare_payload({"reasoning_effort": "minimal", "messages": []}, stream=False)
        self.assertEqual(out5["reasoning_effort"], "minimal")

    def test_optional_sqlite_intent_filters_negatives(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = pathlib.Path(td) / "intent.sqlite3"
            conn = sqlite3.connect(str(db))
            conn.execute("CREATE TABLE intent (text TEXT, intent TEXT, type INTEGER)")
            conn.executemany(
                "INSERT INTO intent VALUES (?, ?, ?)",
                [
                    ("come here", "ComeForward", 1),
                    ("don't come here", "ComeForward", 0),
                    ("let's talk", "GPT", 1),
                ],
            )
            conn.commit()
            conn.close()

            ip = gw_providers.IntentProvider({}, {"intent_sqlite_path": str(db)})
            self.assertEqual(ip.resolve_intent("Come here!")["data"]["intent"], "ComeForward")
            self.assertEqual(ip.resolve_intent("don't come here")["data"]["intent"], "")
            self.assertEqual(ip.resolve_intent("let's talk")["data"]["intent"], "")
            self.assertEqual(ip.resolve_intent("goodbye")["data"]["intent"], "EndGPT")

    def test_robot_shell_scripts_syntax(self) -> None:
        scripts = sorted((POC_ROOT / "robot").glob("*.sh"))
        self.assertGreaterEqual(len(scripts), 4)
        for sh_file in scripts:
            proc = subprocess.run(["bash", "-n", str(sh_file)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(
                proc.returncode,
                0,
                "bash -n failed for %s: %s" % (sh_file, proc.stderr.decode("utf-8", "replace")),
            )

    def test_default_domains_stay_in_sync(self) -> None:
        from stock_api_gateway.server import DEFAULT_DOMAINS

        cfg = json.loads((POC_ROOT / "config.example.json").read_text(encoding="utf-8"))
        self.assertEqual(cfg["tls"]["domains"], DEFAULT_DOMAINS)
        self.assertIn("apiusloona.keyirobot.cn", DEFAULT_DOMAINS)
        installer = (POC_ROOT / "robot" / "install_on_robot.sh").read_text(encoding="utf-8")
        for domain in DEFAULT_DOMAINS:
            self.assertIn('"%s"' % domain, installer)

    def test_openssl_cli_ca_fallback(self) -> None:
        from stock_api_gateway import tls_ca

        orig = tls_ca.HAS_CRYPTOGRAPHY
        try:
            tls_ca.HAS_CRYPTOGRAPHY = False
            with tempfile.TemporaryDirectory() as td:
                tdp = pathlib.Path(td)
                ca_c = tdp / "ca.pem"
                ca_k = tdp / "ca.key"
                srv_c = tdp / "srv.pem"
                srv_k = tdp / "srv.key"
                tls_ca.ensure_root_ca(ca_c, ca_k, validity_days=10)
                tls_ca.sign_server_cert(
                    None,
                    None,
                    domains=["euloona.keyirobot.cn", "factory.loonaai.com"],
                    ips=["127.0.0.1"],
                    cert_path=srv_c,
                    key_path=srv_k,
                    validity_days=10,
                    ca_cert_path=ca_c,
                    ca_key_path=ca_k,
                )
                self.assertTrue(ca_c.exists() and srv_c.exists())
                proc = subprocess.run(
                    ["openssl", "verify", "-CAfile", str(ca_c), str(srv_c)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        finally:
            tls_ca.HAS_CRYPTOGRAPHY = orig


class TestStockAPIGatewayEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self._td.name)
        self.cfg: Dict[str, Any] = {
            "listen_host": "127.0.0.1",
            "state_dir": str(self.base / "state"),
            "ports": {
                "https_443": 0,
                "api_8001": 0,
                "ai_proxy_8500": 0,
                "remote_8701": 0,
                "wakeauth_10088": 0,
                "botclient_5050": 0,
            },
            "tls": {
                "validity_days": 30,
                "extra_ips": ["127.0.0.1"],
                "domains": [
                    "euloona.keyirobot.cn",
                    "loonaotacdn.keyirobot.cn",
                    "factory.loonaai.com",
                    "joyinside.jd.com",
                    "api.weatherapi.com",
                ],
            },
            "robot": {
                "advertised_host": "euloona.keyirobot.cn",
                "freeze_version": "1.5.22.MII",
                "accept_any_botclient_token": False,
                "allow_wakeup_audio_upload": False,
                "allow_snapshot_upload": False,
                "allow_whisper_log_upload": False,
                "allow_joyinside": False,
            },
            "location": {
                "city": "London",
                "region": "London",
                "country": "United Kingdom",
                "country_id": "GB",
                "lat": 51.5074,
                "lng": -0.1278,
                "tz_id": "Europe/London",
            },
            "providers": {
                "chat": {"backend": "mock", "mock_reply": "{happy} Hi from ChatGPT PoC!"},
                "agent_intent": {"backend": "heuristic"},
                "resolve_intent": {"intent_sqlite_path": ""},
                "stt": {"backend": "mock", "mock_text": "hello loona"},
                "tts": {"backend": "mock"},
                "image": {"backend": "mock"},
                "embeddings": {"backend": "mock"},
                "weather": {"backend": "static", "static_temp_c": 21.5, "static_condition": "Sunny"},
            },
            "logging": {"audit_jsonl": True, "save_generated_images": False},
        }
        self.cfg_path = self.base / "config.json"
        self.cfg_path.write_text(json.dumps(self.cfg), encoding="utf-8")

        # Exercise init-ca CLI first
        rc = cli_main(["init-ca", "--config", str(self.cfg_path), "--gateway-ip", "127.0.0.1"])
        self.assertEqual(rc, 0)
        self.ca_cert = self.base / "state" / "certs" / "loona_local_ca.pem"
        self.assertTrue(self.ca_cert.exists())

        self.srv = StockAPIGatewayServer(self.cfg, base_dir=self.base, console_log=False)
        self.srv.start()

    def tearDown(self) -> None:
        self.srv.stop()
        self._td.cleanup()

    def test_tls_rejects_without_private_ca(self) -> None:
        port = self.srv.listeners["api_8001"].bound_port
        ctx = ssl.create_default_context()
        raw = socket.create_connection(("127.0.0.1", port), timeout=5.0)
        try:
            with self.assertRaises(ssl.SSLError):
                ctx.wrap_socket(raw, server_hostname="euloona.keyirobot.cn")
        finally:
            raw.close()

    def test_core_8001_contracts(self) -> None:
        port = self.srv.listeners["api_8001"].bound_port

        st, _, raw = _tls_request(port, "POST", "/ping", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw), "pong")

        st, _, raw = _tls_request(port, "POST", "/loona/login", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        tok = json.loads(raw)["data"]["token"]
        self.assertEqual(len(tok.split(".")), 3)

        st, _, raw = _tls_request(port, "POST", "/v2/key/gpt", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        gpt = json.loads(raw)["data"]
        self.assertEqual(gpt["code"], 1)
        self.assertEqual(gpt["proxyInfo"][0]["proxy"], "https://euloona.keyirobot.cn:8500")

        st, _, raw = _tls_request(port, "POST", "/v2/key/microsoft", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        ms = {item["modelName"]: item["info"] for item in json.loads(raw)["data"]}
        self.assertEqual(ms["asr"]["uri"], "https://euloona.keyirobot.cn:8001/inference/stt")

        st, _, raw = _tls_request(port, "POST", "/aiJoyinside/key", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertFalse(json.loads(raw)["data"]["active"])

        st, _, raw = _tls_request(
            port,
            "POST",
            "/check/loona",
            sni="euloona.keyirobot.cn",
            ca_cert=self.ca_cert,
            body=json.dumps({"robot_version": "1.5.22.MII"}).encode(),
        )
        ota = json.loads(raw)["robot_data"]
        self.assertEqual(ota["robot_version"], "1.5.22.MII")
        self.assertFalse(ota["force"])
        self.assertEqual(ota["list"], [])

        # Privacy upload gates (exact binary-verified JSON value types!)
        st, _, raw = _tls_request(port, "POST", "/switch/hellollona", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertIs(json.loads(raw)["data"]["flag"], False)

        st, _, raw = _tls_request(port, "POST", "/snapshot/need", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertIs(json.loads(raw)["data"], False)

        st, _, raw = _tls_request(port, "POST", "/loonaLog/whisper", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertIs(json.loads(raw)["data"]["whisper"], False)

        st, _, raw = _tls_request(port, "POST", "/upload/check", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertIs(json.loads(raw)["data"]["status"], True)

        st, _, raw = _tls_request(port, "POST", "/tools/ip2region", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertNotEqual(json.loads(raw)["data"]["country_id"], "CN")

        # STT multipart WAV
        ct, mp_body = encode_multipart({}, {"audio": ("speech.wav", b"RIFF\x00\x00\x00\x00WAVE", "audio/wav")})
        st, hdrs, raw = _tls_request(
            port,
            "POST",
            "/inference/stt",
            sni="euloona.keyirobot.cn",
            ca_cert=self.ca_cert,
            headers={"Content-Type": ct},
            body=mp_body,
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("x-audio"), "audio/wav")
        self.assertEqual(json.loads(raw)["combinedPhrases"][0]["text"], "hello loona")

        # AgentIntent routing
        for utt, exp_agent, exp_tool in (
            ("goodbye", "close_agent", "none_tool"),
            ("draw a puppy", "draw_agent", "none_tool"),
            ("what do you see?", "chat_agent", "visual_tool"),
            ("tell me a joke", "chat_agent", "none_tool"),
        ):
            st, _, raw = _tls_request(
                port,
                "POST",
                "/inference/intent",
                sni="euloona.keyirobot.cn",
                ca_cert=self.ca_cert,
                body=json.dumps({"model": "llama31-chat", "messages": [{"role": "user", "content": utt}]}).encode(),
            )
            self.assertEqual(st, 200)
            dec = json.loads(json.loads(raw)["choices"][0]["message"]["content"])
            self.assertEqual(dec["Best_agent"], exp_agent)
            self.assertEqual(dec["Tool_requirement"], exp_tool)

    def test_ai_proxy_8500_contracts(self) -> None:
        port = self.srv.listeners["ai_proxy_8500"].bound_port

        # 1. Chat non-stream
        st, _, raw = _tls_request(
            port,
            "POST",
            "/",
            sni="euloona.keyirobot.cn",
            ca_cert=self.ca_cert,
            headers={"X-target": "https://api.openai.com/v1/chat/completions"},
            body=json.dumps({"model": "gpt-5-mini", "stream": False, "messages": [{"role": "user", "content": "hi"}]}).encode(),
        )
        self.assertEqual(st, 200)
        self.assertIn("ChatGPT PoC", json.loads(raw)["choices"][0]["message"]["content"])

        # 2. Chat SSE stream
        st, hdrs, raw = _tls_request(
            port,
            "POST",
            "/",
            sni="euloona.keyirobot.cn",
            ca_cert=self.ca_cert,
            headers={"X-target": "https://api.openai.com/v1/chat/completions"},
            body=json.dumps({"model": "gpt-5-mini", "stream": True, "messages": [{"role": "user", "content": "hi"}]}).encode(),
        )
        self.assertEqual(st, 200)
        self.assertIn("text/event-stream", hdrs.get("content-type", ""))
        self.assertIn(b"data: [DONE]", raw)
        self.assertIn(b"ChatGPT PoC", raw)

        # 3. Azure TTS SSML -> raw 16kHz PCM
        ssml = b'<speak version="1.0"><voice name="en-US-AvaNeural">Hello world</voice></speak>'
        st, hdrs, raw = _tls_request(
            port,
            "POST",
            "/",
            sni="euloona.keyirobot.cn",
            ca_cert=self.ca_cert,
            headers={
                "X-target": "https://germanywestcentral.tts.speech.microsoft.com/cognitiveservices/v1",
                "Content-Type": "application/ssml+xml",
            },
            body=ssml,
        )
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("content-type"), "audio/basic")
        self.assertGreater(len(raw), 100)
        self.assertEqual(len(raw) % 2, 0)

        # 4. Image generation -> valid JPEG b64_json
        st, _, raw = _tls_request(
            port,
            "POST",
            "/",
            sni="euloona.keyirobot.cn",
            ca_cert=self.ca_cert,
            headers={"X-target": "https://api.openai.com/v1/images/generations"},
            body=json.dumps({"prompt": "a tiny cat"}).encode(),
        )
        self.assertEqual(st, 200)
        jpg = base64.b64decode(json.loads(raw)["data"][0]["b64_json"])
        self.assertEqual(jpg[:2], b"\xff\xd8")

        # 5. Embeddings
        st, _, raw = _tls_request(
            port,
            "POST",
            "/",
            sni="euloona.keyirobot.cn",
            ca_cert=self.ca_cert,
            headers={"X-target": "https://api.openai.com/v1/embeddings"},
            body=json.dumps({"input": ["hello"]}).encode(),
        )
        self.assertEqual(st, 200)
        self.assertEqual(len(json.loads(raw)["data"][0]["embedding"]), 64)

    def test_443_8701_10088_and_5050_contracts(self) -> None:
        p443 = self.srv.listeners["https_443"].bound_port
        p8701 = self.srv.listeners["remote_8701"].bound_port
        p10088 = self.srv.listeners["wakeauth_10088"].bound_port
        p5050 = self.srv.botclient.bound_port

        # :443 state + KVS block + external domains
        st, _, raw = _tls_request(p443, "POST", "/api/v1/robotinfo/ispaired", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertEqual(st, 200)
        self.assertIsNone(json.loads(raw)["data"])

        st, _, _ = _tls_request(p443, "POST", "/api/v1/Videoverify/cutests", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertEqual(st, 403)

        st, _, raw = _tls_request(p443, "POST", "/loona/report", sni="factory.loonaai.com", ca_cert=self.ca_cert, body=b"{}")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["status"], "success")

        st, _, raw = _tls_request(p443, "GET", "/v1/forecast.json?q=auto:ip", sni="api.weatherapi.com", ca_cert=self.ca_cert)
        self.assertEqual(st, 200)
        w = json.loads(raw)
        self.assertEqual(w["location"]["name"], "London")
        self.assertEqual(w["current"]["temp_c"], 21.5)
        self.assertTrue(w["forecast"]["forecastday"])

        st, _, _ = _tls_request(p443, "GET", "/ota/1.5.23.bin", sni="loonaotacdn.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertEqual(st, 404)

        # :8701 remote KVS/Agora block
        st, _, _ = _tls_request(p8701, "GET", "/loona/v2/getremoteinfo", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertEqual(st, 403)
        st, _, _ = _tls_request(p8701, "POST", "/loona/v2/kvsended", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert)
        self.assertEqual(st, 200)

        # :10088 wakeauth -> matched :5050 BotClient handshake + heartbeat + wakeup
        st, _, raw = _tls_request(
            p10088, "POST", "/api/v2/loona/wakeauth", sni="euloona.keyirobot.cn", ca_cert=self.ca_cert, body=b'{"wake":"ok"}'
        )
        self.assertEqual(st, 200)
        wake_token = json.loads(raw)["data"]
        self.assertTrue(wake_token)

        sock = socket.create_connection(("127.0.0.1", p5050), timeout=5.0)
        try:
            sock.sendall(pack_frame(1, json.dumps({"sn": "LOONA_TEST", "token": wake_token}).encode("utf-8")))
            sock.sendall(pack_frame(4, b""))
            hb = recv_exact(sock, 8)
            self.assertEqual(hb, struct.pack("<II", 4, 4))

            self.assertEqual(self.srv.botclient.send_wakeup("wake_now"), 1)
            hdr = recv_exact(sock, 8)
            self.assertIsNotNone(hdr)
            length, cmd = struct.unpack("<II", hdr)
            self.assertEqual(cmd, 2)
            body = recv_exact(sock, length - 4)
            self.assertEqual(body, b"wake_now")
        finally:
            sock.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
