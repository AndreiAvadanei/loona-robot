"""Zero-dependency Python 3.8+ stdlib HTTP/HTTPS client with SSE & multipart support."""
from __future__ import annotations

import http.client
import json
import os
import pathlib
import ssl
import urllib.parse
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterator, Optional, Tuple


class HTTPError(RuntimeError):
    def __init__(self, status: int, reason: str, url: str, body: bytes):
        self.status = status
        self.reason = reason
        self.url = url
        self.body = body
        preview = body.decode("utf-8", "replace")[:240].replace("\n", " ")
        super().__init__("HTTP %d %s for %s: %s" % (status, reason, url, preview))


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


_SSL_CTX: Optional[ssl.SSLContext] = None


def _default_ssl_context() -> ssl.SSLContext:
    global _SSL_CTX
    if _SSL_CTX is not None:
        return _SSL_CTX
    cafile = os.environ.get("SSL_CERT_FILE", "").strip()
    if not cafile or not pathlib.Path(cafile).exists():
        for cand in ("/etc/ssl/certs/ca-certificates.crt", "/etc/ssl/cert.pem"):
            if pathlib.Path(cand).exists():
                cafile = cand
                break
        else:
            cafile = ""
    if cafile:
        ctx = ssl.create_default_context(cafile=cafile)
    else:
        ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    _SSL_CTX = ctx
    return ctx


def encode_multipart(
    fields: Dict[str, Any],
    files: Dict[str, Tuple[str, bytes, str]],
) -> Tuple[str, bytes]:
    boundary = "----LoonaPoCBoundary" + uuid.uuid4().hex
    parts = []
    for k, v in (fields or {}).items():
        vals = v if isinstance(v, (list, tuple)) else [v]
        for item in vals:
            parts.append(
                ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n" % (boundary, k, item)).encode(
                    "utf-8"
                )
            )
    for field_name, (filename, content, content_type) in (files or {}).items():
        head = (
            "--%s\r\n"
            "Content-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
            "Content-Type: %s\r\n\r\n" % (boundary, field_name, filename, content_type)
        ).encode("utf-8")
        parts.append(head + content + b"\r\n")
    parts.append(("--%s--\r\n" % boundary).encode("utf-8"))
    return "multipart/form-data; boundary=" + boundary, b"".join(parts)


def _open_connection(url: str, timeout: float) -> Tuple[http.client.HTTPConnection, str]:
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "https").lower()
    host = parsed.hostname or ""
    if not host:
        raise ValueError("Invalid URL: %s" % url)
    port = parsed.port or (443 if scheme == "https" else 80)
    target = parsed.path or "/"
    if parsed.query:
        target += "?" + parsed.query
    if scheme == "https":
        conn = http.client.HTTPSConnection(host, port, timeout=timeout, context=_default_ssl_context())
    else:
        conn = http.client.HTTPConnection(host, port, timeout=timeout)
    return conn, target


def http_request(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Any = None,
    data: Optional[Dict[str, Any]] = None,
    files: Optional[Dict[str, Tuple[str, bytes, str]]] = None,
    raw_body: Optional[bytes] = None,
    timeout: float = 30.0,
) -> HTTPClientResponse:
    req_headers: Dict[str, str] = {"User-Agent": "LoonaStockAPIGatewayPoC/0.1"}
    if headers:
        req_headers.update(headers)

    body: Optional[bytes] = raw_body
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    elif files is not None:
        ct, body = encode_multipart(data or {}, files)
        req_headers["Content-Type"] = ct
    elif data is not None:
        body = urllib.parse.urlencode(data).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

    if body is not None:
        req_headers["Content-Length"] = str(len(body))

    conn, target = _open_connection(url, timeout)
    try:
        conn.request(method.upper(), target, body=body, headers=req_headers)
        resp = conn.getresponse()
        content = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return HTTPClientResponse(
            status=resp.status,
            reason=resp.reason,
            url=url,
            headers=resp_headers,
            content=content,
        )
    finally:
        conn.close()


def open_stream_lines(
    method: str,
    url: str,
    *,
    headers: Optional[Dict[str, str]] = None,
    json_body: Any = None,
    timeout: float = 60.0,
) -> Iterator[bytes]:
    """Perform a streaming HTTP request and yield raw lines (validates status eagerly)."""
    req_headers: Dict[str, str] = {
        "User-Agent": "LoonaStockAPIGatewayPoC/0.1",
        "Accept": "text/event-stream",
    }
    if headers:
        req_headers.update(headers)

    body: Optional[bytes] = None
    if json_body is not None:
        body = json.dumps(json_body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
        req_headers["Content-Length"] = str(len(body))

    conn, target = _open_connection(url, timeout)
    conn.request(method.upper(), target, body=body, headers=req_headers)
    resp = conn.getresponse()
    if resp.status >= 400:
        err_body = resp.read()
        conn.close()
        raise HTTPError(resp.status, resp.reason, url, err_body)

    def _gen() -> Iterator[bytes]:
        try:
            while True:
                line = resp.readline()
                if not line:
                    break
                yield line
        finally:
            try:
                conn.close()
            except Exception:
                pass

    return _gen()
