#!/usr/bin/env python3
"""One-shot persistent key-only SSH bootstrapper for a stock Loona robot (Python 3.8+ stdlib only).

On stock Loona firmware, ``1.2.82.MII_app`` listens on TCP 9676 (mutual TLS) and executes
BlockPy ``graphical.py`` bundles (command ``101200``) as root via ``/usr/bin/python3``.
The stock OS already ships OpenSSH 7.8p1 (``/usr/sbin/sshd``), but disables it at boot.

This tool uses that documented local graphical-programming protocol to install a
key-only ``sshd`` service (``/etc/init.d/loona_sshd``, port 2222 by default) hooked
into ``/etc/init.d/appinit.sh`` — the exact layout expected by ``robot/boot_hooks.py``
and ``tests/rehearse_install.sh``. It NEVER enables password auth or an unauthenticated
network shell, and no vendor keys or certificates are embedded in this repository.

You must supply:
  1. Your own copy of the official Android APK/XAPK (for ``assets/ssl/{app,server}_socket.bks``),
     OR a directory containing already-converted PEM files (``app_cert.pem``, ``app_key.pem``,
     ``server_cert.pem``).
  2. Your KEYI account user ID (``--auth-id``) and your SSH public key (``--pubkey``).

Example:
  python3 tools/bootstrap_ssh.py \\
    --robot 192.168.1.50 \\
    --apk /path/to/Loona.xapk \\
    --auth-id 123456 \\
    --pubkey ~/.ssh/id_ed25519.pub
"""
from __future__ import annotations

import argparse
import ast
import base64
import glob
import hashlib
import io
import json
import os
import pathlib
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote, urlsplit

COMMAND_AUTH = 1
COMMAND_HEARTBEAT = 2
COMMAND_PROGRAM = 101200
MAX_FRAME_LEN = 16 * 1024 * 1024

BKS_PASSWORD = "123456"
BC_PROVIDER_CLASS = "org.bouncycastle.jce.provider.BouncyCastleProvider"

DEFAULT_WORKSPACE_XML = (
    '<xml xmlns="http://www.w3.org/1999/xhtml">'
    '<block type="program_start" id="program_start" x="80" y="40"></block>'
    "</xml>"
)


class BootstrapError(RuntimeError):
    pass


# ---------------------------------------------------------------------------
# 1. Wire Framing (LE32(4 + len(payload)) | LE32(cmd) | payload)
# ---------------------------------------------------------------------------

def i32(value: int) -> bytes:
    return struct.pack("<i", int(value))


def u32(value: int) -> bytes:
    return struct.pack("<I", int(value) & 0xFFFFFFFF)


def build_frame(command: int, payload: bytes = b"") -> bytes:
    payload = bytes(payload)
    return u32(4 + len(payload)) + u32(command) + payload


def parse_frame(raw: bytes) -> Tuple[int, bytes]:
    if len(raw) < 8:
        raise BootstrapError(f"frame too short: {len(raw)} bytes")
    declared = struct.unpack_from("<I", raw, 0)[0]
    if declared < 4 or declared > MAX_FRAME_LEN or len(raw) != 4 + declared:
        raise BootstrapError(f"invalid frame length: declared={declared}, actual={len(raw) - 4}")
    cmd = struct.unpack_from("<I", raw, 4)[0]
    return cmd, raw[8:]


def recv_exact(sock: socket.socket, n: int, stop_ev: threading.Event) -> Optional[bytes]:
    chunks: List[bytes] = []
    remaining = n
    while remaining > 0:
        if stop_ev.is_set():
            return None
        try:
            chunk = sock.recv(remaining)
        except (socket.timeout, TimeoutError, ssl.SSLWantReadError, ssl.SSLWantWriteError, BlockingIOError):
            continue
        except OSError:
            return None
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def read_frame(sock: socket.socket, stop_ev: threading.Event) -> Optional[Tuple[int, bytes]]:
    head = recv_exact(sock, 4, stop_ev)
    if head is None:
        return None
    declared = struct.unpack_from("<I", head, 0)[0]
    if declared < 4 or declared > MAX_FRAME_LEN:
        raise BootstrapError(f"invalid incoming frame length: {declared}")
    body = recv_exact(sock, declared, stop_ev)
    if body is None:
        return None
    return parse_frame(head + body)


# ---------------------------------------------------------------------------
# 2. TLS Credential Extraction (user-supplied APK/XAPK -> local PEM cache)
# ---------------------------------------------------------------------------

