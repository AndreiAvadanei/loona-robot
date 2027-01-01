"""Local Ollama + deterministic Mock OpenAI-compatible Chat Completions adapters.

Allows switching the chat to 100% offline local LLM inference on a LAN host
(e.g. ``qwen3.5:9b``) with zero code changes (``providers.chat.backend = "ollama"``).
Uses pure stdlib ``http_client`` for Python 3.8+ zero-dependency portability.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Dict, Iterator, List, Optional

from ..config import LoonaConfig
from ..http_client import http_request, iter_response_lines, open_stream_lines
from ..languages import resolve_lang_code
from ..locale_loader import language_prompt_label
from .chat_gemini import apply_default_language_messages

_DATA_URI_RE = re.compile(r"^data:[^;]+;base64,(.+)$", re.S)


def _openai_messages_to_ollama(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for msg in messages or []:
        role = str(msg.get("role", "user")).lower()
        raw_content = msg.get("content", "")
        if isinstance(raw_content, str):
            out.append({"role": role, "content": raw_content})
        elif isinstance(raw_content, list):
            texts: List[str] = []
            images: List[str] = []
            for item in raw_content:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "text" and item.get("text"):
                    texts.append(str(item["text"]))
                elif item.get("type") == "image_url":
                    img = item.get("image_url")
                    url = img.get("url", "") if isinstance(img, dict) else str(img or "")
                    m = _DATA_URI_RE.match(url.strip())
                    if m:
                        images.append(m.group(1).strip())
            entry: Dict[str, Any] = {"role": role, "content": "\n".join(texts)}
            if images:
                entry["images"] = images
            out.append(entry)
    return out or [{"role": "user", "content": "Hello!"}]


class OllamaChatProvider:
    def __init__(self, cfg: LoonaConfig):
        self.cfg = cfg.providers["chat"]
        self.lang_cfg = cfg.language

    def _payload(self, req_json: Dict[str, Any], stream: bool) -> Dict[str, Any]:
        model = str(self.cfg.get("ollama_model", "qwen3.5:9b"))
        think = bool(self.cfg.get("ollama_think", False))
        opts: Dict[str, Any] = {}
        if "temperature" in req_json and req_json["temperature"] is not None:
            opts["temperature"] = float(req_json["temperature"])
        if "max_tokens" in req_json and req_json["max_tokens"]:
            opts["num_predict"] = int(req_json["max_tokens"])
        if req_json.get("skip_language_override"):
            msgs = list(req_json.get("messages") or [])
        else:
            msgs = apply_default_language_messages(req_json.get("messages") or [], self.lang_cfg)
        payload: Dict[str, Any] = {
            "model": model,
            "messages": _openai_messages_to_ollama(msgs),
            "stream": stream,
            "think": think,
        }
        if str(req_json.get("response_mime_type") or "").lower() == "application/json":
            payload["format"] = "json"
        if opts:
            payload["options"] = opts
        return payload

    def complete(self, req_json: Dict[str, Any]) -> Dict[str, Any]:
        base = str(self.cfg.get("ollama_url", "http://127.0.0.1:11434")).rstrip("/")
        model = str(self.cfg.get("ollama_model", "qwen3.5:9b"))
        timeout = float(self.cfg.get("timeout_seconds", 60.0))
        r = http_request("POST", f"{base}/api/chat", json_body=self._payload(req_json, stream=False), timeout=timeout)
        r.raise_for_status()
        data = r.json()
        text = str((data.get("message") or {}).get("content", ""))
        now = int(time.time())
        return {
            "id": f"chatcmpl-{uuid.uuid4().hex[:24]}",
            "object": "chat.completion",
            "created": now,
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text, "refusal": None},
                    "finish_reason": "stop",
                    "logprobs": None,
                }
            ],
            "usage": {
                "prompt_tokens": int(data.get("prompt_eval_count", 0)),
                "completion_tokens": int(data.get("eval_count", 0)),
                "total_tokens": int(data.get("prompt_eval_count", 0)) + int(data.get("eval_count", 0)),
            },
        }

    def stream_sse(self, req_json: Dict[str, Any]) -> Iterator[bytes]:
        base = str(self.cfg.get("ollama_url", "http://127.0.0.1:11434")).rstrip("/")
        model = str(self.cfg.get("ollama_model", "qwen3.5:9b"))
        timeout = float(self.cfg.get("timeout_seconds", 60.0))
        cmpl_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())

        conn, resp = open_stream_lines(
            "POST", f"{base}/api/chat", json_body=self._payload(req_json, stream=True), timeout=timeout
        )

        def _gen() -> Iterator[bytes]:
            role_chunk = {
                "id": cmpl_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(role_chunk, ensure_ascii=False)}\n\n".encode("utf-8")

            for line in iter_response_lines(conn, resp):
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                delta = str((obj.get("message") or {}).get("content", ""))
                if delta:
                    chunk = {
                        "id": cmpl_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {"content": delta}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
                if obj.get("done"):
                    break

            stop_chunk = {
                "id": cmpl_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
            yield f"data: {json.dumps(stop_chunk, ensure_ascii=False)}\n\n".encode("utf-8")
            yield b"data: [DONE]\n\n"

        return _gen()

    def search_web(self, query: str, *, lang: Optional[str] = None) -> Dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            raise ValueError("missing 'query'")
        req: Dict[str, Any] = {"messages": [{"role": "user", "content": q}]}
        if lang:
            eff_code = resolve_lang_code(lang, default="ro")
            req["skip_language_override"] = True
            if eff_code == "en":
                prompt = "Answer briefly, in natural English, without markdown or emoji."
            elif eff_code == "ro":
                prompt = "Answer briefly, in natural Romanian, without markdown or emoji."
            else:
                prompt = f"Answer briefly, in natural {language_prompt_label(eff_code)}, without markdown or emoji."
            req["messages"].insert(0, {"role": "system", "content": prompt})
        res = self.complete(req)
        ans = str(((res.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return {"ok": True, "query": q, "answer": ans, "sources": [], "grounded": False, "model": res.get("model")}


class MockChatProvider:
    """Deterministic zero-network chat provider for offline contract tests."""

    def _reply_text(self, req_json: Dict[str, Any]) -> str:
        msgs = req_json.get("messages") or []
        user_txt = ""
        for m in reversed(msgs):
            if m.get("role") == "user":
                c = m.get("content", "")
                user_txt = c if isinstance(c, str) else " ".join(
                    str(x.get("text", "")) for x in c if isinstance(x, dict)
                )
                break
        return f"{{joy}} Woof! Loona heard: {user_txt[:80] or 'hello'}."

    def complete(self, req_json: Dict[str, Any]) -> Dict[str, Any]:
        now = int(time.time())
        text = self._reply_text(req_json)
        return {
            "id": f"chatcmpl-mock-{now}",
            "object": "chat.completion",
            "created": now,
            "model": "loona-local-mock",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text, "refusal": None},
                    "finish_reason": "stop",
                    "logprobs": None,
                }
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 16, "total_tokens": 26},
        }

    def stream_sse(self, req_json: Dict[str, Any]) -> Iterator[bytes]:
        now = int(time.time())
        cmpl_id = f"chatcmpl-mock-{now}"
        text = self._reply_text(req_json)
        role_chunk = {
            "id": cmpl_id,
            "object": "chat.completion.chunk",
            "created": now,
            "model": "loona-local-mock",
            "choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(role_chunk, ensure_ascii=False)}\n\n".encode("utf-8")
        for word in text.split(" "):
            chunk = {
                "id": cmpl_id,
                "object": "chat.completion.chunk",
                "created": now,
                "model": "loona-local-mock",
                "choices": [{"index": 0, "delta": {"content": word + " "}, "finish_reason": None}],
            }
            yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")
        stop_chunk = {
            "id": cmpl_id,
            "object": "chat.completion.chunk",
            "created": now,
            "model": "loona-local-mock",
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield f"data: {json.dumps(stop_chunk, ensure_ascii=False)}\n\n".encode("utf-8")
        yield b"data: [DONE]\n\n"

    def search_web(self, query: str, *, lang: Optional[str] = None) -> Dict[str, Any]:
        q = str(query or "").strip()
        if not q:
            raise ValueError("missing 'query'")
        return {
            "ok": True,
            "query": q,
            "answer": f"Rezultat local simulat pentru: {q}.",
            "sources": [{"title": "Loona Local Mock News", "url": "https://example.invalid/mock-news"}],
            "grounded": True,
            "model": "loona-local-mock",
        }
