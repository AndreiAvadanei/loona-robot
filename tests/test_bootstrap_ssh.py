#!/usr/bin/env python3
"""Offline unit & loopback tests for tools/bootstrap_ssh.py."""
from __future__ import annotations

import ast
import base64
import io
import json
import pathlib
import socket
import struct
import sys
import tempfile
import threading
import unittest
import urllib.request
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import bootstrap_ssh as B  # noqa: E402

SAMPLE_PUBKEY = (
    "ssh-ed25519 "
    + base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 " + b"A" * 32).decode("ascii")
    + " test@example"
)


class TestBootstrapSSH(unittest.TestCase):
    def test_wire_frame_roundtrip(self) -> None:
        raw = B.build_frame(101200, B.i32(3) + b'{"url":"http://127.0.0.1:23031/x"}')
        cmd, body = B.parse_frame(raw)
        self.assertEqual(cmd, 101200)
        self.assertEqual(struct.unpack_from("<i", body, 0)[0], 3)
        self.assertIn(b"http://127.0.0.1", body[4:])

    def test_pubkey_validation_rejects_bad_inputs(self) -> None:
        self.assertEqual(B.validate_ssh_pubkey(SAMPLE_PUBKEY + "\n"), SAMPLE_PUBKEY)
        for bad in ("", "not-a-key abc", "ssh-ed25519 !!!invalid!!!", SAMPLE_PUBKEY + "\nextra"):
            with self.assertRaises(B.BootstrapError):
                B.validate_ssh_pubkey(bad)

    def test_generated_payload_is_valid_key_only_python(self) -> None:
        code = B.render_ssh_bootstrap_script(SAMPLE_PUBKEY, ssh_port=2222)
        ast.parse(code, filename="graphical.py")
        self.assertIn("PasswordAuthentication no", code)
        self.assertIn("PubkeyAuthentication yes", code)
        self.assertIn("/etc/init.d/loona_sshd", code)
        self.assertIn("def start():", code)
        self.assertNotIn("44445", code)

        with tempfile.TemporaryDirectory() as td:
            zbytes = B.build_program_zip(code, pathlib.Path(td) / "program.zip")
        with zipfile.ZipFile(io.BytesIO(zbytes)) as zf:
            self.assertEqual(set(zf.namelist()), {"graphical.py", "graphical.json", "extend_fields.json"})
            self.assertEqual(zf.read("graphical.py").decode("utf-8"), code)

    def test_http_range_server_and_mock_robot_flow(self) -> None:
        # Spin up a tiny loopback mock of stock MII_app's 9676 command protocol
        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv_sock.bind(("127.0.0.1", 0))
        srv_sock.listen(1)
        robot_port = srv_sock.getsockname()[1]
        fetched: dict = {}

        def mock_robot() -> None:
            conn, _ = srv_sock.accept()
            conn.settimeout(5.0)
            stop = threading.Event()
            try:
                while True:
                    fr = B.read_frame(conn, stop)
                    if fr is None:
                        break
                    cmd, body = fr
                    if cmd == B.COMMAND_AUTH:
                        req = json.loads(body.decode("utf-8"))
                        fetched["auth"] = req
                        conn.sendall(B.build_frame(B.COMMAND_AUTH, json.dumps({"res": True, "model": "M004"}).encode()))
                    elif cmd == B.COMMAND_PROGRAM:
                        sub = struct.unpack_from("<i", body, 0)[0]
                        if sub == 1:
                            conn.sendall(B.build_frame(B.COMMAND_PROGRAM, B.i32(1) + B.i32(0)))
                        elif sub == 3:
                            url = json.loads(body[4:].decode("utf-8"))["url"]
                            # Verify Range 206 + full GET 200 just like stock MII_app
                            req_r = urllib.request.Request(url, headers={"Range": "bytes=0-15"})
                            with urllib.request.urlopen(req_r, timeout=5.0) as r1:
                                fetched["range_status"] = r1.status
                                fetched["range_len"] = len(r1.read())
                            with urllib.request.urlopen(url, timeout=5.0) as r2:
                                zdata = r2.read()
                                fetched["full_status"] = r2.status
                                fetched["zip_valid"] = zipfile.is_zipfile(io.BytesIO(zdata))
                            conn.sendall(B.build_frame(B.COMMAND_PROGRAM, B.i32(3) + B.i32(0)))
                        elif sub == 2:
                            fetched["exited"] = True
                            break
            finally:
                conn.close()
                srv_sock.close()

        thr = threading.Thread(target=mock_robot, daemon=True)
        thr.start()

        res = B.bootstrap_robot_ssh(
            robot_host="127.0.0.1",
            robot_port=robot_port,
            ssl_ctx=None,
            auth_id="999999",
            guide=100,
            cloud_host="euloona.keyirobot.cn",
            pubkey_line=SAMPLE_PUBKEY,
            ssh_port=2222,
            http_port=0,
            advertise_host="127.0.0.1",
            sync_timeout=10.0,
        )
        thr.join(timeout=5.0)

        self.assertTrue(res["ok"])
        self.assertEqual(fetched["auth"]["id"], "999999")
        self.assertEqual(fetched["range_status"], 206)
        self.assertEqual(fetched["range_len"], 16)
        self.assertEqual(fetched["full_status"], 200)
        self.assertTrue(fetched["zip_valid"])
        self.assertTrue(fetched.get("exited"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
