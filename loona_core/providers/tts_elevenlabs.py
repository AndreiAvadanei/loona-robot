"""Azure-SSML-compatible Text-to-Speech adapter backed by ElevenLabs (pcm_16000).

Loona's ``AzureClient::handle_proxy`` sends Azure SSML XML to ``:8500`` with:
  - ``X-target: https://<region>.tts.speech.microsoft.com/cognitiveservices/v1``
  - ``X-Microsoft-OutputFormat: raw-16khz-16bit-mono-pcm``
and expects raw 16kHz 16-bit signed little-endian mono PCM with
``Content-Type: audio/basic``.

ElevenLabs ``eleven_flash_v2_5`` supports ``output_format=pcm_16000`` NATIVELY
so we return raw PCM directly with zero transcoding overhead! Uses pure stdlib
``http_client`` so it runs natively on robot Python 3.8+.
"""
from __future__ import annotations

import json
import math
import pathlib
import re
import struct
import subprocess
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from typing import Any, Dict, Optional, Tuple

from ..config import LoonaConfig, resolve_secret
from ..http_client import http_request
from ..json_store import save_json
from ..languages import LANGUAGE_REGISTRY, SUPERTONIC_LANGUAGES, get_language, resolve_lang_code
from ..locale_loader import get_locale_pack
from .tts_supertonic import SupertonicWorkerClient, VALID_SUPERTONIC_VOICES

_XML_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_NORM_KEY_RE = re.compile(r"[^a-z0-9]+")

# Built-in hardcoded English system prompts emitted directly by 1.2.82.MII_app
# (e.g. when voice intent recognition hits event_code=40001 "didn't understand",
# chat follow-ups, drawing prompts, or weather templates).
# Localized cleanly to natural Romanian when language.force_tts_language is True.
_BUILTIN_EN_TO_RO: Dict[str, str] = {
    "sorry i didn t hear you clearly": "Scuze, nu te-am auzit clar. Poți repeta?",
    "sorry i didn t hear that clearly": "Scuze, nu am auzit clar. Poți să mai spui o dată?",
    "sorry what did you say": "Scuze, ce ai spus?",
    "i just zoned out can you say that again": "M-am luat cu gândurile, poți să mai spui o dată?",
    "i was distracted could you say that again": "Am fost puțin distrasă, poți repeta te rog?",
    "sorry i didn t catch that could you repeat": "Scuze, nu am prins ce ai spus. Poți repeta?",
    "sorry i didn t quite catch that could you repeat it": "Scuze, nu am înțeles chiar bine. Poți să repeți?",
    "sorry i didn t catch that clearly": "Scuze, nu am înțeles clar.",
    "sorry could you repeat that": "Scuze, poți să repeți asta?",
    "i missed that could you say it again": "Am ratat ce ai spus, poți să mai zici o dată?",
    "pardon me could you please repeat": "Mă scuzi, poți să repeți te rog?",
    "are you having a good time chatting with me": "Te distrezi vorbind cu mine?",
    "do you have fun chatting with loona": "Îți place să vorbești cu Loona?",
    "let s chat for a while": "Hai să mai stăm puțin de vorbă!",
    "let s start the game": "Hai să începem jocul!",
    "what do you want to draw": "Ce vrei să desenez?",
    "oh no can you tell me what made you upset": "Oh nu! Îmi poți spune ce te-a supărat?",
    "i m sorry i can t comment on this": "Îmi pare rău, nu pot comenta despre asta.",
    "i don t know this question": "Nu știu răspunsul la această întrebare.",
    "i m sorry according to regulations i am unable to draw such a picture": "Îmi pare rău, dar nu pot desena o astfel de imagine.",
    "sorry the network is not good please try again later": "Scuze, conexiunea are o problemă. Încearcă din nou puțin mai târziu.",
    "the network is not connected": "Nu sunt conectată la rețea acum.",
    "i didn t hear you clearly": "Nu te-am auzit clar, mai spune-mi te rog.",
    "could you say that again": "Poți să mai spui o dată?",
    "say that again": "Mai spune o dată, te rog.",
    "please repeat that": "Te rog să repeți.",
    "no problem": "Nicio problemă!",
    "see you next time": "Ne vedem data viitoare!",
    "bye bye": "Pa pa!",
}

