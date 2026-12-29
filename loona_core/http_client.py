"""Zero-dependency Python 3.8+ stdlib HTTPS/HTTP client for Loona.

Runs identically on:
  - Loona robot's built-in ``/usr/bin/python3`` (Python 3.8.12, OpenSSL 1.1.1a)
    with ZERO pip installs required
  - macOS / Linux LAN hosts (Python 3.8 – 3.14+)

Key resilience features:
  - Parallel ``/etc/resolv.conf`` UDP DNS racer + 5-minute thread-safe IPv4 cache:
    eliminates 5,000 ms per-request stalls when DHCP lists a dead primary DNS
    server before a healthy secondary (e.g. ``1.1.1.1``), while preserving full
    TLS SNI and strict certificate hostname verification against the hostname.
  - Streaming SSE line iteration (``open_stream_lines``) with eager HTTP status
    validation so upstream errors are caught BEFORE sending HTTP 200 to MII_app.
  - Multipart/form-data encoder supporting repeated keys (e.g. ``keyterms``).
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import os
import pathlib
import random
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple, Union


class HTTPError(RuntimeError):
    def __init__(self, status: int, reason: str, url: str, body: bytes):
        self.status = status
        self.reason = reason
        self.url = url
        self.body = body
        preview = body.decode("utf-8", "replace")[:240].replace("\n", " ")
        super().__init__(f"HTTP {status} {reason} for {url}: {preview}")


@dataclass
class HTTPClientResponse:
    status: int
    reason: str
    url: str
    headers: Dict[str, str]
    content: bytes

    def json(self) -> Any:
        return json.loads(self.content.decode("utf-8"))

    def raise_for_status(self) -> None:
        if self.status >= 400:
            raise HTTPError(self.status, self.reason, self.url, self.content)


_SSL_CTX_CACHE: Optional[ssl.SSLContext] = None
_DNS_LOCK = threading.Lock()
_DNS_CACHE: Dict[str, Tuple[str, float]] = {}  # host -> (ipv4, expire_monotonic)
_DNS_TTL_SECONDS = 300.0


def _default_ssl_context() -> ssl.SSLContext:
    global _SSL_CTX_CACHE
    if _SSL_CTX_CACHE is not None:
        return _SSL_CTX_CACHE

    cafile = os.environ.get("SSL_CERT_FILE", "").strip()
    if not cafile or not pathlib.Path(cafile).exists():
        for cand in (
            "/etc/ssl/certs/ca-certificates.crt",
            "/etc/ssl/cert.pem",
        ):
            if pathlib.Path(cand).exists():
                cafile = cand
                break
        else:
            try:
                import certifi  # type: ignore

                cafile = certifi.where()
            except Exception:
                cafile = ""

    if cafile and pathlib.Path(cafile).exists():
        ctx = ssl.create_default_context(cafile=cafile)
    else:
        ctx = ssl.create_default_context()
    _SSL_CTX_CACHE = ctx
    return ctx


def _read_resolv_nameservers() -> List[str]:
    servers: List[str] = []
    try:
        for line in pathlib.Path("/etc/resolv.conf").read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.split("#", 1)[0].strip()
            if line.startswith("nameserver"):
                parts = line.split()
                if len(parts) >= 2:
                    ip_s = parts[1].strip()
                    try:
                        ip_obj = ipaddress.ip_address(ip_s)
                        if ip_obj.version == 4 and ip_s not in servers:
                            servers.append(ip_s)
                    except ValueError:
                        pass
    except OSError:
        pass
    return servers


def _build_dns_a_query(host: str, txid: int) -> bytes:
    header = struct.pack("!HHHHHH", txid, 0x0100, 1, 0, 0, 0)
    qname = b"".join(bytes([len(lbl)]) + lbl.encode("ascii") for lbl in host.strip(".").split(".") if lbl) + b"\x00"
    return header + qname + struct.pack("!HH", 1, 1)  # QTYPE=A, QCLASS=IN


def _parse_dns_a_response(pkt: bytes, expected_txid: int) -> Optional[str]:
    if len(pkt) < 12:
        return None
    txid, flags, qdcount, ancount, _, _ = struct.unpack_from("!HHHHHH", pkt, 0)
    if txid != expected_txid or (flags & 0x000F) != 0 or ancount == 0:
        return None
    pos = 12
    # Skip questions
    for _ in range(qdcount):
        while pos < len(pkt):
            ln = pkt[pos]
            if ln == 0:
                pos += 1
                break
            if (ln & 0xC0) == 0xC0:
                pos += 2
                break
            pos += 1 + ln
        pos += 4  # QTYPE + QCLASS
    # Parse answers looking for first A record (type=1, class=1, rdlen=4)
    for _ in range(ancount):
        if pos >= len(pkt):
            break
        if (pkt[pos] & 0xC0) == 0xC0:
            pos += 2
        else:
            while pos < len(pkt) and pkt[pos] != 0:
                pos += 1 + pkt[pos]
            pos += 1
        if pos + 10 > len(pkt):
            break
        rtype, rclass, _ttl, rdlen = struct.unpack_from("!HHIH", pkt, pos)
        pos += 10
        if rtype == 1 and rclass == 1 and rdlen == 4 and pos + 4 <= len(pkt):
            return socket.inet_ntoa(pkt[pos : pos + 4])
        pos += rdlen
    return None


def _race_udp_dns_a(host: str, timeout: float = 1.5) -> Optional[str]:
    """Query all IPv4 nameservers in /etc/resolv.conf concurrently; return fastest A record."""
    servers = _read_resolv_nameservers()
    if len(servers) < 2:
        return None  # single resolver -> stdlib getaddrinfo is already optimal
    txid = random.randint(1, 65534)
    try:
        query = _build_dns_a_query(host, txid)
    except Exception:
        return None

    socks: List[socket.socket] = []
    try:
        for ns in servers[:4]:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setblocking(False)
            try:
                s.sendto(query, (ns, 53))
                socks.append(s)
            except OSError:
                s.close()
        deadline = time.monotonic() + timeout
        while socks and time.monotonic() < deadline:
            rem = max(0.05, deadline - time.monotonic())
            rdy, _, _ = select.select(socks, [], [], rem)
            if not rdy:
                break
            for s in rdy:
                try:
                    pkt, _ = s.recvfrom(2048)
                    ip = _parse_dns_a_response(pkt, txid)
                    if ip:
                        return ip
                except OSError:
                    pass
    finally:
        for s in socks:
            try:
                s.close()
            except OSError:
                pass
    return None


def resolve_ipv4_cached(host: str) -> str:
    """Resolve ``host`` to IPv4 with fast /etc/resolv.conf racing and 5-minute TTL cache."""
    if not host or host == "localhost":
        return "127.0.0.1"
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass

    now = time.monotonic()
    with _DNS_LOCK:
        hit = _DNS_CACHE.get(host)
        if hit and now < hit[1]:
            return hit[0]

    ip = _race_udp_dns_a(host, timeout=1.5)
    if not ip:
        try:
            infos = socket.getaddrinfo(host, 443, socket.AF_INET, socket.SOCK_STREAM)
            if infos:
                ip = str(infos[0][4][0])
        except OSError:
            ip = host

    if ip and ip != host:
        with _DNS_LOCK:
            _DNS_CACHE[host] = (ip, time.monotonic() + _DNS_TTL_SECONDS)
    return ip or host


class _PinnedIPHTTPConnection(http.client.HTTPConnection):
    """Connects TCP directly to a resolved IPv4 while preserving the original hostname in the Host header."""

    def __init__(self, host: str, port: int, *, connect_ip: str, timeout: float):
        super().__init__(host, port, timeout=timeout)
        self._connect_ip = connect_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self._connect_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self._tunnel()


class _PinnedIPHTTPSConnection(http.client.HTTPSConnection):
    """Connects TCP directly to a resolved IPv4 while keeping strict TLS SNI + cert check for ``host``."""

    def __init__(self, host: str, port: int, *, connect_ip: str, timeout: float, context: ssl.SSLContext):
        super().__init__(host, port, timeout=timeout, context=context)
        self._connect_ip = connect_ip

    def connect(self) -> None:
        raw = socket.create_connection((self._connect_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = raw
            self._tunnel()
        self.sock = self._context.wrap_socket(raw, server_hostname=self.host)


def encode_multipart(
    fields: Optional[Union[Dict[str, Any], Sequence[Tuple[str, str]]]] = None,
    files: Optional[Dict[str, Tuple[str, bytes, str]]] = None,
) -> Tuple[str, bytes]:
    """Encode ``multipart/form-data`` supporting list values (repeated keys) and binary files."""
    boundary = f"----LoonaGW{uuid.uuid4().hex}"
    parts: List[bytes] = []

    pairs: List[Tuple[str, str]] = []
    if isinstance(fields, dict):
        for k, v in fields.items():
            if isinstance(v, (list, tuple)):
                for item in v:
                    pairs.append((str(k), str(item)))
            elif v is not None:
                pairs.append((str(k), str(v)))
    elif fields:
        for k, v in fields:
            pairs.append((str(k), str(v)))

    for k, v in pairs:
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
            f"{v}\r\n".encode("utf-8")
        )

    if files:
        for field_name, (filename, payload, mime) in files.items():
            safe_fn = str(filename).replace('"', "_")
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_fn}"\r\n'
                f"Content-Type: {mime}\r\n\r\n".encode("utf-8")
                + payload
                + b"\r\n"
            )

    parts.append(f"--{boundary}--\r\n".encode("utf-8"))
    return f"multipart/form-data; boundary={boundary}", b"".join(parts)


def _open_connection(url: str, timeout: float) -> Tuple[http.client.HTTPConnection, str]:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if scheme == "https" else 80)
    target = parsed.path or "/"
    if parsed.query:
        target = f"{target}?{parsed.query}"

    connect_ip = resolve_ipv4_cached(host)
    if scheme == "https":
        conn: http.client.HTTPConnection = _PinnedIPHTTPSConnection(
            host, port, connect_ip=connect_ip, timeout=timeout, context=_default_ssl_context()
        )
    else:
        conn = _PinnedIPHTTPConnection(host, port, connect_ip=connect_ip, timeout=timeout)
    return conn, target


def _prepare_request(
    headers: Optional[Dict[str, str]],
    json_body: Any,
    data: Optional[Union[bytes, Dict[str, Any], Sequence[Tuple[str, str]]]],
    files: Optional[Dict[str, Tuple[str, bytes, str]]],
) -> Tuple[Dict[str, str], Optional[bytes]]:
    hdrs: Dict[str, str] = {"User-Agent": "Loona/1.0"}
    if headers:
        hdrs.update(headers)
    lower_keys = {k.lower() for k in hdrs}

    body: Optional[bytes] = None
    if files is not None:
        ct, body = encode_multipart(fields=data if not isinstance(data, bytes) else None, files=files)
        hdrs["Content-Type"] = ct
    elif json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        if "content-type" not in lower_keys:
            hdrs["Content-Type"] = "application/json; charset=utf-8"
    elif isinstance(data, (bytes, bytearray)):
        body = bytes(data)
    elif isinstance(data, dict):
        body = urllib.parse.urlencode(data, doseq=True).encode("utf-8")
        if "content-type" not in lower_keys:
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    elif data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        if "content-type" not in lower_keys:
            hdrs["Content-Type"] = "application/x-www-form-urlencoded"

    if body is not None and "content-length" not in lower_keys:
        hdrs["Content-Length"] = str(len(body))
    return hdrs, body


def http_request(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Any = None,
    data: Optional[Union[bytes, Dict[str, Any], Sequence[Tuple[str, str]]]] = None,
    files: Optional[Dict[str, Tuple[str, bytes, str]]] = None,
    timeout: float = 30.0,
    follow_redirects: bool = False,
    max_redirects: int = 5,
) -> HTTPClientResponse:
    """Execute one HTTP/HTTPS request (optionally following 3xx redirects) and return full response."""
    cur_url = url
    cur_method = method.upper()
    cur_json = json_body
    cur_data = data
    cur_files = files
    for _hop in range(max(1, max_redirects + 1)):
        hdrs, body = _prepare_request(headers, cur_json, cur_data, cur_files)
        conn, target = _open_connection(cur_url, timeout)
        try:
            conn.request(cur_method, target, body=body, headers=hdrs)
            resp = conn.getresponse()
            content = resp.read()
            resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
            out = HTTPClientResponse(
                status=resp.status,
                reason=resp.reason,
                url=cur_url,
                headers=resp_hdrs,
                content=content,
            )
        finally:
            conn.close()

        if follow_redirects and out.status in (301, 302, 303, 307, 308):
            loc = out.headers.get("location", "").strip()
            if not loc:
                return out
            cur_url = urllib.parse.urljoin(cur_url, loc)
            if out.status in (301, 302, 303) and cur_method not in ("GET", "HEAD"):
                cur_method = "GET"
                cur_json = None
                cur_data = None
                cur_files = None
            continue
        return out
    return out


def open_stream_lines(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Any = None,
    timeout: float = 30.0,
) -> Tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    """Open a streaming HTTP/HTTPS response and validate status < 400 eagerly."""
    hdrs, body = _prepare_request(headers, json_body, None, None)
    conn, target = _open_connection(url, timeout)
    try:
        conn.request(method.upper(), target, body=body, headers=hdrs)
        resp = conn.getresponse()
        if resp.status >= 400:
            err_body = resp.read(8192)
            conn.close()
            raise HTTPError(resp.status, resp.reason, url, err_body)
        return conn, resp
    except Exception:
        try:
            conn.close()
        except Exception:
            pass
        raise


def iter_response_lines(conn: http.client.HTTPConnection, resp: http.client.HTTPResponse) -> Iterator[str]:
    """Iterate UTF-8 lines from an open ``http.client.HTTPResponse`` and close cleanly."""
    try:
        while True:
            raw = resp.readline()
            if not raw:
                break
            yield raw.decode("utf-8", "replace").rstrip("\r\n")
    finally:
        try:
            resp.close()
        finally:
            conn.close()