def _find_bcprov_jar(explicit: Optional[str] = None) -> pathlib.Path:
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    env = os.environ.get("LOONA_BCPROV_JAR")
    if env:
        candidates.append(env)
    for pat in (
        "/usr/share/java/bcprov*.jar",
        "/usr/local/share/java/bcprov*.jar",
        "/opt/homebrew/share/java/bcprov*.jar",
        str(pathlib.Path.home() / ".cache" / "loona_hal_bootstrap" / "bcprov*.jar"),
    ):
        candidates.extend(sorted(glob.glob(pat)))
    for c in candidates:
        p = pathlib.Path(c).expanduser()
        if p.is_file():
            return p
    raise BootstrapError(
        "BouncyCastle jar (bcprov-*.jar) not found. Download bcprov-jdk18on.jar and pass "
        "--bcprov /path/to/bcprov.jar (or set LOONA_BCPROV_JAR)."
    )


def _run_cmd(cmd: List[str], cwd: pathlib.Path) -> None:
    proc = subprocess.run(cmd, cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if proc.returncode != 0:
        raise BootstrapError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stdout[-1500:]}")


def _extract_bks(archive: pathlib.Path, out_dir: pathlib.Path) -> Tuple[pathlib.Path, pathlib.Path]:
    needed = ("assets/ssl/app_socket.bks", "assets/ssl/server_socket.bks")
    with zipfile.ZipFile(archive) as zf:
        names = set(zf.namelist())
        if all(n in names for n in needed):
            for n in needed:
                (out_dir / pathlib.Path(n).name).write_bytes(zf.read(n))
            return out_dir / "app_socket.bks", out_dir / "server_socket.bks"
        apks = sorted(n for n in names if n.lower().endswith(".apk") and "config." not in n.lower())
        preferred = [n for n in apks if "loona" in n.lower()]
        member = (preferred or apks or [None])[0]
        if member is None:
            raise BootstrapError(f"{archive} does not contain assets/ssl/*.bks or a nested base APK")
        with zipfile.ZipFile(io.BytesIO(zf.read(member))) as inner:
            inames = set(inner.namelist())
            for n in needed:
                if n not in inames:
                    raise BootstrapError(f"{member} inside {archive} is missing {n}")
                (out_dir / pathlib.Path(n).name).write_bytes(inner.read(n))
    return out_dir / "app_socket.bks", out_dir / "server_socket.bks"


def prepare_tls_pems(
    *,
    apk_path: Optional[pathlib.Path],
    tls_dir: pathlib.Path,
    bcprov_jar: Optional[str] = None,
    force: bool = False,
) -> Tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    tls_dir.mkdir(parents=True, exist_ok=True)
    app_cert = tls_dir / "app_cert.pem"
    app_key = tls_dir / "app_key.pem"
    server_cert = tls_dir / "server_cert.pem"

    if not force and all(p.is_file() and p.stat().st_size > 100 for p in (app_cert, app_key, server_cert)):
        return app_cert, app_key, server_cert

    if apk_path is None:
        raise BootstrapError(
            f"PEM credentials not found in {tls_dir}. Pass --apk /path/to/Loona.xapk (or .apk) "
            "to extract assets/ssl/*.bks from your copy of the official app."
        )
    if not apk_path.is_file():
        raise BootstrapError(f"APK/XAPK file not found: {apk_path}")

    keytool = shutil.which("keytool")
    openssl = shutil.which("openssl")
    if not keytool:
        raise BootstrapError("keytool not found on PATH (install a JDK, e.g. OpenJDK 17+)")
    if not openssl:
        raise BootstrapError("openssl not found on PATH")
    bcprov = _find_bcprov_jar(bcprov_jar)

    app_bks, srv_bks = _extract_bks(apk_path, tls_dir)
    app_p12 = tls_dir / "app_socket.p12"
    srv_p12 = tls_dir / "server_socket.p12"
    for p in (app_p12, srv_p12, app_cert, app_key, server_cert):
        if p.exists():
            p.unlink()

    for bks, p12, alias in ((app_bks, app_p12, "app_socket"), (srv_bks, srv_p12, "mykey")):
        _run_cmd(
            [
                keytool, "-importkeystore",
                "-srckeystore", str(bks), "-srcstoretype", "BKS", "-srcstorepass", BKS_PASSWORD,
                "-destkeystore", str(p12), "-deststoretype", "PKCS12", "-deststorepass", BKS_PASSWORD,
                "-srcalias", alias, "-destalias", alias, "-noprompt",
                "-providerclass", BC_PROVIDER_CLASS, "-providerpath", str(bcprov),
            ],
            cwd=tls_dir,
        )

    _run_cmd([openssl, "pkcs12", "-in", str(app_p12), "-passin", f"pass:{BKS_PASSWORD}", "-nokeys", "-clcerts", "-out", str(app_cert)], tls_dir)
    _run_cmd([openssl, "pkcs12", "-in", str(app_p12), "-passin", f"pass:{BKS_PASSWORD}", "-nocerts", "-nodes", "-out", str(app_key)], tls_dir)
    _run_cmd([openssl, "pkcs12", "-in", str(srv_p12), "-passin", f"pass:{BKS_PASSWORD}", "-nokeys", "-out", str(server_cert)], tls_dir)
    _run_cmd([openssl, "pkey", "-in", str(app_key), "-noout"], tls_dir)

    for p in (app_cert, app_key, server_cert):
        try:
            os.chmod(str(p), 0o600)
        except OSError:
            pass
    return app_cert, app_key, server_cert


