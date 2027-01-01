"""OpenAI-compatible Chat Completions adapter backed by Google Gemini API.

Supports:
  - Streaming SSE (``stream: true``) for ChatMachine, ChatAssist, StorytellingMachine
  - Non-streaming JSON (``stream: false``) for CustomAgent, memory_processor, memory_convert
  - Multimodal ``image_url`` (``data:image/jpeg;base64,...``) for vision chat
  - Modern Gemini 3.x (default ``gemini-3.6-flash`` with ``thinkingLevel: "minimal"``;
    auto-maps ``minimal`` -> ``low`` if user switches to ``gemini-3.7-flash``/``3.8-flash``)
  - Zero third-party dependencies (runs identically on robot Python 3.8 & LAN hosts)
  - Eager connection/status check before yielding SSE chunks so upstream errors
    can cleanly fall back without sending a broken HTTP 200 stream
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Dict, Iterator, List, Optional, Tuple

from ..config import LoonaConfig, resolve_secret
from ..http_client import http_request, iter_response_lines, open_stream_lines
from ..languages import LANGUAGE_REGISTRY, get_language, resolve_lang_code
from ..locale_loader import available_locale_packs, get_locale_pack, language_prompt_label
from ..text_norm import fold_diacritics, normalize_for_match

_DATA_URI_RE = re.compile(r"^data:([^;]+);base64,(.+)$", re.S)
_STORY_LANG_RE = re.compile(r'("user\'s language"\s*:\s*)"[^"]*"', re.I)
_SAME_LANG_RE = re.compile(
    r"(?:Respond|Response)\s+(?:to\s+the\s+user\s+)?in\s+the\s+same\s+language\s+as\s+the\s+user(?:'s\s+latest\s+message)?",
    re.I,
)

# Internal JSON-only utility prompts from MII_app that expect strict structured output
# (memory extraction / evaluation) where we must never break JSON keys or schema.
_STRUCTURED_ONLY_MARKERS = (
    "memory_summary",
    "important_events",
    "judge_reasons_for_disliking",
    "judge_chat_effect",
    '"Best_agent"',
)

_LIVE_SEARCH_PATTERNS = (
    # Romanian news / live lookup triggers
    re.compile(r"\b(?:ultimele\s+stiri|ce\s+stiri|stiri\s+(?:azi|astazi|noi|din|despre|de\s+azi)|noutati\s+(?:azi|astazi|din))\b"),
    re.compile(r"\b(?:cauta\s+pe\s+(?:net|internet|google|web)|cautare\s+(?:pe\s+net|live|web))\b"),
    re.compile(r"\b(?:curs(?:ul)?\s+(?:euro|dolar|bnr|valutar)|cat\s+(?:e|este)\s+(?:euro|dolarul|bitcoin|btc|aurul))\b"),
    re.compile(r"\b(?:pret(?:ul)?\s+(?:bitcoin|btc|eth|aur|actiuni|benzina|motorina))\b"),
    re.compile(r"\b(?:cat\s+(?:e|este|a\s+fost)\s+scorul|cine\s+a\s+castigat|rezultat(?:ul|ele)?\s+(?:meci|meciul|meciului|la\s+fotbal))\b"),
    re.compile(r"\b(?:ce\s+s-?a\s+intamplat\s+(?:azi|astazi|ieri|in\s+lume|in\s+romania))\b"),
    re.compile(r"\b(?:cine\s+(?:e|este)\s+(?:acum|actualul)\s+(?:presedinte|premier|prim-?ministru|campion))\b"),
    # English news / live lookup triggers
    re.compile(r"\b(?:latest\s+news|today'?s?\s+news|news\s+(?:today|about|in)|breaking\s+news)\b"),
    re.compile(r"\b(?:search\s+(?:the\s+)?(?:web|net|internet|online|google)|look\s+up\s+online)\b"),
    re.compile(r"\b(?:live\s+score|who\s+won\s+(?:the|today|last\s+night)|exchange\s+rate|price\s+of\s+(?:bitcoin|btc|gold|euro))\b"),
)


def _strip_accents_lower(text: str) -> str:
    return fold_diacritics(text or "").lower()


def _extract_last_user_text(messages: List[Dict[str, Any]]) -> str:
    for msg in reversed(messages or []):
        if str(msg.get("role", "")).lower() != "user":
            continue
        raw = msg.get("content", "")
        if isinstance(raw, str):
            return raw
        if isinstance(raw, list):
            parts = [str(item.get("text", "")) for item in raw if isinstance(item, dict) and item.get("type") == "text"]
            return " ".join(parts)
    return ""


def needs_live_web_search(
    messages: List[Dict[str, Any]],
    *,
    lang: Optional[str] = None,
    langs: Optional[List[str]] = None,
) -> bool:
    """Detect when a user question needs real-time web grounding (news, scores, prices, live lookup)."""
    joined_preview = "\n".join(
        str(m.get("content", ""))[:1500]
        for m in (messages or [])
        if isinstance(m.get("content"), str)
    )
    if any(marker in joined_preview for marker in _STRUCTURED_ONLY_MARKERS):
        return False
    if "story_summary" in joined_preview:
        return False

    user_txt = _extract_last_user_text(messages)
    if not user_txt:
        return False
    # MII_app wraps user speech inside prompt templates; focus on the tail / quoted user utterance
    tail = user_txt[-400:]
    norm = fold_diacritics(tail).lower()
    if any(pat.search(norm) for pat in _LIVE_SEARCH_PATTERNS):
        return True

    norm_match = normalize_for_match(tail)
    candidate_codes: List[str] = []
    seen: set = set()
    for raw_c in ([lang] if lang else []) + list(langs or []) + available_locale_packs():
        c = resolve_lang_code(raw_c, default="")
        if not c or c in seen:
            continue
        seen.add(c)
        candidate_codes.append(c)

    for code in candidate_codes:
        pack = get_locale_pack(code)
        if pack.is_fallback or not pack.live_search_patterns:
            continue
        for pat in pack.live_search_patterns:
            if pat.search(norm) or pat.search(norm_match):
                return True
    return False


def _extract_grounding_sources(payload: Dict[str, Any]) -> List[Dict[str, str]]:
    """Extract deduplicated web sources from Gemini ``groundingMetadata``."""
    cands = payload.get("candidates") or []
    if not cands:
        return []
    gm = cands[0].get("groundingMetadata") or {}
    chunks = gm.get("groundingChunks") or []
    seen = set()
    sources: List[Dict[str, str]] = []
    for ch in chunks:
        if not isinstance(ch, dict):
            continue
        web = ch.get("web") or {}
        url = str(web.get("uri") or "").strip()
        title = str(web.get("title") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        sources.append({"title": title or url, "url": url})
    return sources


def apply_default_language_messages(
    messages: List[Dict[str, Any]],
    lang_cfg: Optional[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Enforce default response language (e.g. Romanian) across all MII_app prompts.

    - Rewrites Storytelling's hardcoded ``"user's language":"English"`` to the configured language.
    - Rewrites ChatMachine's hardcoded ``Respond in the same language as the user`` inside
      user prompts so there is zero conflict with the system language rule.
    - Appends a strict language directive to the system prompt while explicitly preserving
      English ``{emotion}`` tags (``{joy}``, ``{curiosity}``, etc.) and required JSON keys
      (e.g. ``story_summary``) that ``1.2.82.MII_app`` parses in C++.
    - Leaves internal non-conversational classifier/memory prompts untouched so JSON parsing
      never breaks.
    """
    if not lang_cfg or not lang_cfg.get("force_chat_language", True):
        return messages or []
    raw_code = str(lang_cfg.get("default", "")).strip().lower()
    if not raw_code or raw_code.startswith("en"):
        return messages or []
    lang_code = resolve_lang_code(raw_code, default=raw_code)
    if lang_code == "en":
        return messages or []

    if lang_code in LANGUAGE_REGISTRY:
        prof = get_language(lang_code)
        lang_name = prof.english_name
        lang_label = f"{lang_name} (română)" if lang_code == "ro" else language_prompt_label(lang_code)
    else:
        lang_name = str(lang_cfg.get("name", "")).strip()
        if not lang_name:
            return messages or []
        lang_label = lang_name

    # Check if this is an internal non-conversational JSON-only prompt
    joined_preview = "\n".join(
        str(m.get("content", ""))[:2000]
        for m in (messages or [])
        if isinstance(m.get("content"), str)
    )
    if any(marker in joined_preview for marker in _STRUCTURED_ONLY_MARKERS):
        return messages or []

    is_storytelling = "story_summary" in joined_preview or "user's language" in joined_preview

    out: List[Dict[str, Any]] = []
    for msg in messages or []:
        m = dict(msg)
        raw = m.get("content", "")
        if isinstance(raw, str):
            updated = raw
            if is_storytelling and "user's language" in updated.lower():
                updated = _STORY_LANG_RE.sub(lambda match: f'{match.group(1)}"{lang_name}"', updated)
            if not is_storytelling and _SAME_LANG_RE.search(updated):
                updated = _SAME_LANG_RE.sub(f"Respond in natural, colloquial {lang_label}", updated)
            m["content"] = updated
        out.append(m)

    if is_storytelling:
        directive = (
            f"IMPORTANT LANGUAGE OVERRIDE: Tell the entire story, praise/encouragement, and interactive question "
            f"in natural, vivid, child-friendly {lang_label}. "
            f"Keep all JSON keys inside \"story_summary\" strictly in English exactly as specified in the format, "
            f"while writing the values and story text in {lang_name}. Never use emojis."
        )
    else:
        example_hint = (
            '(for example: "{joy} Salut! Ce mai faci?")'
            if lang_code == "ro"
            else f'(for example: "{{joy}} <your reply in {lang_name}>")'
        )
        directive = (
            f"IMPORTANT DEFAULT LANGUAGE RULE: Your default language is {lang_label}. "
            f"Always reply in natural, warm, colloquial {lang_name} — even if the system instructions, "
            f"conversation history, or user message are in English — unless the user explicitly asks you to "
            f"switch to another language. "
            f"CRITICAL FORMAT RULE: If the prompt asks you to start your reply with an emotion tag in curly braces "
            f"(one of: {{amusement}}, {{approval}}, {{caring}}, {{excitement}}, {{joy}}, {{angry}}, {{disapproval}}, "
            f"{{sadness}}, {{confusion}}, {{curiosity}}, {{realization}}), ALWAYS keep that emotion tag strictly in "
            f"English inside curly braces, followed immediately by your reply in {lang_name} "
            f"{example_hint}. Never translate the tag inside {{}}, and never use emojis."
        )

    # Also append a brief reminder to the last user text turn so it is never overridden by MII_app's long user prompt
    if not is_storytelling:
        reminder = f"\n\n[Language requirement: Reply in natural {lang_label}, keeping any required {{emotion}} tag in English.]"
        for m in reversed(out):
            if str(m.get("role", "")).lower() == "user":
                rc = m.get("content", "")
                if isinstance(rc, str):
                    m["content"] = rc + reminder
                elif isinstance(rc, list):
                    new_list = list(rc)
                    new_list.append({"type": "text", "text": reminder.strip()})
                    m["content"] = new_list
                break

    # Append to existing system message or prepend a new system message
    for m in out:
        if str(m.get("role", "")).lower() == "system" and isinstance(m.get("content"), str):
            m["content"] = m["content"].rstrip() + "\n\n" + directive
            return out
    out.insert(0, {"role": "system", "content": directive})
    return out


