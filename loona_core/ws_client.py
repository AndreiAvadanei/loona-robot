"""Zero-dependency RFC 6455 WebSocket client (Python 3.8+).

Designed specifically for Loona's ARM Cortex-A53 Python 3.8.12 runtime (zero pip
dependencies) as well as macOS/Linux hosts:
  - Uses ``http_client.resolve_ipv4_cached`` + ``_default_ssl_context`` so TLS
    connections avoid 5-second dead-DNS stalls while keeping strict SNI + cert checks.
  - Enables ``TCP_NODELAY`` for sub-20ms realtime audio frames.
  - Fast C-speed integer XOR masking (zero per-byte Python loops on ARM).
  - Full RFC 6455 framing: fragmented messages, interleaved Ping/Pong/Close
    control frames, automatic Pong responses, thread-safe sending, and Python 3.8
    OpenSSL ``SSLWantReadError`` / ``SSLWantWriteError`` retry handling.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import select
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from typing import Any, Dict, Optional, Tuple

from .http_client import _default_ssl_context, resolve_ipv4_cached

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BINARY = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


class WebSocketError(RuntimeError):
    """Raised on WebSocket handshake or protocol failures."""


def _mask_payload(payload: bytes, mask_key: bytes) -> bytes:
    """Fast stdlib RFC 6455 XOR masking using single C-level big-int XOR."""
    n = len(payload)
    if n == 0:
        return b""
    full_mask = (mask_key * ((n // 4) + 1))[:n]
    masked_int = int.from_bytes(payload, "big") ^ int.from_bytes(full_mask, "big")
    return masked_int.to_bytes(n, "big")


def build_client_frame(opcode: int, payload: bytes = b"", *, fin: bool = True, mask_key: Optional[bytes] = None) -> bytes:
    """Serialize one masked RFC 6455 client->server frame."""
    mk = mask_key if (mask_key is not None and len(mask_key) == 4) else os.urandom(4)
    first = (0x80 if fin else 0x00) | (opcode & 0x0F)
    n = len(payload)
    hdr = bytearray([first])
    if n < 126:
        hdr.append(0x80 | n)
    elif n < 65536:
        hdr.append(0x80 | 126)
        hdr.extend(struct.pack("!H", n))
    else:
        hdr.append(0x80 | 127)
        hdr.extend(struct.pack("!Q", n))
    hdr.extend(mk)
    return bytes(hdr) + _mask_payload(payload, mk)


class WebSocketClient:
    """Thread-safe RFC 6455 WebSocket client supporting ``wss://`` and ``ws://``."""

    def __init__(
        self,
        url: str,
        *,
        headers: Optional[Dict[str, str]] = None,
        connect_timeout: float = 12.0,
        ssl_context: Optional[ssl.SSLContext] = None,
    ):
        self.url = url
        self.headers = dict(headers or {})
        self.connect_timeout = float(connect_timeout)
        self.ssl_context = ssl_context

        self._sock: Optional[socket.socket] = None
        self._buf = bytearray()
        self._send_lock = threading.Lock()
        self._closed = threading.Event()
        self.close_code: Optional[int] = None
        self.close_reason: str = ""

    @property
    def is_open(self) -> bool:
        return self._sock is not None and not self._closed.is_set()

    def connect(self) -> None:
        parsed = urllib.parse.urlsplit(self.url)
        scheme = parsed.scheme.lower()
        if scheme not in ("ws", "wss"):
            raise WebSocketError(f"Unsupported WebSocket scheme: {scheme!r}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        connect_ip = resolve_ipv4_cached(host)
        raw = socket.create_connection((connect_ip, port), timeout=self.connect_timeout)
        try:
            raw.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError:
            pass

        sock: socket.socket = raw
        try:
            if scheme == "wss":
                ctx = self.ssl_context or _default_ssl_context()
                sock = ctx.wrap_socket(raw, server_hostname=host)
            sock.settimeout(self.connect_timeout)

            ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
            host_hdr = host if port in (80, 443) else f"{host}:{port}"
            req_lines = [
                f"GET {path} HTTP/1.1",
                f"Host: {host_hdr}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {ws_key}",
                "Sec-WebSocket-Version: 13",
                "User-Agent: Loona/1.0",
            ]
            for k, v in self.headers.items():
                req_lines.append(f"{k}: {v}")
            req_bytes = ("\r\n".join(req_lines) + "\r\n\r\n").encode("iso-8859-1")
            self._sendall_raw(sock, req_bytes, deadline_s=self.connect_timeout)

            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = self._recv_raw(sock, 4096, deadline_s=self.connect_timeout)
                if not chunk:
                    raise WebSocketError("Connection closed during WebSocket handshake")
                buf.extend(chunk)
                if len(buf) > 65536:
                    raise WebSocketError("WebSocket handshake headers too large")

            idx = buf.find(b"\r\n\r\n")
            head = bytes(buf[:idx]).decode("iso-8859-1")
            rest = bytes(buf[idx + 4 :])
            lines = head.split("\r\n")
            if not lines or " 101 " not in lines[0]:
                status_line = lines[0] if lines else "(empty)"
                raise WebSocketError(f"WebSocket upgrade rejected: {status_line}")

            resp_hdrs: Dict[str, str] = {}
            for ln in lines[1:]:
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    resp_hdrs[k.strip().lower()] = v.strip()

            expected_accept = base64.b64encode(
                hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
            ).decode("ascii")
            got_accept = resp_hdrs.get("sec-websocket-accept", "")
            if got_accept != expected_accept:
                raise WebSocketError(f"Invalid Sec-WebSocket-Accept header: {got_accept!r}")

            self._sock = sock
            self._buf = bytearray(rest)
            self._closed.clear()
        except Exception:
            try:
                sock.close()
            except OSError:
                pass
            raise

    @staticmethod
    def _sendall_raw(sock: socket.socket, data: bytes, deadline_s: float = 15.0) -> None:
        view = memoryview(data)
        sent = 0
        end = time.monotonic() + deadline_s
        while sent < len(view):
            try:
                n = sock.send(view[sent:])
                if n <= 0:
                    raise ConnectionResetError("socket closed during send")
                sent += n
            except (BlockingIOError, socket.timeout, ssl.SSLWantWriteError, ssl.SSLWantReadError):
                # The reader sets short timeouts on the same socket; only the deadline counts here
                if time.monotonic() >= end:
                    raise socket.timeout("WebSocket send timed out")
                time.sleep(0.005)

    @staticmethod
    def _recv_raw(sock: socket.socket, n: int, deadline_s: float = 15.0) -> bytes:
        end = time.monotonic() + deadline_s
        while True:
            rem = end - time.monotonic()
            if rem <= 0:
                raise socket.timeout("WebSocket recv timed out")
            try:
                sock.settimeout(min(0.5, max(0.02, rem)))
                return sock.recv(n)
            except socket.timeout:
                if time.monotonic() >= end:
                    raise
                continue
            except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                if time.monotonic() >= end:
                    raise socket.timeout("WebSocket recv timed out")
                time.sleep(0.005)

    def _send_frame(self, opcode: int, payload: bytes = b"") -> None:
        if self._closed.is_set() or self._sock is None:
            raise WebSocketError("WebSocket is closed")
        frame = build_client_frame(opcode, payload)
        with self._send_lock:
            if self._closed.is_set() or self._sock is None:
                raise WebSocketError("WebSocket is closed")
            self._sendall_raw(self._sock, frame, deadline_s=12.0)

    def send_text(self, text: str) -> None:
        self._send_frame(OP_TEXT, text.encode("utf-8"))

    def send_json(self, obj: Any) -> None:
        self._send_frame(OP_TEXT, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    def send_pong(self, payload: bytes = b"") -> None:
        self._send_frame(OP_PONG, payload[:125])

    def _read_exact(self, n: int, timeout: Optional[float]) -> Optional[bytes]:
        if n == 0:
            return b""
        sock = self._sock
        if sock is None:
            return None
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        while len(self._buf) < n:
            if self._closed.is_set():
                return None
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise socket.timeout("WebSocket read timed out")
                sock.settimeout(min(0.4, max(0.02, rem)))
            else:
                sock.settimeout(0.4)
            try:
                chunk = sock.recv(65536)
            except socket.timeout:
                if deadline is not None and time.monotonic() >= deadline:
                    raise
                continue
            except (BlockingIOError, ssl.SSLWantReadError, ssl.SSLWantWriteError):
                if deadline is not None and time.monotonic() >= deadline:
                    raise socket.timeout("WebSocket read timed out")
                # Wait briefly for readability without burning CPU
                try:
                    select.select([sock], [], [], 0.02)
                except Exception:
                    time.sleep(0.005)
                continue
            except OSError:
                return None
            if not chunk:
                return None
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def recv(self, timeout: Optional[float] = None) -> Optional[Tuple[int, bytes]]:
        """Read one complete RFC 6455 message ``(opcode, payload)``; returns ``None`` on EOF/Close.

        Automatically responds to incoming ``PING`` frames with ``PONG`` and reassembles
        multi-frame fragmented messages (including interleaved control frames).
        """
        msg_op: Optional[int] = None
        fragments = bytearray()

        def rest(n: int) -> Optional[bytes]:
            """The short timeout is for waiting. Once a message has begun, giving up halfway would lose our place."""
            try:
                return self._read_exact(n, None if timeout is None else max(timeout, 15.0))
            except socket.timeout:
                raise WebSocketError("The connection stalled in the middle of a message") from None

        while not self._closed.is_set():
            hdr = self._read_exact(2, timeout) if msg_op is None else rest(2)
            if hdr is None:
                return None
            b0, b1 = hdr[0], hdr[1]
            fin = (b0 & 0x80) != 0
            op = b0 & 0x0F
            masked = (b1 & 0x80) != 0
            ln = b1 & 0x7F

            if ln == 126:
                ext = rest(2)
                if ext is None:
                    return None
                ln = struct.unpack("!H", ext)[0]
            elif ln == 127:
                ext = rest(8)
                if ext is None:
                    return None
                ln = struct.unpack("!Q", ext)[0]

            mask_key = b""
            if masked:
                mk = rest(4)
                if mk is None:
                    return None
                mask_key = mk

            payload = rest(ln) if ln > 0 else b""
            if payload is None:
                return None
            if masked and payload:
                payload = _mask_payload(payload, mask_key)

            # Control frames (can appear mid-fragment per RFC 6455)
            if op == OP_PING:
                try:
                    self.send_pong(payload)
                except Exception:
                    pass
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                if len(payload) >= 2:
                    self.close_code = struct.unpack("!H", payload[:2])[0]
                    self.close_reason = payload[2:].decode("utf-8", "replace")
                else:
                    self.close_code = 1005
                    self.close_reason = ""
                self.close(send_frame=False)
                return None

            # Data frames (TEXT / BINARY / CONT)
            if op != OP_CONT:
                msg_op = op
                fragments = bytearray(payload)
            else:
                fragments.extend(payload)

            if fin:
                return (msg_op if msg_op is not None else OP_BINARY), bytes(fragments)

        return None

    def close(self, code: int = 1000, reason: str = "", *, send_frame: bool = True) -> None:
        if self._closed.is_set():
            return
        sock = self._sock
        if send_frame and sock is not None:
            try:
                body = struct.pack("!H", int(code)) + reason.encode("utf-8")[:120]
                frame = build_client_frame(OP_CLOSE, body)
                with self._send_lock:
                    self._sendall_raw(sock, frame, deadline_s=1.0)
            except Exception:
                pass
        self._closed.set()
        self._sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