_WEATHER_COND_EN_TO_RO: Dict[str, str] = {
    "sunny": "însorită",
    "clear": "senină",
    "partly cloudy": "parțial înnorată",
    "cloudy": "înnorată",
    "overcast": "acoperită de nori",
    "mist": "cu ceață ușoară",
    "fog": "cu ceață",
    "patchy rain possible": "cu posibile ploi trecătoare",
    "light rain": "cu ploaie ușoară",
    "moderate rain": "cu ploaie moderată",
    "heavy rain": "cu ploaie puternică",
    "rain": "ploioasă",
    "light snow": "cu ninsoare ușoară",
    "snow": "cu ninsoare",
    "thunder": "cu furtună",
}

_WEATHER_TODAY_RE = re.compile(
    r"^\s*The\s+weather\s+(today|tomorrow)\s+is\s+([^.,]+)",
    re.IGNORECASE,
)
_WEATHER_TEMP_RE = re.compile(
    r"The\s+(?:current\s+)?temperature\s+is\s+(-?\d+(?:\.\d+)?)\s*degrees?\s*Celsius",
    re.IGNORECASE,
)
_WEATHER_MIN_RE = re.compile(
    r"The\s+min(?:imum)?\s+temperature\s+is\s+(-?\d+(?:\.\d+)?)\s*degrees?\s*Celsius",
    re.IGNORECASE,
)
_WEATHER_MAX_RE = re.compile(
    r"The\s+max(?:i?mum)?\s+temperature\s+is\s+(-?\d+(?:\.\d+)?)\s*degrees?\s*Celsius",
    re.IGNORECASE,
)


def localize_builtin_en_prompt(text: str, target_lang: str) -> Tuple[str, bool]:
    """Translate known 1.2.82.MII_app hardcoded English system strings into ``target_lang``.

    Returns ``(localized_text, was_localized)``. Leaves normal target-language text or
    arbitrary user-requested English text untouched.
    """
    if not text or not target_lang:
        return text, False

    raw_tl = str(target_lang).strip().lower()
    code = resolve_lang_code(raw_tl, default=raw_tl[:2])
    if not code or code == "en":
        return text, False

    key = _NORM_KEY_RE.sub(" ", text.lower()).strip()

    if code == "ro":
        if key in _BUILTIN_EN_TO_RO:
            return _BUILTIN_EN_TO_RO[key], True

        # Built-in weather templates emitted by 1.2.82.MII_app WeatherController
        if "the weather today is" in key or "the weather tomorrow is" in key or "degrees celsius" in key:
            parts = []
            m_day = _WEATHER_TODAY_RE.search(text)
            if m_day:
                day_ro = "azi" if m_day.group(1).lower() == "today" else "mâine"
                cond_raw = m_day.group(2).strip().lower()
                cond_ro = _WEATHER_COND_EN_TO_RO.get(cond_raw, cond_raw)
                parts.append(f"Vremea {day_ro} este {cond_ro}.")
            m_cur = _WEATHER_TEMP_RE.search(text)
            if m_cur:
                parts.append(f"Temperatura este de {m_cur.group(1)} grade Celsius.")
            m_min = _WEATHER_MIN_RE.search(text)
            m_max = _WEATHER_MAX_RE.search(text)
            if m_min and m_max:
                parts.append(f"Minima este de {m_min.group(1)} grade și maxima de {m_max.group(1)} grade Celsius.")
            elif m_min:
                parts.append(f"Temperatura minimă este de {m_min.group(1)} grade Celsius.")
            elif m_max:
                parts.append(f"Temperatura maximă este de {m_max.group(1)} grade Celsius.")
            if parts:
                return " ".join(parts), True

        return text, False

    pack = get_locale_pack(code)
    if not pack.is_fallback and key in pack.builtin_en_prompts:
        return pack.builtin_en_prompts[key], True
    return text, False


