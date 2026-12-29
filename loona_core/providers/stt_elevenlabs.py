"""Speech-to-Text adapter backed by ElevenLabs Scribe v2 (with Gemini 3.5 Transcribe fallback).

Handles BOTH Loona STT paths:
  1. POST :8001/inference/stt  (AzureSttClient multipart ``audio`` WAV/OGG)
     -> returns ``{"combinedPhrases": [{"text": "..."}]}`` + header ``X-Audio: audio/wav``
  2. POST :8500/ with ``X-target: https://api.openai.com/v1/audio/transcriptions``
     (Whisper::ask_whisper multipart ``file`` WAV/OGG)
     -> returns ``{"text": "..."}``

Uses pure stdlib ``http_client`` so it runs natively on robot Python 3.8+.
"""
from __future__ import annotations

import base64
import hashlib
import re
import threading
import time
from email.parser import BytesParser
from email.policy import default as email_default_policy
from typing import Dict, Tuple

from ..config import LoonaConfig, resolve_secret
from ..http_client import http_request

# ElevenLabs Scribe v2 can emit non-speech audio event tags such as
# "[zgomot]", "[sunet de apă]", "[sunete de joc]", "(muzică)", "*cough*"
# whenever background noise hits the mic. Strip them cleanly so ambient noise
# never triggers fake AI chat turns or English "didn't understand" prompts.
_AUDIO_EVENT_TAG_RE = re.compile(r"\[[^\]]{1,60}\]|\([^)]{1,60}\)|\*[^*]{1,40}\*")
_MULTI_SPACE_RE = re.compile(r"\s+")
_WORD_CHAR_RE = re.compile(r"\w", re.UNICODE)


def clean_stt_transcript(text: str) -> str:
    """Remove bracketed/parenthesized non-speech audio event tags and punctuation-only noise."""
    s = _AUDIO_EVENT_TAG_RE.sub(" ", str(text or ""))
    s = _MULTI_SPACE_RE.sub(" ", s).strip()
    if not s or not _WORD_CHAR_RE.search(s):
        return ""
    return s


def extract_multipart_audio(content_type: str, body: bytes) -> Tuple[bytes, str, str]:
    """Extract ``(audio_bytes, filename, mime_type)`` from multipart/form-data."""
    if not body:
        return b"", "audio.wav", "audio/wav"
    if "multipart/form-data" not in (content_type or "").lower():
        mime = "audio/ogg" if body[:4] == b"OggS" else "audio/wav"
        ext = "ogg" if mime == "audio/ogg" else "wav"
        return body, f"audio.{ext}", mime

    raw_msg = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("latin-1") + body
    msg = BytesParser(policy=email_default_policy).parsebytes(raw_msg)
    if msg.is_multipart():
        for part in msg.iter_parts():
            cd = part.get("Content-Disposition", "")
            fname = part.get_filename()
            # Loona uses name="audio" (AzureSttClient) or name="file" (Whisper)
            if fname or 'name="audio"' in cd or 'name="file"' in cd:
                payload = part.get_payload(decode=True) or b""
                mime = part.get_content_type() or "audio/wav"
                if payload[:4] == b"OggS":
                    mime = "audio/ogg"
                elif payload[:4] == b"RIFF":
                    mime = "audio/wav"
                out_name = fname or ("audio.ogg" if mime == "audio/ogg" else "audio.wav")
                if "." not in out_name:
                    out_name += ".ogg" if mime == "audio/ogg" else ".wav"
                return payload, out_name, mime
    return body, "audio.wav", "audio/wav"


