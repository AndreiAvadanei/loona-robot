"""Intent Classification & Agent Routing Engine (Dual-Mode: Gemini Embeddings / Ollama / Exact).

Replaces KEYI's cloud intent endpoints:
  1. POST :8001/inference/resolveintent  -> fast RO/EN command matcher + clean semantic similarity
  2. POST :8001/ai/intent                -> same semantic intent classifier
  3. POST :8001/ai/faq                   -> local FAQ matcher
  4. POST :8001/inference/intent         -> fast AgentIntent router (sub-ms RO/EN exit/draw/vision
                                            fast-path + fixed prompt to Gemini 3.5 Flash-Lite / Ollama)
  5. POST :8500/v1/embeddings            -> Gemini or Ollama embeddings

Key reliability & latency improvements verified against 1.2.82.MII_app decompilation:
  - Filters ``type=0`` negative examples from ``intent.sqlite3`` (so negative phrases never
    false-fire) and excludes noisy ``GPT``/``Advise`` rows from vector matching.
  - Loads curated Romanian + bilingual English intents (``data/romanian_intents.json``) with
    diacritic folding (ș->s, ț->t, ă/â->a, î->i) and polite wrapper stripping
    ("Loona, te rog ...", "poți să ...", "hai să ...") for <1 ms command hits.
  - Fixes KEYI's firmware AgentIntent prompt bug (``Do's #2`` omitted ``"close_agent"``!) and
    fast-paths Romanian & English exit/draw/charge/vision utterances in <1 ms so multi-turn chat
    exits cleanly via ``close_agent`` -> ``InnerEvent(0x3d)`` -> ``退出GPT`` every single time.
"""
from __future__ import annotations

import array
import hashlib
import json
import math
import operator
import os
import pathlib
import re
import sqlite3
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

from . import extra_acts
from .config import LoonaConfig, resolve_secret
from .http_client import http_request
from .languages import resolve_lang_code
from .locale_loader import loaded_packs_for_languages
from .providers.chat_gemini import build_thinking_config
from .text_norm import (
    fold_diacritics,
    normalize_for_match as normalize_folded,
    normalize_text,
    script_bucket as _script_bucket,
)

VALID_AGENTS = {
    "chat_agent",
    "draw_agent",
    "charge_setting_agent",
    "assist_agent",
    "close_agent",
}
VALID_TOOLS = {"visual_tool", "none_tool"}

# Intents excluded from generic vector matching:
# - GPT/Chat/ChatGPT: redundant when already talking and hijacks draw/exit prompts
# - Advise: 647 broad English rows in intent.sqlite3 that false-trigger on filler chatter;
#   vision questions ("ce vezi", "what is this") are routed cleanly via AgentIntent visual_tool!
_SKIP_VECTOR_INTENTS = {"GPT", "Chat", "ChatGPT", "Advise"}

_MUL = operator.mul

# Polite / conversational prefix & suffix wrappers stripped before Tier-1 command matching
_PREFIX_WRAPPERS = (
    "hei loona ",
    "hey loona ",
    "hello loona ",
    "salut loona ",
    "buna loona ",
    "loona ",
    "luna ",
    "luno ",
    "te rog frumos ",
    "te rog mult ",
    "te rog ",
    "rog frumos ",
    "please ",
    "poti sa ",
    "poti sa mi ",
    "poti sa te ",
    "ai putea sa ",
    "ai putea sa mi ",
    "vreau sa ",
    "vreau sa mi ",
    "as vrea sa ",
    "hai sa ",
    "haide sa ",
    "hai ",
    "haide ",
    "can you please ",
    "can you ",
    "could you please ",
    "could you ",
    "would you ",
    "ok ",
    "okay ",
    "bine ",
    "bun ",
)
_SUFFIX_WRAPPERS = (
    " te rog frumos",
    " te rog mult",
    " te rog",
    " please",
    " loona",
    " luna",
    " acum",
    " right now",
    " now",
    " pentru mine",
    " for me",
)

# ---- Fast-path regex patterns (operated on diacritic-folded lowercase text) ----

# Exit / end multi-turn chat -> AgentIntent: close_agent, resolveintent: EndGPT
_EXIT_EXACT: Set[str] = {
    "gata",
    "gata cu vorba",
    "gata pentru azi",
    "gata atat",
    "pa",
    "pa pa",
    "la revedere",
    "ne vedem",
    "ne vedem mai tarziu",
    "ne auzim",
    "pe curand",
    "pe mai tarziu",
    "opreste te",
    "opreste",
    "opreste chatul",
    "opreste conversatia",
    "opreste discutia",
    "inchide",
    "inchide chatul",
    "inchide conversatia",
    "incheie conversatia",
    "incheie discutia",
    "iesi",
    "iesi din chat",
    "iesi din conversatie",
    "nu mai vorbim",
    "nu mai vreau sa vorbim",
    "nu mai vorbi",
    "ajunge",
    "destul",
    "atat",
    "las o balta",
    "am treaba",
    "te las",
    "te las acum",
    "trebuie sa plec",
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
    "i am done chatting",
    "im done chatting",
    "that is all",
    "thats all",
    "that s all",
    "never mind",
    "nevermind",
}

# Everyday small-talk / greetings that MUST stay in chat_agent and NEVER trigger
# an animation or game via semantic similarity (e.g. "Ce faci, Loona?" -> "Show"!)
_CHAT_ONLY_PHRASES: Set[str] = {
    "ce faci",
    "ce mai faci",
    "ce mai zici",
    "ce mai zici azi",
    "ce faci azi",
    "ce faci astazi",
    "cum esti",
    "cum te simti",
    "esti bine",
    "salut",
    "buna",
    "buna ziua",
    "buna seara",
    "buna dimineata",
    "hei",
    "hey",
    "servus",
    "neatza",
    "neata",
    "alo",
    "hello",
    "hi",
    "how are you",
    "how are you doing",
    "what are you doing",
    "whats up",
    "what is up",
    "da",
    "nu",
    "bine",
    "multumesc",
    "mersi",
    "super",
    "cool",
    "tare",
    "frumos",
    "ok",
    "okay",
}