def make_client_ssl_context(
    app_cert: pathlib.Path,
    app_key: pathlib.Path,
    server_cert: pathlib.Path,
    *,
    insecure: bool = False,
) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    if insecure:
        ctx.verify_mode = ssl.CERT_NONE
    else:
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cafile=str(server_cert))
        if hasattr(ssl, "VERIFY_X509_PARTIAL_CHAIN"):
            ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
        if hasattr(ssl, "VERIFY_X509_STRICT"):
            ctx.verify_flags &= ~ssl.VERIFY_X509_STRICT
    ctx.load_cert_chain(certfile=str(app_cert), keyfile=str(app_key))
    return ctx


# ---------------------------------------------------------------------------
# 3. On-Robot Key-Only SSH Installer Payload (executed via 101200 graphical.py)
# ---------------------------------------------------------------------------

def validate_ssh_pubkey(pubkey_line: str) -> str:
    line = pubkey_line.strip()
    if not line or "\n" in line or "\r" in line:
        raise BootstrapError("SSH public key must be a single non-empty line")
    parts = line.split()
    valid_types = (
        "ssh-ed25519", "ssh-rsa", "ecdsa-sha2-nistp256", "ecdsa-sha2-nistp384",
        "ecdsa-sha2-nistp521", "sk-ssh-ed25519@openssh.com", "sk-ecdsa-sha2-nistp256@openssh.com",
    )
    if len(parts) < 2 or parts[0] not in valid_types:
        raise BootstrapError(f"Unsupported SSH public key type: {parts[0] if parts else '<empty>'!r}")
    try:
        base64.b64decode(parts[1].encode("ascii"), validate=True)
    except Exception as exc:
        raise BootstrapError(f"Invalid base64 key blob in SSH public key: {exc}") from exc
    return line


