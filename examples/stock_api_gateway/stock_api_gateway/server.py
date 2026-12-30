"""Multi-port SNI TLS + HTTP/1.1 streaming server and CLI for the Stock API Gateway PoC."""
from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import secrets
import signal
import socket
import ssl
import sys
import threading
import time
import traceback
import urllib.parse
from typing import Any, Dict, List, Optional, Tuple

from .botclient import BotClientServer
from .handlers import GatewayRouter, HTTPRequest, HTTPResponse
from .tls_ca import SNICertManager, ensure_root_ca, sign_server_cert

DEFAULT_DOMAINS: List[str] = [
    "euloona.keyirobot.cn",
    "usloona.keyirobot.cn",
    "apiusloona.keyirobot.cn",
    "bjloona.keyirobot.cn",
    "jploona.keyirobot.cn",
    "auloona.keyirobot.cn",
    "loonaotacdn.keyirobot.cn",
    "factory.loonaai.com",
    "joyinside.jd.com",
    "api.weatherapi.com",
    "api.openai.com",
    "generativelanguage.googleapis.com",
]


def _now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def _sock_recv(conn: socket.socket, n: int, deadline_s: float = 30.0) -> bytes:
    """Python 3.8 OpenSSL-safe recv handling transient BlockingIOError/SSLWantRead."""
    end = time.monotonic() + deadline_s
    while True:
        try:
            return conn.recv(n)
        except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
            if time.monotonic() >= end:
                raise socket.timeout("recv timed out")
            time.sleep(0.01)


def _sock_sendall(conn: socket.socket, data: bytes, deadline_s: float = 30.0) -> None:
    """Python 3.8 OpenSSL-safe sendall handling transient SSLWantWrite/BlockingIOError."""
    view = memoryview(data)
    sent = 0
    end = time.monotonic() + deadline_s
    while sent < len(view):
        try:
            n = conn.send(view[sent:])
            if n <= 0:
                raise ConnectionResetError("socket closed during send")
            sent += n
        except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
            if time.monotonic() >= end:
                raise socket.timeout("send timed out")
            time.sleep(0.01)


class AuditLogger:
    """Thread-safe JSONL audit logger with optional console summary."""

    def __init__(self, path: pathlib.Path, enabled: bool = True, console: bool = False):
        self.path = path
        self.enabled = enabled
        self.console = console
        self._lock = threading.Lock()
        if enabled:
            self.path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, event: Dict[str, Any]) -> None:
        rec = {"ts": _now_iso(), **event}
        with self._lock:
            if self.enabled:
                try:
                    with open(self.path, "a", encoding="utf-8") as fp:
                        fp.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
                except OSError:
                    pass
            if self.console:
                if "method" in event:
                    route = (event.get("meta") or {}).get("route", "")
                    print(
                        "[%s] :%s %s %s%s -> %s (%s ms) %s"
                        % (
                            rec["ts"],
                            event.get("port"),
                            event.get("method"),
                            event.get("host", ""),
                            event.get("path", ""),
                            event.get("status"),
                            event.get("duration_ms"),
                            route,
                        ),
                        flush=True,
                    )
                else:
                    print("[%s] %s %s" % (rec["ts"], event.get("service", "gw"), event.get("event", "")), flush=True)


def _read_http_request(
    conn: socket.socket,
    max_body: int = 16 * 1024 * 1024,
) -> Optional[Tuple[str, str, str, Dict[str, str], bytes]]:
    """Read one HTTP/1.1 request (Content-Length, Expect: 100-continue, or chunked)."""
    buf = bytearray()
    header_end = -1
    while header_end < 0:
        chunk = _sock_recv(conn, 8192)
        if not chunk:
            return None
        buf.extend(chunk)
        header_end = buf.find(b"\r\n\r\n")
        if len(buf) > 131072 and header_end < 0:
            raise ValueError("HTTP headers too large")

    head_bytes = bytes(buf[:header_end])
    rest = bytearray(buf[header_end + 4 :])

    lines = head_bytes.decode("iso-8859-1").split("\r\n")
    if not lines or not lines[0].strip():
        return None
    parts = lines[0].split(" ", 2)
    if len(parts) < 2:
        return None
    method = parts[0].upper()
    raw_target = parts[1]
    version = parts[2] if len(parts) > 2 else "HTTP/1.1"

    headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()

    if headers.get("expect", "").lower() == "100-continue":
        try:
            _sock_sendall(conn, b"HTTP/1.1 100 Continue\r\n\r\n")
        except OSError:
            return None

    te = headers.get("transfer-encoding", "").lower()
    if "chunked" in te:
        body = bytearray()
        while True:
            while b"\r\n" not in rest:
                c = _sock_recv(conn, 8192)
                if not c:
                    return method, raw_target, version, headers, bytes(body)
                rest.extend(c)
            nl = rest.find(b"\r\n")
            size_hex = rest[:nl].split(b";", 1)[0].strip()
            del rest[: nl + 2]
            sz = int(size_hex, 16)
            if sz == 0:
                while len(rest) < 2:
                    c = _sock_recv(conn, 1024)
                    if not c:
                        break
                    rest.extend(c)
                break
            while len(rest) < sz + 2:
                c = _sock_recv(conn, min(65536, sz + 2 - len(rest)))
                if not c:
                    break
                rest.extend(c)
            body.extend(rest[:sz])
            del rest[: sz + 2]
            if len(body) > max_body:
                raise ValueError("Chunked body exceeds limit")
        return method, raw_target, version, headers, bytes(body)

    cl = int(headers.get("content-length", "0") or "0")
    if cl > max_body:
        raise ValueError("Content-Length %d exceeds limit" % cl)
    while len(rest) < cl:
        c = _sock_recv(conn, min(65536, cl - len(rest)))
        if not c:
            break
        rest.extend(c)
    return method, raw_target, version, headers, bytes(rest[:cl])


