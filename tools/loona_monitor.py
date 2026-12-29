#!/usr/bin/env python3
"""Live observability monitor & HUD for loona-hald + loona-perceptiond.

Connects to /tmp/loona_hald.sock (subscribe + get_state) and
/tmp/loona_perceptiond.sock (status) with zero external dependencies
(pure Python 3.8+ stdlib — runs directly on the robot or via SSH).

Examples:
  python3 tools/loona_monitor.py                    # live HUD + event log
  python3 tools/loona_monitor.py --once             # single status snapshot
  python3 tools/loona_monitor.py --log /tmp/run.jsonl --no-hud
"""
from __future__ import annotations

import argparse
import datetime
import json
import select
import signal
import socket
import time
from typing import Any, Dict, Optional

MODE_NAMES = {
    1: "GROUND",
    2: "FACE",
    4: "VOICE",
    6: "TALENT_SHOW",
    7: "BULLFIGHT",
    8: "SLAP_HAND",
    20: "STICKY",
    30: "FACE_TO_FACE",
    31: "PET",
    40: "LOW_BATTERY",
    60: "QUIET",
    70: "LASER",
    80: "ACCOMPANY",
    90: "GUARD",
    200: "GPT",
    600: "STORY",
    700: "EAR_ABNORMAL",
    911: "SHELL_GAME",
    912: "GAMEBALL",
    921: "SLOT_GAME",
    922: "WHACK_MOLE",
    923: "FISH_GAME",
    1000: "LAN_CONTROL",
    4000: "IMU_CALIB",
    16000: "SLEEP",
    17000: "WAKEUP",
    18000: "CHARGE_FG",
    20000: "POWEROFF",
}


def unix_rpc(sock_path: str, req: Dict[str, Any], timeout: float = 1.5) -> Optional[Dict[str, Any]]:
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(sock_path)
            s.sendall((json.dumps(req) + "\n").encode("utf-8"))
            buf = bytearray()
            deadline = time.monotonic() + timeout
            while b"\n" not in buf:
                rem = deadline - time.monotonic()
                if rem <= 0 or len(buf) > 1048576:
                    return None
                s.settimeout(rem)
                chunk = s.recv(8192)
                if not chunk:
                    break
                buf.extend(chunk)
            if not buf:
                return None
            return json.loads(bytes(buf).split(b"\n", 1)[0].decode("utf-8", "replace"))
    except (OSError, ValueError):
        return None


def fmt_ts() -> str:
    return datetime.datetime.now().strftime("%H:%M:%S.%f")[:-3]


def fmt_mode(mid: int) -> str:
    nm = MODE_NAMES.get(mid)
    return f"{mid}({nm})" if nm else str(mid)


def format_status_line(
    h: Optional[Dict[str, Any]],
    p: Optional[Dict[str, Any]],
    it: Optional[Dict[str, Any]] = None,
) -> str:
    if not h:
        return f"[{fmt_ts()}] HALD=DISCONNECTED"
    mode = fmt_mode(int(h.get("mode_id", 0)))
    st = h.get("state_id", 0)
    rsp = h.get("rsp_id", 0)
    rname = h.get("rsp_name", "")
    batt = h.get("battery_pct", -1)
    chg = h.get("charge_type", 0)
    bl = h.get("lcd_brightness", -1)
    tg = h.get("touch_gpio", -1)
    wl, wr = h.get("waist_l", 0), h.get("waist_r", 0)
    whl, whr = h.get("wheel_l", 0), h.get("wheel_r", 0)
    vf = h.get("vivideyes_frames", 0)
    tr = h.get("transitions", 0)
    ev_h = h.get("events_handled", 0)
    ev_d = h.get("events_dropped", 0)
    kws = "FULL" if h.get("th1520_fullspeed") else "1WAY"
    algs = [a.get("alg_id") for a in (h.get("active_algs") or []) if isinstance(a, dict)]

    p_str = "PERC=OFF"
    if p:
        p_str = (
            f"PERC(ev={p.get('events_sent', 0)} vivid={p.get('vivid_frames_sent', 0)} "
            f"tof_slp={int(bool(p.get('tof_sleeping')))} rec={p.get('reconnects', 0)})"
        )
    i_str = ""
    if it and it.get("ok"):
        st_i = it.get("stats") or {}
        dr = (it.get("proactive") or {}).get("drives") or {}
        i_str = (
            f" | INTENT(utt={st_i.get('utterances_processed', 0)} "
            f"cmd={st_i.get('native_commands_exec', 0)} chat={st_i.get('chat_turns_exec', 0)} "
            f"pro={st_i.get('proactive_actions_exec', 0)} err={st_i.get('errors', 0)} "
            f"barge={st_i.get('barge_ins', 0)} busy={int(bool(it.get('session_active')))} "
            f"mood={dr.get('mood', 0):.2f} play={dr.get('play', 0):.2f})"
        )
    return (
        f"[{fmt_ts()}] MODE={mode} ST={st} RSP={rsp}({rname}) | "
        f"BAT={batt}%(chg={chg}) BL={bl} T={tg} KWS={kws} | "
        f"W=({wl},{wr}) WHL=({whl},{whr}) | "
        f"TR={tr} EV={ev_h}/{ev_d} VIVID={vf} ALGS={algs} | {p_str}{i_str}"
    )


