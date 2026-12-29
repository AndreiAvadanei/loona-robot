"""Multi-Wi-Fi profile manager, AP fallback hotspot & Captive Portal for loona-robot (Python 3.8 stdlib).

Maintains full compatibility with stock ``/userdata/MII/config/distribute.json`` (JSON array of
``{"ssid", "password" (base64(xor 0x65)), "type": 0|1}``) so multiple Wi-Fi networks (home,
vacation, phone hotspot) work seamlessly across both ``loona-robot`` and stock fallback.

When no known Wi-Fi is reachable, switches ``wlan0`` into a 2.4 GHz WPA2 hotspot
(default SSID ``Loona-Setup``, password ``loona123``, IP ``192.168.14.1``) paired with a
lightweight pure-Python wildcard DNS responder (UDP 53) and HTTP captive-portal redirector
(TCP 80 -> ``http://192.168.14.1:8095/#wifi``).
"""
from __future__ import annotations

import base64
import json
import os
import pathlib
import re
import shutil
import socket
import struct
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple

from .json_store import load_json, save_json

DEFAULT_DISTRIBUTE_PATH = pathlib.Path("/userdata/MII/config/distribute.json")
DEFAULT_AP_CONFIG_PATH = pathlib.Path("/userdata/loona_hal/config/wifi_ap.json")
DEFAULT_WPA_CONF_PATH = pathlib.Path("/tmp/wpa_supplicant.conf")
DEFAULT_HOSTAPD_CONF_PATH = pathlib.Path("/tmp/hostapd.conf")
DEFAULT_UDHCPD_CONF_PATH = pathlib.Path("/tmp/udhcpd_loona.conf")
DEFAULT_WIFI_CMD_PATH = pathlib.Path("/tmp/wifi.cmd")
DEFAULT_WIFI_STATE_PATH = pathlib.Path("/tmp/wifi_connect_state")
DEFAULT_AP_STATE_PATH = pathlib.Path("/tmp/loona_wifi_ap_active")

DEFAULT_AP_SSID = "Loona-Setup"
DEFAULT_AP_PASSWORD = "loona123"
DEFAULT_AP_IP = "192.168.14.1"
DEFAULT_AP_CHANNEL = 6


# ---------------------------------------------------------------------------
# Stock-compatible distribute.json codec & multi-profile store
# ---------------------------------------------------------------------------

def encode_distribute_password(plaintext: str) -> str:
    """Encode a Wi-Fi PSK into Loona ``distribute.json`` format (XOR 0x65 then base64)."""
    raw = str(plaintext or "")
    if not raw:
        return ""
    xored = bytes(b ^ 0x65 for b in raw.encode("utf-8"))
    return base64.b64encode(xored).decode("ascii")


def decode_distribute_password(encoded: str) -> str:
    """Decode Loona ``distribute.json`` password: ``base64`` then bytewise XOR ``0x65``."""
    raw = str(encoded or "").strip()
    if not raw:
        return ""
    data = base64.b64decode(raw)
    return bytes(b ^ 0x65 for b in data).decode("utf-8")


def _clean_line(val: str) -> str:
    return str(val or "").replace("\r", "").replace("\n", "")


def load_wifi_profiles(distribute_path: pathlib.Path = DEFAULT_DISTRIBUTE_PATH) -> List[Dict[str, Any]]:
    if not distribute_path.exists():
        return []
    try:
        raw = json.loads(distribute_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict):
        items = [raw]
    elif isinstance(raw, list):
        items = [x for x in raw if isinstance(x, dict)]
    else:
        return []
    out: List[Dict[str, Any]] = []
    seen = set()
    for item in items:
        ssid = _clean_line(str(item.get("ssid") or "")).strip()
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        wtype = int(item.get("type", 1) if item.get("type") is not None else 1)
        enc_pw = str(item.get("password") or "").strip()
        psk = ""
        if enc_pw:
            try:
                psk = decode_distribute_password(enc_pw)
            except Exception:
                psk = enc_pw
        out.append({"ssid": ssid, "psk": psk, "type": wtype})
    return out


