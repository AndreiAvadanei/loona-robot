"""Resilient dual-channel Unix Domain Socket client for ``loona-hald``.

Uses two separate connections to ``/tmp/loona_hald.sock``:
  1. Synchronous RPC connection (serialized via ``_rpc_lock``, safe pre-send retry,
     strict ``req_id`` matching, 2 MiB line cap).
  2. Dedicated background ``subscribe`` event stream that dispatches live
     broadcasts (``mode_changed``, ``play_rsp``, ``kws_wakeup``, ``sensor_event``,
     ``capture_done``, ``audio_done``) and resets sequence rings cleanly on
     disconnect/reconnect so restarted ``hald`` sequences never collide.

Pure Python 3.8+ standard library.
"""
from __future__ import annotations

import base64
import json
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


EventCallback = Callable[[Dict[str, Any]], None]
LogCallback = Callable[[str, str, str], None]

_MAX_LINE_BYTES = 2 * 1024 * 1024


@dataclass
class RobotRuntimeState:
    connected: bool = False
    mode_id: int = 0
    last_mode_id: int = 0
    state_id: int = 0
    rsp_id: int = 0
    rsp_name: str = ""
    battery_pct: int = 80
    charge_type: int = 0
    lcd_brightness: int = 80
    touch_gpio: int = 1
    posture: int = 0
    tts_playing: bool = False
    capturing: bool = False
    has_mic: bool = False
    sample_rate: int = 16000
    reconnects: int = 0
    personality: int = 0  # 0 calm, 1 talkative, 2 affectionate; +10 astronaut
    last_update_ts: float = 0.0
    extra: Dict[str, Any] = field(default_factory=dict)


