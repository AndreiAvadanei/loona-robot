"""Family Face Directory & live recognition tracker for loona-robot (Python 3.8 stdlib).

Reads the stock-compatible ``/userdata/MII/config/face_call_cfg`` JSON file (supporting both the
modern array format and legacy ``{"face_call": <int>}`` format), maps ``loona-perceptiond``
``30005`` (4-byte LE UID) and ``32005..36005`` (role) sensor events to real family names/roles,
generates warm RO/EN name greetings, and formats live family context for Chat & Live Voice prompts.
"""
from __future__ import annotations

import json
import pathlib
import struct
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from .languages import resolve_lang_code
from .locale_loader import get_locale_pack

FACE_ROLES: List[Dict[str, Any]] = [
    {"index": 0, "name": "Papa", "ro": "Tata", "en": "Dad", "label": "Tata (Papa)", "label_en": "Dad (Papa)", "event_code": 32005},
    {"index": 1, "name": "Mama", "ro": "Mama", "en": "Mum", "label": "Mama", "label_en": "Mom (Mama)", "event_code": 33005},
    {"index": 2, "name": "Kiddo", "ro": "Copil", "en": "Child", "label": "Copil (Kiddo)", "label_en": "Child (Kiddo)", "event_code": 34005},
    {"index": 3, "name": "Buddy", "ro": "Amic", "en": "Buddy", "label": "Amic (Buddy)", "label_en": "Buddy", "event_code": 35005},
    {"index": 4, "name": "Friend", "ro": "Prieten", "en": "Friend", "label": "Prieten (Friend)", "label_en": "Friend", "event_code": 36005},
]

ROLE_CODE_TO_INDEX: Dict[int, int] = {int(r["event_code"]): int(r["index"]) for r in FACE_ROLES}


def role_info(role_index: int) -> Dict[str, Any]:
    idx = max(0, min(len(FACE_ROLES) - 1, int(role_index)))
    return FACE_ROLES[idx]


