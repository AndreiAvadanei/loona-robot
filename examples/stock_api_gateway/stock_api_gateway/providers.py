"""Pluggable OpenAI-compatible, local CLI, Open-Meteo, and mock providers.

Zero third-party Python dependencies (Python 3.8+ stdlib only).
Works out-of-the-box with:
  - OpenAI / ChatGPT (Chat, Whisper STT, OpenAI TTS pcm, Images, Embeddings)
  - Any OpenAI-compatible LAN server (Ollama /v1, vLLM, LM Studio, Speaches)
  - Local CLI TTS (e.g. piper / espeak-ng) via ``backend: "command"``
  - Built-in ``mock`` / ``static`` / ``heuristic`` backends for 100% offline testing
"""
from __future__ import annotations

import array
import base64
import datetime
import hashlib
import json
import math
import os
import pathlib
import re
import shlex
import sqlite3
import struct
import subprocess
import threading
import time
import unicodedata
import xml.etree.ElementTree as ET
from email.parser import BytesParser
from email.policy import default as email_default_policy
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

from .http_client import http_request, open_stream_lines

try:
    import audioop as _audioop  # type: ignore  # stdlib on Python 3.8..3.12
except ImportError:
    _audioop = None


# Valid 1x1 white JPEG (for mock image generation mode)
_MOCK_JPEG_BYTES = base64.b64decode(
    "/9j/4AAQSkZJRgABAQEASABIAAD/2wBDAP//////////////////////////////////////////"
    "////////////////////////////////////////////wgALCAABAAEBAREA/8QAFAABAAAAAAAA"
    "AAAAAAAAAAAAAP/aAAgBAQABPxA="
)