_EXIT_RE = re.compile(
    r"\b("
    r"opreste\s+(?:chatul|conversatia|discutia)"
    r"|opreste\s+te(?!\s+de\s+tot)(?:\s+din\s+vorbit)?"
    r"|inchide\s+(?:chatul|conversatia|discutia)"
    r"|incheie\s+(?:chatul|conversatia|discutia)"
    r"|iesi\s+din\s+(?:chat|conversatie|discutie)"
    r"|nu\s+mai\s+(?:vorbim|vreau\s+sa\s+vorb\w*|am\s+chef\s+sa\s+vorb\w*)"
    r"|gata\s+(?:cu\s+vorba|cu\s+chatul|am\s+terminat|pentru\s+azi|pe\s+azi|pa|stop|ajunge)"
    r"|ajunge\s+(?:pe|pentru)\s+(?:azi|ziua\s+de\s+azi)"
    r"|trebuie\s+sa\s+(?:plec|merg|ma\s+duc)"
    r"|(?:vorbim|ne\s+vedem|ne\s+auzim)\s+(?:maine|mai\s+tarziu|alta\s+data|curand)"
    r"|(?:pa|stop)\s+gata"
    r"|am\s+terminat\s+de\s+vorbit"
    r"|la\s+revedere"
    r"|stop\s+(?:chatting|talking|conversation)"
    r"|exit\s+(?:chat|conversation|gpt)"
    r"|end\s+(?:chat|conversation)"
    r"|close\s+(?:chat|conversation)"
    r"|i\s*(?:am|m)\s+done\s*(?:chatting|talking)?"
    r")\b"
)

_DRAW_RE = re.compile(
    r"\b("
    r"deseneaza|deseneaz\w*|picteaza|schiteaza"
    r"|fa\s+(?:un\s+desen|o\s+imagine|o\s+poza\s+cu)"
    r"|genereaza\s+(?:o\s+imagine|un\s+desen|o\s+poza)"
    r"|creeaza\s+(?:o\s+imagine|un\s+desen|o\s+poza)"
    r"|draw|paint|sketch"
    r"|generate\s+(?:a\s+picture|an?\s+image)"
    r"|make\s+(?:a\s+picture|an?\s+image)"
    r"|create\s+(?:a\s+picture|an?\s+image)"
    r"|picture\s+of|image\s+(?:of|with)"
    r")\b"
)

_CHARGE_SETTING_RE = re.compile(
    r"\b("
    r"setari\s+(?:de\s+)?(?:auto\s*)?incarcare"
    r"|incarcare\s+automata"
    r"|reseteaza\s+incarcarea"
    r"|configureaza\s+incarcarea"
    r"|auto[\s-]?(?:re)?charge"
    r"|recharge\s+setting"
    r"|charging\s+dock"
    r"|battery\s+setting"
    r"|go\s+to\s+charg\w*\s+dock"
    r")\b"
)

_VISUAL_RE = re.compile(
    r"\b("
    r"ce\s+vezi"
    r"|ce\s+(?:este|e)\s+(?:asta|aici|acesta|aceasta)"
    r"|ce\s+(?:tin|am)\s+in\s+mana"
    r"|uita\s+te\s+(?:la\s+asta|aici|la\s+mine|in\s+fata)"
    r"|ce\s+culoare\s+(?:are|este|e)\s+(?:asta|aici)"
    r"|descrie\s+ce\s+vezi"
    r"|poti\s+sa\s+vezi"
    r"|vezi\s+ce\s+(?:tin|am|e)"
    r"|what\s+is\s+this|what\s*s\s+this|whats\s+this"
    r"|what\s+do\s+you\s+see"
    r"|look\s+at\s+(?:this|me|that)"
    r"|what\s+am\s+i\s+holding"
    r"|what\s+color\s+is\s+this"
    r"|can\s+you\s+see\s+(?:this|me|what)"
    r")\b"
)