def _write_http_response(conn: socket.socket, resp: HTTPResponse, keep_alive: bool) -> int:
    hdrs = dict(resp.headers)
    hdrs.setdefault("Server", "LoonaStockAPIGatewayPoC/0.1")
    hdrs["Connection"] = "keep-alive" if keep_alive else "close"

    if resp.stream is not None:
        hdrs.pop("Content-Length", None)
        hdrs["Transfer-Encoding"] = "chunked"
        stream_it = iter(resp.stream)
        try:
            first_chunk = next(stream_it, None)
            head = (
                "HTTP/1.1 %d %s\r\n" % (resp.status, resp.reason)
                + "".join("%s: %s\r\n" % (k, v) for k, v in hdrs.items())
                + "\r\n"
            )
            _sock_sendall(conn, head.encode("iso-8859-1"))
            total = 0
            if first_chunk:
                total += len(first_chunk)
                _sock_sendall(conn, ("%x\r\n" % len(first_chunk)).encode("ascii") + first_chunk + b"\r\n")
            for chunk in stream_it:
                if not chunk:
                    continue
                total += len(chunk)
                _sock_sendall(conn, ("%x\r\n" % len(chunk)).encode("ascii") + chunk + b"\r\n")
            _sock_sendall(conn, b"0\r\n\r\n")
            return total
        finally:
            close_fn = getattr(stream_it, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    body = resp.body or b""
    hdrs["Content-Length"] = str(len(body))
    head = (
        "HTTP/1.1 %d %s\r\n" % (resp.status, resp.reason)
        + "".join("%s: %s\r\n" % (k, v) for k, v in hdrs.items())
        + "\r\n"
    )
    _sock_sendall(conn, head.encode("iso-8859-1") + body)
    return len(body)


class TLSHTTPListener:
    def __init__(
        self,
        name: str,
        listen_host: str,
        listen_port: int,
        cert_mgr: SNICertManager,
        router: GatewayRouter,
        audit: AuditLogger,
    ):
        self.name = name
        self.listen_host = listen_host
        self.listen_port = int(listen_port)
        self.bound_port: int = self.listen_port
        self.cert_mgr = cert_mgr
        self.router = router
        self.audit = audit
        self._stop = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((self.listen_host, self.listen_port))
        self.bound_port = int(s.getsockname()[1])
        s.listen(64)
        s.settimeout(0.5)
        self._sock = s
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._accept_loop,
            name="tls-%s-%d" % (self.name, self.bound_port),
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        if self._thread:
            self._thread.join(timeout=2.0)

    def _accept_loop(self) -> None:
        while not self._stop.is_set() and self._sock:
            try:
                raw_conn, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_conn, args=(raw_conn, addr), daemon=True).start()

    def _handle_conn(self, raw_conn: socket.socket, addr: Tuple[str, int]) -> None:
        peer = "%s:%d" % (addr[0], addr[1])
        raw_conn.settimeout(10.0)
        tls_conn: Optional[ssl.SSLSocket] = None
        try:
            tls_conn = self.cert_mgr.default_ctx.wrap_socket(raw_conn, server_side=True)
            sni = getattr(tls_conn, "server_hostname", None) or ""
            tls_conn.settimeout(30.0)
            while not self._stop.is_set():
                try:
                    parsed = _read_http_request(tls_conn)
                except socket.timeout:
                    break
                if parsed is None:
                    break
                t0 = time.time()
                method, raw_target, version, headers, body = parsed
                url_p = urllib.parse.urlparse(raw_target)
                path = url_p.path or "/"
                query = dict(urllib.parse.parse_qsl(url_p.query))
                eff_sni = sni or headers.get("host", "").split(":", 1)[0]

                req = HTTPRequest(
                    method=method,
                    raw_path=raw_target,
                    path=path,
                    query=query,
                    headers=headers,
                    body=body,
                    sni=eff_sni,
                    listen_port=self.bound_port,
                    service=self.name,
                    client_addr=peer,
                )
                try:
                    resp = self.router.dispatch(req)
                except Exception as exc:
                    resp = HTTPResponse(
                        status=500,
                        reason="Internal Server Error",
                        headers={"Content-Type": "application/json"},
                        body=json.dumps({"error": str(exc)}).encode("utf-8"),
                        meta={"route": "exception", "error": traceback.format_exc()[-400:]},
                    )

                conn_hdr = headers.get("connection", "").lower()
                keep_alive = version == "HTTP/1.1" and conn_hdr != "close"
                if resp.stream is not None:
                    keep_alive = False

                client_aborted = False
                try:
                    sent_bytes = _write_http_response(tls_conn, resp, keep_alive=keep_alive)
                except (BrokenPipeError, ConnectionResetError, ssl.SSLError, OSError) as exc:
                    client_aborted = True
                    sent_bytes = 0
                    resp.meta = {**resp.meta, "client_aborted": True, "abort_reason": str(exc)[:120]}
                    keep_alive = False

                dur_ms = int((time.time() - t0) * 1000)
                self.audit.emit(
                    {
                        "service": self.name,
                        "port": self.bound_port,
                        "host": eff_sni,
                        "client": peer,
                        "method": method,
                        "path": path,
                        "x_target": headers.get("x-target", ""),
                        "status": resp.status,
                        "req_bytes": len(body),
                        "resp_bytes": sent_bytes,
                        "duration_ms": dur_ms,
                        "meta": resp.meta,
                    }
                )
                if not keep_alive or client_aborted:
                    break
        except ssl.SSLError as exc:
            err_s = str(exc)
            if "EOF" not in err_s and "BAD_LENGTH" not in err_s:
                self.audit.emit(
                    {"service": self.name, "port": self.bound_port, "client": peer, "event": "tls_error", "error": err_s}
                )
        except OSError:
            pass
        finally:
            try:
                if tls_conn:
                    tls_conn.close()
                else:
                    raw_conn.close()
            except OSError:
                pass


