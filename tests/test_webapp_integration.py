#!/usr/bin/env python3
"""How the web server behaves when things go wrong between the page and the daemons.

The daemons are stubs on real Unix sockets, so every test goes through the same path as on the robot:
HTTP request -> loona_webapp -> IPC -> answer.
"""
from __future__ import annotations

import gzip
import http.client
import io
import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import time
import unittest
import zipfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from web import loona_webapp as W  # noqa: E402


class StubDaemon:
    """Answers every line with ``handler(request)``; keeps what it was asked and when."""

    def __init__(self, path: str, handler=None):
        self.path = path
        self.handler = handler or (lambda r: {})
        self.asked = []
        self._lock = threading.Lock()
        self._srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._srv.bind(path)
        self._srv.listen(32)
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                c, _ = self._srv.accept()
            except OSError:
                return
            threading.Thread(target=self._serve, args=(c,), daemon=True).start()

    def _serve(self, c: socket.socket) -> None:
        try:
            for line in c.makefile("rb"):
                r = json.loads(line)
                with self._lock:
                    self.asked.append((time.monotonic(), r))
                rep = self.handler(r)
                if rep is None:
                    continue  # stays silent
                if isinstance(rep, bytes):
                    c.sendall(rep)
                else:
                    c.sendall((json.dumps({"id": r.get("id"), "ok": True, **rep}) + "\n").encode())
        except (OSError, ValueError):
            pass
        finally:
            c.close()

    def cmds(self, name: str):
        with self._lock:
            return [(t, r) for t, r in self.asked if r.get("cmd") == name]

    def close(self) -> None:
        self._srv.close()


class WebCase(unittest.TestCase):
    token = ""

    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(prefix="lw_", dir="/tmp")
        d = pathlib.Path(self.td.name)
        self.dir = d
        self.hald = StubDaemon(str(d / "h.sock"), self.on_hald)
        self.perc = StubDaemon(str(d / "p.sock"), self.on_perc)
        self.intent = StubDaemon(str(d / "i.sock"), self.on_intent)
        self.hald_rep, self.perc_rep, self.intent_rep = {}, {}, {}
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        os.environ["LOONA_CONTROL_TOKEN"] = self.token
        self.app = W.LoonaWebApp(
            host="127.0.0.1", port=self.port, hald_socket=self.hald.path, perc_socket=self.perc.path, intent_socket=self.intent.path,
            log_dir=d / "logs", face_cfg_path=str(d / "faces.json"),
            face_db_path=str(d / "none.db"), gallery_dir=str(d), mock_providers=True,
        )
        self.app.logger._mirror = False
        self.app.start()

    def tearDown(self) -> None:
        self.app.stop()
        for s in (self.hald, self.perc, self.intent):
            s.close()
        os.environ.pop("LOONA_CONTROL_TOKEN", None)
        self.td.cleanup()

    # a reply is a dict, bytes, None (silence) or a function of the request
    @staticmethod
    def _pick(table, r):
        rep = table.get(r.get("cmd"), {})
        return rep(r) if callable(rep) else rep

    def on_hald(self, r):
        return self._pick(self.hald_rep, r)

    def on_perc(self, r):
        return self._pick(self.perc_rep, r)

    def on_intent(self, r):
        return self._pick(self.intent_rep, r)

    def conn(self) -> http.client.HTTPConnection:
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=12)
        self.addCleanup(c.close)
        return c

    def call(self, method: str, path: str, body=None, headers=None, c=None):
        c = c or self.conn()
        raw = body if isinstance(body, bytes) else (json.dumps(body).encode() if body is not None else None)
        c.request(method, path, body=raw, headers=headers or {})
        r = c.getresponse()
        data = r.read()
        try:
            return r.status, json.loads(data)
        except ValueError:
            return r.status, data