_XML_TAG_RE = re.compile(r"<[^>]+>")
_VOICE_ATTR_RE = re.compile(r'<voice\b[^>]*\bname=["\']([^"\']+)["\']', re.I)
_SPACE_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[^\w\s\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", re.UNICODE)

_VALID_AGENTS = {
    "chat_agent",
    "draw_agent",
    "charge_setting_agent",
    "assist_agent",
    "close_agent",
}
_VALID_TOOLS = {"visual_tool", "none_tool"}

_EXIT_PHRASES: Set[str] = {
    "stop",
    "stop chatting",
    "stop talking",
    "exit",
    "exit chat",
    "quit",
    "quit chat",
    "end chat",
    "close chat",
    "bye",
    "bye bye",
    "goodbye",
    "good bye",
    "see you",
    "see you later",
    "done",
    "i am done",
    "im done",
    "i m done",
    "that is all",
    "thats all",
    "never mind",
    "nevermind",
}

_DRAW_RE = re.compile(r"\b(?:draw|paint|sketch|generate an? image|make a picture)\b", re.I)
_VISION_RE = re.compile(
    r"\b(?:what do you see|what can you see|what is this|what s this|what am i holding|look at this|describe what you see)\b",
    re.I,
)
_CHARGE_RE = re.compile(r"\b(?:charge setting|charging setting|auto.?recharge|battery setting)\b", re.I)

_SKIP_SQLITE_INTENTS = {"GPT", "Chat", "ChatGPT", "Advise"}

_WMO_CONDITIONS: Dict[int, str] = {
    0: "Clear",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Light rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Light snow",
    73: "Moderate snow",
    75: "Heavy snow",
    80: "Light rain showers",
    81: "Moderate rain showers",
    82: "Heavy rain showers",
    95: "Thunderstorm",
}


def resolve_secret(env_name: str) -> str:
    if not env_name:
        return ""
    return os.environ.get(env_name, "").strip()


def normalize_phrase(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", (text or "").lower())
    no_marks = "".join(c for c in nfkd if unicodedata.category(c) != "Mn")
    cleaned = _PUNCT_RE.sub(" ", no_marks)
    return _SPACE_RE.sub(" ", cleaned).strip()


def extract_ssml_text(ssml_bytes: bytes) -> Tuple[str, str]:
    """Extract ``(plain_text, voice_name)`` from an Azure SSML payload."""
    raw = (ssml_bytes or b"").decode("utf-8", "replace").strip()
    if not raw:
        return "", ""
    voice_name = ""
    try:
        root = ET.fromstring(raw)
        for elem in root.iter():
            tag = elem.tag.split("}", 1)[-1].lower()
            if tag == "voice" and not voice_name:
                voice_name = str(elem.attrib.get("name", ""))
        text = " ".join(t.strip() for t in root.itertext() if t and t.strip())
        return _SPACE_RE.sub(" ", text).strip(), voice_name
    except ET.ParseError:
        m = _VOICE_ATTR_RE.search(raw)
        if m:
            voice_name = m.group(1).strip()
        text = _XML_TAG_RE.sub(" ", raw)
        return _SPACE_RE.sub(" ", text).strip(), voice_name


def extract_multipart_audio(content_type: str, body: bytes) -> Tuple[bytes, str, str]:
    """Extract ``(audio_bytes, filename, mime_type)`` from multipart/form-data or raw audio."""
    if not body:
        return b"", "audio.wav", "audio/wav"
    if "multipart/form-data" not in (content_type or "").lower():
        mime = "audio/ogg" if body[:4] == b"OggS" else "audio/wav"
        ext = "ogg" if mime == "audio/ogg" else "wav"
        return body, "audio." + ext, mime

    raw_msg = ("Content-Type: %s\r\nMIME-Version: 1.0\r\n\r\n" % content_type).encode("latin-1") + body
    msg = BytesParser(policy=email_default_policy).parsebytes(raw_msg)
    if msg.is_multipart():
        for part in msg.iter_parts():
            cd = part.get("Content-Disposition", "")
            fname = part.get_filename()
            # Loona uses name="audio" (:8001/inference/stt) or name="file" (:8500 Whisper)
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


def resample_pcm16_mono(pcm: bytes, src_rate: int, dst_rate: int = 16000) -> bytes:
    """Resample 16-bit signed LE mono PCM from ``src_rate`` to ``dst_rate``."""
    if not pcm or src_rate == dst_rate or src_rate <= 0 or dst_rate <= 0:
        return pcm
    even_len = len(pcm) - (len(pcm) % 2)
    pcm = pcm[:even_len]
    if not pcm:
        return b""
    if _audioop is not None:
        converted, _ = _audioop.ratecv(pcm, 2, 1, int(src_rate), int(dst_rate), None)
        return converted

    # Pure-Python linear interpolation fallback (Python 3.13+ without audioop)
    src = array.array("h")
    src.frombytes(pcm)
    if not src:
        return b""
    src_len = len(src)
    dst_len = max(1, int(round(src_len * (float(dst_rate) / float(src_rate)))))
    ratio = float(src_len) / float(dst_len)
    out = array.array("h", [0] * dst_len)
    for i in range(dst_len):
        pos = i * ratio
        idx = int(pos)
        frac = pos - idx
        s0 = src[idx] if idx < src_len else src[-1]
        s1 = src[idx + 1] if (idx + 1) < src_len else s0
        val = int(round(s0 + (s1 - s0) * frac))
        if val > 32767:
            val = 32767
        elif val < -32768:
            val = -32768
        out[i] = val
    return out.tobytes()


def _supports_reasoning_effort(model_name: str) -> bool:
    m = (model_name or "").lower()
    return m.startswith(("o1", "o3", "o4", "gpt-5"))


class ChatProvider:
    """OpenAI-compatible Chat Completions provider (ChatGPT, Ollama /v1, vLLM, or mock)."""

    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg

    def _prepare_payload(self, body: Dict[str, Any], stream: bool) -> Dict[str, Any]:
        payload = dict(body or {})
        payload["stream"] = bool(stream)
        model_override = str(self.cfg.get("model") or "").strip()
        if model_override:
            payload["model"] = model_override
        eff_model = str(payload.get("model") or "")
        if not _supports_reasoning_effort(eff_model):
            payload.pop("reasoning_effort", None)

        sys_prefix = str(self.cfg.get("system_prompt_prefix") or "").strip()
        if sys_prefix:
            msgs = list(payload.get("messages") or [])
            if msgs and isinstance(msgs[0], dict) and msgs[0].get("role") == "system":
                orig = str(msgs[0].get("content") or "")
                msgs[0] = dict(msgs[0], content=sys_prefix + "\n\n" + orig)
            else:
                msgs.insert(0, {"role": "system", "content": sys_prefix})
            payload["messages"] = msgs
        return payload

    def _auth_headers(self) -> Dict[str, str]:
        hdrs: Dict[str, str] = {}
        key = resolve_secret(str(self.cfg.get("api_key_env", "OPENAI_API_KEY")))
        if key:
            hdrs["Authorization"] = "Bearer " + key
        return hdrs

    def complete(self, body: Dict[str, Any]) -> Dict[str, Any]:
        backend = str(self.cfg.get("backend", "openai")).lower()
        if backend == "mock":
            now = int(time.time())
            reply = str(self.cfg.get("mock_reply", "{happy} Hello from your local Loona API gateway!"))
            return {
                "id": "chatcmpl-loona-poc-%d" % now,
                "object": "chat.completion",
                "created": now,
                "model": str(self.cfg.get("model") or body.get("model") or "mock-chat"),
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": reply},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 0, "completion_tokens": len(reply.split()), "total_tokens": len(reply.split())},
            }

        base_url = str(self.cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
        timeout = float(self.cfg.get("timeout_seconds", 30.0))
        payload = self._prepare_payload(body, stream=False)
        resp = http_request(
            "POST",
            base_url + "/chat/completions",
            headers=self._auth_headers(),
            json_body=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        return resp.json()

    def stream_sse(self, body: Dict[str, Any]) -> Iterator[bytes]:
        backend = str(self.cfg.get("backend", "openai")).lower()
        if backend == "mock":
            now = int(time.time())
            model = str(self.cfg.get("model") or body.get("model") or "mock-chat")
            reply = str(self.cfg.get("mock_reply", "{happy} Hello from your local Loona API gateway!"))

            def _mock_stream() -> Iterator[bytes]:
                first = {
                    "id": "chatcmpl-loona-poc-%d" % now,
                    "object": "chat.completion.chunk",
                    "created": now,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
                }
                yield ("data: " + json.dumps(first, separators=(",", ":")) + "\n\n").encode("utf-8")
                chunk = {
                    "id": "chatcmpl-loona-poc-%d" % now,
                    "object": "chat.completion.chunk",
                    "created": now,
                    "model": model,
                    "choices": [{"index": 0, "delta": {"content": reply}, "finish_reason": None}],
                }
                yield ("data: " + json.dumps(chunk, separators=(",", ":")) + "\n\n").encode("utf-8")
                done = {
                    "id": "chatcmpl-loona-poc-%d" % now,
                    "object": "chat.completion.chunk",
                    "created": now,
                    "model": model,
                    "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                }
                yield ("data: " + json.dumps(done, separators=(",", ":")) + "\n\n").encode("utf-8")
                yield b"data: [DONE]\n\n"

            return _mock_stream()

        base_url = str(self.cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
        timeout = float(self.cfg.get("timeout_seconds", 60.0))
        payload = self._prepare_payload(body, stream=True)
        return open_stream_lines(
            "POST",
            base_url + "/chat/completions",
            headers=self._auth_headers(),
            json_body=payload,
            timeout=timeout,
        )


class IntentProvider:
    """Handles ``:8001/inference/intent`` (AgentIntent), ``/inference/resolveintent``, and ``/ai/faq``."""

    def __init__(self, agent_cfg: Dict[str, Any], resolve_cfg: Dict[str, Any]):
        self.agent_cfg = agent_cfg
        self.resolve_cfg = resolve_cfg
        self._phrase_map: Dict[str, str] = {}
        self._load_optional_sqlite()

    def _load_optional_sqlite(self) -> None:
        db_path_s = str(self.resolve_cfg.get("intent_sqlite_path") or "").strip()
        if not db_path_s:
            return
        db_path = pathlib.Path(db_path_s)
        if not db_path.exists():
            return
        try:
            conn = sqlite3.connect(str(db_path))
            try:
                cur = conn.cursor()
                # Strictly ignore type=0 negative samples and broad chat/advise buckets
                rows = cur.execute("SELECT text, intent, type FROM intent").fetchall()
                for text, intent, row_type in rows:
                    if int(row_type or 0) == 0:
                        continue
                    intent_s = str(intent or "").strip()
                    if not intent_s or intent_s in _SKIP_SQLITE_INTENTS:
                        continue
                    norm = normalize_phrase(str(text or ""))
                    if norm and norm not in self._phrase_map:
                        self._phrase_map[norm] = intent_s
            finally:
                conn.close()
        except Exception:
            pass

    def resolve_intent(self, text: str) -> Dict[str, Any]:
        norm = normalize_phrase(text)
        if not norm:
            return {"code": 0, "data": {"intent": "", "dis": 0.0}, "msg": "成功"}
        if norm in _EXIT_PHRASES:
            return {"code": 0, "data": {"intent": "EndGPT", "dis": 0.99}, "msg": "成功"}
        hit = self._phrase_map.get(norm)
        if hit:
            return {"code": 0, "data": {"intent": hit, "dis": 0.98}, "msg": "成功"}
        return {"code": 0, "data": {"intent": "", "dis": 0.0}, "msg": "成功"}

    def lookup_faq(self, _text: str, _lan: str = "en") -> Dict[str, Any]:
        return {"code": 0, "data": {"dis": 0.0, "q": "", "a": ""}, "msg": "成功"}

    def _heuristic_decision(self, user_text: str) -> Dict[str, str]:
        norm = normalize_phrase(user_text)
        if norm in _EXIT_PHRASES:
            return {"Best_agent": "close_agent", "Tool_requirement": "none_tool"}
        if _DRAW_RE.search(norm):
            return {"Best_agent": "draw_agent", "Tool_requirement": "none_tool"}
        if _CHARGE_RE.search(norm):
            return {"Best_agent": "charge_setting_agent", "Tool_requirement": "none_tool"}
        if _VISION_RE.search(norm):
            return {"Best_agent": "chat_agent", "Tool_requirement": "visual_tool"}
        return {"Best_agent": "chat_agent", "Tool_requirement": "none_tool"}

    def route_agent_intent(self, body: Dict[str, Any]) -> Dict[str, Any]:
        user_text = ""
        for msg in reversed(body.get("messages") or []):
            if isinstance(msg, dict) and msg.get("role") == "user":
                user_text = str(msg.get("content") or "")
                break

        decision = self._heuristic_decision(user_text)
        backend = str(self.agent_cfg.get("backend", "heuristic")).lower()
        if backend == "openai" and decision == {"Best_agent": "chat_agent", "Tool_requirement": "none_tool"}:
            try:
                base_url = str(self.agent_cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
                key = resolve_secret(str(self.agent_cfg.get("api_key_env", "OPENAI_API_KEY")))
                hdrs = {"Authorization": "Bearer " + key} if key else {}
                model = str(self.agent_cfg.get("model") or "gpt-4o-mini")
                timeout = float(self.agent_cfg.get("timeout_seconds", 1.8))
                payload = {
                    "model": model,
                    "temperature": 0.0,
                    "max_tokens": 60,
                    "messages": [
                        {
                            "role": "system",
                            "content": (
                                "Classify the user's utterance for a robot pet. Reply with ONLY valid JSON: "
                                '{"Best_agent":"chat_agent|draw_agent|charge_setting_agent|assist_agent|close_agent",'
                                '"Tool_requirement":"none_tool|visual_tool"}. '
                                "Use close_agent when the user says goodbye or wants to stop talking."
                            ),
                        },
                        {"role": "user", "content": user_text[:400]},
                    ],
                }
                resp = http_request(
                    "POST",
                    base_url + "/chat/completions",
                    headers=hdrs,
                    json_body=payload,
                    timeout=timeout,
                )
                resp.raise_for_status()
                raw_content = str(
                    ((resp.json().get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                ).strip()
                parsed = json.loads(raw_content)
                if (
                    isinstance(parsed, dict)
                    and parsed.get("Best_agent") in _VALID_AGENTS
                    and parsed.get("Tool_requirement") in _VALID_TOOLS
                ):
                    decision = {
                        "Best_agent": str(parsed["Best_agent"]),
                        "Tool_requirement": str(parsed["Tool_requirement"]),
                    }
            except Exception:
                # Stay safely under MII_app's 2.0s AgentIntent timeout
                pass

        now = int(time.time())
        decision_str = json.dumps(decision, separators=(",", ":"))
        return {
            "id": "chatcmpl-loona-agent-%d" % now,
            "object": "chat.completion",
            "created": now,
            "model": str(body.get("model") or "llama31-chat"),
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "reasoning_content": None,
                        "content": decision_str,
                        "tool_calls": [],
                    },
                    "logprobs": None,
                    "finish_reason": "stop",
                    "stop_reason": None,
                }
            ],
            "usage": {"prompt_tokens": 0, "completion_tokens": 16, "total_tokens": 16},
        }


class STTProvider:
    """Speech-to-Text provider supporting OpenAI Whisper / compatible API or mock."""

    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg
        self._lock = threading.Lock()
        # MII_app VariableVAD often posts identical WAV buffers twice ~200ms apart
        self._dedup: Dict[str, Tuple[float, str]] = {}

    def transcribe(self, content_type: str, body: bytes) -> Tuple[str, Dict[str, Any]]:
        audio_bytes, filename, mime = extract_multipart_audio(content_type, body)
        backend = str(self.cfg.get("backend", "openai")).lower()
        if backend == "mock":
            text = str(self.cfg.get("mock_text", "hello loona"))
            return text, {"backend": "mock", "bytes": len(audio_bytes)}

        if not audio_bytes:
            return "", {"backend": backend, "bytes": 0}

        digest = hashlib.sha256(audio_bytes).hexdigest()
        now = time.time()
        with self._lock:
            cached = self._dedup.get(digest)
            if cached and (now - cached[0]) < 10.0:
                return cached[1], {"backend": backend, "cache_hit": True, "bytes": len(audio_bytes)}

        base_url = str(self.cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
        key = resolve_secret(str(self.cfg.get("api_key_env", "OPENAI_API_KEY")))
        hdrs = {"Authorization": "Bearer " + key} if key else {}
        model = str(self.cfg.get("model") or "whisper-1")
        timeout = float(self.cfg.get("timeout_seconds", 20.0))
        fields: Dict[str, Any] = {"model": model}
        lang = str(self.cfg.get("language") or "").strip()
        if lang:
            fields["language"] = lang

        resp = http_request(
            "POST",
            base_url + "/audio/transcriptions",
            headers=hdrs,
            data=fields,
            files={"file": (filename, audio_bytes, mime)},
            timeout=timeout,
        )
        resp.raise_for_status()
        text = str(resp.json().get("text") or "").strip()
        with self._lock:
            self._dedup[digest] = (now, text)
            if len(self._dedup) > 64:
                oldest = min(self._dedup.items(), key=lambda kv: kv[1][0])[0]
                self._dedup.pop(oldest, None)
        return text, {"backend": backend, "model": model, "bytes": len(audio_bytes)}


class TTSProvider:
    """Azure-SSML-compatible TTS returning raw 16kHz 16-bit signed LE mono PCM."""

    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg

    def _mock_pcm(self, duration_s: float = 0.2) -> bytes:
        n = max(160, int(16000 * duration_s))
        samples = [int(1200 * math.sin(2.0 * math.pi * 440.0 * i / 16000.0)) for i in range(n)]
        return struct.pack("<%dh" % n, *samples)

    def synthesize_ssml(self, ssml_body: bytes) -> Tuple[bytes, Dict[str, Any]]:
        text, ssml_voice = extract_ssml_text(ssml_body)
        backend = str(self.cfg.get("backend", "openai")).lower()
        if not text:
            return b"", {"backend": backend, "chars": 0}

        if backend == "mock":
            pcm = self._mock_pcm(0.2)
            return pcm, {"backend": "mock", "chars": len(text), "pcm_bytes": len(pcm)}

        if backend == "command":
            cmd_tpl = str(self.cfg.get("command") or "").strip()
            if not cmd_tpl:
                raise RuntimeError("providers.tts.command is required when backend='command'")
            argv = shlex.split(cmd_tpl)
            timeout = float(self.cfg.get("timeout_seconds", 20.0))
            proc = subprocess.run(
                argv,
                input=text.encode("utf-8"),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
            )
            if proc.returncode != 0:
                raise RuntimeError("TTS command failed: %s" % proc.stderr.decode("utf-8", "replace")[:200])
            src_rate = int(self.cfg.get("input_sample_rate", 16000))
            pcm = resample_pcm16_mono(proc.stdout, src_rate, 16000)
            return pcm, {"backend": "command", "chars": len(text), "pcm_bytes": len(pcm)}

        # Default: OpenAI /v1/audio/speech (response_format="pcm" -> 24kHz s16le mono -> resampled to 16kHz)
        base_url = str(self.cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
        key = resolve_secret(str(self.cfg.get("api_key_env", "OPENAI_API_KEY")))
        hdrs = {"Authorization": "Bearer " + key} if key else {}
        model = str(self.cfg.get("model") or "gpt-4o-mini-tts")
        voice = str(self.cfg.get("voice") or "nova")
        timeout = float(self.cfg.get("timeout_seconds", 20.0))
        payload: Dict[str, Any] = {
            "model": model,
            "voice": voice,
            "input": text,
            "response_format": "pcm",
        }
        speed = self.cfg.get("speed")
        if speed is not None:
            payload["speed"] = float(speed)

        resp = http_request(
            "POST",
            base_url + "/audio/speech",
            headers=hdrs,
            json_body=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        src_rate = int(self.cfg.get("input_sample_rate", 24000))
        pcm = resample_pcm16_mono(resp.content, src_rate, 16000)
        return pcm, {
            "backend": "openai",
            "model": model,
            "voice": voice,
            "ssml_voice": ssml_voice,
            "chars": len(text),
            "pcm_bytes": len(pcm),
        }


class ImageProvider:
    """OpenAI ``/v1/images/generations`` adapter (or minimal valid JPEG mock)."""

    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg

    def generate(self, body: Dict[str, Any]) -> Tuple[Dict[str, Any], bytes]:
        backend = str(self.cfg.get("backend", "openai")).lower()
        now = int(time.time())
        if backend == "mock":
            b64 = base64.b64encode(_MOCK_JPEG_BYTES).decode("ascii")
            return {"created": now, "data": [{"b64_json": b64}]}, _MOCK_JPEG_BYTES

        base_url = str(self.cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
        key = resolve_secret(str(self.cfg.get("api_key_env", "OPENAI_API_KEY")))
        hdrs = {"Authorization": "Bearer " + key} if key else {}
        timeout = float(self.cfg.get("timeout_seconds", 60.0))
        payload = {
            "model": str(self.cfg.get("model") or "gpt-image-1-mini"),
            "prompt": str(body.get("prompt") or "cute robot pet"),
            "n": 1,
            "size": str(self.cfg.get("size") or "1024x1024"),
        }
        if not payload["model"].startswith("gpt-image-"):
            payload["response_format"] = "b64_json"

        resp = http_request(
            "POST",
            base_url + "/images/generations",
            headers=hdrs,
            json_body=payload,
            timeout=timeout,
        )
        resp.raise_for_status()
        obj = resp.json()
        item = (obj.get("data") or [{}])[0]
        raw_bytes = b""
        if item.get("b64_json"):
            raw_bytes = base64.b64decode(item["b64_json"])
        elif item.get("url"):
            dl = http_request("GET", str(item["url"]), timeout=30.0)
            dl.raise_for_status()
            raw_bytes = dl.content
            item["b64_json"] = base64.b64encode(raw_bytes).decode("ascii")
        return {"created": int(obj.get("created") or now), "data": [{"b64_json": item.get("b64_json", "")}]}, raw_bytes


class EmbeddingsProvider:
    """OpenAI ``/v1/embeddings`` adapter (or deterministic offline unit vector)."""

    def __init__(self, cfg: Dict[str, Any]):
        self.cfg = cfg

    def embed(self, texts: List[str]) -> Tuple[List[List[float]], str]:
        backend = str(self.cfg.get("backend", "openai")).lower()
        if backend == "mock":
            dims = int(self.cfg.get("mock_dims", 64))
            vecs: List[List[float]] = []
            for t in texts:
                h = hashlib.sha256(t.encode("utf-8")).digest()
                raw = [((h[i % len(h)] / 127.5) - 1.0) for i in range(dims)]
                norm = math.sqrt(sum(x * x for x in raw)) or 1.0
                vecs.append([x / norm for x in raw])
            return vecs, "mock-embeddings"

        base_url = str(self.cfg.get("base_url", "https://api.openai.com/v1")).rstrip("/")
        key = resolve_secret(str(self.cfg.get("api_key_env", "OPENAI_API_KEY")))
        hdrs = {"Authorization": "Bearer " + key} if key else {}
        model = str(self.cfg.get("model") or "text-embedding-3-small")
        timeout = float(self.cfg.get("timeout_seconds", 20.0))
        resp = http_request(
            "POST",
            base_url + "/embeddings",
            headers=hdrs,
            json_body={"model": model, "input": texts},
            timeout=timeout,
        )
        resp.raise_for_status()
        data = sorted(resp.json().get("data") or [], key=lambda d: int(d.get("index", 0)))
        return [list(d.get("embedding") or []) for d in data], model


class WeatherProvider:
    """WeatherAPI-compatible adapter backed by keyless Open-Meteo or static offline data."""

    def __init__(self, cfg: Dict[str, Any], location: Dict[str, Any]):
        self.cfg = cfg
        self.loc = location
        self._lock = threading.Lock()
        self._cache_ts: float = 0.0
        self._cache: Dict[str, Any] = {}

    def _fetch_open_meteo(self, lat: float, lon: float) -> Dict[str, Any]:
        ttl = float(self.cfg.get("cache_ttl_seconds", 900.0))
        with self._lock:
            if self._cache and (time.time() - self._cache_ts) < ttl:
                return self._cache

        timeout = float(self.cfg.get("timeout_seconds", 5.0))
        url = (
            "https://api.open-meteo.com/v1/forecast?"
            "latitude=%s&longitude=%s"
            "&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m"
            "&daily=temperature_2m_max,temperature_2m_min,weather_code&forecast_days=3&timezone=auto"
            % (lat, lon)
        )
        resp = http_request("GET", url, timeout=timeout)
        resp.raise_for_status()
        raw = resp.json()
        cur = raw.get("current") or {}
        code = int(cur.get("weather_code", 2))
        parsed = {
            "temp_c": float(cur.get("temperature_2m", 18.0)),
            "humidity": int(cur.get("relative_humidity_2m", 55)),
            "wind_kph": float(cur.get("wind_speed_10m", 10.0)),
            "condition_text": _WMO_CONDITIONS.get(code, "Partly cloudy"),
            "daily": raw.get("daily") or {},
        }
        with self._lock:
            self._cache = parsed
            self._cache_ts = time.time()
        return parsed

    def current_and_forecast(self, _query: Dict[str, str], include_forecast: bool = False) -> Dict[str, Any]:
        lat = float(self.loc.get("lat", 51.5074))
        lon = float(self.loc.get("lng", -0.1278))
        city = str(self.loc.get("city", "London"))
        region = str(self.loc.get("region", city))
        country = str(self.loc.get("country", "United Kingdom"))
        tz_id = str(self.loc.get("tz_id", "UTC"))

        backend = str(self.cfg.get("backend", "open_meteo")).lower()
        temp_c = float(self.cfg.get("static_temp_c", 20.0))
        humidity = int(self.cfg.get("static_humidity", 50))
        wind_kph = 8.0
        cond_text = str(self.cfg.get("static_condition", "Partly cloudy"))
        daily: Dict[str, Any] = {}

        if backend == "open_meteo":
            try:
                data = self._fetch_open_meteo(lat, lon)
                temp_c = data["temp_c"]
                humidity = data["humidity"]
                wind_kph = data["wind_kph"]
                cond_text = data["condition_text"]
                daily = data["daily"]
            except Exception:
                pass

        now_local = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
        result: Dict[str, Any] = {
            "location": {
                "name": city,
                "region": region,
                "country": country,
                "lat": lat,
                "lon": lon,
                "tz_id": tz_id,
                "localtime": now_local,
            },
            "current": {
                "temp_c": round(temp_c, 1),
                "temp_f": round(temp_c * 9.0 / 5.0 + 32.0, 1),
                "is_day": 1 if 6 <= datetime.datetime.now().hour < 20 else 0,
                "condition": {"text": cond_text, "icon": "", "code": 1003},
                "wind_kph": round(wind_kph, 1),
                "humidity": humidity,
            },
        }
        if include_forecast:
            dates = daily.get("time") or [datetime.date.today().isoformat()]
            maxs = daily.get("temperature_2m_max") or [temp_c + 2.0]
            mins = daily.get("temperature_2m_min") or [temp_c - 3.0]
            codes = daily.get("weather_code") or [2]
            days = []
            for i, d_str in enumerate(dates[:3]):
                hi = float(maxs[i]) if i < len(maxs) else temp_c + 2.0
                lo = float(mins[i]) if i < len(mins) else temp_c - 3.0
                c_txt = _WMO_CONDITIONS.get(int(codes[i]) if i < len(codes) else 2, cond_text)
                days.append(
                    {
                        "date": str(d_str),
                        "day": {
                            "maxtemp_c": round(hi, 1),
                            "mintemp_c": round(lo, 1),
                            "avgtemp_c": round((hi + lo) / 2.0, 1),
                            "condition": {"text": c_txt, "code": 1003},
                        },
                    }
                )
            result["forecast"] = {"forecastday": days}
        return result