def _resolve_state_dir(cfg: Dict[str, Any], base_dir: pathlib.Path) -> pathlib.Path:
    raw = str(cfg.get("state_dir") or "state")
    p = pathlib.Path(raw)
    return p if p.is_absolute() else (base_dir / p).resolve()


def _load_or_create_jwt_secret(state_dir: pathlib.Path) -> str:
    p = state_dir / "jwt_secret.key"
    if p.exists():
        val = p.read_text(encoding="utf-8").strip()
        if val:
            return val
    state_dir.mkdir(parents=True, exist_ok=True)
    secret = secrets.token_urlsafe(32)
    p.write_text(secret, encoding="utf-8")
    try:
        os.chmod(str(p), 0o600)
    except OSError:
        pass
    return secret


class StockAPIGatewayServer:
    """Starts all stock Loona TLS listeners (:443/:8001/:8500/:8701/:10088) + BotClient (:5050)."""

    def __init__(self, cfg: Dict[str, Any], base_dir: pathlib.Path, console_log: bool = False):
        self.cfg = cfg
        self.state_dir = _resolve_state_dir(cfg, base_dir)
        self.certs_dir = self.state_dir / "certs"
        self.logs_dir = self.state_dir / "logs"

        log_cfg = cfg.get("logging") or {}
        self.audit = AuditLogger(
            self.logs_dir / "gateway_audit.jsonl",
            enabled=bool(log_cfg.get("audit_jsonl", True)),
            console=console_log,
        )

        tls_cfg = cfg.get("tls") or {}
        domains = list(tls_cfg.get("domains") or DEFAULT_DOMAINS)
        extra_ips = list(tls_cfg.get("extra_ips") or ["127.0.0.1"])
        validity_days = int(tls_cfg.get("validity_days", 3650))

        self.cert_mgr = SNICertManager(
            ca_cert_path=self.certs_dir / "loona_local_ca.pem",
            ca_key_path=self.certs_dir / "loona_local_ca.key",
            server_cert_path=self.certs_dir / "gateway_server.pem",
            server_key_path=self.certs_dir / "gateway_server.key",
            domains=domains,
            extra_ips=extra_ips,
            validity_days=validity_days,
        )

        listen_host = str(cfg.get("listen_host", "0.0.0.0"))
        ports = cfg.get("ports") or {}
        self.botclient = BotClientServer(
            listen_host=listen_host,
            listen_port=int(ports.get("botclient_5050", 5050)),
            accept_any_token=bool((cfg.get("robot") or {}).get("accept_any_botclient_token", True)),
            audit_cb=self.audit.emit,
        )
        jwt_secret = _load_or_create_jwt_secret(self.state_dir)
        self.router = GatewayRouter(cfg, self.botclient, self.state_dir, jwt_secret)

        self.listeners: Dict[str, TLSHTTPListener] = {}
        for name, default_port in (
            ("https_443", 443),
            ("api_8001", 8001),
            ("ai_proxy_8500", 8500),
            ("remote_8701", 8701),
            ("wakeauth_10088", 10088),
        ):
            port = int(ports.get(name, default_port))
            if port >= 0:
                self.listeners[name] = TLSHTTPListener(
                    name, listen_host, port, self.cert_mgr, self.router, self.audit
                )

    def start(self) -> None:
        self.botclient.start()
        for lst in self.listeners.values():
            lst.start()
        self.audit.emit(
            {
                "service": "gateway",
                "event": "started",
                "ports": {k: v.bound_port for k, v in self.listeners.items()},
                "botclient_port": self.botclient.bound_port,
            }
        )

    def stop(self) -> None:
        for lst in self.listeners.values():
            lst.stop()
        self.botclient.stop()
        self.audit.emit({"service": "gateway", "event": "stopped"})