def format_event(ev: Dict[str, Any]) -> str:
    et = ev.get("event", "?")
    ts = fmt_ts()
    if et == "mode_changed":
        return (
            f"[{ts}] >>> MODE_CHANGED: {fmt_mode(int(ev.get('old_mode', 0)))} -> "
            f"{fmt_mode(int(ev.get('new_mode', 0)))} ({ev.get('mode_name', '')})"
        )
    if et == "play_rsp":
        algs = [a.get("alg_id") for a in (ev.get("algs") or []) if isinstance(a, dict)]
        return (
            f"[{ts}]  >> PLAY_RSP: mode={fmt_mode(int(ev.get('mode_id', 0)))} "
            f"st={ev.get('state_id')} rsp={ev.get('rsp_id')}({ev.get('rsp_name')}) "
            f"mp4={int(bool(ev.get('is_mp4')))} txt={int(bool(ev.get('is_txt')))} "
            f"kws_th={ev.get('wake_up_threshold')} algs={algs}"
        )
    if et == "alg_diff":
        stop_ids = [a.get("alg_id") for a in (ev.get("stop") or []) if isinstance(a, dict)]
        start_ids = [a.get("alg_id") for a in (ev.get("start") or []) if isinstance(a, dict)]
        return f"[{ts}]   * ALG_DIFF #{ev.get('alg_seq')}: stop={stop_ids} start={start_ids}"
    if et == "kws_wakeup":
        return (
            f"[{ts}] !!! KWS_WAKEUP: score={ev.get('score')} passed={ev.get('passed')} "
            f"doa={ev.get('doa_deg')}deg(has={ev.get('has_doa')}) mode={ev.get('mode_id')}"
        )
    if et == "sensor_event":
        kind = "INNER" if ev.get("is_inner") else "EVENT"
        return (
            f"[{ts}]   + {kind}: code={ev.get('code')} handled={ev.get('handled')} "
            f"param={ev.get('param_hex', '')} mode={ev.get('mode_id')} st={ev.get('state_id')}"
        )
    if et == "doa_turn":
        return f"[{ts}]  >> DOA_TURN: body_deg={ev.get('body_deg')}"
    if et == "capture_done":
        return (
            f"[{ts}]  >> CAPTURE_DONE #{ev.get('seq', 0)}: ok={ev.get('ok')} speech={ev.get('speech_detected')} "
            f"cancel={ev.get('cancelled')} voiced={ev.get('voiced_ms', 0)}ms dur={ev.get('duration_ms')}ms "
            f"peak_rms={ev.get('peak_rms')} noise={ev.get('noise_floor')} err={ev.get('err', '')}"
        )
    if et == "audio_done":
        return f"[{ts}]  >> AUDIO_DONE #{ev.get('seq', 0)}: reason={ev.get('reason', 'eof')}"
    if et == "tof_sleep":
        return f"[{ts}]   * TOF_SLEEP: sleeping={ev.get('sleeping')}"
    if et == "charge_status":
        return f"[{ts}]   * CHARGE_STATUS: ok={ev.get('ok')}"
    return f"[{ts}]   . {et}: {json.dumps(ev, ensure_ascii=False)}"


