"""Unified Persistent Conversation Memory & Family Notes Store for Loona.

Keeps the recent conversation turns (Live Voice, web page chat, web search, classic voice) together with long-term
family notes in ``<state_dir>/conversation_memory.json`` (atomic writes), so that every channel continues the same
conversation, also after a restart.
"""
from __future__ import annotations

import datetime
import pathlib
import threading
import time
from typing import Any, Dict, List, Optional

from .json_store import load_json, save_json


def _rel_time_ro(ts: float, now: Optional[float] = None) -> str:
    cur = time.time() if now is None else now
    diff = max(0, int(cur - ts))
    if diff < 60:
        return "acum"
    if diff < 3600:
        return f"acum {diff // 60} min"
    if diff < 86400:
        return f"acum {diff // 3600}h"
    return datetime.datetime.fromtimestamp(ts).strftime("%d.%m %H:%M")


class ConversationMemory:
    """Thread-safe persistent conversation history + long-term notes."""

    def __init__(
        self,
        path: pathlib.Path,
        *,
        max_turns: int = 80,
        max_notes: int = 40,
    ):
        self.path = pathlib.Path(path)
        self.max_turns = max(10, int(max_turns))
        self.max_notes = max(5, int(max_notes))
        self._lock = threading.Lock()
        self._turns: List[Dict[str, Any]] = []
        self._notes: List[Dict[str, Any]] = []
        self._load()

    def _load(self) -> None:
        raw = load_json(self.path)
        if not isinstance(raw, dict):
            return
        turns = raw.get("turns")
        notes = raw.get("notes")
        if isinstance(turns, list):
            self._turns = [t for t in turns if isinstance(t, dict) and t.get("text")][-self.max_turns :]
        if isinstance(notes, list):
            self._notes = [n for n in notes if isinstance(n, dict) and n.get("text")][-self.max_notes :]

    def _save_locked(self) -> None:
        try:
            payload = {
                "version": 1,
                "updated_at": time.time(),
                "turns": self._turns[-self.max_turns :],
                "notes": self._notes[-self.max_notes :],
            }
            save_json(self.path, payload)
        except OSError:
            pass

    def add_turn(
        self,
        role: str,
        text: str,
        *,
        channel: str = "live",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        clean = " ".join(str(text or "").split()).strip()
        if not clean:
            return None
        role_s = str(role or "user").strip().lower()
        if role_s not in ("user", "assistant", "action"):
            role_s = "action"
        now = time.time()
        entry: Dict[str, Any] = {
            "ts": round(now, 2),
            "channel": str(channel or "live"),
            "role": role_s,
            "text": clean[:600],
        }
        if meta:
            entry["meta"] = dict(meta)

        with self._lock:
            # Coalesce exact back-to-back duplicate within 4 seconds (e.g. MII_app VAD double-post)
            if self._turns:
                last = self._turns[-1]
                if (
                    last.get("role") == role_s
                    and last.get("text") == entry["text"]
                    and (now - float(last.get("ts") or 0)) < 4.0
                ):
                    return last
            self._turns.append(entry)
            if len(self._turns) > self.max_turns:
                self._turns = self._turns[-self.max_turns :]
            self._save_locked()
        return entry

    def add_note(self, text: str, *, category: str = "family") -> Dict[str, Any]:
        clean = " ".join(str(text or "").split()).strip()
        if not clean:
            raise ValueError("Notiță goală")
        now = time.time()
        low = clean.lower()
        with self._lock:
            # Replace near-exact duplicate instead of duplicating
            for existing in self._notes:
                if str(existing.get("text") or "").strip().lower() == low:
                    existing["ts"] = round(now, 2)
                    existing["category"] = str(category or "family")
                    self._save_locked()
                    return dict(existing)
            item = {
                "ts": round(now, 2),
                "category": str(category or "family"),
                "text": clean[:240],
            }
            self._notes.append(item)
            if len(self._notes) > self.max_notes:
                self._notes = self._notes[-self.max_notes :]
            self._save_locked()
            return dict(item)

    def delete_note(self, *, index: Optional[int] = None, text: Optional[str] = None) -> bool:
        """Delete a single family note by 0-based index or exact case-insensitive text."""
        with self._lock:
            removed = False
            if index is not None:
                try:
                    idx = int(index)
                except (TypeError, ValueError):
                    idx = -1
                if 0 <= idx < len(self._notes):
                    self._notes.pop(idx)
                    removed = True
            if not removed and text is not None:
                needle = " ".join(str(text or "").split()).strip().lower()
                if needle:
                    for i, n in enumerate(self._notes):
                        if str(n.get("text") or "").strip().lower() == needle:
                            self._notes.pop(i)
                            removed = True
                            break
            if removed:
                self._save_locked()
            return removed

    def recent_turns(self, limit: int = 20, *, max_age_seconds: Optional[float] = None) -> List[Dict[str, Any]]:
        now = time.time()
        with self._lock:
            items = list(self._turns)
        if max_age_seconds is not None and max_age_seconds > 0:
            cutoff = now - float(max_age_seconds)
            items = [it for it in items if float(it.get("ts") or 0) >= cutoff]
        return [dict(it) for it in items[-max(1, int(limit)) :]]

    def list_notes(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [dict(n) for n in self._notes]

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "turn_count": len(self._turns),
                "note_count": len(self._notes),
                "notes": [dict(n) for n in self._notes],
                "recent_turns": [dict(t) for t in self._turns[-20:]],
            }

    def clear(self, *, clear_notes: bool = False) -> Dict[str, Any]:
        with self._lock:
            self._turns = []
            if clear_notes:
                self._notes = []
            self._save_locked()
        return self.summary()

    def format_for_prompt(
        self,
        *,
        max_turns: int = 18,
        max_age_seconds: float = 24 * 3600.0,
        max_chars: int = 2600,
    ) -> str:
        """Build a concise, clean Romanian context block for LLM/Gemini Live system prompts."""
        now = time.time()
        notes = self.list_notes()
        turns = self.recent_turns(limit=max_turns, max_age_seconds=max_age_seconds)
        sections: List[str] = []

        if notes:
            note_lines = [f"- {n['text']}" for n in notes]
            sections.append("LUCRURI MEMORATE DESPRE FAMILIE ȘI PREFERINȚE:\n" + "\n".join(note_lines))

        if turns:
            ch_labels = {
                "live": "Live",
                "web_chat": "Chat App",
                "web_search": "Știri",
                "mii_voice": "Voce",
                "story": "Poveste",
            }
            role_labels = {
                "user": "Utilizator",
                "assistant": "Loona",
                "action": "Acțiune",
            }
            lines: List[str] = []
            for t in turns:
                rel = _rel_time_ro(float(t.get("ts") or now), now)
                ch = ch_labels.get(str(t.get("channel", "")), str(t.get("channel", "")))
                rl = role_labels.get(str(t.get("role", "")), "Info")
                lines.append(f"- [{rel} · {ch}] {rl}: {t['text']}")
            # Keep newest turns if total exceeds max_chars
            while len("\n".join(lines)) > max_chars and len(lines) > 4:
                lines.pop(0)
            sections.append(
                "ISTORICUL RECENT AL DISCUȚIILOR CU ROBOȚELUL (continuă natural de aici dacă utilizatorul face referire la ce ați vorbit):\n"
                + "\n".join(lines)
            )

        return "\n\n".join(sections)

    def to_openai_messages(self, *, max_turns: int = 10, max_age_seconds: float = 6 * 3600.0) -> List[Dict[str, str]]:
        """Return recent user/assistant turns formatted for OpenAI/Gemini chat history."""
        turns = self.recent_turns(limit=max_turns, max_age_seconds=max_age_seconds)
        out: List[Dict[str, str]] = []
        for t in turns:
            role = t.get("role")
            if role not in ("user", "assistant"):
                continue
            out.append({"role": role, "content": str(t.get("text") or "")})
        return out