# Targeted Romanian/bilingual command regex patterns for <1 ms resolveintent hits
# Supports both imperative ("spune-mi", "vino", "dansează", "fă ca...") and 2nd-person
# subjunctive ("poți să-mi spui", "poți să vii", "poți să dansezi", "poți să faci ca...").
_COMMAND_PATTERNS: List[Tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:du\s+te|te\s+duci|merg[ei]|duci)\s+la\s+(?:incarc\w*|statie|priza)\b|\bincarc[ai]\s*(?:te)?\b"), "GoToCharge"),
    (re.compile(r"\b(?:cata|cat\s+la\s+suta|nivel\w*|arata\w*)\s+.*bateri\w*\b|\bbaterie\b"), "PowerDisplay"),
    (re.compile(r"\b(?:spun[ei]|spui|zi|zici|vreau|povest\w*)(?:\s+mi)?\s+o\s+poveste\b|\btell\s+(?:me\s+)?a\s+story\b"), "TellStory"),
    (re.compile(r"\b(?:cum\s+e|ce)\s+vreme\w*\b|\bprognoza\s+meteo\b|\bcate\s+grade\s+sunt\b"), "Weather"),
    (re.compile(r"\b(?:cat\s+(?:e|este)\s+ceasul|ce\s+ora\s+(?:e|este)|ce\s+data\s+e)\b"), "Date"),
    (re.compile(r"\b(?:fa\s+te|faci|prefa\s+te\s+ca\s+esti)\s+mort\w*\b|\bplay\s+dead\b"), "PlayDead"),
    (re.compile(r"\b(?:bat[ei]|dai?|da\s+mi)\s+(?:palma|pumnul)\b|\b(?:high\s+five|fist\s+bump)\b"), "FistBump"),
    (re.compile(r"\b(?:plimb[ai](?:\s+te)?|vino|vii)\s+(?:pe\s+aici|aici|la\s+mine|incoace)\b|\bplimb[ai]\s+te\b|\bmerg[ei]\s+(?:inainte|drept|in\s+fata)\b"), "ComeForward"),
    (re.compile(r"\b(?:da\s+te|dai|merg[ei]|fa\s+un\s+pas)\s+inapoi\b|\bretrag[ei]\s*(?:te)?\b"), "BackUp"),
    (re.compile(r"\b(?:intoarc[ei]|intorci|invart[ei]|invarti|rotest[ei]|fa\s+o\s+pirueta)\b(?!\s+la\s+(?:stanga|dreapta))"), "TurnAround"),
    (re.compile(r"\b(?:la\s+stanga|vireaz\w*\s+la\s+stanga|intoarc\w*\s+(?:te\s+)?la\s+stanga)\b"), "TurnLeft"),
    (re.compile(r"\b(?:la\s+dreapta|vireaz\w*\s+la\s+dreapta|intoarc\w*\s+(?:te\s+)?la\s+dreapta)\b"), "TurnRight"),
    (re.compile(r"\b(?:urmeaz\w*\s+ma|urmez[ei]|(?:vino|vii|hai|merg[ei])\s+dupa\s+mine)\b"), "Follow"),
    (re.compile(r"\b(?:stai\s+pe\s+loc|nu\s+te\s+misca|stai\s+nemiscat\w*)\b"), "StandStill"),
    (re.compile(r"\b(?:culc[ai](?:\s+te)?|du\s+te\s+la\s+somn|merg[ei]\s+la\s+somn|la\s+culcare|mod\s+somn|dormi)\b"), "Sleep"),
    (re.compile(r"\b(?:fa\s+un\s+spectacol|fa\s+un\s+truc|arata\s+mi\s+ce\s+stii|fa\s+un\s+show)\b"), "Show"),
    (re.compile(r"\b(?:cant[ai](?:m)?(?:\s+mi)?(?:\s+(?:un\s+cantec|un\s+colind|o\s+melodie|ceva))?|pune\s+muzica)\b"), "Sing"),
    (re.compile(r"\b(?:fa\s+beatbox|beatbox|da\s+un\s+beat)\b"), "BBOX"),
    (re.compile(r"\b(?:volum\w*|sonor\w*)\s+(?:mai\s+mic|mai\s+incet|la\s+\d+)\b|\b(?:scad[ei]|micsoreaz\w*)\s+volumul\b|\bda\s+mai\s+incet\b"), "TurnDowmVolume"),
    (re.compile(r"\b(?:luminozitat\w*)\s+(?:mai\s+mica|la\s+\d+)\b|\b(?:scad[ei]|micsoreaz\w*)\s+luminozitatea\b"), "TurnDownBrightness"),
    (re.compile(r"\b(?:cine\s+sunt(?:\s+eu)?|ma\s+recunosti|stii\s+cine\s+sunt)\b"), "Recognition"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*pisic\w*\b"), "Cat"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*(?:caine|catel)\w*\b|\blatr[ai]\b"), "Dog"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*gain\w*\b"), "Chicken"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*vac\w*\b"), "Cow"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*rat\w*\b"), "Duck"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*broasc\w*\b"), "Frog"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*porc\w*\b"), "Pig"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*lup\w*\b|\burl[ai]\s+ca\s+un\s+lup\b"), "Wolf"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*tigr\w*\b"), "Tiger"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*pand\w*\b"), "Panda"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*iepur\w*\b"), "Rabbit"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*dinozaur\w*\b"), "Dinosaur"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*lenes\w*\b"), "Sloth"),
    (re.compile(r"\b(?:fa\s+ca|faci\s+ca|imit[ai]|fii)\s+(?:un|o)?\s*maimut\w*\b"), "TheMonkeyKing"),
    (re.compile(r"\b(?:jocul\s+cu\s+taurul|cu\s+taurul|corida)\b"), "Bullfight"),
    (re.compile(r"\b(?:unde\s+e|adu|cauta|joaca\s+te\s+cu|jucam\s+cu)\s+minge\w*\b"), "Gameball"),
    (re.compile(r"\b(?:hai\s+la\s+pescuit|joc\s+de\s+pescuit)\b"), "Fishing"),
    (re.compile(r"\b(?:da\s+cu\s+banul|arunca\s+moneda|cap\s+sau\s+pajura)\b"), "TossACoin"),
    (re.compile(r"\b(?:jocul\s+cu\s+cartita|loveste\s+cartita)\b"), "WhackAMole"),
    (re.compile(r"\b(?:alba\s+neagra|jocul\s+cu\s+(?:pahare|scoici))\b"), "ShellGame"),
    (re.compile(r"\b(?:hai\s+sa\s+ne\s+jucam|vreau\s+sa\s+ne\s+jucam|ce\s+jocuri\s+(?:ai|stii))\b"), "Games"),
    (re.compile(r"\b(?:inchide\s+te|opreste\s+te\s+de\s+tot|stinge\s+te)\b"), "PowerOff"),
]


def strip_command_wrappers(
    folded: str,
    prefix_wrappers: Tuple[str, ...] = _PREFIX_WRAPPERS,
    suffix_wrappers: Tuple[str, ...] = _SUFFIX_WRAPPERS,
) -> str:
    """Strip conversational politeness wrappers ('loona', 'te rog', 'poți să', 'please', etc.)."""
    s = f" {folded.strip()} "
    changed = True
    while changed:
        changed = False
        cur = s.strip()
        for pref in prefix_wrappers:
            if cur.startswith(pref):
                cur = cur[len(pref) :].strip()
                changed = True
                break
        for suff in suffix_wrappers:
            if cur.endswith(suff):
                cur = cur[: -len(suff)].strip()
                changed = True
                break
        s = f" {cur} "
    return s.strip()


def _is_exit_utterance(raw_text: str) -> bool:
    folded = normalize_folded(raw_text)
    if not folded:
        return False
    stripped = strip_command_wrappers(folded)
    if folded in _EXIT_EXACT or stripped in _EXIT_EXACT:
        return True
    if _EXIT_RE.search(folded) or (stripped and _EXIT_RE.search(stripped)):
        return True
    return False


def _l2_normalize_list(vec: List[float]) -> List[float]:
    norm = math.sqrt(sum(x * x for x in vec))
    if norm > 1e-12:
        inv = 1.0 / norm
        return [x * inv for x in vec]
    return list(vec)


def _token_jaccard(a: str, b: str) -> float:
    sa = set(a.split())
    sb = set(b.split())
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


def ollama_embed(
    texts: List[str],
    ollama_url: str,
    model: str,
    timeout: float = 15.0,
) -> List[List[float]]:
    url = ollama_url.rstrip("/") + "/api/embed"
    r = http_request("POST", url, json_body={"model": model, "input": texts}, timeout=timeout)
    r.raise_for_status()
    data = r.json()
    embs = data.get("embeddings")
    if not isinstance(embs, list) or len(embs) != len(texts):
        raise RuntimeError(f"unexpected ollama embed response for {model}")
    return embs


