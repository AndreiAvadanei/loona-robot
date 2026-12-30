"""Local plain-TCP BotClient wakeup & heartbeat server (port 5050).

Replaces ``<region>loona.keyirobot.cn:5050`` completely.
Wire format:
  [uint32 LE length = 4 + len(body)][uint32 LE cmd][body bytes]
Commands:
  1 = onconnected (robot -> server JSON: {"sn": "...", "token": "..."})
  2 = wakeup (server -> robot; robot replies with wakeup ack)
  4 = heartbeat (8 bytes total: length=4, cmd=4; echoed back verbatim)
"""
from __future__ import annotations

import json
import socket
import struct
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple


def pack_frame(cmd: int, body: bytes = b"") -> bytes:
    return struct.pack("<II", 4 + len(body), cmd) + body


def recv_exact(sock: socket.socket, n: int) -> Optional[bytes]:
    buf = bytearray()
    while len(buf) < n:
        try:
            chunk = sock.recv(n - len(buf))
        except socket.timeout:
            continue
        except OSError:
            return None
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


class RobotSession:
    def __init__(self, conn_id: int, sock: socket.socket, peer: Tuple[str, int]):
        self.conn_id = conn_id
        self.sock = sock
        self.peer = "%s:%d" % (peer[0], peer[1])
        self.sn: str = ""
        self.token: str = ""
        self.connected_at: float = time.time()
        self.last_heartbeat_at: Optional[float] = None
        self.heartbeat_count: int = 0
        self.wakeup_responses: List[Dict[str, Any]] = []
        self._send_lock = threading.Lock()

    def send_frame(self, cmd: int, body: bytes = b"") -> bool:
        frame = pack_frame(cmd, body)
        with self._send_lock:
            try:
                self.sock.sendall(frame)
                return True
            except OSError:
                return False


class BotClientServer:
    """Persistent plain-TCP server replacing KEYI's wakeup/heartbeat port 5050."""

    def __init__(
        self,
        listen_host: str,
        listen_port: int,
        accept_any_token: bool = True,
        audit_cb: Optional[Callable[[Dict[str, Any]], None]] = None,
    ):
        self.listen_host = listen_host
        self.listen_port = int(listen_port)
        self.bound_port: int = self.listen_port
        self.accept_any_token = accept_any_token
        self.audit_cb = audit_cb
        self._valid_tokens: Set[str] = set()
        self._tokens_lock = threading.Lock()
        self._sessions: Dict[int, RobotSession] = {}
        self._sessions_lock = threading.Lock()
        self._next_id = 0
        self._stop = threading.Event()
        self._sock: Optional[socket.socket] = None
        self._thread: Optional[threading.Thread] = None

    def register_wake_token(self, token: str) -> None:
        with self._tokens_lock:
            self._valid_tokens.add(token)
            if len(self._valid_tokens) > 256:
                self._valid_tokens.pop()

    def _is_token_allowed(self, token: str) -> bool:
        if self.accept_any_token:
            return True
        with self._tokens_lock:
            return token in self._valid_tokens

    def start(self) -> None:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((self.listen_host, self.listen_port))
        self.bound_port = int(sock.getsockname()[1])
        sock.listen(16)
        sock.settimeout(0.5)
        self._sock = sock
        self._stop.clear()
        self._thread = threading.Thread(target=self._accept_loop, name="botclient-5050", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._sock:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        with self._sessions_lock:
            for s in list(self._sessions.values()):
                try:
                    s.sock.close()
                except OSError:
                    pass
            self._sessions.clear()
        if self._thread:
            self._thread.join(timeout=2.0)

    def _emit(self, event: Dict[str, Any]) -> None:
        if self.audit_cb:
            try:
                self.audit_cb(event)
            except Exception:
                pass

    def _accept_loop(self) -> None:
        while not self._stop.is_set() and self._sock:
            try:
                conn, addr = self._sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with self._sessions_lock:
                self._next_id += 1
                cid = self._next_id
                sess = RobotSession(cid, conn, addr)
                self._sessions[cid] = sess
            threading.Thread(
                target=self._handle_client,
                args=(sess,),
                name="botclient-conn-%d" % cid,
                daemon=True,
            ).start()

    def _handle_client(self, sess: RobotSession) -> None:
        sess.sock.settimeout(1.0)
        self._emit({"service": "botclient_5050", "event": "connect", "conn_id": sess.conn_id, "peer": sess.peer})
        try:
            while not self._stop.is_set():
                hdr = recv_exact(sess.sock, 8)
                if not hdr:
                    break
                length, cmd = struct.unpack("<II", hdr)
                if length < 4 or length > 1024 * 1024:
                    self._emit(
                        {
                            "service": "botclient_5050",
                            "event": "bad_frame",
                            "conn_id": sess.conn_id,
                            "length": length,
                            "cmd": cmd,
                        }
                    )
                    break
                body_len = length - 4
                body = recv_exact(sess.sock, body_len) if body_len > 0 else b""
                if body is None:
                    break

                if cmd == 1:
                    try:
                        obj = json.loads(body.decode("utf-8"))
                    except Exception:
                        obj = {}
                    sess.sn = str(obj.get("sn", ""))
                    sess.token = str(obj.get("token", ""))
                    ok = self._is_token_allowed(sess.token)
                    self._emit(
                        {
                            "service": "botclient_5050",
                            "event": "onconnected",
                            "conn_id": sess.conn_id,
                            "sn": sess.sn,
                            "token_valid": ok,
                        }
                    )
                    if not ok:
                        break
                elif cmd == 4:
                    sess.last_heartbeat_at = time.time()
                    sess.heartbeat_count += 1
                    sess.send_frame(4, b"")
                    self._emit(
                        {
                            "service": "botclient_5050",
                            "event": "heartbeat",
                            "conn_id": sess.conn_id,
                            "sn": sess.sn,
                            "count": sess.heartbeat_count,
                        }
                    )
                elif cmd == 2:
                    text = body.decode("utf-8", "replace")
                    sess.wakeup_responses.append({"ts": time.time(), "body": text})
                    self._emit(
                        {
                            "service": "botclient_5050",
                            "event": "wakeup_ack",
                            "conn_id": sess.conn_id,
                            "sn": sess.sn,
                            "body": text,
                        }
                    )
                else:
                    self._emit(
                        {
                            "service": "botclient_5050",
                            "event": "unknown_cmd",
                            "conn_id": sess.conn_id,
                            "cmd": cmd,
                            "body_len": len(body),
                        }
                    )
        finally:
            try:
                sess.sock.close()
            except OSError:
                pass
            with self._sessions_lock:
                self._sessions.pop(sess.conn_id, None)
            self._emit({"service": "botclient_5050", "event": "disconnect", "conn_id": sess.conn_id, "sn": sess.sn})

    def send_wakeup(self, payload: str = "wakeup") -> int:
        raw = payload.encode("utf-8")
        sent = 0
        with self._sessions_lock:
            sessions = list(self._sessions.values())
        for s in sessions:
            if s.send_frame(2, raw):
                sent += 1
        return sent