def parse_ssml(ssml_bytes: bytes) -> Tuple[str, str, str]:
    """Extract ``(plain_text, xml_lang, voice_name)`` from Azure SSML."""
    raw = ssml_bytes.decode("utf-8", "replace").strip()
    if not raw:
        return "", "en-US", ""
    lang = "en-US"
    voice_name = ""
    try:
        root = ET.fromstring(raw)
        for k, v in root.attrib.items():
            if k.endswith("lang") and v:
                lang = v
        for elem in root.iter():
            tag = elem.tag.split("}")[-1].lower()
            if tag == "voice":
                voice_name = elem.attrib.get("name", "") or voice_name
            for k, v in elem.attrib.items():
                if k.endswith("lang") and v:
                    lang = v
        text = "".join(root.itertext())
    except Exception:
        text = _XML_TAG_RE.sub(" ", raw)
    text = _SPACE_RE.sub(" ", text).strip()
    return text, lang, voice_name


def _generate_mock_pcm(duration_s: float = 0.35, freq_hz: float = 440.0, sample_rate: int = 16000) -> bytes:
    """Generate a short, clean 16kHz 16-bit signed LE mono sine chime for offline tests."""
    n = int(sample_rate * duration_s)
    buf = bytearray(n * 2)
    for i in range(n):
        env = min(1.0, i / 400.0, (n - i) / 400.0)
        val = int(9000 * env * math.sin(2.0 * math.pi * freq_hz * i / sample_rate))
        struct.pack_into("<h", buf, i * 2, val)
    return bytes(buf)


def _effective_forced_tts_code(lang_cfg: Optional[Dict[str, Any]]) -> str:
    if not lang_cfg:
        return ""
    tts_code = str(lang_cfg.get("tts_language_code") or "").strip().lower()
    def_code = str(lang_cfg.get("default") or "").strip().lower()
    if tts_code == "ro" and def_code and resolve_lang_code(def_code, default="ro") != "ro":
        return def_code
    return tts_code or def_code


def _select_voice_id(
    cfg: Dict, lang_cfg: Dict, lang: str, voice_name: str, asked_lang: Optional[str] = None
) -> Tuple[str, str]:
    """Choose ``(voice_id, elevenlabs_language_code)``.

    ``asked_lang`` is a language our own code chose on purpose for this sentence: same
    voice, other pronunciation.

    ``1.2.82.MII_app`` hardcodes ``xml:lang="en-US"`` in Azure SSML even when Loona speaks
    another language. When ``language.force_tts_language`` is True, we override to the
    configured voice and pass ``prof.elevenlabs_lang_code`` for crisp native pronunciation.
    """
    vmap = cfg.get("voice_map") or {}
    if lang_cfg and lang_cfg.get("force_tts_language", False):
        forced_code = _effective_forced_tts_code(lang_cfg)
        forced_resolved = resolve_lang_code(forced_code, default="") if forced_code else ""
        bcp47 = get_language(forced_resolved).bcp47 if (forced_resolved and forced_resolved in LANGUAGE_REGISTRY) else ""
        forced_voice = str(
            lang_cfg.get("tts_voice_id")
            or vmap.get(forced_code)
            or (vmap.get(forced_resolved) if forced_resolved else None)
            or vmap.get(f"{forced_code}-{forced_code.upper()}")
            or (vmap.get(bcp47) if bcp47 else None)
            or cfg.get("default_voice_id")
            or "3z9q8Y7plHbvhDZehEII"
        )
        raw_target = str(asked_lang or forced_code).strip().lower()
        target_resolved = resolve_lang_code(raw_target, default="") if raw_target else ""
        el_code = (
            get_language(target_resolved).elevenlabs_lang_code
            if (target_resolved and target_resolved in LANGUAGE_REGISTRY)
            else raw_target
        )
        return forced_voice, el_code

    raw_target = str(asked_lang or lang or "").strip()
    lang_prefix = raw_target.split("-", 1)[0].lower()
    target_resolved = resolve_lang_code(raw_target, default="") if raw_target else ""
    el_code = (
        get_language(target_resolved).elevenlabs_lang_code
        if (target_resolved and target_resolved in LANGUAGE_REGISTRY)
        else lang_prefix
    )
    if voice_name and voice_name in vmap:
        return str(vmap[voice_name]), el_code
    if lang and lang in vmap:
        return str(vmap[lang]), el_code
    if el_code and el_code in vmap:
        return str(vmap[el_code]), el_code
    for k, v in vmap.items():
        if k.lower().startswith(lang_prefix + "-") or k.lower() == lang_prefix:
            return str(v), el_code
    return str(vmap.get("default") or cfg.get("default_voice_id") or "3z9q8Y7plHbvhDZehEII"), el_code