def gemini_embed(
    texts: List[str],
    api_key: str,
    model: str = "gemini-embedding-2",
    output_dim: int = 384,
    timeout: float = 15.0,
) -> List[List[float]]:
    """Embed one or many texts via Gemini ``embedContent`` / ``batchEmbedContents``."""
    if not texts:
        return []
    if len(texts) == 1:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:embedContent"
        body: Dict[str, Any] = {
            "model": f"models/{model}",
            "content": {"parts": [{"text": texts[0]}]},
        }
        if output_dim and output_dim > 0:
            body["outputDimensionality"] = int(output_dim)
        r = http_request("POST", url, json_body=body, headers={"x-goog-api-key": api_key}, timeout=timeout)
        r.raise_for_status()
        vals = (r.json().get("embedding") or {}).get("values")
        if not isinstance(vals, list):
            raise RuntimeError(f"unexpected gemini embedContent response for {model}")
        return [vals]

    # Batch up to 100 items per request (Gemini API batchEmbedContents limit)
    out: List[List[float]] = []
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
    for start in range(0, len(texts), 100):
        chunk = texts[start : start + 100]
        reqs = []
        for t in chunk:
            item: Dict[str, Any] = {
                "model": f"models/{model}",
                "content": {"parts": [{"text": t}]},
            }
            if output_dim and output_dim > 0:
                item["outputDimensionality"] = int(output_dim)
            reqs.append(item)
        r = http_request(
            "POST",
            url,
            json_body={"requests": reqs},
            headers={"x-goog-api-key": api_key},
            timeout=max(timeout, 30.0),
        )
        r.raise_for_status()
        embs = r.json().get("embeddings") or []
        if len(embs) != len(chunk):
            raise RuntimeError(f"unexpected gemini batchEmbedContents count {len(embs)} != {len(chunk)}")
        for e in embs:
            out.append(e["values"])
    return out