def parse_face_call_cfg_data(raw: Any) -> Tuple[List[Dict[str, Any]], bool]:
    """Parse decoded JSON from ``face_call_cfg``.

    Returns ``(entries, valid)``. Supports:
      - Modern list of ``{"index": int, "myName": str, "callingName": str, "callingNameIndex": 0..4, ...}``
      - Legacy stock dict ``{"face_call": <int>}`` (1 -> Mama, 2 -> Kiddo, else -> Papa for index 0)
    """
    if isinstance(raw, list):
        out: List[Dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            out.append(dict(item))
        return out, True
    if isinstance(raw, dict) and "face_call" in raw:
        try:
            lv = int(raw.get("face_call", 0))
        except (TypeError, ValueError):
            lv = 0
        ridx = lv if lv in (1, 2) else 0
        ri = role_info(ridx)
        return (
            [
                {
                    "index": 0,
                    "myName": "",
                    "callingName": ri["name"],
                    "callingNameIndex": ridx,
                    "birthday": "",
                    "gender": "",
                    "likeColor": {},
                    "luckyNum": "",
                    "otherInfo": "",
                }
            ],
            True,
        )
    return [], False


def decode_uid_from_param_hex(param_hex: str) -> Optional[int]:
    """Decode a 4-byte little-endian face UID from ``loona-hald`` event ``param_hex``."""
    s = str(param_hex or "").strip()
    if len(s) != 8:
        return None
    try:
        raw = bytes.fromhex(s)
        uid = int(struct.unpack("<i", raw)[0])
        return uid if uid >= 0 else None
    except (ValueError, struct.error):
        return None


class FamilyDirectory:
    """Thread-safe family roster & live face-recognition state backed by ``face_call_cfg``."""

    def __init__(self, face_cfg_path: pathlib.Path = pathlib.Path("/userdata/MII/config/face_call_cfg")) -> None:
        self.face_cfg_path = pathlib.Path(face_cfg_path)
        self._lock = threading.Lock()
        self._mtime_ns: int = -1
        self._entries: List[Dict[str, Any]] = []
        self._by_uid: Dict[int, Dict[str, Any]] = {}
        self._last_seen: Optional[Dict[str, Any]] = None
        self._seen_by_uid: Dict[int, Dict[str, Any]] = {}
        self._last_uid_mono: float = 0.0
        self.reload(force=True)

    def _entry_to_member(self, entry: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        raw_idx = entry.get("index")
        try:
            uid = int(raw_idx)
        except (TypeError, ValueError):
            return None
        if uid < 0:
            return None
        try:
            ridx = int(entry.get("callingNameIndex", 4))
        except (TypeError, ValueError):
            ridx = 4
        ri = role_info(ridx)
        name = " ".join(str(entry.get("myName") or "").split()).strip()[:40]
        return {
            "uid": uid,
            "name": name,
            "role": str(entry.get("callingName") or ri["name"]),
            "role_index": ri["index"],
            "role_ro": ri["ro"],
            "role_en": ri["en"],
        }

    def reload(self, *, force: bool = False) -> None:
        """Reload ``face_call_cfg`` if missing/modified (or unconditionally when ``force=True``)."""
        try:
            st = self.face_cfg_path.stat()
            mtime_ns = int(getattr(st, "st_mtime_ns", int(st.st_mtime * 1e9)))
        except OSError:
            with self._lock:
                if self._mtime_ns != -2:
                    self._mtime_ns = -2
                    self._entries = []
                    self._by_uid = {}
            return

        with self._lock:
            if not force and mtime_ns == self._mtime_ns:
                return

        try:
            raw = json.loads(self.face_cfg_path.read_text(encoding="utf-8"))
        except Exception:
            return
        entries, valid = parse_face_call_cfg_data(raw)
        if not valid:
            return
        by_uid: Dict[int, Dict[str, Any]] = {}
        for e in entries:
            m = self._entry_to_member(e)
            if m is not None:
                by_uid[m["uid"]] = m
        with self._lock:
            self._mtime_ns = mtime_ns
            self._entries = entries
            self._by_uid = by_uid

    def list_members(self) -> List[Dict[str, Any]]:
        self.reload(force=False)
        with self._lock:
            return [dict(self._by_uid[k]) for k in sorted(self._by_uid.keys())]

    def lookup_uid(self, uid: int) -> Optional[Dict[str, Any]]:
        self.reload(force=False)
        with self._lock:
            m = self._by_uid.get(int(uid))
            return dict(m) if m is not None else None

    def lookup_role_code(self, code: int) -> Optional[Dict[str, Any]]:
        ridx = ROLE_CODE_TO_INDEX.get(int(code))
        if ridx is None:
            return None
        self.reload(force=False)
        with self._lock:
            matches = [m for m in self._by_uid.values() if int(m["role_index"]) == ridx]
            if len(matches) == 1:
                return dict(matches[0])
            if matches:
                # Prefer a named member if present
                named = [m for m in matches if m.get("name")]
                return dict((named or matches)[0])
        ri = role_info(ridx)
        return {
            "uid": -1,
            "name": "",
            "role": ri["name"],
            "role_index": ri["index"],
            "role_ro": ri["ro"],
            "role_en": ri["en"],
        }

    def record_seen(
        self,
        *,
        uid: Optional[int] = None,
        role_code: Optional[int] = None,
        now_mono: Optional[float] = None,
        now_wall: Optional[float] = None,
    ) -> Optional[Dict[str, Any]]:
        """Record a live face recognition event (30005 UID or 32005..36005 role)."""
        self.reload(force=False)
        mono = time.monotonic() if now_mono is None else float(now_mono)
        wall = time.time() if now_wall is None else float(now_wall)

        member: Optional[Dict[str, Any]] = None
        if uid is not None and int(uid) >= 0:
            member = self.lookup_uid(int(uid))
            if member is None:
                ri = role_info(4)
                member = {
                    "uid": int(uid),
                    "name": "",
                    "role": ri["name"],
                    "role_index": ri["index"],
                    "role_ro": ri["ro"],
                    "role_en": ri["en"],
                }
            rec = dict(member)
            rec["ts"] = round(wall, 2)
            rec["mono"] = mono
            with self._lock:
                self._last_seen = rec
                self._seen_by_uid[int(uid)] = dict(rec)
                self._last_uid_mono = mono
            return dict(rec)

        if role_code is not None and int(role_code) in ROLE_CODE_TO_INDEX:
            # perceptiond emits 30005 (exact UID) followed immediately by 32005..36005 (role).
            # Keep the exact UID/name from 30005 if it arrived within the last 1.5s!
            with self._lock:
                if self._last_seen is not None and (mono - self._last_uid_mono) <= 1.5:
                    self._last_seen["ts"] = round(wall, 2)
                    self._last_seen["mono"] = mono
                    luid = int(self._last_seen.get("uid", -1))
                    if luid >= 0:
                        self._seen_by_uid[luid] = dict(self._last_seen)
                    return dict(self._last_seen)
            member = self.lookup_role_code(int(role_code))
            if member is not None:
                rec = dict(member)
                rec["ts"] = round(wall, 2)
                rec["mono"] = mono
                with self._lock:
                    self._last_seen = rec
                    muid = int(rec.get("uid", -1))
                    if muid >= 0:
                        self._seen_by_uid[muid] = dict(rec)
                return dict(rec)
        return None

    def _hydrate_seen_locked(self, rec: Dict[str, Any], now_m: float) -> Dict[str, Any]:
        out = {k: v for k, v in rec.items() if k != "mono"}
        uid = int(rec.get("uid", -1))
        if uid >= 0 and uid in self._by_uid:
            out.update(self._by_uid[uid])
        age = max(0.0, now_m - float(rec.get("mono", 0.0)))
        out["age_sec"] = round(age, 1)
        return out

    def last_seen(self, *, max_age_sec: Optional[float] = None) -> Optional[Dict[str, Any]]:
        self.reload(force=False)
        now_m = time.monotonic()
        with self._lock:
            if self._last_seen is None:
                return None
            age = max(0.0, now_m - float(self._last_seen.get("mono", 0.0)))
            if max_age_sec is not None and age > float(max_age_sec):
                return None
            return self._hydrate_seen_locked(self._last_seen, now_m)

    def recent_seen(
        self,
        *,
        max_age_sec: float = 15.0,
        now_mono: Optional[float] = None,
    ) -> List[Dict[str, Any]]:
        """Return all distinct recognized family members seen within ``max_age_sec`` (freshest/primary first)."""
        self.reload(force=False)
        now_m = time.monotonic() if now_mono is None else float(now_mono)
        limit = max(0.0, float(max_age_sec))
        with self._lock:
            primary_uid = int(self._last_seen.get("uid", -1)) if self._last_seen is not None else -1
            candidates: List[Tuple[int, float, Dict[str, Any]]] = []
            for uid, rec in self._seen_by_uid.items():
                mono = float(rec.get("mono", 0.0))
                if (now_m - mono) <= limit:
                    is_primary = 1 if uid == primary_uid else 0
                    candidates.append((is_primary, mono, self._hydrate_seen_locked(rec, now_m)))
            if not candidates and self._last_seen is not None:
                mono = float(self._last_seen.get("mono", 0.0))
                if (now_m - mono) <= limit:
                    return [self._hydrate_seen_locked(self._last_seen, now_m)]
            candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
            return [item[2] for item in candidates]

    @staticmethod
    def display_name(member: Optional[Dict[str, Any]], *, lang: str = "ro") -> str:
        if not member:
            return ""
        nm = str(member.get("name") or "").strip()
        if nm:
            return nm
        code = resolve_lang_code(lang, default="ro")
        if code == "ro":
            return str(member.get("role_ro") or member.get("role") or "").strip()
        if code == "en":
            return str(member.get("role_en") or member.get("role") or "").strip()
        ridx = member.get("role_index")
        if ridx is not None:
            try:
                return get_locale_pack(code).family_role_name(int(ridx))
            except Exception:
                pass
        return str(member.get("role_en") or member.get("role") or "").strip()

    @classmethod
    def greeting_text(cls, member: Optional[Dict[str, Any]], *, lang: str = "ro") -> str:
        code = resolve_lang_code(lang, default="ro")
        who = cls.display_name(member, lang=code)
        if code == "ro":
            return f"Hei, {who}! Ce mă bucur să te văd!" if who else "Hei, mă bucur să te văd!"
        if code == "en":
            return f"Hey {who}! So happy to see you!" if who else "Hey! So happy to see you!"
        pack = get_locale_pack(code)
        if who:
            return pack.msg("family_greet", default=f"Hi, {who}!", name=who)
        return pack.msg("family_greet_generic", default="Hello!")

    @classmethod
    def greeting_text_many(cls, members: List[Dict[str, Any]], *, lang: str = "ro") -> str:
        code = resolve_lang_code(lang, default="ro")
        names: List[str] = []
        for m in members or []:
            nm = cls.display_name(m, lang=code)
            if nm and nm not in names:
                names.append(nm)
        if len(names) <= 1:
            return cls.greeting_text(members[0] if members else None, lang=code)
        if code == "ro":
            joined = ", ".join(names[:-1]) + " și " + names[-1]
            return f"Hei, {joined}! Ce mă bucur să vă văd!"
        if code == "en":
            joined = ", ".join(names[:-1]) + " and " + names[-1]
            return f"Hey {joined}! So happy to see you!"
        joined = ", ".join(names)
        pack = get_locale_pack(code)
        return pack.msg("family_greet", default=f"Hi, {joined}!", name=joined)

    def format_for_prompt(
        self,
        *,
        lang: str = "ro",
        active_max_age_sec: float = 120.0,
        simultaneous_window_sec: float = 12.0,
    ) -> str:
        code = resolve_lang_code(lang, default="ro")
        ro = code == "ro"
        pack = None if code in ("ro", "en") else get_locale_pack(code)
        members = self.list_members()
        recent = self.recent_seen(max_age_sec=active_max_age_sec)
        lines: List[str] = []
        if members:
            parts: List[str] = []
            for m in members[:16]:
                if ro:
                    role_lbl = m["role_ro"]
                elif code == "en":
                    role_lbl = m["role_en"]
                else:
                    role_lbl = pack.family_role_name(int(m.get("role_index", 4))) if pack is not None else m["role_en"]
                if m["name"]:
                    parts.append(f"{m['name']} ({role_lbl})")
                else:
                    parts.append(f"{role_lbl} #{m['uid'] + 1}")
            prefix = "FAMILIA ÎNREGISTRATĂ A LOONEI: " if ro else "LOONA'S REGISTERED FAMILY: "
            lines.append(prefix + ", ".join(parts) + ".")
        named_recent = []
        for s in recent:
            who = self.display_name(s, lang=code)
            if who:
                age = int(round(float(s.get("age_sec", 0.0))))
                named_recent.append((who, age))
        if named_recent:
            sim_lim = max(1.0, float(simultaneous_window_sec))
            now_group = [(w, a) for w, a in named_recent if a <= sim_lim]
            earlier_group = [(w, a) for w, a in named_recent if a > sim_lim]
            if len(now_group) >= 2:
                if ro:
                    desc = ", ".join(f"{w} (acum {a}s)" for w, a in now_group)
                    lines.append(f"PERSOANE RECUNOSCUTE ACUM ÎN FAȚA CAMEREI: {desc}.")
                else:
                    desc = ", ".join(f"{w} ({a}s ago)" for w, a in now_group)
                    lines.append(f"PEOPLE CURRENTLY IN FRONT OF CAMERA: {desc}.")
                if earlier_group:
                    if ro:
                        edesc = ", ".join(f"{w} (acum {a}s)" for w, a in earlier_group)
                        lines.append(f"ALȚI MEMBRI VĂZUȚI RECENT: {edesc}.")
                    else:
                        edesc = ", ".join(f"{w} ({a}s ago)" for w, a in earlier_group)
                        lines.append(f"OTHER FAMILY MEMBERS SEEN RECENTLY: {edesc}.")
            else:
                who0, age0 = named_recent[0]
                if ro:
                    lines.append(f"PERSOANA RECUNOSCUTĂ ACUM ÎN FAȚA CAMEREI: {who0} (văzută acum {age0}s).")
                else:
                    lines.append(f"PERSON CURRENTLY IN FRONT OF CAMERA: {who0} (seen {age0}s ago).")
                rest = named_recent[1:]
                if rest:
                    if ro:
                        rdesc = ", ".join(f"{w} (acum {a}s)" for w, a in rest)
                        lines.append(f"ALȚI MEMBRI VĂZUȚI RECENT: {rdesc}.")
                    else:
                        rdesc = ", ".join(f"{w} ({a}s ago)" for w, a in rest)
                        lines.append(f"OTHER FAMILY MEMBERS SEEN RECENTLY: {rdesc}.")
        elif members:
            if ro:
                lines.append(
                    "IDENTITATE VIZUALĂ ACTIVĂ: Nicio față nu este identificată de cameră în acest moment — "
                    "NU presupune că vorbești cu prima persoană din listă și nu prelua un apelativ din "
                    "replicile mai vechi decât dacă persoana îți spune cine este."
                )
            else:
                lines.append(
                    "ACTIVE VISUAL IDENTITY: No face is visually identified by the camera right now — "
                    "do NOT assume you are speaking to the first person on the list and do not carry over "
                    "a name from older turns unless the speaker tells you who they are."
                )
        return "\n".join(lines)

    def snapshot(self) -> Dict[str, Any]:
        members = self.list_members()
        return {
            "count": len(members),
            "members": members,
            "last_seen": self.last_seen(),
            "currently_seen": self.recent_seen(max_age_sec=15.0),
            "cfg_path": str(self.face_cfg_path),
        }