VALID_TTS_BACKENDS = ("elevenlabs", "supertonic", "macos_say", "mock")


class TTSProvider:
    def __init__(self, cfg: LoonaConfig):
        self.cfg = cfg.providers["tts"]
        self.lang_cfg = cfg.language
        self.offline = False  # Offline Mode: never ElevenLabs, not even as the chosen voice
        self._state_file = cfg.state_dir / "tts_settings.json"
        self._lock = threading.Lock()
        self._last_result: Dict[str, Any] = {}
        self.supertonic = SupertonicWorkerClient(self.cfg)
        self._load_persisted_settings()

    def _load_persisted_settings(self) -> None:
        if not self._state_file.exists():
            return
        try:
            saved = json.loads(self._state_file.read_text(encoding="utf-8"))
            if not isinstance(saved, dict):
                return
        except Exception:
            return
        backend = str(saved.get("backend") or "").strip().lower()
        # Preserve test/mock configs unless explicitly switched in a non-mock environment
        if backend in VALID_TTS_BACKENDS and str(self.cfg.get("backend", "")).lower() != "mock":
            self.cfg["backend"] = backend
        if "fallback_to_cloud" in saved:
            self.cfg["fallback_to_cloud"] = bool(saved["fallback_to_cloud"])
        if "speed" in saved and saved["speed"] is not None:
            self.cfg["speed"] = max(0.7, min(1.3, float(saved["speed"])))
        self.supertonic.update_options(
            voice=saved.get("supertonic_voice"),
            steps=saved.get("supertonic_steps"),
            speed=saved.get("supertonic_speed"),
            threads=saved.get("supertonic_threads"),
            lang=saved.get("supertonic_lang"),
        )

    def _save_persisted_settings(self) -> None:
        payload = {
            "backend": str(self.cfg.get("backend", "elevenlabs")).lower(),
            "fallback_to_cloud": bool(self.cfg.get("fallback_to_cloud", True)),
            "speed": float(self.cfg.get("speed", 1.0)),
            "supertonic_voice": self.supertonic.voice,
            "supertonic_steps": self.supertonic.steps,
            "supertonic_speed": self.supertonic.speed,
            "supertonic_threads": self.supertonic.threads,
            "supertonic_lang": self.supertonic.lang,
        }
        try:
            save_json(self._state_file, payload)
        except OSError:
            pass

    def status(self) -> Dict[str, Any]:
        with self._lock:
            backend = str(self.cfg.get("backend", "elevenlabs")).lower()
            el_env = str(self.cfg.get("elevenlabs_api_key_env", "ELEVENLABS_API_KEY"))
            return {
                "backend": backend,
                "fallback_to_cloud": bool(self.cfg.get("fallback_to_cloud", True)),
                "speed": float(self.cfg.get("speed", 1.0)),
                "elevenlabs": {
                    "configured": bool(resolve_secret(el_env)),
                    "model": str(self.cfg.get("elevenlabs_model", "eleven_flash_v2_5")),
                    "voice_id": str(self.cfg.get("default_voice_id", "")),
                },
                "supertonic": self.supertonic.status(),
                "last_result": dict(self._last_result),
            }

    def update_config(
        self,
        *,
        backend: Optional[str] = None,
        supertonic_voice: Optional[str] = None,
        supertonic_steps: Optional[int] = None,
        supertonic_speed: Optional[float] = None,
        supertonic_threads: Optional[int] = None,
        supertonic_lang: Optional[str] = None,
        fallback_to_cloud: Optional[bool] = None,
        speed: Optional[float] = None,
        preload: bool = False,
    ) -> Dict[str, Any]:
        unload_local = False
        with self._lock:
            if backend is not None:
                b = str(backend).strip().lower()
                if b not in VALID_TTS_BACKENDS:
                    raise ValueError(f"backend TTS invalid: {backend!r} (permis: {', '.join(VALID_TTS_BACKENDS)})")
                if b == "supertonic":
                    ok, reason = self.supertonic.is_installed()
                    if not ok:
                        raise RuntimeError(f"Supertonic 3 local indisponibil: {reason}")
                prev_b = str(self.cfg.get("backend", "elevenlabs")).lower()
                self.cfg["backend"] = b
                if prev_b == "supertonic" and b != "supertonic":
                    unload_local = True
            if fallback_to_cloud is not None:
                self.cfg["fallback_to_cloud"] = bool(fallback_to_cloud)
            if speed is not None:
                self.cfg["speed"] = max(0.7, min(1.3, float(speed)))
            if supertonic_voice is not None:
                v = str(supertonic_voice).strip().upper()
                if v not in VALID_SUPERTONIC_VOICES:
                    raise ValueError(f"voce Supertonic invalidă: {supertonic_voice!r}")
            self.supertonic.update_options(
                voice=supertonic_voice,
                steps=supertonic_steps,
                speed=supertonic_speed,
                threads=supertonic_threads,
                lang=supertonic_lang,
            )
            self._save_persisted_settings()

        if unload_local:
            self.supertonic.unload()
        elif preload and str(self.cfg.get("backend", "")).lower() == "supertonic":
            self.supertonic.preload()
        return self.status()

    def preload_local(self) -> Dict[str, Any]:
        self.supertonic.preload()
        return self.status()

    def unload_local(self) -> Dict[str, Any]:
        self.supertonic.unload()
        return self.status()

    def close(self) -> None:
        self.supertonic.close()

    def benchmark(
        self,
        text: str = "Bună! Eu sunt Loona, robotul tău.",
        *,
        backend: Optional[str] = None,
        voice: Optional[str] = None,
        steps: Optional[int] = None,
        speed: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Strictly SILENT synthesis benchmark (never plays audio on speaker)."""
        clean = (text or "").strip() or "Bună! Eu sunt Loona, robotul tău."
        eff_backend = str(backend or self.cfg.get("backend", "elevenlabs")).strip().lower()
        t0 = time.monotonic()
        if eff_backend == "supertonic":
            pcm, meta = self.supertonic.synthesize(clean, voice=voice, steps=steps, speed=speed)
        elif eff_backend == "mock":
            pcm = _generate_mock_pcm()
            meta = {"backend": "mock", "chars": str(len(clean)), "bytes": str(len(pcm))}
        elif eff_backend == "macos_say":
            pcm = self._synth_macos_say(clean)
            meta = {"backend": "macos_say", "chars": str(len(clean)), "bytes": str(len(pcm))}
        else:
            def_code = resolve_lang_code((self.lang_cfg or {}).get("default"), default="ro")
            pcm, meta = self._synth_elevenlabs(clean, get_language(def_code).bcp47, "")
        wall_ms = round((time.monotonic() - t0) * 1000.0, 1)
        audio_s = round(len(pcm) / 32000.0, 2)
        rtf = round((wall_ms / 1000.0) / max(audio_s, 1e-6), 2) if audio_s > 0 else 0.0
        res = {
            "ok": True,
            "silent": True,
            "text": clean,
            "backend": eff_backend,
            "wall_ms": wall_ms,
            "audio_s": audio_s,
            "rtf": rtf,
            "pcm_bytes": len(pcm),
            "meta": meta,
            "tts": self.status(),
        }
        with self._lock:
            self._last_result = {
                "backend": eff_backend,
                "wall_ms": wall_ms,
                "audio_s": audio_s,
                "rtf": rtf,
                "voice": meta.get("voice") or meta.get("voice_id") or "",
                "rss_mb": meta.get("rss_mb", 0.0),
                "fallback": False,
            }
        return res

    def synthesize_ssml(self, ssml_bytes: bytes, *, asked_lang: Optional[str] = None) -> Tuple[bytes, Dict[str, str]]:
        text, lang, voice_name = parse_ssml(ssml_bytes)
        raw_asked = str(asked_lang or "").strip().lower()
        asked_lang = resolve_lang_code(raw_asked, default=raw_asked[:2]) if raw_asked else None
        if not text:
            return b"\x00" * 3200, {"backend": "silence", "lang": lang, "chars": "0"}

        localized = False
        if self.lang_cfg and self.lang_cfg.get("force_tts_language", False):
            target_code = _effective_forced_tts_code(self.lang_cfg)
            text, localized = localize_builtin_en_prompt(text, asked_lang or target_code)

        t0 = time.monotonic()
        backend = str(self.cfg.get("backend", "elevenlabs")).lower()
        if backend == "mock":
            pcm = _generate_mock_pcm()
            meta = {
                "backend": "mock",
                "lang": lang,
                "chars": str(len(text)),
                "localized_ro": str(localized).lower(),
                "text": text[:120],
            }
            return pcm, meta
        if backend == "macos_say":
            pcm = self._synth_macos_say(text)
            return pcm, {
                "backend": "macos_say",
                "lang": lang,
                "chars": str(len(text)),
                "localized_ro": str(localized).lower(),
            }

        if backend == "supertonic":
            raw_target = asked_lang or (
                (_effective_forced_tts_code(self.lang_cfg) or "ro")
                if (self.lang_cfg and self.lang_cfg.get("force_tts_language", False))
                else ((lang or "ro").split("-", 1)[0].lower() or "ro")
            )
            target_lang = resolve_lang_code(raw_target, default=raw_target or "ro")
            if target_lang not in SUPERTONIC_LANGUAGES:
                reason = f"supertonic_unsupported_language:{target_lang}"
                if self.offline:
                    raise RuntimeError(f"offline_mode_active: Supertonic 3 does not support language '{target_lang}'")
                if not bool(self.cfg.get("fallback_to_cloud", True)):
                    raise RuntimeError(
                        f"Supertonic 3 does not support language '{target_lang}' and fallback_to_cloud is disabled"
                    )
                pcm, meta = self._synth_elevenlabs(text, lang, voice_name, asked_lang or target_lang)
                meta["fallback_from"] = "supertonic"
                meta["fallback_error"] = reason
                if localized:
                    meta["localized_ro"] = "true"
                with self._lock:
                    self._last_result = {
                        "backend": "elevenlabs",
                        "voice": meta.get("voice_id", ""),
                        "wall_ms": round((time.monotonic() - t0) * 1000.0, 1),
                        "audio_s": round(len(pcm) / 32000.0, 2),
                        "fallback": True,
                        "fallback_error": reason,
                    }
                return pcm, meta
            try:
                pcm, st_meta = self.supertonic.synthesize(text, lang=target_lang)
                str_meta = {k: str(v) for k, v in st_meta.items()}
                if localized:
                    str_meta["localized_ro"] = "true"
                wall_ms = round((time.monotonic() - t0) * 1000.0, 1)
                audio_s = round(len(pcm) / 32000.0, 2)
                with self._lock:
                    self._last_result = {
                        "backend": "supertonic",
                        "voice": st_meta.get("voice", self.supertonic.voice),
                        "wall_ms": wall_ms,
                        "audio_s": audio_s,
                        "rtf": st_meta.get("rtf", 0.0),
                        "rss_mb": st_meta.get("rss_mb", 0.0),
                        "fallback": False,
                    }
                return pcm, str_meta
            except Exception as exc:
                if self.offline or not bool(self.cfg.get("fallback_to_cloud", True)):
                    raise
                pcm, meta = self._synth_elevenlabs(text, lang, voice_name, asked_lang)
                meta["fallback_from"] = "supertonic"
                meta["fallback_error"] = str(exc)[:140]
                if localized:
                    meta["localized_ro"] = "true"
                with self._lock:
                    self._last_result = {
                        "backend": "elevenlabs",
                        "voice": meta.get("voice_id", ""),
                        "wall_ms": round((time.monotonic() - t0) * 1000.0, 1),
                        "audio_s": round(len(pcm) / 32000.0, 2),
                        "fallback": True,
                        "fallback_error": str(exc)[:140],
                    }
                return pcm, meta

        pcm, meta = self._synth_elevenlabs(text, lang, voice_name, asked_lang)
        if localized:
            meta["localized_ro"] = "true"
        wall_ms = round((time.monotonic() - t0) * 1000.0, 1)
        audio_s = round(len(pcm) / 32000.0, 2)
        with self._lock:
            self._last_result = {
                "backend": "elevenlabs",
                "voice": meta.get("voice_id", ""),
                "wall_ms": wall_ms,
                "audio_s": audio_s,
                "rtf": round((wall_ms / 1000.0) / max(audio_s, 1e-6), 2) if audio_s > 0 else 0.0,
                "fallback": False,
            }
        return pcm, meta

    def _synth_elevenlabs(
        self, text: str, lang: str, voice_name: str, asked_lang: Optional[str] = None
    ) -> Tuple[bytes, Dict[str, str]]:
        if self.offline:
            raise RuntimeError("offline_mode_active")
        api_key = resolve_secret(str(self.cfg.get("elevenlabs_api_key_env", "ELEVENLABS_API_KEY")))
        if not api_key:
            raise RuntimeError(f"Missing env var {self.cfg.get('elevenlabs_api_key_env', 'ELEVENLABS_API_KEY')}")

        voice_id, el_lang_code = _select_voice_id(self.cfg, self.lang_cfg, lang, voice_name, asked_lang)
        configured_model = str(self.cfg.get("elevenlabs_model", "eleven_flash_v2_5"))
        model_id = configured_model
        target_code = resolve_lang_code(asked_lang or el_lang_code or lang, default="")
        if target_code and target_code in LANGUAGE_REGISTRY:
            prof = get_language(target_code)
            el_lang_code = prof.elevenlabs_lang_code
            if configured_model in ("eleven_flash_v2_5", "eleven_turbo_v2_5") and prof.elevenlabs_model == "eleven_v3":
                model_id = "eleven_v3"
        timeout = float(self.cfg.get("timeout_seconds", 20.0))

        url = f"https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=pcm_16000"
        payload: Dict[str, object] = {
            "text": text,
            "model_id": model_id,
            "voice_settings": {
                "stability": float(self.cfg.get("stability", 0.5)),
                "similarity_boost": float(self.cfg.get("similarity_boost", 0.75)),
                "speed": float(self.cfg.get("speed", 1.0)),
            },
        }
        # language_code is supported by eleven_flash_v2_5 / eleven_turbo_v2_5 / eleven_v3 (not multilingual_v2)
        if el_lang_code and model_id != "eleven_multilingual_v2":
            payload["language_code"] = el_lang_code
        r = http_request(
            "POST",
            url,
            headers={"xi-api-key": api_key, "Accept": "application/octet-stream"},
            json_body=payload,
            timeout=timeout,
        )
        r.raise_for_status()
        pcm = r.content
        if len(pcm) % 2 == 1:
            pcm += b"\x00"
        return pcm, {
            "backend": "elevenlabs",
            "model": model_id,
            "voice_id": voice_id,
            "lang": el_lang_code or lang,
            "ssml_lang": lang,
            "chars": str(len(text)),
            "bytes": str(len(pcm)),
        }

    def _synth_macos_say(self, text: str) -> bytes:
        """Offline fallback on macOS using built-in `say` + `ffmpeg` -> 16kHz s16le mono PCM."""
        with tempfile.TemporaryDirectory() as td:
            aiff = pathlib.Path(td) / "out.aiff"
            pcm = pathlib.Path(td) / "out.pcm"
            subprocess.run(["say", "-o", str(aiff), text], check=True, timeout=15)
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(aiff), "-f", "s16le", "-acodec", "pcm_s16le", "-ac", "1", "-ar", "16000", str(pcm)],
                check=True,
                timeout=15,
            )
            return pcm.read_bytes()
