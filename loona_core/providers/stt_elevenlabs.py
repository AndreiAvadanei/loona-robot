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
from typing import Dict, List, Optional, Tuple

from ..config import LoonaConfig, resolve_secret
from ..http_client import http_request
from ..languages import LANGUAGE_REGISTRY, get_language, resolve_lang_code
from ..locale_loader import get_locale_pack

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
        self._lang_override: Optional[str] = None
        self._cache_lock = threading.Lock()
        # MII_app VariableVAD often posts the exact same WAV buffer twice (~200ms apart:
        # once on small pause and once on final pause). Short-TTL SHA-256 dedup saves ~550ms
        # and keeps both ASR events 100% consistent.
        self._dedup_cache: Dict[str, Tuple[float, str]] = {}

    def set_language(self, lang: Optional[str]) -> None:
        """Update active STT language dynamically (ISO 639-1/3 or ``'auto'`` / ``None``)."""
        raw = str(lang or "").strip().lower()
        with self._cache_lock:
            self._dedup_cache.clear()
            if not raw:
                self._lang_override = None
            elif raw == "auto":
                self._lang_override = "auto"
            else:
                code = resolve_lang_code(raw, default="")
                if not code:
                    raise ValueError(f"Unsupported STT language: {lang!r}")
                self._lang_override = code

    def _effective_language_code(self) -> str:
        override = self._lang_override
        if override == "auto":
            return ""
        if override and override in LANGUAGE_REGISTRY:
            return get_language(override).iso639_3

        cfg_lang = str(self.cfg.get("language_code", "")).strip()
        lang_cfg_stt = str((self.lang_cfg or {}).get("stt_language_code", "")).strip()
        lang_cfg_def = str((self.lang_cfg or {}).get("default", "")).strip()

        # Respect dynamic language_cfg updates even when providers.stt.language_code still holds default "ron"
        if cfg_lang == "ron":
            if lang_cfg_stt and lang_cfg_stt != "ron":
                r = resolve_lang_code(lang_cfg_stt, default="")
                return get_language(r).iso639_3 if (r and r in LANGUAGE_REGISTRY) else lang_cfg_stt
            if lang_cfg_def:
                r = resolve_lang_code(lang_cfg_def, default="ro")
                if r != "ro" and r in LANGUAGE_REGISTRY:
                    return get_language(r).iso639_3
            return "ron"

        if cfg_lang:
            r = resolve_lang_code(cfg_lang, default="")
            return get_language(r).iso639_3 if (r and r in LANGUAGE_REGISTRY) else cfg_lang
        if lang_cfg_stt:
            r = resolve_lang_code(lang_cfg_stt, default="")
            return get_language(r).iso639_3 if (r and r in LANGUAGE_REGISTRY) else lang_cfg_stt
        return ""

    def _active_registry_code(self) -> str:
        override = self._lang_override
        if override and override != "auto" and override in LANGUAGE_REGISTRY:
            return override
        iso3 = self._effective_language_code()
        if iso3:
            r = resolve_lang_code(iso3, default="")
            if r and r in LANGUAGE_REGISTRY:
                return r
        def_l = str((self.lang_cfg or {}).get("default", "")).strip()
        if def_l:
            return resolve_lang_code(def_l, default="ro")
        return ""

    def _effective_keyterms(self) -> List[str]:
        cfg_terms = [str(k).strip() for k in (self.cfg.get("keyterms") or []) if str(k).strip()]
        active_code = self._active_registry_code()
        pack_terms: List[str] = []
        if active_code:
            pack = get_locale_pack(active_code)
            if not pack.is_fallback and pack.stt_keyterms:
                pack_terms = [str(k).strip() for k in pack.stt_keyterms if str(k).strip()]

        # Prioritize active non-RO locale keyterms so they fit before the 100-term Scribe v2 limit
        ordered = (pack_terms + cfg_terms) if (pack_terms and active_code != "ro") else (cfg_terms + pack_terms)
        seen: set = set()
        out: List[str] = []
        for term in ordered:
            key = term.lower()
            if key in seen:
                continue
            seen.add(key)
            out.append(term)
            if len(out) >= 100:
                break
        return out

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
        keyterms = self._effective_keyterms()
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
        active_code = self._active_registry_code()
        if active_code and active_code in LANGUAGE_REGISTRY:
            lang_name = get_language(active_code).english_name
        else:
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