def main() -> int:
    ap = argparse.ArgumentParser(description="Live observability HUD for loona-hald + loona-perceptiond")
    ap.add_argument("--hald-socket", default="/tmp/loona_hald.sock")
    ap.add_argument("--perc-socket", default="/tmp/loona_perceptiond.sock")
    ap.add_argument("--intent-socket", default="/tmp/loona_intentd.sock")
    ap.add_argument("--poll-sec", type=float, default=2.0, help="Periodic state summary interval (seconds)")
    ap.add_argument("--once", action="store_true", help="Print one status snapshot and exit")
    ap.add_argument("--json", action="store_true", help="Print raw JSON lines")
    ap.add_argument("--log", default="", help="Optional JSONL file path to record all events and snapshots")
    ap.add_argument("--no-hud", action="store_true", help="Suppress stdout HUD (use with --log)")
    ap.add_argument("--duration", type=float, default=0.0, help="Stop automatically after N seconds (0=forever)")
    args = ap.parse_args()

    if args.once:
        h = unix_rpc(args.hald_socket, {"cmd": "get_state"})
        p = unix_rpc(args.perc_socket, {"cmd": "status"})
        it = unix_rpc(args.intent_socket, {"cmd": "status"}, timeout=1.0)
        if args.json:
            print(json.dumps({"hald": h, "perceptiond": p, "intentd": it}, ensure_ascii=False))
        else:
            print(format_status_line(h, p, it))
        return 0 if h else 1

    stop = False

    def _on_sig(_s: int, _f: Any) -> None:
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _on_sig)
    signal.signal(signal.SIGTERM, _on_sig)

    log_fp = open(args.log, "a", encoding="utf-8") if args.log else None
    t_start = time.monotonic()
    next_poll = 0.0
    sub_sock: Optional[socket.socket] = None
    rx_buf = b""

    def emit(text: str, raw_obj: Optional[Dict[str, Any]] = None) -> None:
        if not args.no_hud:
            if args.json and raw_obj is not None:
                print(json.dumps(raw_obj, ensure_ascii=False), flush=True)
            else:
                print(text, flush=True)
        if log_fp and raw_obj is not None:
            rec = dict(raw_obj)
            rec["monitor_ts"] = time.time()
            log_fp.write(json.dumps(rec, ensure_ascii=False) + "\n")
            log_fp.flush()

    try:
        while not stop:
            now = time.monotonic()
            if args.duration > 0 and (now - t_start) >= args.duration:
                break

            if sub_sock is None:
                try:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(2.0)
                    s.connect(args.hald_socket)
                    s.sendall(b'{"cmd":"subscribe"}\n')
                    s.setblocking(False)
                    sub_sock = s
                    rx_buf = b""
                    emit(f"[{fmt_ts()}] Connected to {args.hald_socket} (subscribed)", {"event": "monitor_connected"})
                except OSError:
                    time.sleep(0.5)
                    continue

            if now >= next_poll:
                next_poll = now + max(0.2, args.poll_sec)
                h = unix_rpc(args.hald_socket, {"cmd": "get_state"}, timeout=1.0)
                p = unix_rpc(args.perc_socket, {"cmd": "status"}, timeout=1.0)
                it = unix_rpc(args.intent_socket, {"cmd": "status"}, timeout=1.0)
                emit(format_status_line(h, p, it), {"event": "status_snapshot", "hald": h, "perceptiond": p, "intentd": it})

            rlist, _, _ = select.select([sub_sock], [], [], 0.25)
            if rlist:
                try:
                    chunk = sub_sock.recv(8192)
                except BlockingIOError:
                    continue
                except OSError:
                    chunk = b""
                if not chunk:
                    emit(f"[{fmt_ts()}] Sub socket closed; reconnecting...", {"event": "monitor_disconnected"})
                    try:
                        sub_sock.close()
                    except OSError:
                        pass
                    sub_sock = None
                    continue
                rx_buf += chunk
                while b"\n" in rx_buf:
                    line, rx_buf = rx_buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        ev = json.loads(line.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    if "event" in ev:
                        emit(format_event(ev), ev)
    finally:
        if sub_sock is not None:
            try:
                sub_sock.close()
            except OSError:
                pass
        if log_fp is not None:
            log_fp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