def _openai_messages_to_gemini(messages: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Convert OpenAI ``messages`` (including multimodal content arrays) to Gemini format."""
    sys_parts: List[Dict[str, Any]] = []
    contents: List[Dict[str, Any]] = []

    for msg in messages or []:
        role = str(msg.get("role", "user")).lower()
        raw_content = msg.get("content", "")
        parts: List[Dict[str, Any]] = []

        if isinstance(raw_content, str):
            if raw_content:
                parts.append({"text": raw_content})
        elif isinstance(raw_content, list):
            for item in raw_content:
                if not isinstance(item, dict):
                    continue
                itype = item.get("type")
                if itype == "text" and item.get("text"):
                    parts.append({"text": str(item["text"])})
                elif itype == "image_url":
                    img = item.get("image_url")
                    url = img.get("url", "") if isinstance(img, dict) else str(img or "")
                    m = _DATA_URI_RE.match(url.strip())
                    if m:
                        parts.append(
                            {
                                "inlineData": {
                                    "mimeType": m.group(1).strip(),
                                    "data": m.group(2).strip(),
                                }
                            }
                        )
        if not parts:
            continue

        if role == "system":
            sys_parts.extend(parts)
        else:
            g_role = "model" if role == "assistant" else "user"
            # Merge consecutive same-role turns so Gemini never rejects alternating-turn rules
            if contents and contents[-1]["role"] == g_role:
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": g_role, "parts": parts})

    if not contents:
        contents = [{"role": "user", "parts": [{"text": "Hello!"}]}]
    return sys_parts, contents


def build_thinking_config(model: str, cfg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Build model-appropriate Gemini thinkingConfig (Gemini 3.x thinkingLevel vs 2.5 thinkingBudget)."""
    ml = (model or "").lower()
    if "gemini-3" in ml:
        lvl = str(cfg.get("gemini_thinking_level", "minimal")).strip().lower()
        if not lvl or lvl in ("none", "off"):
            return None
        # gemini-3.7-flash and gemini-3.8-flash require >= "low" (reject "minimal")
        if lvl == "minimal" and any(x in ml for x in ("gemini-3.7", "gemini-3.8", "gemini-3.1-pro")):
            lvl = "low"
        return {"thinkingLevel": lvl}
    budget = cfg.get("gemini_thinking_budget", 0)
    if budget is not None and int(budget) >= 0:
        return {"thinkingBudget": int(budget)}
    return None


def _build_gemini_body(
    req_json: Dict[str, Any],
    model: str,
    cfg: Dict[str, Any],
    lang_cfg: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    raw_msgs = req_json.get("messages") or []
    effective_lang = None if req_json.get("skip_language_override") else lang_cfg
    msgs = apply_default_language_messages(raw_msgs, effective_lang)
    sys_parts, contents = _openai_messages_to_gemini(msgs)
    gen_cfg: Dict[str, Any] = {}
    if "temperature" in req_json and req_json["temperature"] is not None:
        gen_cfg["temperature"] = float(req_json["temperature"])
    if "max_tokens" in req_json and req_json["max_tokens"]:
        gen_cfg["maxOutputTokens"] = int(req_json["max_tokens"])
    elif "max_completion_tokens" in req_json and req_json["max_completion_tokens"]:
        gen_cfg["maxOutputTokens"] = int(req_json["max_completion_tokens"])
    if req_json.get("response_mime_type"):
        gen_cfg["responseMimeType"] = str(req_json["response_mime_type"])
    if req_json.get("thinking_level"):  # a request may ask for more thought than a chat answer gets
        cfg = {**cfg, "gemini_thinking_level": req_json["thinking_level"], "gemini_thinking_budget": 2048}
    tc = build_thinking_config(model, cfg)
    if tc is not None:
        gen_cfg["thinkingConfig"] = tc

    body: Dict[str, Any] = {"contents": contents}
    if sys_parts:
        body["systemInstruction"] = {"parts": sys_parts}
    if gen_cfg:
        body["generationConfig"] = gen_cfg

    # Live Google Search grounding (explicit web_search=True OR auto-detected news/live query)
    explicit_ws = req_json.get("web_search")
    auto_ws = bool(cfg.get("enable_web_search", True)) and not req_json.get("response_mime_type")
    active_lang = str((lang_cfg or {}).get("default") or "").strip() or None
    use_search = (explicit_ws is True) or (
        explicit_ws is None and auto_ws and needs_live_web_search(raw_msgs, lang=active_lang)
    )
    if use_search:
        body["tools"] = [{"google_search": {}}]
    return body


def _extract_text_from_gemini_payload(payload: Dict[str, Any]) -> Tuple[str, str]:
    cands = payload.get("candidates") or []
    if not cands:
        return "", ""
    cand = cands[0]
    parts = (cand.get("content") or {}).get("parts") or []
    chunks = []
    for p in parts:
        if isinstance(p, dict) and p.get("text") and not p.get("thought"):
            chunks.append(str(p["text"]))
    finish = str(cand.get("finishReason") or "")
    return "".join(chunks), finish


class GeminiChatProvider:
    def __init__(self, cfg: LoonaConfig):
        self.cfg = cfg.providers["chat"]
        self.lang_cfg = cfg.language

    def _api_key(self) -> str:
        key = resolve_secret(str(self.cfg.get("gemini_api_key_env", "GEMINI_API_KEY")))
        if not key:
            raise RuntimeError(f"Missing env var {self.cfg.get('gemini_api_key_env', 'GEMINI_API_KEY')}")
        return key

    def complete(self, req_json: Dict[str, Any]) -> Dict[str, Any]:
        api_key = self._api_key()
        model = str(self.cfg.get("gemini_model", "gemini-3.6-flash"))
        timeout = float(self.cfg.get("timeout_seconds", 30.0))
        body = _build_gemini_body(req_json, model, self.cfg, self.lang_cfg)

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        r = http_request("POST", url, json_body=body, headers={"x-goog-api-key": api_key}, timeout=timeout)
        r.raise_for_status()
        data = r.json()

        text, _ = _extract_text_from_gemini_payload(data)
        sources = _extract_grounding_sources(data)
        usage = data.get("usageMetadata") or {}
        now = int(time.time())
        out: Dict[str, Any] = {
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
                "prompt_tokens": int(usage.get("promptTokenCount", 0)),
                "completion_tokens": int(usage.get("candidatesTokenCount", 0)),
                "total_tokens": int(usage.get("totalTokenCount", 0)),
            },
        }
        if sources:
            out["sources"] = sources
            out["grounded"] = True
        return out

    def search_web(self, query: str, *, lang: Optional[str] = None) -> Dict[str, Any]:
        """Run a dedicated live web/news search using Gemini native Google Search grounding."""
        q = str(query or "").strip()
        if not q:
            raise ValueError("missing 'query'")
        default_code = str(self.lang_cfg.get("default", "ro")) if self.lang_cfg else "ro"
        eff_code = resolve_lang_code(lang or default_code, default="ro")
        if eff_code == "en":
            lang_label = "English"
        elif eff_code == "ro":
            lang_label = "Romanian"
        else:
            lang_label = language_prompt_label(eff_code)
        req_json = {
            "web_search": True,
            "skip_language_override": True,
            "temperature": 0.3,
            "max_tokens": 500,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"You are Loona, a helpful robot assistant with live web search. "
                        f"Answer concisely, accurately, and up-to-date in natural {lang_label} "
                        f"(3-5 short sentences or crisp bullet points suitable for reading aloud). "
                        f"Do not invent facts and do not use emojis or markdown links."
                    ),
                },
                {"role": "user", "content": q},
            ],
        }
        res = self.complete(req_json)
        answer = str(((res.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        return {
            "ok": True,
            "query": q,
            "answer": answer,
            "sources": res.get("sources") or [],
            "grounded": bool(res.get("grounded") or res.get("sources")),
            "model": res.get("model"),
        }

    def stream_sse(self, req_json: Dict[str, Any]) -> Iterator[bytes]:
        """Open & validate the Gemini SSE stream eagerly before returning the chunk iterator."""
        api_key = self._api_key()
        model = str(self.cfg.get("gemini_model", "gemini-3.6-flash"))
        timeout = float(self.cfg.get("timeout_seconds", 30.0))
        body = _build_gemini_body(req_json, model, self.cfg, self.lang_cfg)
        cmpl_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent?alt=sse"
        conn, resp = open_stream_lines("POST", url, json_body=body, headers={"x-goog-api-key": api_key}, timeout=timeout)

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
                if not line or not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw or raw == "[DONE]":
                    continue
                try:
                    payload = json.loads(raw)
                except Exception:
                    continue
                delta_text, _ = _extract_text_from_gemini_payload(payload)
                if delta_text:
                    chunk = {
                        "id": cmpl_id,
                        "object": "chat.completion.chunk",
                        "created": created,
                        "model": model,
                        "choices": [{"index": 0, "delta": {"content": delta_text}, "finish_reason": None}],
                    }
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n".encode("utf-8")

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