class LocalIntentEngine:
    """Fast bilingual (RO+EN) command matcher + semantic intent classifier + AgentIntent router."""

    def __init__(self, cfg: LoonaConfig):
        self.cfg = cfg
        self.resolve_cfg = cfg.providers["resolve_intent"]
        self.agent_cfg = cfg.providers["agent_intent"]
        self.offline_mode = False
        self._lock = threading.Lock()

        # Loaded from romanian_intents.json (highest priority) + intent.sqlite3 (type=1) + voice_intents.json
        self.phrases: List[Tuple[str, str, int]] = []  # (norm_phrase, intent_name, row_type)
        self.exact_map: Dict[str, str] = {}
        self.folded_exact_map: Dict[str, str] = {}
        self.negative_phrases: Set[str] = set()
        self.intent_names: List[str] = []

        data_dir = cfg.intent_db_path.parent
        # Load Romanian curated intents FIRST so they take exact-match priority!
        self._load_romanian_intents(data_dir / "romanian_intents.json")
        self._load_extra_acts()
        self._load_sqlite(cfg.intent_db_path)
        self._load_voice_intents_aliases(data_dir / "voice_intents.json")

        # Keep immutable base snapshots so hot-reloading locale packs is instant and leak-free
        self._base_phrases: List[Tuple[str, str, int]] = list(self.phrases)
        self._base_exact_map: Dict[str, str] = dict(self.exact_map)
        self._base_folded_exact_map: Dict[str, str] = dict(self.folded_exact_map)
        self._base_intent_names: List[str] = list(self.intent_names)

        # Active multilingual pack matchers (populated by reload_languages)
        self._active_langs: List[str] = []
        self._prefix_wrappers: Tuple[str, ...] = _PREFIX_WRAPPERS
        self._suffix_wrappers: Tuple[str, ...] = _SUFFIX_WRAPPERS
        self._exit_exact: Set[str] = set(_EXIT_EXACT)
        self._chat_only: Set[str] = set(_CHAT_ONLY_PHRASES)
        self._exit_patterns: Tuple[re.Pattern, ...] = (_EXIT_RE,)
        self._draw_patterns: Tuple[re.Pattern, ...] = (_DRAW_RE,)
        self._visual_patterns: Tuple[re.Pattern, ...] = (_VISUAL_RE,)
        self._charge_setting_patterns: Tuple[re.Pattern, ...] = (_CHARGE_SETTING_RE,)
        self._command_patterns: List[Tuple[re.Pattern, str]] = list(_COMMAND_PATTERNS)
        self._extra_act_matchers: List[Dict[str, Any]] = list(extra_acts.ACTS)
        self._not_a_request_res: Tuple[re.Pattern, ...] = (extra_acts.NOT_A_REQUEST_RE,)
        self._question_res: Tuple[re.Pattern, ...] = (extra_acts.QUESTION_RE,)
        self._phrases_sig: str = ""

        # Cached embeddings (stored as Python float lists + script buckets for fast ARM Cortex-A53 dot products)
        self._dim: int = 0
        self._vectors: Optional[List[List[float]]] = None
        self._bucket_indices: Dict[str, List[int]] = {}
        self._index_ready = False

        init_lang = resolve_lang_code((cfg.language or {}).get("default") or "ro", default="ro")
        self.reload_languages([init_lang])

        backend = str(self.resolve_cfg.get("backend", "gemini")).lower()
        if backend in ("gemini", "ollama") and self.resolve_cfg.get("preindex_on_startup"):
            self.ensure_embedding_index()

    def reload_languages(self, langs: List[str]) -> None:
        """Hot-reload active + secondary locale packs on top of baseline RO/EN intents."""
        clean_langs: List[str] = []
        for raw in langs or ["ro"]:
            a = resolve_lang_code(raw, default="ro")
            b = resolve_lang_code(raw, default="en")
            c = a if a == b else ""
            if c and c not in clean_langs:
                clean_langs.append(c)
        if not clean_langs:
            clean_langs = ["ro"]
        primary = clean_langs[0]

        with self._lock:
            self.phrases = list(self._base_phrases)
            self.exact_map = dict(self._base_exact_map)
            self.folded_exact_map = dict(self._base_folded_exact_map)
            intents = set(self._base_intent_names)
            seen = {(p[0], p[1]) for p in self.phrases}

            prefixes: Set[str] = set(_PREFIX_WRAPPERS)
            suffixes: Set[str] = set(_SUFFIX_WRAPPERS)
            exit_exact: Set[str] = set(_EXIT_EXACT)
            chat_only: Set[str] = set(_CHAT_ONLY_PHRASES)
            exit_pats: List[re.Pattern] = [_EXIT_RE]
            draw_pats: List[re.Pattern] = [_DRAW_RE]
            visual_pats: List[re.Pattern] = [_VISUAL_RE]
            charge_pats: List[re.Pattern] = [_CHARGE_SETTING_RE]
            cmd_pats: List[Tuple[re.Pattern, str]] = list(_COMMAND_PATTERNS)

            for pack in loaded_packs_for_languages(clean_langs):
                for p in pack.prefix_wrappers:
                    pf = normalize_folded(p)
                    if pf:
                        prefixes.add(pf + " ")
                for s in pack.suffix_wrappers:
                    sf = normalize_folded(s)
                    if sf:
                        suffixes.add(" " + sf)
                for ex in pack.exit_exact:
                    exf = normalize_folded(ex)
                    if exf:
                        exit_exact.add(exf)
                for ch in pack.chat_only:
                    chf = normalize_folded(ch)
                    if chf:
                        chat_only.add(chf)
                if pack.code not in ("ro", "en"):
                    exit_pats.extend(pack.exit_patterns)
                    draw_pats.extend(pack.draw_patterns)
                    visual_pats.extend(pack.visual_patterns)
                    charge_pats.extend(pack.charge_setting_patterns)
                    cmd_pats.extend(pack.command_patterns)
                is_primary_non_ro = (pack.code == primary and pack.code != "ro")
                for intent_name, phrase_list in (pack.intents or {}).items():
                    iname = str(intent_name).strip()
                    if not iname or iname in _SKIP_VECTOR_INTENTS:
                        continue
                    for raw in phrase_list:
                        self._register_phrase(str(raw), iname, seen, intents, priority=is_primary_non_ro)
                if pack.code not in ("ro", "en"):
                    for act_intent, meta in (pack.extra_acts or {}).items():
                        if act_intent not in extra_acts.EVENTS or not isinstance(meta, dict):
                            continue
                        for raw in meta.get("phrases") or []:
                            self._register_phrase(str(raw), act_intent, seen, intents, priority=is_primary_non_ro)

            self.intent_names = sorted(intents)
            self._active_langs = clean_langs
            self._prefix_wrappers = tuple(sorted(prefixes, key=len, reverse=True))
            self._suffix_wrappers = tuple(sorted(suffixes, key=len, reverse=True))
            self._exit_exact = exit_exact
            self._chat_only = chat_only
            self._exit_patterns = tuple(exit_pats)
            self._draw_patterns = tuple(draw_pats)
            self._visual_patterns = tuple(visual_pats)
            self._charge_setting_patterns = tuple(charge_pats)
            self._command_patterns = cmd_pats
            self._extra_act_matchers, self._not_a_request_res, self._question_res = extra_acts.locale_matchers(clean_langs)

            new_sig = f"{len(self.phrases)}:{','.join(clean_langs)}"
            if new_sig != self._phrases_sig:
                self._phrases_sig = new_sig
                self._index_ready = False
                self._vectors = None
                self._bucket_indices = {}

    def _strip_wrappers(self, folded: str) -> str:
        return strip_command_wrappers(folded, self._prefix_wrappers, self._suffix_wrappers)

    def _is_exit_utterance_inst(self, raw_text: str) -> bool:
        folded = normalize_folded(raw_text)
        if not folded:
            return False
        # Never let a stripped cross-language exit word hijack an exact active non-exit intent (e.g. lv "pa labi" -> TurnRight)
        exact_hit = self.folded_exact_map.get(folded, "")
        if exact_hit and exact_hit != "EndGPT":
            return False
        stripped = self._strip_wrappers(folded)
        if folded in self._exit_exact or stripped in self._exit_exact:
            return True
        for pat in self._exit_patterns:
            if pat.search(folded) or (stripped and pat.search(stripped)):
                return True
        return False

    def _register_phrase(self, raw: str, intent_name: str, seen: Set[Tuple[str, str]], intents: Set[str], priority: bool = False) -> None:
        norm = normalize_text(str(raw))
        folded = normalize_folded(str(raw))
        if not norm or (len(norm) < 2 and _script_bucket(norm) not in ("cjk", "kana", "hangul")):
            return
        if (norm, intent_name) not in seen:
            seen.add((norm, intent_name))
            self.phrases.append((norm, intent_name, 1))
        if priority:
            self.exact_map[norm] = intent_name
            if folded:
                self.folded_exact_map[folded] = intent_name
        else:
            self.exact_map.setdefault(norm, intent_name)
            if folded:
                self.folded_exact_map.setdefault(folded, intent_name)
        intents.add(intent_name)

    def _load_romanian_intents(self, json_path: pathlib.Path) -> None:
        if not json_path.exists():
            return
        try:
            obj = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            return
        intents = set(self.intent_names)
        seen = {(p[0], p[1]) for p in self.phrases}
        mapping = obj.get("intents") or {}
        for intent_name, phrase_list in mapping.items():
            iname = str(intent_name).strip()
            if not iname or iname in _SKIP_VECTOR_INTENTS or not isinstance(phrase_list, list):
                continue
            for raw in phrase_list:
                self._register_phrase(str(raw), iname, seen, intents, priority=True)
        self.intent_names = sorted(intents)

    def _load_extra_acts(self) -> None:
        seen = {(p[0], p[1]) for p in self.phrases}
        intents = set(self.intent_names)
        for act in extra_acts.ACTS:
            for raw in [*act["phrases_ro"], *act["phrases_en"]]:
                self._register_phrase(raw, act["intent"], seen, intents)
        self.intent_names = sorted(intents)

    def match_extra_act(self, text: str) -> str:
        """The performance of our own (loona_core/data/extra_acts.json) this asks for, or ""."""
        folded = normalize_folded(text)
        stripped = self._strip_wrappers(folded)
        for phrase in (folded, stripped):
            name = self.folded_exact_map.get(phrase, "")
            if name in extra_acts.EVENTS:
                return name
            if name:
                return ""
        if any(r.search(folded) for r in self._not_a_request_res) or len(stripped.split()) > 14:
            return ""
        question = any(r.search(folded) for r in self._question_res)
        for act in self._extra_act_matchers:
            if act["regex"].search(folded) and (act.get("question") or not question):
                return act["intent"]
        return ""

    def _find_fallback_sqlite(self) -> Optional[pathlib.Path]:
        """Auto-discover stock ``intent.sqlite3`` directly on the robot (or in $LOONA_ROOTFS) when not bundled."""
        roots = [pathlib.Path("/app/MII/resource/material")]
        rootfs_env = os.environ.get("LOONA_ROOTFS", "").strip()
        if rootfs_env:
            roots.append(pathlib.Path(rootfs_env) / "app" / "MII" / "resource" / "material")
        for mat_root in roots:
            if not mat_root.is_dir():
                continue
            for cand in sorted(
                mat_root.glob("*.material/intent.sqlite3"),
                key=lambda p: tuple(int(x) for x in re.findall(r"\d+", p.parent.name)),
                reverse=True,
            ):
                try:
                    if cand.is_file() and cand.stat().st_size > 0:
                        return cand
                except OSError:
                    continue
        return None

    def _load_sqlite(self, db_path: pathlib.Path) -> None:
        if not db_path.exists():
            fallback = self._find_fallback_sqlite()
            if fallback is None:
                return
            db_path = fallback
        conn = sqlite3.connect(str(db_path))
        try:
            rows = conn.execute("SELECT data, intent_name, type FROM DataItems").fetchall()
        finally:
            conn.close()
        intents = set(self.intent_names)
        seen = {(p[0], p[1]) for p in self.phrases}
        for raw_data, intent_name, row_type in rows:
            if not raw_data or not intent_name:
                continue
            rt = int(row_type or 0)
            iname = str(intent_name).strip()
            folded = normalize_folded(str(raw_data))
            if rt == 0:
                # type=0 rows in DataItems are negative/counter-examples!
                if folded:
                    self.negative_phrases.add(folded)
                continue
            if iname in _SKIP_VECTOR_INTENTS:
                continue
            self._register_phrase(str(raw_data), iname, seen, intents, priority=False)
        self.intent_names = sorted(intents)

    def _load_voice_intents_aliases(self, json_path: pathlib.Path) -> None:
        """Augment intent.sqlite3 with canonical app voice-intent aliases (e.g. PlayDead, FistBump)."""
        if not json_path.exists():
            return
        try:
            obj = json.loads(json_path.read_text(encoding="utf-8"))
        except Exception:
            return
        intents = set(self.intent_names)
        seen = {(p[0], p[1]) for p in self.phrases}
        for entry in obj.get("intents", []):
            intent_name = str(entry.get("intent") or "").strip()
            if not intent_name or intent_name in _SKIP_VECTOR_INTENTS:
                continue
            candidates = list(entry.get("aliases") or [])
            sub = str(entry.get("sub_title") or "").strip()
            if sub:
                candidates.append(sub)
            for raw in candidates:
                self._register_phrase(str(raw), intent_name, seen, intents, priority=False)
        self.intent_names = sorted(intents)

    def _active_embed_spec(self) -> Tuple[str, str, int]:
        backend = str(self.resolve_cfg.get("backend", "gemini")).lower()
        if backend == "gemini":
            model = str(self.resolve_cfg.get("gemini_embed_model", "gemini-embedding-2"))
            dim = int(self.resolve_cfg.get("gemini_embed_dim", 384))
            return "gemini", model, dim
        model = str(self.resolve_cfg.get("ollama_embed_model", "all-minilm:l6-v2"))
        return backend, model, 0

    def _cache_paths(self) -> Tuple[pathlib.Path, pathlib.Path]:
        backend, model, dim = self._active_embed_spec()
        safe_m = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{backend}_{model}_{dim}")
        # Include phrase content hash so updates to romanian_intents.json always invalidate old cache
        h = hashlib.sha256(f"{backend}:{model}:{dim}:{len(self.phrases)}:".encode())
        for p_norm, p_int, _ in self.phrases:
            h.update(p_norm.encode("utf-8"))
            h.update(b"\t")
            h.update(p_int.encode("utf-8"))
            h.update(b"\n")
        sig = h.hexdigest()[:12]
        meta = self.cfg.state_dir / f"intent_idx_{safe_m}_{sig}.meta.json"
        vec = self.cfg.state_dir / f"intent_idx_{safe_m}_{sig}.f32"
        return meta, vec

    def _embed_batch(self, texts: List[str], timeout: float) -> Tuple[List[List[float]], str]:
        backend, model, dim = self._active_embed_spec()
        if backend == "gemini":
            api_key = resolve_secret(str(self.resolve_cfg.get("gemini_api_key_env", "GEMINI_API_KEY")))
            if not api_key:
                raise RuntimeError("Missing GEMINI_API_KEY for gemini embeddings")
            return gemini_embed(texts, api_key, model=model, output_dim=dim, timeout=timeout), model
        if backend == "ollama":
            ollama_url = str(self.resolve_cfg.get("ollama_url", "http://127.0.0.1:11434"))
            return ollama_embed(texts, ollama_url, model, timeout=timeout), model
        raise RuntimeError(f"embedding backend {backend!r} does not support vector embed")

    def _build_buckets(self) -> None:
        buckets: Dict[str, List[int]] = {}
        for idx, (p_norm, _, _) in enumerate(self.phrases):
            b = _script_bucket(p_norm)
            buckets.setdefault(b, []).append(idx)
        self._bucket_indices = buckets

    def ensure_embedding_index(self) -> bool:
        """Load cached embedding matrix or build it via configured backend (Gemini or Ollama)."""
        if self._index_ready:
            return True
        backend, model, _ = self._active_embed_spec()
        if backend not in ("gemini", "ollama") or not self.phrases:
            return False

        with self._lock:
            if self._index_ready:
                return True
            meta_p, vec_p = self._cache_paths()
            if meta_p.exists() and vec_p.exists():
                try:
                    meta = json.loads(meta_p.read_text(encoding="utf-8"))
                    dim = int(meta["dim"])
                    count = int(meta["count"])
                    if count == len(self.phrases) and dim > 0:
                        raw = array.array("f")
                        raw.frombytes(vec_p.read_bytes())
                        if len(raw) == count * dim:
                            self._dim = dim
                            self._vectors = [list(raw[i * dim : (i + 1) * dim]) for i in range(count)]
                            self._build_buckets()
                            self._index_ready = True
                            return True
                except Exception:
                    pass

            batch_size = 100 if backend == "gemini" else 64
            all_vecs: List[List[float]] = []
            dim = 0
            try:
                for start in range(0, len(self.phrases), batch_size):
                    batch = [p[0] for p in self.phrases[start : start + batch_size]]
                    embs, _ = self._embed_batch(batch, timeout=30.0)
                    for e in embs:
                        normed = _l2_normalize_list(e)
                        if dim == 0:
                            dim = len(normed)
                        all_vecs.append(normed)
                flat = array.array("f")
                for v in all_vecs:
                    flat.extend(v)
                vec_p.parent.mkdir(parents=True, exist_ok=True)
                vec_p.write_bytes(flat.tobytes())
                meta_p.write_text(
                    json.dumps({"backend": backend, "model": model, "dim": dim, "count": len(all_vecs)}),
                    encoding="utf-8",
                )
                self._dim = dim
                self._vectors = all_vecs
                self._build_buckets()
                self._index_ready = True
                return True
            except Exception:
                return False

    def resolve_intent(self, text: str, req_type: int = 0) -> Dict[str, Any]:
        """Return exact ``{"code":0,"data":{"intent":...,"dis":...},"msg":"成功"}``."""
        norm = normalize_text(text)
        folded = normalize_folded(text)
        if not norm or not folded:
            return {"code": 0, "data": {"intent": "", "dis": 0.0}, "msg": "成功"}

        # 0. Explicit negative counter-examples (type=0) & conversational small-talk guard
        stripped = self._strip_wrappers(folded)
        if folded in self.negative_phrases or folded in self._chat_only or stripped in self._chat_only:
            return {"code": 0, "data": {"intent": "", "dis": 0.0}, "msg": "成功"}

        # Before the generic patterns: "cântă podul de piatră" is that song, not just any song
        extra = self.match_extra_act(text)
        if extra:
            return {"code": 0, "data": {"intent": extra, "dis": 0.98}, "msg": "成功"}

        # 1. Coordinate with AgentIntent: let draw_agent & visual_tool handle draw/vision cleanly
        #    so resolveintent never hijacks "desenează un Moș Crăciun" into Christmas animation!
        if any(p.search(folded) for p in self._draw_patterns) or any(p.search(folded) for p in self._visual_patterns):
            return {"code": 0, "data": {"intent": "", "dis": 0.0}, "msg": "成功"}

        # 2. Sub-millisecond exit check (paired with AgentIntent -> close_agent)
        if self._is_exit_utterance_inst(text):
            return {"code": 0, "data": {"intent": "EndGPT", "dis": 0.99}, "msg": "成功"}

        # 3. Tier-1 exact & diacritic-folded & wrapper-stripped match (<1 ms, zero API call!)
        if norm in self.exact_map:
            return {"code": 0, "data": {"intent": self.exact_map[norm], "dis": 1.0}, "msg": "成功"}
        if folded in self.folded_exact_map:
            return {"code": 0, "data": {"intent": self.folded_exact_map[folded], "dis": 0.99}, "msg": "成功"}
        if stripped and stripped in self.folded_exact_map:
            return {"code": 0, "data": {"intent": self.folded_exact_map[stripped], "dis": 0.98}, "msg": "成功"}

        # 4. Curated multilingual command regex patterns (<1 ms)
        for pat, intent_name in self._command_patterns:
            if pat.search(folded) or (stripped and pat.search(stripped)):
                return {"code": 0, "data": {"intent": intent_name, "dis": 0.97}, "msg": "成功"}

        # 5. Guard against long free-form conversational sentences triggering random animations
        max_words = int(self.resolve_cfg.get("max_semantic_words", 7))
        query_for_embed = stripped or norm
        word_count = len(query_for_embed.split())
        if max_words > 0 and word_count > max_words:
            return {"code": 0, "data": {"intent": "", "dis": 0.0}, "msg": "成功"}

        backend, _, _ = self._active_embed_spec()
        default_thr = 0.89 if backend == "gemini" else 0.78
        threshold = float(self.resolve_cfg.get("threshold", default_thr))

        # Destructive/exit intents must NEVER trigger via fuzzy semantic similarity
        # (handled deterministically by Tier-1 exact/regex + AgentIntent LLM close_agent).
        _no_fuzzy = {"EndGPT", "PowerOff", "Close", "Farewell"}

        # 6. Tier-2 Semantic similarity search (Gemini or Ollama; skipped immediately in 100% Offline Mode!)
        if not self.offline_mode and backend in ("gemini", "ollama") and self.ensure_embedding_index() and self._vectors:
            try:
                timeout = float(self.resolve_cfg.get("timeout_seconds", 2.0))
                embs, _ = self._embed_batch([query_for_embed], timeout=timeout)
                q_vec = _l2_normalize_list(embs[0])
                if backend == "gemini":
                    # gemini-embedding-2 is cross-lingual: search across all indexed phrases
                    # so even Tier-3 languages match canonical intents semantically!
                    cand_idxs = list(range(len(self._vectors)))
                else:
                    cand_idxs = self._bucket_indices.get(_script_bucket(query_for_embed)) or list(range(len(self._vectors)))
                vecs = self._vectors
                best_score = -1.0
                best_intent = ""
                for idx in cand_idxs:
                    cand_intent = self.phrases[idx][1]
                    if cand_intent in _no_fuzzy:
                        continue
                    s = sum(map(_MUL, q_vec, vecs[idx]))
                    if s > best_score:
                        best_score = s
                        best_intent = cand_intent
                if best_score >= threshold:
                    return {
                        "code": 0,
                        "data": {"intent": best_intent, "dis": round(float(best_score), 6)},
                        "msg": "成功",
                    }
                return {"code": 0, "data": {"intent": "", "dis": round(max(0.0, float(best_score)), 6)}, "msg": "成功"}
            except Exception:
                pass

        # 7. Fast lexical fallback (works offline or in mock/exact mode)
        best_score = 0.0
        best_intent = ""
        target_q = stripped or folded
        for p_norm, p_intent, _ in self.phrases:
            if p_intent in _no_fuzzy:
                continue
            sc = _token_jaccard(target_q, normalize_folded(p_norm))
            if sc > best_score:
                best_score = sc
                best_intent = p_intent
        if best_score >= max(threshold, 0.80):
            return {
                "code": 0,
                "data": {"intent": best_intent, "dis": round(best_score, 6)},
                "msg": "成功",
            }
        return {"code": 0, "data": {"intent": "", "dis": round(best_score, 6)}, "msg": "成功"}

    def _fast_agent_route(self, user_text: str) -> Optional[Dict[str, str]]:
        """Sub-millisecond deterministic fast-path for unambiguous multilingual exit, draw, charge-setting, & vision."""
        folded = normalize_folded(user_text)
        if not folded:
            return None
        if self._is_exit_utterance_inst(user_text):
            return {"Best_agent": "close_agent", "Tool_requirement": "none_tool"}
        if any(p.search(folded) for p in self._draw_patterns):
            return {"Best_agent": "draw_agent", "Tool_requirement": "none_tool"}
        if any(p.search(folded) for p in self._charge_setting_patterns):
            return {"Best_agent": "charge_setting_agent", "Tool_requirement": "none_tool"}
        if any(p.search(folded) for p in self._visual_patterns):
            return {"Best_agent": "chat_agent", "Tool_requirement": "visual_tool"}
        return None

    def _heuristic_route(self, user_text: str) -> Dict[str, str]:
        fast = self._fast_agent_route(user_text)
        if fast is not None:
            return fast
        return {"Best_agent": "chat_agent", "Tool_requirement": "none_tool"}

    def _patch_agent_intent_messages(self, messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Replace KEYI's contradictory firmware prompt (which omitted 'close_agent' in Do's #2)
        with a clean, concise, bilingual (Romanian & English) routing prompt for fast, accurate LLM routing."""
        clean_sys = (
            "You are the fast intent router for Loona, a pet robot dog. "
            "Given the user's utterance (in any language), select the best agent and tool.\n"
            "Agents (choose exactly ONE for Best_agent):\n"
            "1. \"close_agent\": The user wants to end, stop, exit, pause, or wrap up the chat conversation, "
            "even politely or indirectly (e.g. 'gata', 'pa', 'la revedere', 'oprește-te', 'ieși', 'ajunge', "
            "'nu mai vorbim', 'am treabă', 'mă duc acum', 'vorbim mâine', 'mulțumesc, ne auzim', 'bye', 'stop', 'exit', 'done').\n"
            "2. \"draw_agent\": The user asks to draw, sketch, paint, or generate a picture/image "
            "(e.g. 'desenează...', 'fă un desen...', 'draw...').\n"
            "3. \"charge_setting_agent\": The user asks to change auto-recharge / charging settings "
            "(e.g. 'setări încărcare', 'auto recharge settings').\n"
            "4. \"assist_agent\": The user asks troubleshooting/help questions about Loona hardware, errors, or settings.\n"
            "5. \"chat_agent\": Normal conversation, questions, jokes, greetings, stories, or anything else.\n"
            "Tools (choose exactly ONE for Tool_requirement):\n"
            "- \"visual_tool\": Present-tense question requiring Loona's camera to see an object or person "
            "('ce vezi', 'ce este asta', 'ce țin în mână', 'uită-te aici', 'what is this', 'what do you see').\n"
            "- \"none_tool\": Everything else (including general facts, past/future questions, or non-chat agents).\n"
            "Output ONLY valid JSON: {\"Best_agent\": \"...\", \"Tool_requirement\": \"...\"}"
        )
        patched: List[Dict[str, Any]] = [{"role": "system", "content": clean_sys}]
        for m in messages:
            if str(m.get("role", "")).lower() != "system":
                patched.append(dict(m))
        return patched

    def _normalize_agent_decision(self, raw_text: str, fallback_user: str) -> Dict[str, str]:
        m = re.search(r"\{.*\}", raw_text or "", re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
                agent = str(obj.get("Best_agent", "chat_agent")).strip()
                tool = str(obj.get("Tool_requirement", "none_tool")).strip()
                if agent in VALID_AGENTS and tool in VALID_TOOLS:
                    return {"Best_agent": agent, "Tool_requirement": tool}
            except Exception:
                pass
        return self._heuristic_route(fallback_user)

    def _route_via_gemini(self, messages: List[Dict[str, Any]], user_text: str) -> Optional[Dict[str, str]]:
        api_key = resolve_secret(str(self.agent_cfg.get("gemini_api_key_env", "GEMINI_API_KEY")))
        if not api_key:
            return None
        model = str(self.agent_cfg.get("gemini_model", "gemini-3.5-flash-lite"))
        timeout = float(self.agent_cfg.get("timeout_seconds", 1.8))

        patched_msgs = self._patch_agent_intent_messages(messages)
        sys_parts = []
        contents = []
        for m in patched_msgs:
            role = m.get("role", "user")
            content = str(m.get("content", ""))
            if role == "system":
                sys_parts.append({"text": content})
            else:
                g_role = "model" if role == "assistant" else "user"
                contents.append({"role": g_role, "parts": [{"text": content}]})
        if not contents:
            contents = [{"role": "user", "parts": [{"text": user_text}]}]

        gen_cfg: Dict[str, Any] = {
            "temperature": 0.1,
            "maxOutputTokens": 96,
            "responseMimeType": "application/json",
        }
        tc = build_thinking_config(model, self.agent_cfg)
        if tc is not None:
            gen_cfg["thinkingConfig"] = tc

        body: Dict[str, Any] = {"contents": contents, "generationConfig": gen_cfg}
        if sys_parts:
            body["systemInstruction"] = {"parts": sys_parts}

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        r = http_request("POST", url, json_body=body, headers={"x-goog-api-key": api_key}, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        cands = data.get("candidates") or []
        if not cands:
            return None
        parts = (cands[0].get("content") or {}).get("parts") or []
        txt = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and not p.get("thought"))
        return self._normalize_agent_decision(txt, user_text)

    def _route_via_ollama(self, messages: List[Dict[str, Any]], user_text: str) -> Optional[Dict[str, str]]:
        ollama_url = str(self.agent_cfg.get("ollama_url", "http://127.0.0.1:11434"))
        model = str(self.agent_cfg.get("ollama_model", "qwen3.5:9b"))
        timeout = float(self.agent_cfg.get("timeout_seconds", 1.8))
        payload = {
            "model": model,
            "messages": self._patch_agent_intent_messages(messages),
            "stream": False,
            "think": False,
            "format": "json",
            "options": {"temperature": 0.1, "num_predict": 96},
        }
        r = http_request("POST", ollama_url.rstrip("/") + "/api/chat", json_body=payload, timeout=timeout)
        r.raise_for_status()
        txt = (r.json().get("message") or {}).get("content", "")
        return self._normalize_agent_decision(txt, user_text)

    def route_agent_intent(self, req_json: Dict[str, Any]) -> Dict[str, Any]:
        """Handle ``POST :8001/inference/intent`` returning OpenAI ``chat.completion``."""
        messages = req_json.get("messages") or []
        user_text = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                user_text = str(m.get("content", ""))
                break

        # 1. Sub-millisecond fast-path for unambiguous RO/EN exit, draw, charge-setting, & vision
        decision: Optional[Dict[str, str]] = self._fast_agent_route(user_text)

        # 2. Otherwise consult configured fast LLM backend (Gemini 3.5 Flash-Lite / Ollama; skipped in Offline Mode!)
        if decision is None and not self.offline_mode:
            backend = str(self.agent_cfg.get("backend", "gemini")).lower()
            if backend == "gemini":
                try:
                    decision = self._route_via_gemini(messages, user_text)
                except Exception:
                    decision = None
            elif backend == "ollama":
                try:
                    decision = self._route_via_ollama(messages, user_text)
                except Exception:
                    decision = None
            elif backend in ("heuristic", "mock"):
                decision = self._heuristic_route(user_text)

        if decision is None:
            decision = self._heuristic_route(user_text)

        content_str = json.dumps(decision, ensure_ascii=False)
        now = int(time.time())
        return {
            "id": f"chatcmpl-loona-intent-{now}",
            "object": "chat.completion",
            "created": now,
            "model": str(req_json.get("model", "llama31-chat")),
            "choices": [
                {
                    "index": 0,
                    "message": {
                        "role": "assistant",
                        "reasoning_content": None,
                        "content": content_str,
                        "tool_calls": [],
                    },
                    "logprobs": None,
                    "finish_reason": "stop",
                    "stop_reason": None,
                }
            ],
            "usage": {"prompt_tokens": 0, "completion_tokens": 16, "total_tokens": 16},
        }