class STTProvider:
    def __init__(self, cfg: LoonaConfig):
        self.cfg = cfg.providers["stt"]
        self.lang_cfg = cfg.language
        self._cache_lock = threading.Lock()
        # MII_app VariableVAD often posts the exact same WAV buffer twice (~200ms apart:
        # once on small pause and once on final pause). Short-TTL SHA-256 dedup saves ~550ms
        # and keeps both ASR events 100% consistent.
        self._dedup_cache: Dict[str, Tuple[float, str]] = {}

    def _effective_language_code(self) -> str:
        lang = str(self.cfg.get("language_code", "")).strip()
        if lang:
            return lang
        return str((self.lang_cfg or {}).get("stt_language_code", "")).strip()

    def _transcribe_elevenlabs(self, audio_bytes: bytes, filename: str, mime: str) -> str:
        api_key = resolve_secret(str(self.cfg.get("elevenlabs_api_key_env", "ELEVENLABS_API_KEY")))
        if not api_key:
            raise RuntimeError(f"Missing env var {self.cfg.get('elevenlabs_api_key_env', 'ELEVENLABS_API_KEY')}")
        model_id = str(self.cfg.get("elevenlabs_model", "scribe_v2"))
        timeout = float(self.cfg.get("timeout_seconds", 15.0))
        fields: Dict[str, object] = {
            "model_id": model_id,
            # Disable audio event tags like [zgomot] / [sunet de apă] on robot microphone noise
            "tag_audio_events": "false",
        }
        lang = self._effective_language_code()
        if lang:
            fields["language_code"] = lang
        keyterms = [str(k).strip() for k in (self.cfg.get("keyterms") or []) if str(k).strip()][:100]
        if keyterms and model_id == "scribe_v2":
            fields["keyterms"] = keyterms

        r = http_request(
            "POST",
            "https://api.elevenlabs.io/v1/speech-to-text",
            headers={"xi-api-key": api_key},
            data=fields,
            files={"file": (filename, audio_bytes, mime)},
            timeout=timeout,
        )
        r.raise_for_status()
        obj = r.json()
        return clean_stt_transcript(str(obj.get("text", "")))

    def _transcribe_gemini(self, audio_bytes: bytes, mime: str) -> str:
        api_key = resolve_secret(str(self.cfg.get("gemini_api_key_env", "GEMINI_API_KEY")))
        if not api_key:
            raise RuntimeError(f"Missing env var {self.cfg.get('gemini_api_key_env', 'GEMINI_API_KEY')}")
        model = str(self.cfg.get("gemini_model", "gemini-3.5-transcribe"))
        timeout = float(self.cfg.get("timeout_seconds", 15.0))
        b64 = base64.b64encode(audio_bytes).decode("ascii")
        gen_cfg: Dict[str, object] = {"temperature": 0.0}
        if "transcribe" not in model.lower():
            gen_cfg["thinkingConfig"] = (
                {"thinkingLevel": "minimal"} if "gemini-3" in model.lower() else {"thinkingBudget": 0}
            )
        lang_name = str((self.lang_cfg or {}).get("name", "")).strip()
        lang_hint = (
            f" The speaker primarily speaks {lang_name} (with occasional English commands or the robot name 'Loona')."
            if lang_name
            else ""
        )
        body = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {
                            "text": "Transcribe the spoken words verbatim in the original language."
                            + lang_hint
                            + " Return ONLY the transcript text, nothing else. If silent or unintelligible, return empty string."
                        },
                        {"inlineData": {"mimeType": mime, "data": b64}},
                    ],
                }
            ],
            "generationConfig": gen_cfg,
        }
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        r = http_request("POST", url, json_body=body, headers={"x-goog-api-key": api_key}, timeout=timeout)
        r.raise_for_status()
        obj = r.json()
        cands = obj.get("candidates") or []
        if not cands:
            return ""
        parts = (cands[0].get("content") or {}).get("parts") or []
        return clean_stt_transcript("".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought")))

    def transcribe(self, content_type: str, body: bytes) -> Tuple[str, Dict[str, str]]:
        audio_bytes, filename, mime = extract_multipart_audio(content_type, body)
        if len(audio_bytes) < 64:
            return "", {"backend": "empty", "bytes": str(len(audio_bytes))}

        backend = str(self.cfg.get("backend", "elevenlabs"))
        if backend == "mock":
            return "hello loona", {"backend": "mock", "bytes": str(len(audio_bytes)), "mime": mime}

        ttl = float(self.cfg.get("dedup_cache_seconds", 10.0))
        digest = hashlib.sha256(audio_bytes).hexdigest() if ttl > 0 else ""
        now = time.monotonic()
        if digest:
            with self._cache_lock:
                # Prune stale entries
                stale = [k for k, (ts, _) in self._dedup_cache.items() if now - ts > ttl]
                for k in stale:
                    self._dedup_cache.pop(k, None)
                hit = self._dedup_cache.get(digest)
                if hit is not None:
                    return hit[1], {
                        "backend": f"{backend}_dedup_cache",
                        "bytes": str(len(audio_bytes)),
                        "mime": mime,
                    }

        if backend == "gemini":
            text = self._transcribe_gemini(audio_bytes, mime)
            meta = {"backend": "gemini", "bytes": str(len(audio_bytes)), "mime": mime}
        else:
            # Default: ElevenLabs Scribe v2 (with optional Gemini fallback if ElevenLabs errors)
            try:
                text = self._transcribe_elevenlabs(audio_bytes, filename, mime)
                meta = {
                    "backend": "elevenlabs",
                    "lang": self._effective_language_code() or "auto",
                    "bytes": str(len(audio_bytes)),
                    "mime": mime,
                }
            except Exception:
                if self.cfg.get("fallback_to_gemini", True) and resolve_secret(
                    str(self.cfg.get("gemini_api_key_env", "GEMINI_API_KEY"))
                ):
                    text = self._transcribe_gemini(audio_bytes, mime)
                    meta = {"backend": "gemini_fallback", "bytes": str(len(audio_bytes)), "mime": mime}
                else:
                    raise

        if digest:
            with self._cache_lock:
                self._dedup_cache[digest] = (time.monotonic(), text)
        return text, meta