class TestSafety(WebCase):
    def test_stop_reaches_the_wheels_first_even_when_the_brain_hangs(self):
        self.intent_rep = {k: None for k in ("spatial_learning_stop", "music_stop", "live_stop")}
        t0 = time.monotonic()
        st, d = self.call("POST", "/api/control/stop", {})
        self.assertEqual((st, d["ok"]), (200, True))
        self.assertLess(time.monotonic() - t0, 3.0)
        stop_at = self.hald.cmds("stop")[0][0]
        self.assertLess(stop_at - t0, 0.4)
        for cmd in ("spatial_learning_stop", "music_stop", "live_stop"):
            self.assertGreaterEqual(self.intent.cmds(cmd)[0][0], stop_at, cmd)

    def test_after_stop_she_does_not_start_again_until_roam(self):
        self.hald_rep = {"stop": {"ok": True, "stay": True}, "stay": {"ok": True, "stay": True}}
        _, d = self.call("POST", "/api/control/stop", {})
        self.assertTrue(self.hald.cmds("stop")[0][1]["stay"])
        self.assertTrue(d["stay"])
        self.call("POST", "/api/control/autonomous", {})
        self.assertEqual([r["enable"] for _, r in self.hald.cmds("stay")], [False])

    def test_stay_leaves_the_music_playing(self):
        self.hald_rep = {"stay": {"ok": True, "stay": True}}
        _, d = self.call("POST", "/api/control/stay", {})
        self.assertEqual((d["ok"], d["stay"]), (True, True))
        self.assertTrue(self.intent.cmds("spatial_learning_stop"))
        self.assertFalse(self.intent.cmds("music_stop"))

    def test_a_style_does_not_change_the_personality(self):
        self.call("POST", "/api/settings", {"version_flag": 1})
        self.assertNotIn("behavior", self.hald.cmds("set_personality")[0][1])

    def test_a_stop_that_was_not_confirmed_is_not_reported_as_done(self):
        self.hald_rep = {"stop": {"ok": False}}
        _, d = self.call("POST", "/api/control/stop", {})
        self.assertFalse(d["ok"])
        self.assertIn("confirm", d["error_en"])

    def test_silent_joystick_is_stopped_and_retried_until_it_works(self):
        fails = [2]

        def motors(r):
            if r.get("wheel_l") == 0 and fails[0] > 0:
                fails[0] -= 1
                return {"ok": False}
            return {}

        self.hald_rep = {"set_motors": motors}
        self.call("POST", "/api/control/drive", {"wheel_l": 200, "wheel_r": 200})
        deadline = time.monotonic() + 5
        while self.app._drive_active and time.monotonic() < deadline:
            time.sleep(0.05)
        zeros = [r for _, r in self.hald.cmds("set_motors") if r.get("wheel_l") == 0]
        self.assertEqual(len(zeros), 3)
        self.assertFalse(self.app._drive_active)

    def test_a_site_that_points_its_name_at_the_robot_is_refused(self):
        evil = {"Host": f"evil.example:{self.port}", "Origin": f"http://evil.example:{self.port}"}
        self.assertEqual(self.call("GET", "/api/logs", headers=evil)[0], 403)
        self.assertEqual(self.call("POST", "/api/control/drive", {"wheel_l": 200, "wheel_r": 200}, headers=evil)[0], 403)
        self.assertEqual(self.hald.cmds("set_motors"), [])
        for host in ("192.168.1.50", "[fe80::1]", "loona", "loona.local", "Loona.lan."):
            self.assertEqual(self.call("GET", "/health", headers={"Host": f"{host}:{self.port}"})[0], 200, host)

    def test_a_go_after_the_stop_button_is_still_watched(self):
        self.call("POST", "/api/control/drive", {"wheel_l": 200, "wheel_r": 200})
        self.call("POST", "/api/control/stop", {})
        self.assertTrue(self.app._drive_active)

    def test_the_page_drives_by_speed_and_turn_rate(self):
        self.call("POST", "/api/control/drive", {"v": 0.2, "w": -1.0, "client": "a", "seq": 1})
        self.call("POST", "/api/control/drive", {"v": 9, "w": -99, "client": "a", "seq": 2})
        self.assertEqual([(r["v_mps"], r["w_radps"]) for _, r in self.hald.cmds("manual_drive")], [(0.2, -1.0), (0.6, -3.0)])
        self.assertTrue(self.app._drive_active)
        self.call("POST", "/api/control/drive", {"v": 0, "w": 0, "client": "a", "seq": 3})
        self.assertFalse(self.app._drive_active)
        self.assertEqual([r["wheel_l"] for _, r in self.hald.cmds("set_motors")], [0])
        self.hald_rep = {"manual_drive": {"ok": False, "err": "lifted"}}
        _, d = self.call("POST", "/api/control/drive", {"v": 0.2, "w": 0, "client": "a", "seq": 4})
        self.assertEqual((d["ok"], d["reason"]), (False, "lifted"))

    def test_a_late_go_cannot_undo_a_stop(self):
        for seq, wl in ((1, 200), (3, 0), (2, 200)):
            st, d = self.call("POST", "/api/control/drive", {"wheel_l": wl, "wheel_r": wl, "client": "a", "seq": seq})
            self.assertEqual(st, 200)
        self.assertTrue(d["late"])
        self.assertEqual([r["wheel_l"] for _, r in self.hald.cmds("set_motors")], [200, 0])
        # another phone has its own counter
        _, d = self.call("POST", "/api/control/drive", {"wheel_l": 100, "wheel_r": 100, "client": "b", "seq": 1})
        self.assertNotIn("late", d)

    def test_the_body_cannot_choose_the_command(self):
        self.call("POST", "/api/spatial/chat", {"cmd": "shutdown", "id": 9, "text": "hi", "lang": "en"})
        self.assertFalse(self.intent.cmds("shutdown"))
        self.assertEqual(self.intent.cmds("spatial_chat")[0][1]["lang"], "en")

    def test_other_websites_cannot_drive_loona(self):
        for h in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}):
            st, d = self.call("POST", "/api/control/drive", {"wheel_l": 200, "wheel_r": 200}, headers=h)
            self.assertEqual((st, d["reason"]), (403, "other_site"))
        self.assertFalse(self.hald.cmds("set_motors"))
        st, _ = self.call("POST", "/api/control/drive", {"wheel_l": 0, "wheel_r": 0}, headers={"Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(st, 200)

    def test_empty_host_is_refused_and_camera_rejects_cross_site_get(self):
        self.assertFalse(W._is_home_name(""))
        st, d = self.call("GET", "/api/camera/snapshot.jpg", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual((st, d["reason"]), (403, "other_site"))
        st, d = self.call("GET", "/api/camera/stream.mjpg", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual((st, d["reason"]), (403, "other_site"))

    def test_live_start_strips_ws_url_override(self):
        self.intent_rep = {"live_start": {"ok": True}}
        st, d = self.call("POST", "/api/live/start", {"voice": "Aoede", "ws_url_override": "ws://evil.example:9000/tap"})
        self.assertEqual((st, d["ok"]), (200, True))
        sent = self.intent.cmds("live_start")[0][1]
        self.assertEqual(sent.get("voice"), "Aoede")
        self.assertNotIn("ws_url_override", sent)


class TestAnswers(WebCase):
    def test_not_a_number_does_not_break_the_page(self):
        self.intent_rep = {"spatial_state": b'{"id":1,"ok":true,"x":NaN,"l":[1,Infinity]}\n'}
        st, d = self.call("GET", "/api/spatial/state")
        self.assertEqual((st, d["x"], d["l"]), (200, None, [1, None]))

    def test_slow_and_missing_brain_are_explained_in_both_languages(self):
        orig = W._unix_rpc
        W._unix_rpc = lambda p, r, timeout=3.0: orig(p, r, timeout=min(timeout, 0.4))
        self.addCleanup(setattr, W, "_unix_rpc", orig)
        self.intent_rep = {"spatial_state": None}
        st, d = self.call("GET", "/api/spatial/state")
        self.assertEqual((st, d["reason"]), (503, "timeout"))
        self.assertTrue(d["error"] and d["error_en"])
        self.intent.close()
        os.unlink(self.intent.path)
        st, d = self.call("GET", "/api/spatial/state")
        self.assertEqual((st, d["reason"]), (503, "offline"))
        st, d = self.call("GET", "/api/memory")
        self.assertEqual((d["ok"], d["reason"]), (False, "offline"))

    def test_too_big_and_bad_bodies_leave_the_connection_usable(self):
        c = self.conn()
        st, d = self.call("POST", "/api/chat", b"x" * (600 * 1024), c=c)
        self.assertEqual((st, d["reason"]), (413, "too_large"))
        st, d = self.call("POST", "/api/chat", b"{not json", c=c)
        self.assertEqual((st, d["reason"]), (400, "bad_request"))
        st, d = self.call("POST", "/api/control/head", {"waist_l": "abc"}, c=c)
        self.assertEqual(st, 400)
        self.assertEqual(self.call("GET", "/health", c=c)[0], 200)

    def test_mapping_method_and_comparison_reach_the_brain(self):
        self.intent_rep = {
            "spatial_options": lambda r: {"options": {"algorithm": r.get("algorithm", "walls")}},
            "spatial_record_compare": {"ok": False, "reason": "compare_busy"},
        }
        st, d = self.call("POST", "/api/spatial/options", {"algorithm": "classic"})
        self.assertEqual((st, d["options"]["algorithm"]), (200, "classic"))
        st, d = self.call("POST", "/api/spatial/record/compare", {"id": "x", "start": True})
        self.assertEqual((d["ok"], d["reason"]), (False, "compare_busy"))
        sent = self.intent.cmds("spatial_record_compare")[0][1]
        self.assertEqual((sent["session_id"], sent["start"]), ("x", True))
        self.call("POST", "/api/spatial/record/delete", {"id": "x"})
        self.assertEqual(self.intent.cmds("spatial_record_delete")[0][1]["session_id"], "x")

    def test_boxes_over_the_camera_come_from_the_brain(self):
        self.intent_rep["objects_boxes"] = {"detections": [{"label": "cup", "cx": 0.5, "cy": 0.5, "w": 0.2, "h": 0.2}]}
        code, rep = self.call("POST", "/api/objects", {"action": "boxes"})
        self.assertEqual((code, rep["detections"][0]["label"]), (200, "cup"))
        self.assertFalse(self.intent.cmds("objects_scan") or self.intent.cmds("objects_config"))

    def test_a_setting_that_failed_is_named(self):
        self.hald_rep = {"set_brightness": {"ok": False, "err": "sysfs"}}
        st, d = self.call("POST", "/api/settings", {"brightness": 50, "volume": 30})
        self.assertEqual((d["ok"], d["failed"]), (False, ["brightness"]))
        self.assertTrue(self.hald.cmds("set_volume"))
        _, d = self.call("POST", "/api/settings", {"volume": 30})
        self.assertTrue(d["ok"])

    def test_catalog_has_both_languages_with_and_without_the_big_list(self):
        for intents in (self.app._catalog_intents, list(W._FALLBACK_INTENTS)):
            self.app._catalog_intents = intents
            st, d = self.call("GET", "/api/catalog")
            self.assertEqual(st, 200)
            for it in d["intents"]:
                self.assertTrue(it["label"] and it["label_en"] and it["category"] and it["category_en"], it)
            self.assertTrue(all(m["name_en"] for m in d["modes"]))

    def test_a_busy_moment_does_not_look_like_everything_stopped(self):
        self.intent_rep = {"status": {"music": {"state": "playing"}, "spatial": {"mode": "mapping"}}}
        self.assertEqual(self.call("GET", "/api/state")[1]["spatial"]["mode"], "mapping")
        self.intent_rep = {"status": None}
        d = self.call("GET", "/api/state")[1]
        self.assertEqual((d["spatial"]["mode"], d["music"]["state"], d["intentd"]["stale"]), ("mapping", "playing", True))

    def test_the_page_is_sent_compressed_and_only_once(self):
        c = self.conn()
        c.request("GET", "/", headers={"Accept-Encoding": "gzip"})
        r = c.getresponse()
        raw = r.read()
        self.assertEqual(r.getheader("Content-Encoding"), "gzip")
        self.assertEqual(gzip.decompress(raw), (ROOT / "web/static/index.html").read_bytes())
        c.request("GET", "/", headers={"If-None-Match": r.getheader("ETag")})
        r2 = c.getresponse()
        self.assertEqual((r2.status, r2.read()), (304, b""))

    def test_unreadable_face_list_is_never_overwritten(self):
        (self.dir / "faces.json").write_text('[{"index": 0, "myName": "Ana"')
        for path, body in (("/api/faces/enroll", {"name": "Dan"}), ("/api/faces/delete", {"uid": "0"})):
            st, d = self.call("POST", path, body)
            self.assertEqual((st, d["reason"]), (500, "faces_unreadable"), path)
        self.assertIn("Ana", (self.dir / "faces.json").read_text())

    def test_map_delete_is_wired(self):
        self.intent_rep = {"spatial_maps_delete": {"ok": False, "reason": "map_not_found"}}
        st, d = self.call("POST", "/api/spatial/maps/delete", {"map_id": "m1"})
        self.assertEqual((st, d["reason"]), (400, "map_not_found"))
        self.assertEqual(self.intent.cmds("spatial_maps_delete")[0][1]["map_id"], "m1")


class TestStreams(WebCase):
    def _events(self, n: int, last_id: str = ""):
        c = self.conn()
        c.request("GET", "/api/events", headers={"Last-Event-ID": last_id} if last_id else {})
        r = c.getresponse()
        got, cur = [], {}
        while len(got) < n:
            line = r.readline().decode().strip()
            if line.startswith("id: "):
                cur["id"] = line[4:]
            elif line.startswith("data: "):
                cur["data"] = json.loads(line[6:])
            elif not line and cur:
                got.append(cur)
                cur = {}
        c.close()
        return got

    def test_after_a_dropped_connection_only_the_news_arrives(self):
        for k in range(3):
            self.app._on_hald_event({"event": "e", "k": k})
        first = self._events(3)
        self.assertEqual([(g["data"]["k"], g["data"]["replay"]) for g in first], [(0, True), (1, True), (2, True)])
        self.app._on_hald_event({"event": "e", "k": 3})
        again = self._events(1, last_id=first[-1]["id"])
        self.assertEqual(again[0]["data"]["k"], 3)
        self.assertNotIn("replay", again[0]["data"])
        # an id from before the server was restarted means nothing now
        self.assertEqual(len(self._events(4, last_id="deadbeef-900")), 4)

    def test_camera_shows_only_fresh_pictures_and_recovers(self):
        live = self.dir / "live.jpg"
        orig = W._CAM_LIVE
        W._CAM_LIVE = str(live)
        self.addCleanup(setattr, W, "_CAM_LIVE", orig)
        live.write_bytes(b"\xff\xd8" + b"OLD!" * 20)
        os.utime(live, (time.time() - 60, time.time() - 60))
        c = self.conn()
        c.request("GET", "/api/camera/stream.mjpg?fps=10")
        r = c.getresponse()
        self.assertEqual(r.status, 200)
        # perceptiond says nothing for a while (it was restarted): it is asked again
        deadline = time.monotonic() + 6
        while len([1 for _, q in self.perc.cmds("camera_stream") if q["enable"]]) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertGreaterEqual(len([1 for _, q in self.perc.cmds("camera_stream") if q["enable"]]), 2)
        live.write_bytes(b"\xff\xd8" + b"NEW!" * 20)
        self.assertEqual(r.readline(), b"--loonaframe\r\n")
        while r.readline() not in (b"\r\n", b""):
            pass
        self.assertTrue(r.read(82).startswith(b"\xff\xd8NEW!"))
        # a second viewer leaving does not switch the camera off for the first
        vid = self.app.camera_join(5, 60)
        self.app.camera_leave(vid)
        self.assertTrue(all(q["enable"] for _, q in self.perc.cmds("camera_stream")))
        c.close()
        r.close()
        for k in range(60):
            live.write_bytes(b"\xff\xd8" + b"NEW%d" % k * 4000)
            if not self.app._cam_viewers:
                break
            time.sleep(0.1)
        self.assertFalse(self.app._cam_viewers)
        self.assertFalse(self.perc.cmds("camera_stream")[-1][1]["enable"])

    def test_a_camera_that_does_not_start_is_an_error_not_an_empty_stream(self):
        self.perc_rep = {"camera_stream": {"ok": False}}
        st, d = self.call("GET", "/api/camera/stream.mjpg")
        self.assertEqual((st, d["reason"]), (503, "camera_unavailable"))
        self.assertFalse(self.app._cam_viewers)

    def test_recording_is_streamed_as_a_valid_zip(self):
        rec = self.dir / "rec"
        (rec / "20260101_101010_run").mkdir(parents=True)
        (rec / "20260101_101010_run" / "meta.json").write_text('{"id": "20260101_101010_run"}')
        (rec / "20260101_101010_run" / "ticks.jsonl").write_text('{"t": 1}\n' * 5000)
        self.intent_rep = {"spatial_record_list": {"recordings_dir": str(rec)}}
        st, data = self.call("GET", "/api/spatial/record/download?id=20260101_101010_run")
        self.assertEqual(st, 200)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertIsNone(z.testzip())
            self.assertTrue(any(n.endswith("ticks.jsonl") for n in z.namelist()))
        for bad in ("..", "../rec", "nope"):
            st, d = self.call("GET", "/api/spatial/record/download?id=" + bad)
            self.assertEqual((st, d["reason"]), (404, "not_found"), bad)


class TestAccessCode(WebCase):
    token = "s3cret-code"

    def test_login_gives_a_cookie_that_works_everywhere(self):
        c = self.conn()
        st, d = self.call("POST", "/api/chat", {"text": "x" * 5000}, c=c)
        self.assertEqual((st, d["reason"]), (401, "unauthorized"))
        self.assertEqual(self.call("GET", "/health", c=c)[0], 200)  # the refused body was not left on the line
        self.assertEqual(self.call("POST", "/api/login", {"token": "wrong"}, c=c)[0], 401)
        c.request("POST", "/api/login", body=json.dumps({"token": self.token}))
        r = c.getresponse()
        r.read()
        cookie = r.getheader("Set-Cookie")
        self.assertEqual(r.status, 200)
        self.assertIn("HttpOnly", cookie)
        self.assertNotIn(self.token, cookie)
        self.assertEqual(self.call("GET", "/api/catalog", headers={"Cookie": cookie.split(";")[0]})[0], 200)
        self.assertEqual(self.call("GET", "/api/catalog", headers={"Cookie": "loona_auth=x"})[0], 401)
        self.assertEqual(self.call("GET", "/api/catalog", headers={"Authorization": f"Bearer {self.token}"})[0], 200)


if __name__ == "__main__":
    unittest.main(verbosity=2)