def render_ssh_bootstrap_script(pubkey_line: str, ssh_port: int = 2222) -> str:
    """Return the ``graphical.py`` payload installed on Loona via command 101200.

    Strictly key-only OpenSSH on ``ssh_port``, using the exact ``/etc/init.d/loona_sshd``
    and ``/etc/init.d/appinit.sh`` hook expected by ``loona-robot``.
    """
    clean_pub = validate_ssh_pubkey(pubkey_line)
    port = int(ssh_port)
    if not (1 <= port <= 65535):
        raise BootstrapError(f"Invalid SSH port: {port}")

    pubkey_b64 = base64.b64encode((clean_pub + "\n").encode("utf-8")).decode("ascii")

    script = f'''# coding=utf-8
import base64
import json
import os
import shutil
import subprocess
import time
import module

PUBKEY_B64 = "{pubkey_b64}"
SSH_PORT = {port}

SSHD_CONF = """Port {port}
ListenAddress 0.0.0.0
HostKey /etc/ssh/ssh_host_rsa_key
HostKey /etc/ssh/ssh_host_ecdsa_key
HostKey /etc/ssh/ssh_host_ed25519_key
PidFile /run/sshd_loona_lab.pid
PermitRootLogin yes
PubkeyAuthentication yes
PasswordAuthentication no
PermitEmptyPasswords no
ChallengeResponseAuthentication no
AuthorizedKeysFile /home/root/.ssh/authorized_keys
StrictModes no
PrintMotd no
Subsystem sftp /usr/libexec/sftp-server
ClientAliveInterval 30
ClientAliveCountMax 10
"""

INIT_SCRIPT = """#!/bin/sh
PATH=/sbin:/bin:/usr/sbin:/usr/bin
CONF=/etc/ssh/sshd_config_loona_lab
PIDFILE=/run/sshd_loona_lab.pid
LOGFILE=/userdata/sshd_loona_lab.log
echo "$(date '+%Y-%m-%d %H:%M:%S') sshd init invoked: $1" >> /userdata/sshd_loona_lab_init.log 2>&1
case "$1" in
  start)
    mkdir -p /run/sshd /var/empty
    chmod 755 /run/sshd /var/empty
    /usr/sbin/sshd -t -f "$CONF" >/dev/null 2>&1 || exit 1
    /usr/sbin/sshd -f "$CONF" -E "$LOGFILE"
    ;;
  stop)
    if [ -f "$PIDFILE" ]; then
      kill "$(cat $PIDFILE)" 2>/dev/null
      rm -f "$PIDFILE"
    fi
    ;;
  restart)
    "$0" stop
    sleep 1
    "$0" start
    ;;
esac
exit 0
"""

APPINIT_HOOK = """
# loona_lab sshd hook
if [ -x /etc/init.d/loona_sshd ]; then
    /etc/init.d/loona_sshd start >/dev/null 2>&1 || true
fi
"""


def _write_atomic(path, content, mode):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".bootstrap.tmp"
    with open(tmp, "wb") as fp:
        fp.write(content if isinstance(content, bytes) else content.encode("utf-8"))
        fp.flush()
        os.fsync(fp.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _install_sshd():
    result = {{"ok": False, "ts": int(time.time()), "ssh_port": SSH_PORT, "steps": []}}
    try:
        # 1. Privilege-separation user required by OpenSSH 7.8p1
        passwd_txt = open("/etc/passwd", "r", encoding="utf-8", errors="ignore").read()
        if "sshd:" not in passwd_txt:
            subprocess.run(
                ["/usr/sbin/adduser", "-S", "-D", "-H", "-s", "/bin/false", "-h", "/var/empty", "sshd"],
                check=False,
            )
            result["steps"].append("added_sshd_user")

        # 2. Directories and authorized_keys (append idempotently)
        for d, m in (("/var/empty", 0o755), ("/run/sshd", 0o755), ("/home/root/.ssh", 0o700)):
            os.makedirs(d, exist_ok=True)
            os.chmod(d, m)

        pubkey_line = base64.b64decode(PUBKEY_B64).decode("utf-8").strip()
        ak_path = "/home/root/.ssh/authorized_keys"
        existing = []
        if os.path.isfile(ak_path):
            existing = [ln.strip() for ln in open(ak_path, "r", encoding="utf-8", errors="ignore") if ln.strip()]
        if pubkey_line not in existing:
            existing.append(pubkey_line)
        _write_atomic(ak_path, "\\n".join(existing) + "\\n", 0o600)
        result["steps"].append("authorized_keys_ready")

        # 3. Generate SSH host keys if missing
        if not os.path.isfile("/etc/ssh/ssh_host_ed25519_key"):
            subprocess.run(["/usr/libexec/openssh/sshd_check_keys"], check=False)
            result["steps"].append("generated_host_keys")

        # 4. Write sshd_config and init script
        _write_atomic("/etc/ssh/sshd_config_loona_lab", SSHD_CONF, 0o644)
        _write_atomic("/etc/init.d/loona_sshd", INIT_SCRIPT, 0o755)
        result["steps"].append("wrote_sshd_files")

        # 5. Syntax-check sshd config
        chk = subprocess.run(
            ["/usr/sbin/sshd", "-t", "-f", "/etc/ssh/sshd_config_loona_lab"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if chk.returncode != 0:
            raise RuntimeError("sshd -t failed: " + chk.stderr.decode("utf-8", "replace"))

        # 6. Hook /etc/init.d/appinit.sh safely with backup and sh -n validation
        appinit = "/etc/init.d/appinit.sh"
        backup = appinit + ".loona_lab_orig"
        if os.path.isfile(appinit):
            if not os.path.isfile(backup):
                shutil.copy2(appinit, backup)
            orig = open(appinit, "r", encoding="utf-8", errors="surrogateescape").read()
            if "/etc/init.d/loona_sshd" not in orig:
                patched = orig.rstrip() + "\\n" + APPINIT_HOOK
                tmp_ai = appinit + ".bootstrap.tmp"
                with open(tmp_ai, "wb") as fp:
                    fp.write(patched.encode("utf-8", "surrogateescape"))
                os.chmod(tmp_ai, 0o755)
                subprocess.run(["/bin/sh", "-n", tmp_ai], check=True)
                os.replace(tmp_ai, appinit)
                result["steps"].append("hooked_appinit")

        # 7. Start sshd immediately and sync flash
        subprocess.run(["/etc/init.d/loona_sshd", "restart"], check=True)
        subprocess.run(["/bin/sync"], check=False)
        result["ok"] = True
    except Exception as exc:
        result["error"] = str(exc)

    try:
        _write_atomic("/tmp/loona_bootstrap_ssh.json", json.dumps(result, indent=2) + "\\n", 0o644)
    except Exception:
        pass


def start():
    _ = module.Module()
    _install_sshd()
'''
    ast.parse(script, filename="graphical.py")
    return script