class HaldClient:
    """Thread-safe RPC + EventBus client for ``loona-hald``."""

    def __init__(
        self,
        socket_path: str = "/tmp/loona_hald.sock",
        rpc_timeout: float = 4.0,
        log_cb: Optional[LogCallback] = None,
    ):
        self.socket_path = socket_path
        self.rpc_timeout = float(rpc_timeout)
        self._log_cb = log_cb

        self._rpc_lock = threading.Lock()
        self._rpc_sock: Optional[socket.socket] = None
        self._rpc_buf = bytearray()
        self._next_id = 1

        self._sub_lock = threading.Lock()
        self._callbacks: List[EventCallback] = []
        self._stop_ev = threading.Event()
        self._sub_thread: Optional[threading.Thread] = None
        self._sub_sock: Optional[socket.socket] = None

        self._state_lock = threading.Lock()
        self._state = RobotRuntimeState()

        # Race-free sequence event waiters + per-epoch ring (cleared on every disconnect/reconnect!)
        self._wait_cond = threading.Condition()
        self._conn_epoch = 0
        self._recent_seq_events: Dict[str, List[Dict[str, Any]]] = {}

    def _log(self, level: str, msg: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(level, "hald_client", msg)
            except Exception:
                pass

    def start(self) -> None:
        if self._sub_thread is not None and self._sub_thread.is_alive():
            return
        self._stop_ev.clear()
        self._sub_thread = threading.Thread(target=self._sub_loop, name="hald-sub", daemon=True)
        self._sub_thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        with self._wait_cond:
            self._wait_cond.notify_all()
        self._close_sub_sock()
        with self._rpc_lock:
            self._close_rpc_locked()
        if self._sub_thread is not None and self._sub_thread.is_alive():
            self._sub_thread.join(timeout=2.0)
        self._sub_thread = None

    def add_event_listener(self, cb: EventCallback) -> None:
        with self._sub_lock:
            if cb not in self._callbacks:
                self._callbacks.append(cb)

    def remove_event_listener(self, cb: EventCallback) -> None:
        with self._sub_lock:
            if cb in self._callbacks:
                self._callbacks.remove(cb)

    def state_snapshot(self) -> RobotRuntimeState:
        with self._state_lock:
            return RobotRuntimeState(
                connected=self._state.connected,
                mode_id=self._state.mode_id,
                last_mode_id=self._state.last_mode_id,
                state_id=self._state.state_id,
                rsp_id=self._state.rsp_id,
                rsp_name=self._state.rsp_name,
                battery_pct=self._state.battery_pct,
                charge_type=self._state.charge_type,
                lcd_brightness=self._state.lcd_brightness,
                touch_gpio=self._state.touch_gpio,
                posture=self._state.posture,
                tts_playing=self._state.tts_playing,
                capturing=self._state.capturing,
                has_mic=self._state.has_mic,
                sample_rate=self._state.sample_rate,
                reconnects=self._state.reconnects,
                personality=self._state.personality,
                last_update_ts=self._state.last_update_ts,
                extra=dict(self._state.extra),
            )

    def _close_rpc_locked(self) -> None:
        if self._rpc_sock is not None:
            try:
                self._rpc_sock.close()
            except OSError:
                pass
            self._rpc_sock = None
        self._rpc_buf.clear()

    def _close_sub_sock(self) -> None:
        with self._sub_lock:
            s = self._sub_sock
            self._sub_sock = None
        if s is not None:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

    def _ensure_rpc_locked(self) -> socket.socket:
        if self._rpc_sock is not None:
            return self._rpc_sock
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(self.rpc_timeout)
            s.connect(self.socket_path)
        except OSError:
            try:
                s.close()
            except OSError:
                pass
            raise
        self._rpc_sock = s
        self._rpc_buf.clear()
        return s

    def _recv_line_rpc_locked(self, sock: socket.socket, timeout: float) -> str:
        sock.settimeout(timeout)
        deadline = time.monotonic() + timeout
        while True:
            nl = self._rpc_buf.find(b"\n")
            if nl >= 0:
                raw = bytes(self._rpc_buf[:nl])
                del self._rpc_buf[: nl + 1]
                return raw.decode("utf-8", "replace")
            if len(self._rpc_buf) > _MAX_LINE_BYTES:
                raise RuntimeError("hald RPC line exceeded 2 MiB limit")
            rem = deadline - time.monotonic()
            if rem <= 0:
                raise TimeoutError(f"hald RPC timeout after {timeout:.2f}s")
            sock.settimeout(rem)
            chunk = sock.recv(65536)
            if not chunk:
                raise ConnectionResetError("hald RPC EOF")
            self._rpc_buf.extend(chunk)

    def request(
        self,
        cmd: str,
        timeout: Optional[float] = None,
        *,
        idempotent: Optional[bool] = None,
        **params: Any,
    ) -> Dict[str, Any]:
        """Send one JSON-line RPC to ``loona-hald`` and return matched reply dict."""
        eff_timeout = self.rpc_timeout if timeout is None else float(timeout)
        if idempotent is None:
            idempotent = cmd in ("ping", "get_state", "audio_status", "get_volume", "get_brightness", "get_low_battery_config", "get_deep_sleep")
        last_err: Optional[Exception] = None
        for attempt in range(2):
            with self._rpc_lock:
                req_id = self._next_id
                self._next_id += 1
                payload: Dict[str, Any] = {"id": req_id, "cmd": cmd}
                payload.update(params)
                wire = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
                sent = False
                try:
                    sock = self._ensure_rpc_locked()
                    sock.settimeout(eff_timeout)
                    sock.sendall(wire)
                    sent = True
                    deadline = time.monotonic() + eff_timeout
                    while True:
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            raise TimeoutError(f"hald RPC '{cmd}' reply mismatch timeout")
                        line = self._recv_line_rpc_locked(sock, rem)
                        obj = json.loads(line)
                        if not isinstance(obj, dict):
                            raise RuntimeError(f"Unexpected hald reply: {line[:120]}")
                        # Ignore unsolicited lines or mismatched ids cleanly
                        if "id" in obj and int(obj["id"]) != req_id:
                            continue
                        return obj
                except Exception as e:
                    last_err = e
                    self._close_rpc_locked()
                    # Only retry if the connection died BEFORE sendall OR command is idempotent
                    if attempt == 0 and (not sent or idempotent):
                        time.sleep(0.04)
                        continue
                    break
        raise RuntimeError(f"hald RPC '{cmd}' failed: {last_err}")

    # ── High-level typed RPC wrappers ────────────────────────────────────────

    def ping(self) -> bool:
        try:
            r = self.request("ping", timeout=1.5)
            return bool(r.get("ok"))
        except Exception:
            return False

    def get_state(self) -> Dict[str, Any]:
        r = self.request("get_state")
        if r.get("ok"):
            with self._state_lock:
                self._state.connected = True
                self._state.mode_id = int(r.get("mode_id", self._state.mode_id))
                self._state.last_mode_id = int(r.get("last_mode_id", self._state.last_mode_id))
                self._state.state_id = int(r.get("state_id", self._state.state_id))
                self._state.rsp_id = int(r.get("rsp_id", self._state.rsp_id))
                self._state.rsp_name = str(r.get("rsp_name", self._state.rsp_name))
                self._state.battery_pct = int(r.get("battery_pct", self._state.battery_pct))
                self._state.charge_type = int(r.get("charge_type", self._state.charge_type))
                self._state.lcd_brightness = int(r.get("lcd_brightness", self._state.lcd_brightness))
                self._state.touch_gpio = int(r.get("touch_gpio", self._state.touch_gpio))
                self._state.posture = int(r.get("posture", self._state.posture))
                self._state.personality = int(r.get("target_behavior", self._state.personality))
                self._state.last_update_ts = time.time()
        return r

    def audio_status(self) -> Dict[str, Any]:
        r = self.request("audio_status")
        if r.get("ok"):
            with self._state_lock:
                self._state.tts_playing = bool(r.get("tts_playing", False))
                self._state.capturing = bool(r.get("capturing", False))
                self._state.has_mic = bool(r.get("has_mic", False))
                self._state.sample_rate = int(r.get("sample_rate", 16000))
        return r

    def switch_mode(self, mode_id: int, param_hex: str = "", face_cooldown_ms: int = 0) -> Dict[str, Any]:
        kw: Dict[str, Any] = {"mode_id": int(mode_id)}
        if param_hex:
            kw["param_hex"] = param_hex
        if face_cooldown_ms and int(face_cooldown_ms) > 0:
            kw["face_cooldown_ms"] = int(face_cooldown_ms)
        return self.request("switch_mode", **kw)

    def switch_state(self, state_id: int) -> Dict[str, Any]:
        rep = self.request("switch_state", state_id=int(state_id))
        if rep.get("ok"):
            with self._state_lock:
                if "mode_id" in rep:
                    self._state.mode_id = int(rep["mode_id"])
                if "state_id" in rep:
                    self._state.state_id = int(rep["state_id"])
                if "rsp_id" in rep:
                    self._state.rsp_id = int(rep["rsp_id"])
        return rep

    def inject_event(self, event_code: int, param_hex: str = "") -> Dict[str, Any]:
        kw: Dict[str, Any] = {"event_code": int(event_code)}
        if param_hex:
            kw["param_hex"] = param_hex
        rep = self.request("inject_event", **kw)
        if rep.get("ok"):
            with self._state_lock:
                if "mode_id" in rep:
                    self._state.mode_id = int(rep["mode_id"])
                if "state_id" in rep:
                    self._state.state_id = int(rep["state_id"])
                if "rsp_id" in rep:
                    self._state.rsp_id = int(rep["rsp_id"])
        return rep

    def inject_inner(self, inner_code: int, **kwargs: Any) -> Dict[str, Any]:
        return self.request("inject_inner", inner_code=int(inner_code), **kwargs)

    def play_rsp(self, rsp_id: int) -> Dict[str, Any]:
        return self.request("play_rsp", rsp_id=int(rsp_id))

    def set_motors(self, manual: bool = False, background: bool = False, **kwargs: int) -> Dict[str, Any]:
        """``manual``: somebody drives by hand, so animations pause until a few seconds after the last command.
        ``background``: refused while somebody drives, while she maps or navigates, and while she was told to stay."""
        extra: Dict[str, Any] = {"manual": True} if manual else {"background": True} if background else {}
        return self.request("set_motors", **{k: int(v) for k, v in kwargs.items()}, **extra)

    def manual_drive(self, v_mps: float, w_radps: float, ttl_ms: int = 500) -> Dict[str, Any]:
        """Driving by hand: +v forward, +w to the left, corrected with the gyroscope. Stops by itself after ``ttl_ms``."""
        return self.request("manual_drive", v_mps=float(v_mps), w_radps=float(w_radps), ttl_ms=int(ttl_ms))

    def set_leds(self, left: int, right: int) -> Dict[str, Any]:
        return self.request("set_leds", left=max(0, min(100, int(left))), right=max(0, min(100, int(right))))

    def set_personality(self, behavior: Optional[int] = None, version_flag: Optional[int] = None) -> Dict[str, Any]:
        kw: Dict[str, Any] = {} if behavior is None else {"behavior": int(behavior)}
        if version_flag is not None:
            kw["version_flag"] = int(version_flag)
        return self.request("set_personality", **kw)

    def get_low_battery_config(self) -> Dict[str, Any]:
        return self.request("get_low_battery_config")

    def set_low_battery_config(self, cfg: Dict[str, Any]) -> Dict[str, Any]:
        return self.request("set_low_battery_config", config=cfg)

    def show_screen_nv12(self, path: str) -> Dict[str, Any]:
        return self.request("show_screen_nv12", path=str(path))

    def get_face_theme(self) -> Dict[str, Any]:
        return self.request("get_face_theme")

    def set_face_theme(self, **kwargs: Any) -> Dict[str, Any]:
        return self.request("set_face_theme", **kwargs)

    def randomize_face_theme(self, keep_locked: bool = True) -> Dict[str, Any]:
        return self.request("randomize_face_theme", keep_locked=bool(keep_locked))

    def get_face_preview(
        self,
        path: str = "/tmp/loona_face_preview.bmp",
        pack: str = "",
        palette: str = "",
    ) -> Dict[str, Any]:
        kw: Dict[str, Any] = {"path": str(path)}
        if pack:
            kw["pack"] = str(pack)
        if palette:
            kw["palette"] = str(palette)
        return self.request("get_face_preview", **kw)

    def pin_alg(self, alg_id: int, enable: bool = True, attr: int = 0) -> Dict[str, Any]:
        return self.request("pin_alg", idempotent=True, alg_id=int(alg_id), attr=int(attr), enable=bool(enable))

    def get_deep_sleep(self) -> bool:
        r = self.request("get_deep_sleep")
        return bool(r.get("enabled", False))

    def set_deep_sleep(self, enable: bool) -> Dict[str, Any]:
        return self.request("set_deep_sleep", idempotent=True, enable=bool(enable))

    # ── Native 50 Hz Spatial Motion & Hardware-IMU Turn RPCs ─────────────────

    def spatial_acquire(
        self,
        waist_deg: int = 30,
        *,
        pin_cliff: bool = True,
        pin_charge: bool = True,
        pin_eyes: bool = True,
    ) -> Dict[str, Any]:
        return self.request(
            "spatial_acquire",
            timeout=3.0,
            waist_deg=max(10, min(90, int(waist_deg))),
            pin_cliff=bool(pin_cliff),
            pin_charge=bool(pin_charge),
            pin_eyes=bool(pin_eyes),
        )

    def spatial_release(self, return_mode: int = 0) -> Dict[str, Any]:
        return self.request("spatial_release", timeout=3.0, return_mode=max(0, int(return_mode)))

    def spatial_drive(
        self,
        v_mps: float,
        w_radps: float,
        ttl_ms: int = 650,
        waist_deg: Optional[int] = None,
    ) -> Dict[str, Any]:
        kw: Dict[str, Any] = {
            "v_mps": float(v_mps),
            "w_radps": float(w_radps),
            "ttl_ms": max(100, min(1500, int(ttl_ms))),
        }
        if waist_deg is not None:
            kw["waist_deg"] = max(10, min(90, int(waist_deg)))
        return self.request("spatial_drive", timeout=1.5, **kw)

    def spatial_turn(self, angle_deg: float) -> Dict[str, Any]:
        return self.request("spatial_turn", timeout=1.5, angle_deg=float(angle_deg))

    def spatial_odom(self) -> Dict[str, Any]:
        return self.request("spatial_odom", timeout=1.5, idempotent=False)

    def open_mic_stream(self, timeout: float = 3.0) -> tuple:
        """Open a dedicated AF_UNIX socket subscribed exclusively to 40 ms ``mic_pcm`` frames."""
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(timeout)
            s.connect(self.socket_path)
            s.sendall(b'{"id":1,"cmd":"mic_stream"}\n')
            buf = bytearray()
            deadline = time.monotonic() + timeout
            while True:
                nl = buf.find(b"\n")
                if nl >= 0:
                    line = bytes(buf[:nl]).decode("utf-8", "replace")
                    ack = json.loads(line)
                    rem_buf = bytes(buf[nl + 1 :])
                    return s, ack, rem_buf
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("hald mic_stream handshake timeout")
                s.settimeout(rem)
                chunk = s.recv(4096)
                if not chunk:
                    raise ConnectionResetError("hald mic_stream EOF")
                buf.extend(chunk)
        except Exception:
            try:
                s.close()
            except OSError:
                pass
            raise

    def get_volume(self) -> int:
        r = self.request("get_volume")
        return int(r.get("volume", 60))

    def set_volume(self, volume: int) -> Dict[str, Any]:
        v = max(0, min(100, int(volume)))
        return self.request("set_volume", volume=v)

    def get_audio_boost(self) -> float:
        r = self.request("get_audio_boost")
        return float(r.get("audio_boost", 1.6))

    def set_audio_boost(self, boost: float) -> Dict[str, Any]:
        b = max(1.0, min(2.5, float(boost)))
        return self.request("set_audio_boost", audio_boost=round(b, 2))

    def get_brightness(self) -> int:
        r = self.request("get_brightness")
        return int(r.get("brightness", 80))

    def set_brightness(self, brightness: int) -> Dict[str, Any]:
        b = max(10, min(100, int(brightness)))
        return self.request("set_brightness", brightness=b)

    def get_kws_threshold(self) -> Dict[str, Any]:
        return self.request("get_kws_threshold")

    def set_kws_threshold(self, threshold: float) -> Dict[str, Any]:
        val = 0.0 if float(threshold) <= 0.0 else max(0.60, min(0.95, float(threshold)))
        return self.request("set_kws_threshold", threshold=round(val, 3))

    def set_wake_phrases(
        self,
        phrases: List[Dict[str, Any]],
        thresh: Optional[float] = None,
    ) -> Dict[str, Any]:
        clean: List[Dict[str, Any]] = []
        for item in phrases or []:
            if not isinstance(item, dict):
                continue
            ph = " ".join(str(item.get("phonemes") or "").strip().lower().split())
            if not ph:
                continue
            off = float(item.get("thresh_offset", 0.0) or 0.0)
            maj = 1 if item.get("major") is None else int(item.get("major"))
            clean.append(
                {
                    "phonemes": ph,
                    "thresh_offset": round(max(-0.35, min(0.35, off)), 3),
                    "major": 0 if maj == 0 else 1,
                }
            )
        if not clean:
            return {"ok": False, "applied": 0, "err": "empty phrases"}
        kw: Dict[str, Any] = {"phrases": clean}
        if thresh is not None:
            kw["thresh"] = round(max(0.35, min(0.98, float(thresh))), 3)
        return self.request("set_wake_phrases", idempotent=True, **kw)

    def play_audio_pcm(
        self,
        pcm_s16: bytes,
        sample_rate: int = 16000,
        clear: bool = True,
        cancel_ev: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """Stream arbitrary-length S16_LE mono PCM to ``loona-hald`` JACK staging mixer."""
        if not pcm_s16:
            return {"ok": False, "err": "empty_pcm"}
        if len(pcm_s16) % 2 == 1:
            pcm_s16 = pcm_s16 + b"\x00"
        # 256 KB raw (~341 KB base64) stays well within IpcServer's 2 MiB line cap
        chunk_bytes = 256_000
        last_reply: Dict[str, Any] = {"ok": False}
        for off in range(0, len(pcm_s16), chunk_bytes):
            if cancel_ev is not None and cancel_ev.is_set():
                if off > 0:
                    try:
                        self.stop_audio()
                    except Exception:
                        pass
                return {"ok": False, "err": "cancelled"}
            chunk = pcm_s16[off : off + chunk_bytes]
            b64 = base64.b64encode(chunk).decode("ascii")
            rep = self.request(
                "play_audio",
                timeout=8.0,
                idempotent=False,
                pcm_b64=b64,
                sample_rate=int(sample_rate),
                clear=(bool(clear) if off == 0 else False),
            )
            last_reply = rep
            if not rep.get("ok"):
                if off > 0:
                    try:
                        self.stop_audio()
                    except Exception:
                        pass
                with self._state_lock:
                    self._state.tts_playing = False
                return rep
            with self._state_lock:
                self._state.tts_playing = True
        # Always return the FINAL chunk's seq so audio_done matches completion of the entire clip!
        return last_reply

    def play_audio_file(self, path: str, clear: bool = True) -> Dict[str, Any]:
        rep = self.request("play_audio", idempotent=False, path=str(path), clear=bool(clear))
        if rep.get("ok"):
            with self._state_lock:
                self._state.tts_playing = True
        return rep

    def stop_audio(self) -> Dict[str, Any]:
        with self._state_lock:
            self._state.tts_playing = False
        return self.request("stop_audio", idempotent=True)

    def start_capture(
        self,
        *,
        path: str = "/tmp/loona_intent_utt.wav",
        max_ms: int = 8000,
        silence_ms: int = 650,
        start_timeout_ms: int = 5000,
        min_speech_ms: int = 200,
        rms_thresh: int = 450,
        echo_tail_ms: int = 160,
    ) -> Dict[str, Any]:
        rep = self.request(
            "start_capture",
            idempotent=False,
            path=str(path),
            max_ms=int(max_ms),
            silence_ms=int(silence_ms),
            start_timeout_ms=int(start_timeout_ms),
            min_speech_ms=int(min_speech_ms),
            rms_thresh=int(rms_thresh),
            echo_tail_ms=int(echo_tail_ms),
        )
        if rep.get("ok"):
            with self._state_lock:
                self._state.capturing = True
        return rep

    def stop_capture(self) -> Dict[str, Any]:
        with self._state_lock:
            self._state.capturing = False
        return self.request("stop_capture", idempotent=True)

    def mock_mic_speech(self, speech_ms: int = 450, silence_ms: int = 500, amp: int = 6500) -> Dict[str, Any]:
        return self.request("mock_mic_speech", speech_ms=int(speech_ms), silence_ms=int(silence_ms), amp=int(amp))

    def stop_all(self, stay: bool = False) -> Dict[str, Any]:
        """``stay``: and do not start wandering again by herself."""
        return self.request("stop", idempotent=True, stay=bool(stay))

    def stay(self, enable: bool = True) -> Dict[str, Any]:
        """Stand still until told otherwise. Talking, driving and mapping still work; afterwards she stays again."""
        return self.request("stay", idempotent=True, enable=bool(enable))

    # ── Race-free sequence event waiters (epoch-isolated across hald restarts) ─

    def wake_waiters(self) -> None:
        with self._wait_cond:
            self._wait_cond.notify_all()

    def wait_for_event_seq(
        self,
        event_name: str,
        seq: int,
        timeout: float,
        cancel_ev: Optional[threading.Event] = None,
    ) -> Optional[Dict[str, Any]]:
        """Wait for broadcast ``event_name`` matching ``seq`` (fails fast on disconnect/seq<=0)."""
        if int(seq) <= 0:
            return None
        deadline = time.monotonic() + float(timeout)
        with self._wait_cond:
            start_epoch = self._conn_epoch
            while not self._stop_ev.is_set():
                if self._conn_epoch != start_epoch:
                    return None
                ring = self._recent_seq_events.get(event_name)
                if ring:
                    for idx, item in enumerate(ring):
                        if item.get("seq") is not None and int(item["seq"]) == int(seq):
                            del ring[idx]
                            return dict(item)
                if cancel_ev is not None and cancel_ev.is_set():
                    return None
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return None
                self._wait_cond.wait(timeout=min(0.05, rem))
        return None

    # ── Background subscriber loop ───────────────────────────────────────────

    def _reset_epoch_on_disconnect(self) -> None:
        with self._state_lock:
            self._state.connected = False
            self._state.tts_playing = False
            self._state.capturing = False
        with self._wait_cond:
            self._conn_epoch += 1
            self._recent_seq_events.clear()
            self._wait_cond.notify_all()

    def _notify_waiters(self, ev_obj: Dict[str, Any]) -> None:
        ev_name = str(ev_obj.get("event", ""))
        if ev_name not in ("capture_done", "audio_done"):
            return
        with self._wait_cond:
            ring = self._recent_seq_events.setdefault(ev_name, [])
            ring.append(dict(ev_obj))
            if len(ring) > 32:
                del ring[:-32]
            self._wait_cond.notify_all()

    def _update_state_from_event(self, ev_obj: Dict[str, Any]) -> None:
        ev_name = str(ev_obj.get("event", ""))
        now = time.time()
        with self._state_lock:
            self._state.connected = True
            self._state.last_update_ts = now
            if ev_name == "mode_changed":
                if "old_mode" in ev_obj:
                    self._state.last_mode_id = int(ev_obj["old_mode"])
                if "new_mode" in ev_obj:
                    self._state.mode_id = int(ev_obj["new_mode"])
            elif ev_name == "play_rsp":
                if "mode_id" in ev_obj:
                    self._state.mode_id = int(ev_obj["mode_id"])
                if "state_id" in ev_obj:
                    self._state.state_id = int(ev_obj["state_id"])
                if "rsp_id" in ev_obj:
                    self._state.rsp_id = int(ev_obj["rsp_id"])
                if "rsp_name" in ev_obj:
                    self._state.rsp_name = str(ev_obj["rsp_name"])
            elif ev_name in ("sensor_event", "kws_wakeup"):
                if "mode_id" in ev_obj:
                    self._state.mode_id = int(ev_obj["mode_id"])
                if "state_id" in ev_obj:
                    self._state.state_id = int(ev_obj["state_id"])
                if ev_name == "sensor_event":
                    code = int(ev_obj.get("code", 0) or 0)
                    if code == 10010:
                        self._state.charge_type = 1
                    elif code == 10011:
                        self._state.charge_type = 2
                    elif code == 11010:
                        self._state.charge_type = 0
                    elif code == 10002:
                        self._state.posture = 3
                    elif code == 10003:
                        self._state.posture = 2
                    elif code == 11002:
                        self._state.posture = 0
            elif ev_name == "audio_done":
                self._state.tts_playing = False
            elif ev_name == "capture_done":
                self._state.capturing = False

    def _async_resync_state(self) -> None:
        try:
            self.get_state()
            self.audio_status()
        except Exception as e:
            self._log("WARN", f"Post-reconnect resync failed: {e}")

    def _sub_loop(self) -> None:
        backoff = 0.25
        ever_connected = False
        while not self._stop_ev.is_set():
            sock: Optional[socket.socket] = None
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(3.0)
                sock.connect(self.socket_path)
                with self._sub_lock:
                    self._sub_sock = sock
                sock.sendall(b'{"id":0,"cmd":"subscribe"}\n')
                buf = bytearray()
                subscribed = False
                backoff = 0.25

                sock.settimeout(1.0)
                while not self._stop_ev.is_set():
                    try:
                        chunk = sock.recv(65536)
                    except socket.timeout:
                        continue
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > _MAX_LINE_BYTES:
                        self._log("WARN", "Subscriber line buffer exceeded 2 MiB; reconnecting")
                        break
                    while True:
                        nl = buf.find(b"\n")
                        if nl < 0:
                            break
                        line = bytes(buf[:nl]).decode("utf-8", "replace").strip()
                        del buf[: nl + 1]
                        if not line:
                            continue
                        try:
                            obj = json.loads(line)
                        except Exception:
                            continue
                        if not isinstance(obj, dict):
                            continue
                        if not subscribed and obj.get("subscribed"):
                            subscribed = True
                            with self._state_lock:
                                self._state.connected = True
                                if ever_connected:
                                    self._state.reconnects += 1
                            with self._wait_cond:
                                self._conn_epoch += 1
                                self._recent_seq_events.clear()
                                self._wait_cond.notify_all()
                            if ever_connected:
                                self._log("INFO", "Reconnected subscriber to loona-hald; resyncing state")
                            ever_connected = True
                            threading.Thread(target=self._async_resync_state, daemon=True).start()
                            continue
                        if "event" in obj:
                            self._update_state_from_event(obj)
                            self._notify_waiters(obj)
                            with self._sub_lock:
                                cbs = list(self._callbacks)
                            for cb in cbs:
                                try:
                                    cb(obj)
                                except Exception as exc:
                                    self._log("ERROR", f"Event listener error on {obj.get('event')}: {exc}")
            except OSError as exc:
                if not self._stop_ev.is_set() and ever_connected:
                    self._log("WARN", f"Subscriber socket error ({exc}); reconnecting")
            finally:
                self._reset_epoch_on_disconnect()
                self._close_sub_sock()
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            if not self._stop_ev.is_set():
                self._stop_ev.wait(timeout=backoff)
                backoff = min(2.0, backoff * 1.5)


class PerceptionClient:
    """Persistent low-latency Unix Domain Socket RPC client for ``loona-perceptiond``."""

    def __init__(self, socket_path: str = "/tmp/loona_perceptiond.sock", timeout: float = 6.0):
        self.socket_path = socket_path
        self.timeout = float(timeout)
        self._lock = threading.Lock()
        self._sock: Optional[socket.socket] = None
        self._buf = bytearray()
        self._next_id = 1

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None
        self._buf.clear()

    def _ensure_sock_locked(self, timeout: float) -> socket.socket:
        if self._sock is not None:
            return self._sock
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            s.settimeout(timeout)
            s.connect(self.socket_path)
        except OSError:
            try:
                s.close()
            except OSError:
                pass
            raise
        self._sock = s
        self._buf.clear()
        return s

    def request(self, cmd: str, timeout: Optional[float] = None, **params: Any) -> Dict[str, Any]:
        eff = self.timeout if timeout is None else float(timeout)
        idempotent = cmd in ("status", "get_tof", "face_status")
        last_err: Optional[Exception] = None
        for attempt in range(2):
            with self._lock:
                rid = self._next_id
                self._next_id += 1
                payload: Dict[str, Any] = {"id": rid, "cmd": cmd}
                payload.update(params)
                wire = (json.dumps(payload, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")
                sent = False
                try:
                    s = self._ensure_sock_locked(eff)
                    s.settimeout(eff)
                    s.sendall(wire)
                    sent = True
                    deadline = time.monotonic() + eff
                    while True:
                        nl = self._buf.find(b"\n")
                        if nl >= 0:
                            line = bytes(self._buf[:nl]).decode("utf-8", "replace")
                            del self._buf[: nl + 1]
                            obj = json.loads(line)
                            if isinstance(obj, dict) and "id" in obj and int(obj["id"]) != rid:
                                continue
                            return obj
                        if len(self._buf) > _MAX_LINE_BYTES:
                            raise RuntimeError("perceptiond reply too large")
                        rem = deadline - time.monotonic()
                        if rem <= 0:
                            raise TimeoutError(f"perceptiond RPC '{cmd}' timed out")
                        s.settimeout(rem)
                        chunk = s.recv(16384)
                        if not chunk:
                            raise ConnectionResetError("perceptiond EOF")
                        self._buf.extend(chunk)
                except Exception as exc:
                    last_err = exc
                    self._close_locked()
                    if attempt == 0 and (not sent or idempotent):
                        time.sleep(0.02)
                        continue
                    break
        raise RuntimeError(f"perceptiond RPC '{cmd}' failed: {last_err}")

    def status(self) -> Dict[str, Any]:
        return self.request("status", timeout=2.0)

    def get_tof(self) -> Dict[str, Any]:
        return self.request("get_tof", timeout=1.5)

    def inject_tof(
        self,
        distances_mm: List[int],
        statuses: List[int],
        *,
        valid: bool = True,
        sc: Optional[int] = None,
        dock_visible: bool = False,
        dock_x: float = 0.0,
        dock_y: float = 0.0,
    ) -> Dict[str, Any]:
        kw: Dict[str, Any] = {
            "d": [int(x) for x in distances_mm[:64]],
            "s": [int(x) for x in statuses[:64]],
            "valid": bool(valid),
            "dock_visible": bool(dock_visible),
            "dock_x": float(dock_x),
            "dock_y": float(dock_y),
        }
        if sc is not None:
            kw["sc"] = int(sc)
        return self.request("inject_tof", timeout=2.0, **kw)

    def capture_snapshot(self, path: str = "/tmp/loona_cam_snap.jpg", quality: int = 82) -> Dict[str, Any]:
        return self.request("capture_snapshot", timeout=5.0, path=str(path), quality=int(quality))

    def camera_stream(self, enable: bool, path: str = "/tmp/loona_cam_live.jpg", fps: int = 10, quality: int = 72) -> Dict[str, Any]:
        return self.request("camera_stream", timeout=3.0, enable=bool(enable), path=str(path), fps=int(fps), quality=int(quality))

    def h264_stream(
        self,
        enable: bool,
        socket: str = "/tmp/loona_cam_h264.sock",
        resolution: str = "800x600",
        fps: int = 20,
    ) -> Dict[str, Any]:
        res = "1600x1200" if str(resolution) == "1600x1200" else "800x600"
        return self.request(
            "h264_stream",
            timeout=3.0,
            enable=bool(enable),
            socket=str(socket),
            resolution=res,
            fps=max(5, min(30, int(fps))),
        )

    def face_register(self, uid: str, timeout_ms: int = 15000, role: int = -1) -> Dict[str, Any]:
        kw: Dict[str, Any] = {"uid": str(uid), "timeout_ms": int(timeout_ms)}
        if 0 <= int(role) <= 4:
            kw["role"] = int(role)
        return self.request("face_register", timeout=max(5.0, timeout_ms / 1000.0 + 4.0), **kw)

    def face_delete(self, uid: str) -> Dict[str, Any]:
        return self.request("face_delete", timeout=4.0, uid=str(uid))

    def face_status(self) -> Dict[str, Any]:
        return self.request("face_status", timeout=3.0)

    def reload_face_roles(self, path: str = "") -> Dict[str, Any]:
        kw: Dict[str, Any] = {}
        if path:
            kw["path"] = str(path)
        return self.request("reload_face_roles", timeout=3.0, **kw)

    def prepare_suspend(self, suspend: bool) -> Dict[str, Any]:
        return self.request("prepare_suspend", timeout=5.0, suspend=bool(suspend))
