#!/usr/bin/env python3
"""Stock-compatible Wi-Fi credential decoder, STA/NTP bring-up & AP Captive Portal fallback for ``loona_hal``.

Reads all saved Wi-Fi profiles from ``/userdata/MII/config/distribute.json`` (Base64 + XOR ``0x65``),
writes ``/tmp/wpa_supplicant.conf`` with priority order, and triggers ``/tmp/wifi.cmd`` (``sta_start``).

If no saved Wi-Fi connects within ``--wait-sec`` (e.g. on vacation or a fresh network), optionally
brings up the 2.4 GHz WPA2 setup hotspot (default ``Loona-Setup`` / ``loona123`` on ``192.168.14.1``)
with Captive Portal DNS + HTTP:80 redirector so you can configure new Wi-Fi networks from your phone.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import socket
import sys
import time
from typing import Any, Dict, List, Optional

HAL_ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(HAL_ROOT) not in sys.path:
    sys.path.insert(0, str(HAL_ROOT))

from loona_core.wifi_manager import (  # noqa: E402
    DEFAULT_AP_CONFIG_PATH,
    DEFAULT_AP_IP,
    WifiManager,
    decode_distribute_password,
    encode_distribute_password,
    load_wifi_profiles,
    render_wpa_supplicant_conf,
    write_secret_file_atomic,
)


def write_wpa_conf_atomic(conf_text: str, dst_path: pathlib.Path) -> None:
    write_secret_file_atomic(conf_text, dst_path, mode=0o600)


def _push_ap_screen_card(ssid: str, password: str, url: str, hald_sock: str = "/tmp/loona_hald.sock") -> None:
    """Best-effort: once loona-hald is up, show the hotspot credentials on Loona's 320x240 screen."""
    try:
        from web.screen_renderer import render_wifi_ap_card, write_nv12_atomic
    except Exception:
        return
    nv12, _ = render_wifi_ap_card(ssid, password, url)
    nv12_path = write_nv12_atomic(nv12, "/tmp/loona_wifi_ap.nv12")
    req = (json.dumps({"id": 1, "cmd": "show_screen_nv12", "path": nv12_path}) + "\n").encode("utf-8")
    for _ in range(25):
        if pathlib.Path(hald_sock).exists():
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(2.0)
                s.connect(hald_sock)
                s.sendall(req)
                s.makefile("rb").readline()
                s.close()
                return
            except OSError:
                pass
        time.sleep(1.0)


def bring_up_wifi(
    *,
    distribute_path: pathlib.Path = pathlib.Path("/userdata/MII/config/distribute.json"),
    wpa_conf_path: pathlib.Path = pathlib.Path("/tmp/wpa_supplicant.conf"),
    wifi_cmd_path: pathlib.Path = pathlib.Path("/tmp/wifi.cmd"),
    wifi_state_path: pathlib.Path = pathlib.Path("/tmp/wifi_connect_state"),
    ap_config_path: pathlib.Path = DEFAULT_AP_CONFIG_PATH,
    wait_seconds: float = 30.0,
    ap_fallback: bool = False,
    web_port: int = 8095,
) -> int:
    profiles = load_wifi_profiles(distribute_path)
    connected = False

    if profiles:
        conf_text = render_wpa_supplicant_conf(profiles)
        write_wpa_conf_atomic(conf_text, wpa_conf_path)
        print(f"[wifi_boot] Wrote {len(profiles)} profile(s) to {wpa_conf_path}", flush=True)

        try:
            wifi_state_path.unlink()
        except OSError:
            pass
        wifi_cmd_path.write_text("sta_start\n", encoding="utf-8")
        print(f"[wifi_boot] Sent sta_start -> {wifi_cmd_path}", flush=True)

        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        while time.monotonic() < deadline:
            if wifi_state_path.exists():
                try:
                    st = wifi_state_path.read_text(encoding="utf-8", errors="ignore").strip().lower()
                    if st == "ok":
                        connected = True
                        break
                    if st in ("failed", "pw_err"):
                        break
                except OSError:
                    pass
            time.sleep(0.5)
    else:
        print(f"[wifi_boot] No Wi-Fi profiles found in {distribute_path}", file=sys.stderr)

    if connected:
        print("[wifi_boot] Wi-Fi connected; triggering ntp_start", flush=True)
        try:
            wifi_cmd_path.write_text("ntp_start\n", encoding="utf-8")
        except OSError:
            pass
        return 0

    if not ap_fallback:
        if not profiles:
            return 1
        print(f"[wifi_boot] Timed out waiting {wait_seconds:.0f}s for Wi-Fi connection", file=sys.stderr)
        return 0

    mgr = WifiManager(
        distribute_path=distribute_path,
        ap_config_path=ap_config_path,
        wpa_conf_path=wpa_conf_path,
        wifi_cmd_path=wifi_cmd_path,
        wifi_state_path=wifi_state_path,
        web_port=web_port,
    )
    ap_cfg = mgr.get_ap_config()
    if not ap_cfg.get("auto_fallback", True):
        print("[wifi_boot] AP auto_fallback disabled in wifi_ap.json", flush=True)
        return 0

    print(
        f"[wifi_boot] No known Wi-Fi connected; starting AP Captive Portal '{ap_cfg['ssid']}' on {DEFAULT_AP_IP}",
        flush=True,
    )
    mgr.start_ap_mode(start_portal=True)
    _push_ap_screen_card(ap_cfg["ssid"], ap_cfg["password"], f"http://{DEFAULT_AP_IP}:{web_port}")

    # Keep the Captive Portal DNS/HTTP redirector alive while AP mode remains active
    try:
        while mgr.is_ap_active():
            time.sleep(2.0)
    finally:
        mgr.stop_captive_portal()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="Loona HAL stock-compatible Wi-Fi boot decoder & AP Captive Portal fallback")
    ap.add_argument("--distribute", default="/userdata/MII/config/distribute.json")
    ap.add_argument("--wpa-conf", default="/tmp/wpa_supplicant.conf")
    ap.add_argument("--wifi-cmd", default="/tmp/wifi.cmd")
    ap.add_argument("--wifi-state", default="/tmp/wifi_connect_state")
    ap.add_argument("--ap-config", default=str(DEFAULT_AP_CONFIG_PATH))
    ap.add_argument("--wait-sec", type=float, default=35.0)
    ap.add_argument("--ap-fallback", action="store_true", help="Start Loona-Setup hotspot + Captive Portal if STA fails")
    ap.add_argument("--web-port", type=int, default=8095)
    args = ap.parse_args(argv)
    return bring_up_wifi(
        distribute_path=pathlib.Path(args.distribute),
        wpa_conf_path=pathlib.Path(args.wpa_conf),
        wifi_cmd_path=pathlib.Path(args.wifi_cmd),
        wifi_state_path=pathlib.Path(args.wifi_state),
        ap_config_path=pathlib.Path(args.ap_config),
        wait_seconds=args.wait_sec,
        ap_fallback=args.ap_fallback,
        web_port=args.web_port,
    )


if __name__ == "__main__":
    sys.exit(main())
