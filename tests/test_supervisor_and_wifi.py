#!/usr/bin/env python3
"""Unit & integration tests for Process Supervisor/OOM Guard & Wi-Fi AP Captive Portal."""

from __future__ import annotations

import http.client
import json
import os
import pathlib
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest

_HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
if str(_HAL_DIR) not in sys.path:
    sys.path.insert(0, str(_HAL_DIR))

from loona_core.wifi_manager import (  # noqa: E402
    DEFAULT_AP_IP,
    DEFAULT_AP_PASSWORD,
    DEFAULT_AP_SSID,
    CaptiveDNSServer,
    CaptiveHTTPRedirector,
    WifiManager,
    build_dns_a_response,
    decode_distribute_password,
    encode_distribute_password,
    load_wifi_profiles,
    parse_iwlist_scan,
    render_hostapd_conf,
    render_udhcpd_conf,
    render_wpa_supplicant_conf,
    save_wifi_profiles,
)
from robot.supervisor import ManagedService, StackSupervisor, detect_mii_lib_dir  # noqa: E402
from web.screen_renderer import render_wifi_ap_card  # noqa: E402


class TestWifiManagerAndCaptivePortal(unittest.TestCase):
    def test_distribute_password_roundtrip(self) -> None:
        for pw in ("loona123", "MyStrongPass!@#2026", "", "a" * 32):
            enc = encode_distribute_password(pw)
            self.assertEqual(decode_distribute_password(enc), pw)

    def test_multi_wifi_crud_and_secret_redaction(self) -> None:
        with tempfile.TemporaryDirectory(prefix="loona_wifi_t_") as td:
            tdp = pathlib.Path(td)
            mgr = WifiManager(
                distribute_path=tdp / "distribute.json",
                ap_config_path=tdp / "wifi_ap.json",
                wpa_conf_path=tdp / "wpa.conf",
                hostapd_conf_path=tdp / "hostapd.conf",
                udhcpd_conf_path=tdp / "udhcpd.conf",
                ap_state_path=tdp / "ap_state.json",
                mock_mode=True,
            )
            mgr.save_profile("HomeNet", "secretpass1")
            mgr.save_profile("CabinWiFi", "cabinpass22", prioritize=True)
            mgr.save_profile("GuestOpen", "", open_net=True, prioritize=False)

            pub = mgr.list_profiles_public()
            self.assertEqual([p["ssid"] for p in pub], ["CabinWiFi", "HomeNet", "GuestOpen"])
            # Never leak plaintext PSKs in public profile listings or status
            dumped = json.dumps(mgr.get_status())
            self.assertNotIn("secretpass1", dumped)
            self.assertNotIn("cabinpass22", dumped)

            # Stock distribute.json compatibility check
            raw_profiles = load_wifi_profiles(tdp / "distribute.json")
            self.assertEqual(len(raw_profiles), 3)
            self.assertEqual(raw_profiles[0]["ssid"], "CabinWiFi")
            self.assertEqual(raw_profiles[0]["psk"], "cabinpass22")
            self.assertEqual(raw_profiles[2]["type"], 0)

            # Rendered wpa_supplicant.conf contains all 3 networks with decreasing priority (100, 99, 98)
            wpa_txt = (tdp / "wpa.conf").read_text(encoding="utf-8")
            self.assertIn('ssid="CabinWiFi"', wpa_txt)
            self.assertIn('ssid="HomeNet"', wpa_txt)
            self.assertIn("key_mgmt=NONE", wpa_txt)
            self.assertIn("priority=100", wpa_txt)
            self.assertIn("priority=99", wpa_txt)
            self.assertIn("priority=98", wpa_txt)

            # Prioritize HomeNet and delete GuestOpen
            mgr.prioritize_profile("HomeNet")
            self.assertEqual([p["ssid"] for p in mgr.list_profiles_public()], ["HomeNet", "CabinWiFi", "GuestOpen"])
            mgr.delete_profile("GuestOpen")
            self.assertEqual([p["ssid"] for p in mgr.list_profiles_public()], ["HomeNet", "CabinWiFi"])

    def test_ap_defaults_hostapd_udhcpd_and_screen_card(self) -> None:
        with tempfile.TemporaryDirectory(prefix="loona_ap_t_") as td:
            tdp = pathlib.Path(td)
            mgr = WifiManager(
                distribute_path=tdp / "distribute.json",
                ap_config_path=tdp / "wifi_ap.json",
                wpa_conf_path=tdp / "wpa.conf",
                hostapd_conf_path=tdp / "hostapd.conf",
                udhcpd_conf_path=tdp / "udhcpd.conf",
                ap_state_path=tdp / "ap_state.json",
                mock_mode=True,
            )
            ap = mgr.get_ap_config()
            self.assertEqual(ap["ssid"], DEFAULT_AP_SSID)
            self.assertEqual(ap["password"], DEFAULT_AP_PASSWORD)
            self.assertEqual(ap["password"], "loona123")

            conf = render_hostapd_conf(ap["ssid"], ap["password"], channel=ap["channel"])
            self.assertIn("hw_mode=g", conf)
            self.assertIn("wpa=2", conf)
            self.assertIn("wpa_passphrase=loona123", conf)

            dhcp = render_udhcpd_conf(DEFAULT_AP_IP)
            self.assertIn(f"opt dns {DEFAULT_AP_IP}", dhcp)
            self.assertIn(f"opt router {DEFAULT_AP_IP}", dhcp)

            # Short WPA2 password rejected
            with self.assertRaises(ValueError):
                mgr.set_ap_config(password="short")

            st = mgr.start_ap_mode(start_portal=False)
            self.assertEqual(st["mode"], "ap")
            self.assertTrue(st["ap"]["active"])

            nv12, bmp = render_wifi_ap_card(ap["ssid"], ap["password"], f"http://{DEFAULT_AP_IP}:8095/#wifi")
            self.assertEqual(len(nv12), 320 * 240 * 3 // 2)
            self.assertTrue(bmp.startswith(b"BM"))

            # Verify wifi_boot._push_ap_screen_card sends valid show_screen_nv12 IPC command
            from tools.wifi_boot import _push_ap_screen_card
            sock_p = f"/tmp/loona_test_apcard_{os.getpid()}.sock"
            try:
                os.unlink(sock_p)
            except OSError:
                pass
            got_cmds = []
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(sock_p)
            srv.listen(2)
            srv.settimeout(2.0)

            def _accept_one() -> None:
                try:
                    c, _ = srv.accept()
                    line = c.makefile("rb").readline().decode("utf-8", "replace").strip()
                    got_cmds.append(json.loads(line))
                    c.sendall(b'{"id":1,"ok":true}\n')
                    c.close()
                finally:
                    srv.close()

            thr = threading.Thread(target=_accept_one, daemon=True)
            thr.start()
            try:
                _push_ap_screen_card(ap["ssid"], ap["password"], f"http://{DEFAULT_AP_IP}:8095", hald_sock=sock_p)
                thr.join(timeout=2.0)
                self.assertEqual(len(got_cmds), 1)
                self.assertEqual(got_cmds[0]["cmd"], "show_screen_nv12")
                self.assertTrue(os.path.isfile(got_cmds[0]["path"]))
            finally:
                try:
                    os.unlink(sock_p)
                except OSError:
                    pass

    def test_iwlist_parser(self) -> None:
        sample = """
wlan0     Scan completed :
          Cell 01 - Address: AA:BB:CC:DD:EE:01
                    ESSID:"Home-2G"
                    Encryption key:on
                    Quality=65/70  Signal level=-45 dBm
                    IE: IEEE 802.11i/WPA2 Version 1
          Cell 02 - Address: AA:BB:CC:DD:EE:02
                    ESSID:"FreeCafe"
                    Encryption key:off
                    Quality=30/70  Signal level=-80 dBm
"""
        nets = parse_iwlist_scan(sample)
        self.assertEqual(len(nets), 2)
        self.assertEqual(nets[0]["ssid"], "Home-2G")
        self.assertEqual(nets[0]["security"], "WPA2")
        self.assertGreater(nets[0]["signal_pct"], nets[1]["signal_pct"])
        self.assertEqual(nets[1]["security"], "Open")

    def test_captive_dns_and_http_redirector(self) -> None:
        # Build minimal DNS standard query for "captive.apple.com" type A
        qname = b"\x07captive\x05apple\x03com\x00"
        query = struct.pack("!HHHHHH", 0x1234, 0x0100, 1, 0, 0, 0) + qname + struct.pack("!HH", 1, 1)
        resp = build_dns_a_response(query, DEFAULT_AP_IP)
        self.assertIsNotNone(resp)
        assert resp is not None
        self.assertEqual(resp[:2], b"\x12\x34")
        self.assertEqual(resp[-4:], socket.inet_aton(DEFAULT_AP_IP))

        # Live loopback CaptiveDNSServer + CaptiveHTTPRedirector on ephemeral ports
        dns = CaptiveDNSServer(answer_ip=DEFAULT_AP_IP, bind_host="127.0.0.1", port=0)
        self.assertTrue(dns.start())
        dns_port = dns.port

        redir = CaptiveHTTPRedirector("http://192.168.14.1:8095/#wifi", bind_host="127.0.0.1", port=0)
        self.assertTrue(redir.start())
        http_port = redir.port
        try:
            u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            u.settimeout(2.0)
            u.sendto(query, ("127.0.0.1", dns_port))
            pkt, _ = u.recvfrom(512)
            u.close()
            self.assertEqual(pkt[:2], b"\x12\x34")
            self.assertEqual(pkt[-4:], socket.inet_aton(DEFAULT_AP_IP))

            conn = http.client.HTTPConnection("127.0.0.1", http_port, timeout=2.0)
            conn.request("GET", "/generate_204", headers={"Host": "connectivitycheck.gstatic.com"})
            r = conn.getresponse()
            r.read()
            conn.close()
            self.assertEqual(r.status, 302)
            self.assertEqual(r.getheader("Location"), "http://192.168.14.1:8095/#wifi")
        finally:
            dns.stop()
            redir.stop()


class TestProcessSupervisorAndOOM(unittest.TestCase):
    def test_restart_on_crash_and_oom_unload_trigger(self) -> None:
        with tempfile.TemporaryDirectory(prefix="loona_sup_t_") as td:
            tdp = pathlib.Path(td)
            pid_file = tdp / "dummy.pid"
            status_file = tdp / "supervisor.json"
            intent_sock = str(tdp / "intent.sock")
            restarts = []

            # Mini dummy intentd control socket to verify soft-OOM unload_idle_models RPC
            oom_calls = []
            stop_srv = threading.Event()
            srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            srv.bind(intent_sock)
            srv.listen(4)
            srv.settimeout(0.2)

            def _serve_intent() -> None:
                while not stop_srv.is_set():
                    try:
                        c, _ = srv.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    try:
                        raw = c.recv(4096).decode("utf-8", "replace").strip()
                        req = json.loads(raw)
                        if req.get("cmd") == "unload_idle_models":
                            oom_calls.append(req)
                        c.sendall(b'{"id":1,"ok":true,"unloaded":["supertonic"]}\n')
                    finally:
                        c.close()

            sthr = threading.Thread(target=_serve_intent, daemon=True)
            sthr.start()

            try:
                # Start a short-lived child script that writes its own PID and stays alive
                marker = tdp / "starts.txt"
                cmd = [
                    sys.executable,
                    "-c",
                    f"import os, time; open({str(marker)!r}, 'a').write(str(os.getpid()) + '\\n'); time.sleep(30)",
                ]
                svc = ManagedService(
                    name="dummy",
                    cmd=cmd,
                    pidfile=str(pid_file),
                    oom_score=0,
                )
                # Write a dead PID so supervisor detects crash immediately
                pid_file.write_text("999999\n", encoding="utf-8")

                sup = StackSupervisor(
                    services=[svc],
                    status_path=status_file,
                    intent_socket=intent_sock,
                    grace_sec=0.0,
                    poll_sec=0.2,
                    oom_soft_mb=200.0,
                    oom_relief_cooldown_sec=0.1,
                    log_dir=tdp / "logs",
                    meminfo_fn=lambda: (1024.0, 120.0),
                )

                sup.step_once()
                time.sleep(0.15)
                sup.step_once()

                self.assertGreaterEqual(svc.restarts, 1)
                self.assertTrue(status_file.is_file())
                self.assertTrue((tdp / "logs" / "supervisor.log").is_file())
                snap = json.loads(status_file.read_text(encoding="utf-8"))
                self.assertEqual(snap["services"][0]["restarts"], svc.restarts)
                self.assertEqual(snap["mem_available_mb"], 120.0)
                self.assertGreaterEqual(len(oom_calls), 1)
                self.assertEqual(oom_calls[0]["cmd"], "unload_idle_models")

                # Clean up spawned dummy process
                svc.kill_current()
                restarts.append(svc.restarts)
            finally:
                stop_srv.set()
                try:
                    srv.close()
                except OSError:
                    pass
                sthr.join(timeout=1.5)

    def test_detect_mii_lib_dir_prefers_highest_semver(self):
        with tempfile.TemporaryDirectory() as td:
            mii = pathlib.Path(td)
            for ver in ("1.4.78.MII", "1.5.9.MII", "1.5.22.MII", "1.5.27.MII"):
                (mii / ver / "lib").mkdir(parents=True)
            (mii / "1.5.99.MII").mkdir(parents=True)  # missing lib/ -> ignored
            self.assertEqual(detect_mii_lib_dir(mii), str(mii / "1.5.27.MII" / "lib"))
            self.assertEqual(detect_mii_lib_dir(mii / "missing"), "/app/MII/1.5.22.MII/lib")


if __name__ == "__main__":
    unittest.main(verbosity=2)