def build_program_zip(python_code: str, out_zip: pathlib.Path) -> bytes:
    ast.parse(python_code, filename="graphical.py")
    extend_fields = {"compatible": 2, "oth": ""}
    js_data = {
        "code_string": DEFAULT_WORKSPACE_XML,
        "python_code": python_code,
        "res": [],
        "extend_fields": extend_fields,
        "var_list": ["name"],
        "guiType": 2,
        "org_lan": "en",
        "win_height": 800.0,
    }
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("graphical.py", python_code.encode("utf-8"))
        zf.writestr("graphical.json", json.dumps(js_data, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        zf.writestr("extend_fields.json", json.dumps(extend_fields, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    return out_zip.read_bytes()


# ---------------------------------------------------------------------------
# 4. Local HTTP Range Server (emulates phone AndServer on port 23031)
# ---------------------------------------------------------------------------

def _parse_range(header: str, total: int) -> Optional[Tuple[int, int]]:
    header = header.strip()
    if not header.lower().startswith("bytes="):
        return None
    spec = header[6:].split(",", 1)[0].strip()
    if "-" not in spec:
        return None
    left, right = spec.split("-", 1)
    try:
        if left == "":
            suffix = int(right)
            if suffix <= 0:
                return None
            return max(0, total - suffix), total - 1
        start = int(left)
        end = int(right) if right else total - 1
    except ValueError:
        return None
    if start < 0 or start >= total or end < start:
        return None
    return start, min(end, total - 1)


def local_ip_for(remote_host: str) -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect((remote_host, 9))
            return s.getsockname()[0]
        finally:
            s.close()
    except OSError:
        return "127.0.0.1"


class ProgramHTTPServer:
    def __init__(self, zip_bytes: bytes, *, host: str = "0.0.0.0", port: int = 23031, file_name: str = "program.zip"):
        self.data = zip_bytes
        self.host = host
        self.port = int(port)
        self.file_name = file_name
        self.requests: List[Tuple[str, str, int]] = []
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "ProgramHTTPServer":
        outer = self

        class _Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                self._serve("GET")

            def do_HEAD(self) -> None:
                self._serve("HEAD")

            def do_POST(self) -> None:
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > 0:
                        self.rfile.read(min(n, 1024 * 1024))
                except Exception:
                    pass
                self._serve("POST")

            def _serve(self, method: str) -> None:
                parsed = urlsplit(self.path)
                if parsed.path in ("/down/connection", "/down/connection/"):
                    body = json.dumps({"ok": True}).encode("utf-8")
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Connection", "close")
                    self.end_headers()
                    if method != "HEAD":
                        self.wfile.write(body)
                    self.close_connection = True
                    outer.requests.append((method, parsed.path, 200))
                    return

                if parsed.path not in ("/down/downloadFile", "/down/downloadFile/"):
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    outer.requests.append((method, parsed.path, 404))
                    return

                qs = parse_qs(parsed.query, keep_blank_values=True)
                req_name = (qs.get("fileName") or qs.get("filename") or [""])[0]
                if req_name and pathlib.Path(req_name).name != outer.file_name:
                    self.send_response(HTTPStatus.NOT_FOUND)
                    self.send_header("Content-Length", "0")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    self.close_connection = True
                    outer.requests.append((method, parsed.path, 404))
                    return

                data = outer.data
                total = len(data)
                etag = '"' + hashlib.md5(data).hexdigest() + '"'
                rng = self.headers.get("Range")
                start, end, status = 0, total - 1, HTTPStatus.OK
                if rng:
                    pr = _parse_range(rng, total)
                    if pr is None:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{total}")
                        self.send_header("Content-Length", "0")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.close_connection = True
                        outer.requests.append((method, parsed.path, 416))
                        return
                    start, end = pr
                    status = HTTPStatus.PARTIAL_CONTENT

                chunk = data[start : end + 1] if total else b""
                self.send_response(status)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Disposition", f"attachment;filename={outer.file_name}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("ETag", etag)
                self.send_header("Content-Length", str(len(chunk)))
                if status == HTTPStatus.PARTIAL_CONTENT:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
                self.send_header("Connection", "close")
                self.end_headers()
                if method != "HEAD" and chunk:
                    self.wfile.write(chunk)
                self.close_connection = True
                outer.requests.append((method, parsed.path, int(status)))

        httpd = _Server((self.host, self.port), _Handler)
        self.port = int(httpd.server_address[1])
        self._httpd = httpd
        self._thread = threading.Thread(target=httpd.serve_forever, name="bootstrap-http", daemon=True)
        self._thread.start()
        return self

    def url_for_robot(self, robot_host: str, advertise_host: Optional[str] = None) -> str:
        ip = advertise_host or local_ip_for(robot_host)
        return f"http://{ip}:{self.port}/down/downloadFile?fileName={quote(self.file_name)}"

    def stop(self) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
            self._httpd = None
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None


# ---------------------------------------------------------------------------
# 5. Minimal Robot Client (Connect -> Auth -> 101200 Enter/Sync/Exit)
# ---------------------------------------------------------------------------

class MinimalRobotClient:
    def __init__(self, host: str, port: int, ssl_ctx: Optional[ssl.SSLContext], timeout: float = 8.0):
        self.host = host
        self.port = int(port)
        self.ssl_ctx = ssl_ctx
        self.timeout = float(timeout)
        self._sock: Optional[socket.socket] = None
        self._stop = threading.Event()
        self._send_lock = threading.Lock()
        self._cond = threading.Condition()
        self._inbox: List[Tuple[int, bytes]] = []
        self._reader: Optional[threading.Thread] = None
        self._hb: Optional[threading.Thread] = None

    def connect(self) -> "MinimalRobotClient":
        raw = socket.create_connection((self.host, self.port), timeout=self.timeout)
        if self.ssl_ctx is not None:
            sock: socket.socket = self.ssl_ctx.wrap_socket(raw, server_hostname=self.host)
        else:
            sock = raw
        sock.settimeout(0.25)
        self._sock = sock
        self._stop.clear()
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._hb = threading.Thread(target=self._hb_loop, daemon=True)
        self._reader.start()
        self._hb.start()
        return self

    def close(self) -> None:
        self._stop.set()
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        with self._cond:
            self._cond.notify_all()

    def send(self, command: int, payload: bytes = b"") -> None:
        if self._sock is None:
            raise BootstrapError("not connected")
        frame = build_frame(command, payload)
        with self._send_lock:
            self._sock.sendall(frame)

    def _read_loop(self) -> None:
        assert self._sock is not None
        try:
            while not self._stop.is_set():
                fr = read_frame(self._sock, self._stop)
                if fr is None:
                    break
                with self._cond:
                    self._inbox.append(fr)
                    self._cond.notify_all()
        except Exception:
            pass
        finally:
            self._stop.set()
            with self._cond:
                self._cond.notify_all()

    def _hb_loop(self) -> None:
        while not self._stop.wait(5.0):
            try:
                self.send(COMMAND_HEARTBEAT)
            except Exception:
                break

    def wait_for(self, command: int, timeout: float = 10.0) -> bytes:
        deadline = time.monotonic() + timeout
        with self._cond:
            while True:
                for idx, (cmd, body) in enumerate(self._inbox):
                    if cmd == command:
                        self._inbox.pop(idx)
                        return body
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError(f"timed out waiting for command {command} response")
                if self._stop.is_set():
                    raise BootstrapError("robot closed connection before responding")
                self._cond.wait(timeout=min(rem, 0.25))

    def authenticate(self, auth_id: str, guide: int, cloud_host: str) -> Dict[str, Any]:
        payload = json.dumps(
            {"id": str(auth_id), "guide": int(guide), "host": str(cloud_host)},
            separators=(",", ":"),
        ).encode("utf-8")
        self.send(COMMAND_AUTH, payload)
        raw = self.wait_for(COMMAND_AUTH, timeout=8.0)
        data = json.loads(raw.decode("utf-8", "replace"))
        ok = data.get("res") is True or str(data.get("res")).lower() == "true"
        if not ok:
            raise BootstrapError(f"robot auth rejected (guide={guide}): {data}")
        return data


def bootstrap_robot_ssh(
    *,
    robot_host: str,
    robot_port: int,
    ssl_ctx: Optional[ssl.SSLContext],
    auth_id: str,
    guide: int,
    cloud_host: str,
    pubkey_line: str,
    ssh_port: int = 2222,
    http_port: int = 23031,
    advertise_host: Optional[str] = None,
    sync_timeout: float = 25.0,
) -> Dict[str, Any]:
    script = render_ssh_bootstrap_script(pubkey_line, ssh_port=ssh_port)
    with tempfile.TemporaryDirectory(prefix="loona_boot_") as td:
        zip_bytes = build_program_zip(script, pathlib.Path(td) / "program.zip")

    srv = ProgramHTTPServer(zip_bytes, host="0.0.0.0", port=http_port).start()
    client = MinimalRobotClient(robot_host, robot_port, ssl_ctx).connect()
    try:
        try:
            auth = client.authenticate(auth_id, guide, cloud_host)
        except BootstrapError:
            if guide == 0:
                raise
            print(f"[bootstrap] auth with guide={guide} rejected; retrying with guide=0...")
            auth = client.authenticate(auth_id, 0, cloud_host)

        print(f"[bootstrap] authenticated with robot (model={auth.get('model', '?')})")

        client.send(COMMAND_PROGRAM, i32(1))
        enter_body = client.wait_for(COMMAND_PROGRAM, timeout=10.0)
        if len(enter_body) < 8:
            raise BootstrapError(f"unexpected 101200 enter response: {enter_body.hex()}")
        subtype, status = struct.unpack_from("<ii", enter_body, 0)
        if subtype != 1 or status != 0:
            raise BootstrapError(f"101200 enter failed: subtype={subtype} status={status}")
        print("[bootstrap] entered graphical-program mode (101200/1 OK)")

        url = srv.url_for_robot(robot_host, advertise_host=advertise_host)
        print(f"[bootstrap] serving key-only SSH bundle at {url}")
        sync_json = json.dumps({"url": url}, separators=(",", ":")).encode("utf-8")
        client.send(COMMAND_PROGRAM, i32(3) + sync_json)

        sync_body = client.wait_for(COMMAND_PROGRAM, timeout=sync_timeout)
        if len(sync_body) < 8:
            raise BootstrapError(f"unexpected 101200 sync response: {sync_body.hex()}")
        s_sub, s_stat = struct.unpack_from("<ii", sync_body, 0)
        if s_sub != 3 or s_stat != 0:
            raise BootstrapError(f"101200 sync/exec failed: subtype={s_sub} status={s_stat}")
        print("[bootstrap] robot downloaded and executed SSH bootstrap (101200/3 OK)")

        try:
            client.send(COMMAND_PROGRAM, i32(2))
        except Exception:
            pass

        return {
            "ok": True,
            "url": url,
            "http_requests": len(srv.requests),
            "ssh_port": ssh_port,
        }
    finally:
        client.close()
        srv.stop()


def check_tcp_open(host: str, port: int, wait_s: float = 8.0) -> bool:
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        try:
            with socket.create_connection((host, port), timeout=1.5):
                return True
        except OSError:
            time.sleep(0.5)
    return False


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(
        description="Enable persistent key-only OpenSSH on a stock Loona robot via graphical programming (101200)."
    )
    ap.add_argument("--robot", help="Robot LAN IP address (e.g. 192.168.1.50)")
    ap.add_argument("--robot-port", type=int, default=9676, help="Robot mTLS command port (default: 9676)")
    ap.add_argument("--apk", help="Path to your official Loona Android APK/XAPK (extracts assets/ssl/*.bks)")
    ap.add_argument(
        "--tls-dir",
        default=str(pathlib.Path.home() / ".cache" / "loona_hal_bootstrap" / "tls"),
        help="Cache directory for converted PEM certs",
    )
    ap.add_argument("--bcprov", help="Path to BouncyCastle bcprov-*.jar (or set LOONA_BCPROV_JAR)")
    ap.add_argument("--auth-id", help="Your KEYI account user_id for command-1 robot authentication")
    ap.add_argument("--guide", type=int, default=100, help="finish_guide value (default: 100, falls back to 0)")
    ap.add_argument("--cloud-host", default="euloona.keyirobot.cn", help="Regional KEYI cloud host (default: euloona.keyirobot.cn)")
    ap.add_argument("--pubkey", required=True, help="Path to your SSH public key (e.g. ~/.ssh/id_ed25519.pub)")
    ap.add_argument("--ssh-port", type=int, default=2222, help="Port for persistent sshd on robot (default: 2222)")
    ap.add_argument("--http-port", type=int, default=23031, help="Local HTTP port to serve program.zip (default: 23031)")
    ap.add_argument("--advertise-host", help="Explicit host LAN IP to embed in download URL (auto-detected if omitted)")
    ap.add_argument("--insecure-tls", action="store_true", help="Skip verifying robot TLS certificate chain")
    ap.add_argument("--dry-run", action="store_true", help="Build and validate the SSH bootstrap bundle locally without connecting")
    args = ap.parse_args(argv)

    pub_path = pathlib.Path(args.pubkey).expanduser()
    if not pub_path.is_file():
        print(f"ERROR: SSH public key not found: {pub_path}", file=sys.stderr)
        return 1
    pubkey_line = validate_ssh_pubkey(pub_path.read_text(encoding="utf-8"))

    if args.dry_run:
        script = render_ssh_bootstrap_script(pubkey_line, ssh_port=args.ssh_port)
        with tempfile.TemporaryDirectory(prefix="loona_dry_") as td:
            z = build_program_zip(script, pathlib.Path(td) / "program.zip")
        print(f"[dry-run] OK: generated valid graphical.py ({len(script)} bytes) and program.zip ({len(z)} bytes)")
        print(f"[dry-run] target sshd port={args.ssh_port}, key={pubkey_line.split()[0]} ...{pubkey_line[-18:]}")
        return 0

    if not args.robot or not args.auth_id:
        print("ERROR: --robot and --auth-id are required (unless using --dry-run)", file=sys.stderr)
        return 2

    app_cert, app_key, server_cert = prepare_tls_pems(
        apk_path=pathlib.Path(args.apk).expanduser().resolve() if args.apk else None,
        tls_dir=pathlib.Path(args.tls_dir).expanduser(),
        bcprov_jar=args.bcprov,
    )
    ssl_ctx = make_client_ssl_context(app_cert, app_key, server_cert, insecure=args.insecure_tls)

    res = bootstrap_robot_ssh(
        robot_host=args.robot,
        robot_port=args.robot_port,
        ssl_ctx=ssl_ctx,
        auth_id=args.auth_id,
        guide=args.guide,
        cloud_host=args.cloud_host,
        pubkey_line=pubkey_line,
        ssh_port=args.ssh_port,
        http_port=args.http_port,
        advertise_host=args.advertise_host,
    )

    print(f"[bootstrap] checking TCP {args.robot}:{args.ssh_port}...")
    reachable = check_tcp_open(args.robot, args.ssh_port, wait_s=8.0)
    if reachable:
        print(f"\nSUCCESS: OpenSSH is listening on {args.robot}:{args.ssh_port} (key-only auth).")
    else:
        print(
            f"\nWARNING: Bundle succeeded ({res['http_requests']} HTTP reqs), but port {args.ssh_port} "
            "did not respond within 8s. Wait a few seconds and retry SSH."
        )

    priv_guess = str(pub_path)[:-4] if str(pub_path).endswith(".pub") else "~/.ssh/id_ed25519"
    print(
        "\nNext, add this block to ~/.ssh/config so all loona-robot scripts work as `ssh loona`:\n\n"
        f"Host loona\n"
        f"    HostName {args.robot}\n"
        f"    Port {args.ssh_port}\n"
        f"    User root\n"
        f"    IdentityFile {priv_guess}\n"
        f"    IdentitiesOnly yes\n\n"
        "Verify with: ssh loona 'id && cat /tmp/loona_bootstrap_ssh.json'\n"
    )
    return 0 if reachable else 1


if __name__ == "__main__":
    sys.exit(main())