def load_config(path: pathlib.Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="gateway.py",
        description="Minimal Stock Loona (1.2.82.MII_app) Full-API Gateway PoC",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ca = sub.add_parser("init-ca", help="Generate Private Root CA and multi-SAN server certificate")
    p_ca.add_argument("--config", required=True, help="Path to config JSON")
    p_ca.add_argument("--gateway-ip", action="append", default=[], help="Extra LAN IP SAN to embed in server cert")
    p_ca.add_argument("--force", action="store_true", help="Regenerate CA and server certificates")

    p_srv = sub.add_parser("serve", help="Run the multi-port TLS + BotClient :5050 API gateway")
    p_srv.add_argument("--config", required=True, help="Path to config JSON")
    p_srv.add_argument("--quiet", action="store_true", help="Suppress console request log lines")

    args = parser.parse_args(argv)
    cfg_path = pathlib.Path(args.config).resolve()
    cfg = load_config(cfg_path)
    base_dir = cfg_path.parent
    state_dir = _resolve_state_dir(cfg, base_dir)
    certs_dir = state_dir / "certs"

    if args.cmd == "init-ca":
        tls_cfg = cfg.get("tls") or {}
        domains = list(tls_cfg.get("domains") or DEFAULT_DOMAINS)
        ips = list(tls_cfg.get("extra_ips") or ["127.0.0.1"]) + list(args.gateway_ip or [])
        validity = int(tls_cfg.get("validity_days", 3650))
        ca_cert_path = certs_dir / "loona_local_ca.pem"
        ca_key_path = certs_dir / "loona_local_ca.key"
        srv_cert_path = certs_dir / "gateway_server.pem"
        srv_key_path = certs_dir / "gateway_server.key"

        ca_cert, ca_key = ensure_root_ca(ca_cert_path, ca_key_path, validity_days=validity, force=args.force)
        if args.force:
            for p in (srv_cert_path, srv_key_path):
                if p.exists():
                    p.unlink()
        sign_server_cert(
            ca_cert,
            ca_key,
            domains=domains,
            ips=ips,
            cert_path=srv_cert_path,
            key_path=srv_key_path,
            validity_days=min(validity, 1825),
            ca_cert_path=ca_cert_path,
            ca_key_path=ca_key_path,
        )
        print("Private Root CA : %s" % ca_cert_path)
        print("Server cert     : %s" % srv_cert_path)
        print("Server key      : %s" % srv_key_path)
        return 0

    srv = StockAPIGatewayServer(cfg, base_dir=base_dir, console_log=not args.quiet)
    stop_ev = threading.Event()

    def _on_signal(_signum, _frame):
        stop_ev.set()

    signal.signal(signal.SIGINT, _on_signal)
    signal.signal(signal.SIGTERM, _on_signal)

    srv.start()
    print(
        "Stock API Gateway PoC listening on %s | TLS: %s | BotClient: %d"
        % (
            cfg.get("listen_host", "0.0.0.0"),
            ", ".join("%s=:%d" % (k, v.bound_port) for k, v in srv.listeners.items()),
            srv.botclient.bound_port,
        ),
        flush=True,
    )
    print("Audit log: %s" % (srv.logs_dir / "gateway_audit.jsonl"), flush=True)
    try:
        while not stop_ev.is_set():
            stop_ev.wait(0.5)
    finally:
        srv.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