def save_wifi_profiles(
    profiles: List[Dict[str, Any]],
    distribute_path: pathlib.Path = DEFAULT_DISTRIBUTE_PATH,
) -> None:
    """Atomically write multi-Wi-Fi ``distribute.json`` with mode 0600."""
    distribute_path.parent.mkdir(parents=True, exist_ok=True)
    payload = []
    seen = set()
    for p in profiles:
        ssid = _clean_line(str(p.get("ssid") or "")).strip()
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        psk = _clean_line(str(p.get("psk") or ""))
        wtype = 0 if (int(p.get("type", 1)) == 0 or not psk) else 1
        payload.append({
            "ssid": ssid,
            "password": encode_distribute_password(psk) if (wtype != 0 and psk) else "",
            "type": wtype,
        })
    tmp = distribute_path.with_name(f"{distribute_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            json.dump(payload, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(str(tmp), str(distribute_path))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def render_wpa_supplicant_conf(profiles: List[Dict[str, Any]], ctrl_dir: str = "/var/run/wpa_supplicant") -> str:
    lines = [
        f"ctrl_interface={ctrl_dir}",
        "update_config=1",
        "ap_scan=1",
        "",
    ]
    for idx, prof in enumerate(profiles):
        ssid = _clean_line(prof["ssid"])
        psk = _clean_line(prof.get("psk", ""))
        wtype = int(prof.get("type", 1))
        lines.append("network={")
        lines.append(f'    ssid="{ssid}"')
        lines.append("    scan_ssid=1")
        if wtype == 0 or not psk:
            lines.append("    key_mgmt=NONE")
        else:
            lines.append(f'    psk="{psk}"')
        lines.append(f"    priority={max(1, 100 - idx)}")
        lines.append("}")
        lines.append("")
    return "\n".join(lines)


def write_secret_file_atomic(text: str, dst_path: pathlib.Path, mode: int = 0o600) -> None:
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst_path.with_name(f"{dst_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fp:
            fp.write(text)
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(str(tmp), str(dst_path))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def render_hostapd_conf(
    ssid: str = DEFAULT_AP_SSID,
    password: str = DEFAULT_AP_PASSWORD,
    *,
    interface: str = "wlan0",
    channel: int = DEFAULT_AP_CHANNEL,
) -> str:
    clean_ssid = _clean_line(ssid).strip()[:32] or DEFAULT_AP_SSID
    clean_pw = _clean_line(password)
    ch = max(1, min(11, int(channel)))
    lines = [
        f"interface={interface}",
        "driver=nl80211",
        f"ssid={clean_ssid}",
        "hw_mode=g",
        f"channel={ch}",
        "ieee80211n=1",
        "ignore_broadcast_ssid=0",
    ]
    if len(clean_pw) >= 8:
        lines.extend([
            "wpa=2",
            "wpa_key_mgmt=WPA-PSK",
            "rsn_pairwise=CCMP",
            f"wpa_passphrase={clean_pw[:63]}",
        ])
    else:
        lines.append("wpa=0")
    return "\n".join(lines) + "\n"


def render_udhcpd_conf(
    ap_ip: str = DEFAULT_AP_IP,
    *,
    interface: str = "wlan0",
    lease_file: str = "/tmp/udhcpd_loona.leases",
    pidfile: str = "/tmp/udhcpd_loona.pid",
) -> str:
    prefix = ".".join(ap_ip.split(".")[:3])
    return (
        f"start {prefix}.20\n"
        f"end {prefix}.200\n"
        f"interface {interface}\n"
        f"lease_file {lease_file}\n"
        f"pidfile {pidfile}\n"
        f"option subnet 255.255.255.0\n"
        f"opt router {ap_ip}\n"
        f"opt dns {ap_ip}\n"
        f"option domain local\n"
        f"option lease 3600\n"
    )


# ---------------------------------------------------------------------------
# Pure-Python Captive Portal (Wildcard UDP DNS + HTTP:80 Redirector)
# ---------------------------------------------------------------------------

def build_dns_a_response(query: bytes, answer_ip: str) -> Optional[bytes]:
    """Build a minimal RFC 1035 DNS response answering any query with ``answer_ip``."""
    if len(query) < 12:
        return None
    txid = query[:2]
    qdcount = struct.unpack_from(">H", query, 4)[0]
    if qdcount < 1:
        return None
    # Walk QNAME
    idx = 12
    n = len(query)
    while idx < n:
        ln = query[idx]
        idx += 1
        if ln == 0:
            break
        if ln & 0xC0:
            idx += 1
            break
        idx += ln
    if idx + 4 > n:
        return None
    qtype, qclass = struct.unpack_from(">HH", query, idx)
    question = query[12 : idx + 4]
    flags = 0x8180  # QR=1, RD=1, RA=1, NOERROR
    if qtype in (1, 255):  # A or ANY
        ip_bytes = socket.inet_aton(answer_ip)
        header = txid + struct.pack(">HHHHH", flags, 1, 1, 0, 0)
        answer = struct.pack(">HHHLH", 0xC00C, 1, qclass, 30, 4) + ip_bytes
        return header + question + answer
    # For AAAA/HTTPS/etc. return empty NOERROR so client falls back to A immediately
    header = txid + struct.pack(">HHHHH", flags, 1, 0, 0, 0)
    return header + question


class CaptiveDNSServer:
    """Tiny UDP DNS wildcard responder used ONLY while Loona is in AP setup mode."""

    def __init__(self, answer_ip: str = DEFAULT_AP_IP, bind_host: str = "0.0.0.0", port: int = 53) -> None:
        self.answer_ip = answer_ip
        self.bind_host = bind_host
        self.port = int(port)
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._thr: Optional[threading.Thread] = None

    def start(self) -> bool:
        if self._sock is not None:
            return True
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((self.bind_host, self.port))
            s.settimeout(0.5)
            self.port = int(s.getsockname()[1])
            self._sock = s
            self._stop.clear()
            self._thr = threading.Thread(target=self._loop, name="captive-dns", daemon=True)
            self._thr.start()
            return True
        except OSError:
            return False

    def _loop(self) -> None:
        assert self._sock is not None
        while not self._stop.is_set():
            try:
                data, addr = self._sock.recvfrom(512)
            except socket.timeout:
                continue
            except OSError:
                break
            resp = build_dns_a_response(data, self.answer_ip)
            if resp:
                try:
                    self._sock.sendto(resp, addr)
                except OSError:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thr is not None:
            self._thr.join(timeout=1.5)
            self._thr = None


class CaptiveHTTPRedirector:
    """Tiny TCP 80 server redirecting iOS/Android/Windows captive-portal probes to Loona's Web App."""

    def __init__(self, target_url: str, bind_host: str = "0.0.0.0", port: int = 80) -> None:
        self.target_url = target_url
        self.bind_host = bind_host
        self.port = int(port)
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thr: Optional[threading.Thread] = None

    def start(self) -> bool:
        if self._httpd is not None:
            return True
        target = self.target_url

        class _Srv(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        class _H(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def _redir(self) -> None:
                body = (
                    f'<!doctype html><html><head><meta http-equiv="refresh" content="0;url={target}">'
                    f'<title>Loona Wi-Fi Setup</title></head>'
                    f'<body><a href="{target}">Open Loona Wi-Fi Setup</a></body></html>'
                ).encode("utf-8")
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def do_GET(self) -> None:
                self._redir()

            def do_HEAD(self) -> None:
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self) -> None:
                self._redir()

        try:
            srv = _Srv((self.bind_host, self.port), _H)
            self.port = int(srv.server_address[1])
            self._httpd = srv
            self._thr = threading.Thread(target=srv.serve_forever, name="captive-http", daemon=True)
            self._thr.start()
            return True
        except OSError:
            return False

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thr is not None:
            self._thr.join(timeout=1.5)
            self._thr = None


# ---------------------------------------------------------------------------
# Wi-Fi Scanner & Live Manager
# ---------------------------------------------------------------------------

def parse_iwlist_scan(raw_text: str) -> List[Dict[str, Any]]:
    """Parse ``iwlist wlan0 scanning`` output into deduplicated networks sorted by signal."""
    cells = re.split(r"\bCell\s+\d+\s+-\s+Address:", raw_text)
    best: Dict[str, Dict[str, Any]] = {}
    for cell in cells[1:]:
        m_ssid = re.search(r'ESSID:"([^"]*)"', cell)
        if not m_ssid:
            continue
        ssid = m_ssid.group(1).strip()
        if not ssid or ssid.startswith("\\x00"):
            continue
        sig_pct = 50
        m_qual = re.search(r"Quality[=:](\d+)/(\d+)", cell)
        m_dbm = re.search(r"Signal level[=:](-\d+)\s*dBm", cell)
        if m_dbm:
            dbm = int(m_dbm.group(1))
            sig_pct = max(0, min(100, int((dbm + 95) * 100 / 55)))
        elif m_qual and int(m_qual.group(2)) > 0:
            sig_pct = max(0, min(100, int(int(m_qual.group(1)) * 100 / int(m_qual.group(2)))))
        encrypted = bool(re.search(r"Encryption key:on", cell, re.I))
        sec = "WPA2" if ("WPA2" in cell or "IEEE 802.11i" in cell) else ("WPA" if "WPA" in cell else ("WEP" if encrypted else "Open"))
        prev = best.get(ssid)
        if prev is None or sig_pct > prev["signal_pct"]:
            best[ssid] = {"ssid": ssid, "signal_pct": sig_pct, "encrypted": encrypted, "security": sec}
    return sorted(best.values(), key=lambda x: (-x["signal_pct"], x["ssid"].lower()))


class WifiManager:
    """High-level Wi-Fi manager used by both ``tools/wifi_boot.py`` and ``web/loona_webapp.py``."""

    def __init__(
        self,
        *,
        distribute_path: pathlib.Path = DEFAULT_DISTRIBUTE_PATH,
        ap_config_path: pathlib.Path = DEFAULT_AP_CONFIG_PATH,
        wpa_conf_path: pathlib.Path = DEFAULT_WPA_CONF_PATH,
        hostapd_conf_path: pathlib.Path = DEFAULT_HOSTAPD_CONF_PATH,
        udhcpd_conf_path: pathlib.Path = DEFAULT_UDHCPD_CONF_PATH,
        wifi_cmd_path: pathlib.Path = DEFAULT_WIFI_CMD_PATH,
        wifi_state_path: pathlib.Path = DEFAULT_WIFI_STATE_PATH,
        ap_state_path: pathlib.Path = DEFAULT_AP_STATE_PATH,
        web_port: int = 8095,
        mock_mode: bool = False,
    ) -> None:
        self.distribute_path = distribute_path
        self.ap_config_path = ap_config_path
        self.wpa_conf_path = wpa_conf_path
        self.hostapd_conf_path = hostapd_conf_path
        self.udhcpd_conf_path = udhcpd_conf_path
        self.wifi_cmd_path = wifi_cmd_path
        self.wifi_state_path = wifi_state_path
        self.ap_state_path = ap_state_path
        self.web_port = int(web_port)
        self.mock_mode = bool(mock_mode)
        self._lock = threading.Lock()
        self._dns: Optional[CaptiveDNSServer] = None
        self._http_redir: Optional[CaptiveHTTPRedirector] = None
        self._mock_mode_state = "sta"
        self._mock_active_ssid = "HomeWiFi-Demo"
        self._mock_ip = "192.168.1.50"

    # ---- AP Config (default Loona-Setup / loona123) ----
    def get_ap_config(self) -> Dict[str, Any]:
        raw = load_json(self.ap_config_path) if self.ap_config_path.exists() else None
        if not isinstance(raw, dict):
            raw = {}
        ssid = _clean_line(str(raw.get("ssid") or DEFAULT_AP_SSID)).strip()[:32] or DEFAULT_AP_SSID
        pw = _clean_line(str(raw.get("password") if "password" in raw else DEFAULT_AP_PASSWORD))
        ch = max(1, min(11, int(raw.get("channel") or DEFAULT_AP_CHANNEL)))
        return {
            "ssid": ssid,
            "password": pw,
            "channel": ch,
            "ip": DEFAULT_AP_IP,
            "auto_fallback": bool(raw.get("auto_fallback", True)),
        }

    def set_ap_config(
        self,
        *,
        ssid: Optional[str] = None,
        password: Optional[str] = None,
        channel: Optional[int] = None,
        auto_fallback: Optional[bool] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            cur = self.get_ap_config()
            if ssid is not None:
                s = _clean_line(ssid).strip()[:32]
                if not s:
                    raise ValueError("AP SSID cannot be empty")
                cur["ssid"] = s
            if password is not None:
                pw = _clean_line(password)
                if pw and len(pw) < 8:
                    raise ValueError("WPA2 password must be at least 8 characters (or empty for open)")
                cur["password"] = pw[:63]
            if channel is not None:
                cur["channel"] = max(1, min(11, int(channel)))
            if auto_fallback is not None:
                cur["auto_fallback"] = bool(auto_fallback)
            save_json(self.ap_config_path, cur)
            try:
                os.chmod(str(self.ap_config_path), 0o600)
            except OSError:
                pass
            return cur

    # ---- Multi-Wi-Fi Profile CRUD ----
    def list_profiles_public(self) -> List[Dict[str, Any]]:
        profiles = load_wifi_profiles(self.distribute_path)
        return [
            {
                "ssid": p["ssid"],
                "security": "Open" if (int(p.get("type", 1)) == 0 or not p.get("psk")) else "WPA2",
                "has_password": bool(p.get("psk")),
                "priority": idx + 1,
            }
            for idx, p in enumerate(profiles)
        ]

    def save_profile(self, ssid: str, password: str = "", *, open_net: bool = False, prioritize: bool = True) -> List[Dict[str, Any]]:
        clean_ssid = _clean_line(ssid).strip()
        if not clean_ssid or len(clean_ssid) > 64:
            raise ValueError("Invalid Wi-Fi SSID")
        clean_pw = "" if open_net else _clean_line(password)
        if not open_net and clean_pw and len(clean_pw) < 8:
            raise ValueError("WPA2 password must be at least 8 characters")
        with self._lock:
            profiles = load_wifi_profiles(self.distribute_path)
            existing_pw = ""
            rest = []
            for p in profiles:
                if p["ssid"] == clean_ssid:
                    existing_pw = p.get("psk", "")
                else:
                    rest.append(p)
            final_pw = "" if open_net else (clean_pw if clean_pw else existing_pw)
            entry = {"ssid": clean_ssid, "psk": final_pw, "type": 0 if (open_net or not final_pw) else 1}
            updated = ([entry] + rest) if prioritize else (rest + [entry])
            save_wifi_profiles(updated, self.distribute_path)
            write_secret_file_atomic(render_wpa_supplicant_conf(updated), self.wpa_conf_path, 0o600)
        return self.list_profiles_public()

    def delete_profile(self, ssid: str) -> List[Dict[str, Any]]:
        clean_ssid = _clean_line(ssid).strip()
        with self._lock:
            profiles = load_wifi_profiles(self.distribute_path)
            updated = [p for p in profiles if p["ssid"] != clean_ssid]
            if len(updated) == len(profiles):
                raise KeyError(f"Wi-Fi profile not found: {clean_ssid}")
            save_wifi_profiles(updated, self.distribute_path)
            write_secret_file_atomic(render_wpa_supplicant_conf(updated), self.wpa_conf_path, 0o600)
        return self.list_profiles_public()

    def prioritize_profile(self, ssid: str) -> List[Dict[str, Any]]:
        clean_ssid = _clean_line(ssid).strip()
        with self._lock:
            profiles = load_wifi_profiles(self.distribute_path)
            hit = [p for p in profiles if p["ssid"] == clean_ssid]
            if not hit:
                raise KeyError(f"Wi-Fi profile not found: {clean_ssid}")
            updated = hit + [p for p in profiles if p["ssid"] != clean_ssid]
            save_wifi_profiles(updated, self.distribute_path)
            write_secret_file_atomic(render_wpa_supplicant_conf(updated), self.wpa_conf_path, 0o600)
        return self.list_profiles_public()

    # ---- Hardware / Runtime Control ----
    def scan_networks(self) -> List[Dict[str, Any]]:
        if self.mock_mode:
            return [
                {"ssid": "HomeWiFi-Demo", "signal_pct": 92, "encrypted": True, "security": "WPA2"},
                {"ssid": "Vacation-Cabin-5G", "signal_pct": 76, "encrypted": True, "security": "WPA2"},
                {"ssid": "Phone-Hotspot", "signal_pct": 64, "encrypted": True, "security": "WPA2"},
                {"ssid": "Cafe-Guest", "signal_pct": 41, "encrypted": False, "security": "Open"},
            ]
        iwlist = shutil.which("iwlist") or ("/sbin/iwlist" if os.path.exists("/sbin/iwlist") else None)
        if iwlist:
            try:
                p = subprocess.run([iwlist, "wlan0", "scanning"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10.0)
                if p.returncode == 0 and p.stdout:
                    nets = parse_iwlist_scan(p.stdout.decode("utf-8", "replace"))
                    if nets:
                        return nets
            except Exception:
                pass
        return []

    def is_ap_active(self) -> bool:
        if self.mock_mode:
            return self._mock_mode_state == "ap"
        if self.ap_state_path.exists():
            return True
        try:
            p = subprocess.run(["pidof", "hostapd"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=2.0)
            return p.returncode == 0 and bool(p.stdout.strip())
        except Exception:
            return False

    def _query_sta_info(self) -> Tuple[bool, str, str]:
        if self.mock_mode:
            if self._mock_mode_state == "ap":
                return False, "", DEFAULT_AP_IP
            return True, self._mock_active_ssid, self._mock_ip
        ssid = ""
        ip = ""
        connected = False
        wpa_cli = shutil.which("wpa_cli") or ("/usr/sbin/wpa_cli" if os.path.exists("/usr/sbin/wpa_cli") else None)
        if wpa_cli:
            try:
                out = subprocess.check_output([wpa_cli, "-i", "wlan0", "status"], stderr=subprocess.DEVNULL, timeout=2.5).decode("utf-8", "replace")
                for ln in out.splitlines():
                    k, _, v = ln.partition("=")
                    if k == "wpa_state" and v.strip().upper() == "COMPLETED":
                        connected = True
                    elif k == "ssid":
                        ssid = v.strip()
                    elif k == "ip_address":
                        ip = v.strip()
            except Exception:
                pass
        if not ip:
            try:
                out = subprocess.check_output(["ifconfig", "wlan0"], stderr=subprocess.DEVNULL, timeout=2.0).decode("utf-8", "replace")
                m = re.search(r"inet addr:(\d+\.\d+\.\d+\.\d+)", out) or re.search(r"inet\s+(\d+\.\d+\.\d+\.\d+)", out)
                if m:
                    ip = m.group(1)
            except Exception:
                pass
        return connected, ssid, ip

    def get_status(self) -> Dict[str, Any]:
        ap_cfg = self.get_ap_config()
        ap_on = self.is_ap_active()
        connected, ssid, ip = self._query_sta_info()
        mode = "ap" if ap_on else ("sta" if connected else "disconnected")
        return {
            "ok": True,
            "mode": mode,
            "connected": bool(connected and not ap_on),
            "active_ssid": ap_cfg["ssid"] if ap_on else ssid,
            "ip": DEFAULT_AP_IP if ap_on else (ip or ""),
            "profiles": self.list_profiles_public(),
            "ap": {
                "active": ap_on,
                "ssid": ap_cfg["ssid"],
                "has_password": bool(ap_cfg["password"]),
                "is_default_password": ap_cfg["password"] == DEFAULT_AP_PASSWORD,
                "channel": ap_cfg["channel"],
                "ip": DEFAULT_AP_IP,
                "auto_fallback": ap_cfg["auto_fallback"],
                "portal_url": f"http://{DEFAULT_AP_IP}:{self.web_port}/#wifi",
            },
        }

    def stop_captive_portal(self) -> None:
        if self._dns is not None:
            self._dns.stop()
            self._dns = None
        if self._http_redir is not None:
            self._http_redir.stop()
            self._http_redir = None
        try:
            if self.ap_state_path.exists():
                self.ap_state_path.unlink()
        except OSError:
            pass

    def start_ap_mode(self, *, start_portal: bool = True) -> Dict[str, Any]:
        """Bring up 2.4 GHz WPA2 hotspot (``Loona-Setup`` / ``loona123``) + Captive Portal."""
        ap_cfg = self.get_ap_config()
        conf_txt = render_hostapd_conf(ap_cfg["ssid"], ap_cfg["password"], channel=ap_cfg["channel"])
        write_secret_file_atomic(conf_txt, self.hostapd_conf_path, 0o600)
        udhcpd_txt = render_udhcpd_conf(DEFAULT_AP_IP)
        write_secret_file_atomic(udhcpd_txt, self.udhcpd_conf_path, 0o644)

        if self.mock_mode:
            self._mock_mode_state = "ap"
            self.ap_state_path.write_text(json.dumps({"ssid": ap_cfg["ssid"], "ip": DEFAULT_AP_IP}) + "\n", encoding="utf-8")
            return self.get_status()

        # Stop STA (including sta_2.sh so it cannot race and kill hostapd) and bring up hostapd + udhcpd
        for proc_name in ("sta_2.sh", "wpa_supplicant", "udhcpc", "hostapd", "udhcpd"):
            subprocess.run(["killall", proc_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        subprocess.run(["ifconfig", "wlan0", "down"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        time.sleep(0.4)
        subprocess.run(["ifconfig", "wlan0", "up"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        time.sleep(0.3)
        subprocess.run(["/usr/sbin/hostapd", str(self.hostapd_conf_path), "-B"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        time.sleep(0.3)
        subprocess.run(["ifconfig", "wlan0", DEFAULT_AP_IP, "netmask", "255.255.255.0"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        time.sleep(0.5)
        pathlib.Path("/tmp/udhcpd_loona.leases").touch(exist_ok=True)
        subprocess.Popen(["/usr/sbin/udhcpd", "-fS", str(self.udhcpd_conf_path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        self.ap_state_path.write_text(json.dumps({"ssid": ap_cfg["ssid"], "ip": DEFAULT_AP_IP, "ts": int(time.time())}) + "\n", encoding="utf-8")
        if start_portal:
            self._dns = CaptiveDNSServer(answer_ip=DEFAULT_AP_IP, port=53)
            self._dns.start()
            self._http_redir = CaptiveHTTPRedirector(f"http://{DEFAULT_AP_IP}:{self.web_port}/#wifi", port=80)
            self._http_redir.start()
        return self.get_status()

    def connect_sta(
        self,
        *,
        wait_seconds: float = 30.0,
        fallback_to_ap: bool = False,
    ) -> Dict[str, Any]:
        """Apply all saved profiles and connect ``wlan0`` via stock ``wifi_daemon.sh`` (``sta_start``)."""
        profiles = load_wifi_profiles(self.distribute_path)
        if not profiles:
            if fallback_to_ap:
                return self.start_ap_mode(start_portal=True)
            return {"ok": False, "reason": "no_profiles", "error": "Nu există rețele Wi-Fi salvate", "error_en": "No saved Wi-Fi networks"}

        write_secret_file_atomic(render_wpa_supplicant_conf(profiles), self.wpa_conf_path, 0o600)
        self.stop_captive_portal()

        if self.mock_mode:
            self._mock_mode_state = "sta"
            self._mock_active_ssid = profiles[0]["ssid"]
            self._mock_ip = "192.168.1.50"
            return self.get_status()

        # Trigger stock wifi_daemon.sh STA bring-up
        for proc_name in ("hostapd", "udhcpd"):
            subprocess.run(["killall", proc_name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
        try:
            self.wifi_state_path.unlink()
        except OSError:
            pass
        self.wifi_cmd_path.write_text("sta_start\n", encoding="utf-8")

        deadline = time.monotonic() + max(0.0, float(wait_seconds))
        connected = False
        while time.monotonic() < deadline:
            if self.wifi_state_path.exists():
                try:
                    st = self.wifi_state_path.read_text(encoding="utf-8", errors="ignore").strip().lower()
                    if st == "ok":
                        connected = True
                        break
                    if st in ("failed", "pw_err"):
                        break
                except OSError:
                    pass
            time.sleep(0.5)

        if connected:
            try:
                self.wifi_cmd_path.write_text("ntp_start\n", encoding="utf-8")
            except OSError:
                pass
            return self.get_status()

        if fallback_to_ap:
            return self.start_ap_mode(start_portal=True)
        return self.get_status()
