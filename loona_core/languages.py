"""Canonical Multilingual Language Registry & Persisted User Language Preferences.

Single source of truth across ``loona-hald``, ``loona-intentd``, ``loona-webapp``,
TinyASR (all 38 models / 75 languages), Supertonic 3 (31 offline TTS languages x 10 voices),
ElevenLabs (Flash v2.5 + v3 fallback), Gemini Chat / Live Voice, and TH1520 wake words.

Zero-regression invariant: when ``<state_dir>/language_settings.json`` does not exist yet
(existing robots or legacy tests), ``default_language`` inherits ``config.language.default``
(``"ro"`` by default) so existing Romanian/English behavior stays 100% intact.
"""
from __future__ import annotations

import pathlib
import threading
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, List, Optional, Tuple

from .json_store import load_json, save_json
from .wake_phonemes import compose_wake_phrases

# 31 native Supertonic 3 offline TTS languages
SUPERTONIC_LANGUAGES: FrozenSet[str] = frozenset(
    {
        "ar", "bg", "cs", "da", "de", "el", "en", "es", "et", "fi", "fr",
        "hi", "hr", "hu", "id", "it", "ja", "ko", "lt", "lv", "nl", "pl",
        "pt", "ro", "ru", "sk", "sl", "sv", "tr", "uk", "vi",
    }
)

# 32 languages natively supported by ElevenLabs eleven_flash_v2_5 (pcm_16000)
ELEVENLABS_FLASH_LANGUAGES: FrozenSet[str] = frozenset(
    {
        "en", "ja", "zh", "de", "hi", "fr", "ko", "pt", "it", "es", "id",
        "nl", "tr", "fil", "pl", "sv", "bg", "ro", "ar", "cs", "el", "fi",
        "hr", "ms", "sk", "da", "ta", "uk", "ru", "hu", "nb", "no", "vi",
    }
)

# Right-to-left scripts (auto-sets dir="rtl" in PWA)
RTL_LANGUAGES: FrozenSet[str] = frozenset({"ar", "he", "fa", "ur", "ps", "ku"})

# 36 full-pack languages (Tier 0 + Tier 1 + Tier 2):
# 100% of Loona 1.5.27.MII UI (22 codes) + 100% of Supertonic 3 (31 langs) + 100% of Loona 3.0.1 APK (17 langs) + RO/EN/UK.
FULL_PACK_LANGUAGES: Tuple[str, ...] = (
    # Tier 0 (Existing baseline)
    "ro", "en",
    # Tier 1 (14 primary global / European / Asian Loona markets)
    "pl", "de", "fr", "es", "it", "pt", "nl", "uk", "ja", "ko", "zh", "ru", "tr", "ar",
    # Tier 2 (20 remaining 1.5.27.MII UI + Supertonic 3 + APK languages)
    "sv", "el", "hr", "sl", "he", "cs", "sk", "hu", "bg", "da", "fi", "nb",
    "hi", "id", "vi", "th", "ms", "et", "lt", "lv",
)

# Canonical alias -> normalized code mapping (handles BCP-47, ISO 639-3, and Loona 1.5.27 codes)
LANG_ALIASES: Dict[str, str] = {
    "ron": "ro", "rum": "ro", "romanian": "ro",
    "eng": "en", "english": "en",
    "pol": "pl", "polish": "pl",
    "deu": "de", "ger": "de", "german": "de",
    "fra": "fr", "fre": "fr", "french": "fr",
    "spa": "es", "spanish": "es",
    "ita": "it", "italian": "it",
    "por": "pt", "pt_br": "pt", "pt-br": "pt", "portuguese": "pt",
    "nld": "nl", "dut": "nl", "dutch": "nl",
    "ukr": "uk", "ukrainian": "uk",
    "jpn": "ja", "japanese": "ja",
    "kor": "ko", "korean": "ko",
    "zho": "zh", "cmn": "zh", "chi": "zh", "tw": "zh", "ft": "zh", "zh-tw": "zh", "zh-cn": "zh", "zh-hk": "zh", "chinese": "zh",
    "rus": "ru", "russian": "ru",
    "tur": "tr", "turkish": "tr",
    "ara": "ar", "arabic": "ar",
    "swe": "sv", "swedish": "sv",
    "ell": "el", "gre": "el", "greek": "el",
    "hrv": "hr", "croatian": "hr",
    "slv": "sl", "slovenian": "sl",
    "heb": "he", "iw": "he", "hebrew": "he",
    "ces": "cs", "cze": "cs", "czech": "cs",
    "slk": "sk", "slo": "sk", "slovak": "sk",
    "hun": "hu", "hungarian": "hu",
    "bul": "bg", "bulgarian": "bg",
    "dan": "da", "danish": "da",
    "fin": "fi", "finnish": "fi",
    "no": "nb", "nor": "nb", "nob": "nb", "norwegian": "nb",
    "hin": "hi", "hindi": "hi",
    "ind": "id", "in": "id", "indonesian": "id",
    "vie": "vi", "vietnamese": "vi",
    "tha": "th", "thai": "th",
    "msa": "ms", "may": "ms", "malay": "ms",
    "est": "et", "estonian": "et",
    "lit": "lt", "lithuanian": "lt",
    "lav": "lv", "latvian": "lv",
    # Tier 3 aliases
    "srp": "sr", "bos": "bs", "mkd": "mk", "sqi": "sq", "alb": "sq",
    "isl": "is", "afr": "af", "fas": "fa", "per": "fa", "urd": "ur",
    "ben": "bn", "tam": "ta", "tel": "te", "mal": "ml", "kan": "kn",
    "mar": "mr", "guj": "gu", "pan": "pa", "sin": "si", "hye": "hy",
    "kat": "ka", "aze": "az", "kaz": "kk", "kir": "ky", "uzb": "uz",
    "tgk": "tg", "tuk": "tk", "mon": "mn", "mya": "my", "khm": "km",
    "lao": "lo", "amh": "am", "kur": "ku", "bel": "be", "tat": "tt",
    "bak": "ba", "ori": "or", "asm": "as", "yue": "yue", "fil": "fil", "tl": "fil",
    "nep": "ne", "pus": "ps",
}


@dataclass(frozen=True)
class LanguageProfile:
    code: str
    bcp47: str
    iso639_3: str
    english_name: str
    native_name: str
    script: str
    tier: int                          # 0=baseline, 1=core, 2=full-pack(36), 3=universal(75+)
    country: str
    tinyasr_models: Tuple[str, ...]    # ordered preference of TinyASR bundle IDs
    tinyasr_lang_code: str             # language code passed to tinyasr_file_new()
    supertonic_lang: Optional[str]     # None if not natively in Supertonic 3
    rtl: bool = False

    @property
    def elevenlabs_model(self) -> str:
        return "eleven_flash_v2_5" if self.code in ELEVENLABS_FLASH_LANGUAGES else "eleven_v3"

    @property
    def elevenlabs_lang_code(self) -> str:
        if self.code == "nb":
            return "no"
        return self.code

    @property
    def has_offline_tts(self) -> bool:
        return self.supertonic_lang is not None

    @property
    def has_offline_stt(self) -> bool:
        return bool(self.tinyasr_models)

    @property
    def has_full_pack(self) -> bool:
        return self.tier <= 2

    def to_dict(self) -> Dict[str, Any]:
        return {
            "code": self.code,
            "bcp47": self.bcp47,
            "iso639_3": self.iso639_3,
            "english_name": self.english_name,
            "native_name": self.native_name,
            "script": self.script,
            "tier": self.tier,
            "country": self.country,
            "rtl": self.rtl,
            "tinyasr_models": list(self.tinyasr_models),
            "tinyasr_lang_code": self.tinyasr_lang_code,
            "supertonic_lang": self.supertonic_lang,
            "elevenlabs_model": self.elevenlabs_model,
            "has_offline_stt": self.has_offline_stt,
            "has_offline_tts": self.has_offline_tts,
            "has_full_pack": self.has_full_pack,
        }


def _p(
    code: str,
    bcp47: str,
    iso3: str,
    en: str,
    native: str,
    script: str,
    tier: int,
    country: str,
    tinyasr: Tuple[str, ...],
    tinyasr_code: Optional[str] = None,
) -> LanguageProfile:
    st = code if code in SUPERTONIC_LANGUAGES else None
    return LanguageProfile(
        code=code,
        bcp47=bcp47,
        iso639_3=iso3,
        english_name=en,
        native_name=native,
        script=script,
        tier=tier,
        country=country,
        tinyasr_models=tinyasr,
        tinyasr_lang_code=tinyasr_code or code,
        supertonic_lang=st,
        rtl=(code in RTL_LANGUAGES),
    )


_PROFILES_LIST: Tuple[LanguageProfile, ...] = (
    # ── Tier 0: Existing baseline (100% preserved) ───────────────────────────
    _p("ro", "ro-RO", "ron", "Romanian", "Română", "latin", 0, "RO", ("ro-romgleza-v1", "ro-sq")),
    _p("en", "en-GB", "eng", "English", "English", "latin", 0, "GB", ("en-es-it-pt", "ro-romgleza-v1", "en-ru-uk")),
    # ── Tier 1: Core Global / European / Asian Loona 1.5.27 Markets (14) ─────
    _p("pl", "pl-PL", "pol", "Polish", "Polski", "latin", 1, "PL", ("pl-cs-sk",)),
    _p("de", "de-DE", "deu", "German", "Deutsch", "latin", 1, "DE", ("fr-de",)),
    _p("fr", "fr-FR", "fra", "French", "Français", "latin", 1, "FR", ("fr-de",)),
    _p("es", "es-ES", "spa", "Spanish", "Español", "latin", 1, "ES", ("en-es-it-pt",)),
    _p("it", "it-IT", "ita", "Italian", "Italiano", "latin", 1, "IT", ("en-es-it-pt",)),
    _p("pt", "pt-PT", "por", "Portuguese", "Português", "latin", 1, "PT", ("en-es-it-pt",)),
    _p("nl", "nl-NL", "nld", "Dutch", "Nederlands", "latin", 1, "NL", ("nl-sv-no-da-is-af",)),
    _p("uk", "uk-UA", "ukr", "Ukrainian", "Українська", "cyrillic", 1, "UA", ("en-ru-uk",)),
    _p("ja", "ja-JP", "jpn", "Japanese", "日本語", "kana", 1, "JP", ("ja",)),
    _p("ko", "ko-KR", "kor", "Korean", "한국어", "hangul", 1, "KR", ("ko",)),
    _p("zh", "zh-CN", "cmn", "Chinese", "中文", "cjk", 1, "CN", ("zh",)),
    _p("ru", "ru-RU", "rus", "Russian", "Русский", "cyrillic", 1, "RU", ("en-ru-uk",)),
    _p("tr", "tr-TR", "tur", "Turkish", "Türkçe", "latin", 1, "TR", ("tr-az",)),
    _p("ar", "ar-SA", "ara", "Arabic", "العربية", "arabic", 1, "SA", ("ar",)),
    # ── Tier 2: Full 1.5.27 UI + All Supertonic 3 + APK Parity (20 -> 36) ────
    _p("sv", "sv-SE", "swe", "Swedish", "Svenska", "latin", 2, "SE", ("nl-sv-no-da-is-af",)),
    _p("el", "el-GR", "ell", "Greek", "Ελληνικά", "greek", 2, "GR", ("el",)),
    _p("hr", "hr-HR", "hrv", "Croatian", "Hrvatski", "latin", 2, "HR", ("bg-sr-hr-bs-sl-mk",)),
    _p("sl", "sl-SI", "slv", "Slovenian", "Slovenščina", "latin", 2, "SI", ("bg-sr-hr-bs-sl-mk",)),
    _p("he", "he-IL", "heb", "Hebrew", "עברית", "hebrew", 2, "IL", ("he",)),
    _p("cs", "cs-CZ", "ces", "Czech", "Čeština", "latin", 2, "CZ", ("pl-cs-sk",)),
    _p("sk", "sk-SK", "slk", "Slovak", "Slovenčina", "latin", 2, "SK", ("pl-cs-sk",)),
    _p("hu", "hu-HU", "hun", "Hungarian", "Magyar", "latin", 2, "HU", ("hu-fi-et",)),
    _p("bg", "bg-BG", "bul", "Bulgarian", "Български", "cyrillic", 2, "BG", ("bg-sr-hr-bs-sl-mk",)),
    _p("da", "da-DK", "dan", "Danish", "Dansk", "latin", 2, "DK", ("nl-sv-no-da-is-af",)),
    _p("fi", "fi-FI", "fin", "Finnish", "Suomi", "latin", 2, "FI", ("hu-fi-et",)),
    _p("nb", "nb-NO", "nob", "Norwegian", "Norsk", "latin", 2, "NO", ("nl-sv-no-da-is-af",), tinyasr_code="no"),
    _p("hi", "hi-IN", "hin", "Hindi", "हिन्दी", "devanagari", 2, "IN", ("hi-mr-ur",)),
    _p("id", "id-ID", "ind", "Indonesian", "Bahasa Indonesia", "latin", 2, "ID", ("id-ms",)),
    _p("vi", "vi-VN", "vie", "Vietnamese", "Tiếng Việt", "latin", 2, "VN", ("vi",)),
    _p("th", "th-TH", "tha", "Thai", "ไทย", "thai", 2, "TH", ("th-lo",)),
    _p("ms", "ms-MY", "msa", "Malay", "Bahasa Melayu", "latin", 2, "MY", ("id-ms",)),
    _p("et", "et-EE", "est", "Estonian", "Eesti", "latin", 2, "EE", ("hu-fi-et",)),
    _p("lt", "lt-LT", "lit", "Lithuanian", "Lietuvių", "latin", 2, "LT", ("lt-lv",)),
    _p("lv", "lv-LV", "lav", "Latvian", "Latviešu", "latin", 2, "LV", ("lt-lv",)),
    # ── Tier 3: Universal Long-Tail (All remaining TinyASR & Loona langs) ────
    _p("sr", "sr-RS", "srp", "Serbian", "Српски", "cyrillic", 3, "RS", ("bg-sr-hr-bs-sl-mk",)),
    _p("bs", "bs-BA", "bos", "Bosnian", "Bosanski", "latin", 3, "BA", ("bg-sr-hr-bs-sl-mk",)),
    _p("mk", "mk-MK", "mkd", "Macedonian", "Македонски", "cyrillic", 3, "MK", ("bg-sr-hr-bs-sl-mk",)),
    _p("sq", "sq-AL", "sqi", "Albanian", "Shqip", "latin", 3, "AL", ("ro-sq",)),
    _p("is", "is-IS", "isl", "Icelandic", "Íslenska", "latin", 3, "IS", ("nl-sv-no-da-is-af",)),
    _p("af", "af-ZA", "afr", "Afrikaans", "Afrikaans", "latin", 3, "ZA", ("nl-sv-no-da-is-af",)),
    _p("fa", "fa-IR", "fas", "Persian", "فارسی", "arabic", 3, "IR", ("fa", "en-fa")),
    _p("ur", "ur-PK", "urd", "Urdu", "اردو", "arabic", 3, "PK", ("hi-mr-ur",)),
    _p("mr", "mr-IN", "mar", "Marathi", "मराठी", "devanagari", 3, "IN", ("hi-mr-ur",)),
    _p("bn", "bn-BD", "ben", "Bengali", "বাংলা", "other", 3, "BD", ("bn", "gu-bn-pa-si-or-as")),
    _p("gu", "gu-IN", "guj", "Gujarati", "ગુજરાતી", "other", 3, "IN", ("gu-bn-pa-si-or-as",)),
    _p("pa", "pa-IN", "pan", "Punjabi", "ਪੰਜਾਬੀ", "other", 3, "IN", ("gu-bn-pa-si-or-as",)),
    _p("si", "si-LK", "sin", "Sinhala", "සිංහල", "other", 3, "LK", ("gu-bn-pa-si-or-as",)),
    _p("or", "or-IN", "ori", "Odia", "ଓଡ଼ିଆ", "other", 3, "IN", ("gu-bn-pa-si-or-as",)),
    _p("as", "as-IN", "asm", "Assamese", "অসমীয়া", "other", 3, "IN", ("gu-bn-pa-si-or-as",)),
    _p("ta", "ta-IN", "tam", "Tamil", "தமிழ்", "other", 3, "IN", ("ta-te-kn-ml",)),
    _p("te", "te-IN", "tel", "Telugu", "తెలుగు", "other", 3, "IN", ("ta-te-kn-ml",)),
    _p("kn", "kn-IN", "kan", "Kannada", "ಕನ್ನಡ", "other", 3, "IN", ("ta-te-kn-ml",)),
    _p("ml", "ml-IN", "mal", "Malayalam", "മലയാളം", "other", 3, "IN", ("ta-te-kn-ml",)),
    _p("hy", "hy-AM", "hye", "Armenian", "Հայերեն", "other", 3, "AM", ("ka-hy",)),
    _p("ka", "ka-GE", "kat", "Georgian", "ქართული", "other", 3, "GE", ("ka-hy",)),
    _p("az", "az-AZ", "aze", "Azerbaijani", "Azərbaycan", "latin", 3, "AZ", ("tr-az",)),
    _p("kk", "kk-KZ", "kaz", "Kazakh", "Қазақша", "cyrillic", 3, "KZ", ("kk-ky",)),
    _p("ky", "ky-KG", "kir", "Kyrgyz", "Кыргызча", "cyrillic", 3, "KG", ("kk-ky",)),
    _p("uz", "uz-UZ", "uzb", "Uzbek", "Oʻzbek", "latin", 3, "UZ", ("uz",)),
    _p("tg", "tg-TJ", "tgk", "Tajik", "Тоҷикӣ", "cyrillic", 3, "TJ", ("tg",)),
    _p("tk", "tk-TM", "tuk", "Turkmen", "Türkmen", "latin", 3, "TM", ("tk",)),
    _p("mn", "mn-MN", "mon", "Mongolian", "Монгол", "cyrillic", 3, "MN", ("mn",)),
    _p("my", "my-MM", "mya", "Burmese", "မြန်မာ", "other", 3, "MM", ("my",)),
    _p("km", "km-KH", "khm", "Khmer", "ខ្មែរ", "other", 3, "KH", ("en-km",)),
    _p("lo", "lo-LA", "lao", "Lao", "ລາວ", "other", 3, "LA", ("th-lo",)),
    _p("am", "am-ET", "amh", "Amharic", "አማርኛ", "other", 3, "ET", ("am",)),
    _p("ku", "ku-IQ", "kur", "Kurdish", "کوردی", "arabic", 3, "IQ", ("ku",)),
    _p("be", "be-BY", "bel", "Belarusian", "Беларуская", "cyrillic", 3, "BY", ("be",)),
    _p("tt", "tt-RU", "tat", "Tatar", "Татарча", "cyrillic", 3, "RU", ("tt-ba",)),
    _p("ba", "ba-RU", "bak", "Bashkir", "Башҡортса", "cyrillic", 3, "RU", ("tt-ba",)),
    _p("yue", "yue-HK", "yue", "Cantonese", "粵語", "cjk", 3, "HK", ("yue",)),
    _p("fil", "fil-PH", "fil", "Filipino", "Filipino", "latin", 3, "PH", ()),
    _p("ne", "ne-NP", "nep", "Nepali", "नेपाली", "devanagari", 3, "NP", ()),
    _p("ps", "ps-AF", "pus", "Pashto", "پښتو", "arabic", 3, "AF", ()),
)

LANGUAGE_REGISTRY: Dict[str, LanguageProfile] = {p.code: p for p in _PROFILES_LIST}


def resolve_lang_code(raw: Any, default: str = "ro") -> str:
    """Normalize any BCP-47, ISO 639-1/3, or Loona code into a registered key (or ``default``)."""
    s = str(raw or "").strip().lower()
    if not s:
        return default if default in LANGUAGE_REGISTRY else "ro"
    if s in LANGUAGE_REGISTRY:
        return s
    if s in LANG_ALIASES:
        return LANG_ALIASES[s]
    base = s.replace("_", "-").split("-", 1)[0]
    if base in LANGUAGE_REGISTRY:
        return base
    if base in LANG_ALIASES:
        return LANG_ALIASES[base]
    return default if default in LANGUAGE_REGISTRY else "ro"


def get_language(code: Any, default: str = "ro") -> LanguageProfile:
    return LANGUAGE_REGISTRY[resolve_lang_code(code, default=default)]


def list_languages(*, max_tier: int = 3) -> List[Dict[str, Any]]:
    return [p.to_dict() for p in _PROFILES_LIST if p.tier <= max_tier]


class LanguageSettingsStore:
    """Thread-safe persisted user language preference store (``<state_dir>/language_settings.json``)."""

    def __init__(self, state_dir: pathlib.Path, *, config_default: str = "ro") -> None:
        self.path = pathlib.Path(state_dir) / "language_settings.json"
        self._config_default = resolve_lang_code(config_default, default="ro")
        self._lock = threading.Lock()
        self._data: Dict[str, Any] = self._default_payload()
        self._load()

    def _default_payload(self) -> Dict[str, Any]:
        sec = ["en"] if self._config_default != "en" else ["ro"]
        return {
            "version": 1,
            "default_language": self._config_default,
            "secondary_languages": sec,
            "ui_language": "auto",  # "auto" follows default_language, or explicit language code
            "auto_detect_speech": False,
            "custom_wake_phrases": [],
        }

    def _load(self) -> None:
        raw = load_json(self.path)
        if not isinstance(raw, dict):
            return
        cur = self._default_payload()
        if raw.get("default_language"):
            cur["default_language"] = resolve_lang_code(raw["default_language"], default=self._config_default)
        if isinstance(raw.get("secondary_languages"), list):
            secs: List[str] = []
            for item in raw["secondary_languages"]:
                c = resolve_lang_code(item, default="")
                if c and c != cur["default_language"] and c not in secs:
                    secs.append(c)
            cur["secondary_languages"] = secs[:4]
        ui = str(raw.get("ui_language") or "auto").strip().lower()
        cur["ui_language"] = "auto" if ui == "auto" else resolve_lang_code(ui, default=cur["default_language"])
        if "auto_detect_speech" in raw:
            cur["auto_detect_speech"] = bool(raw["auto_detect_speech"])
        if isinstance(raw.get("custom_wake_phrases"), list):
            cur["custom_wake_phrases"] = [x for x in raw["custom_wake_phrases"] if isinstance(x, dict)][:6]
        self._data = cur

    def _save_locked(self) -> None:
        try:
            save_json(self.path, self._data)
        except OSError:
            pass

    @property
    def default_language(self) -> str:
        with self._lock:
            return str(self._data["default_language"])

    def enabled_languages(self) -> List[str]:
        with self._lock:
            out = [str(self._data["default_language"])]
            for s in self._data.get("secondary_languages") or []:
                if s not in out:
                    out.append(str(s))
            return out

    def get(self) -> Dict[str, Any]:
        with self._lock:
            d = dict(self._data)
            d["secondary_languages"] = list(d.get("secondary_languages") or [])
            d["custom_wake_phrases"] = [dict(x) for x in (d.get("custom_wake_phrases") or [])]
        prof = get_language(d["default_language"])
        eff_ui = d["default_language"] if d["ui_language"] == "auto" else d["ui_language"]
        if not get_language(eff_ui).has_full_pack:
            eff_ui = "en"
        d["effective_ui_language"] = eff_ui
        d["profile"] = prof.to_dict()
        d["wake_phrases"] = compose_wake_phrases(
            d["default_language"],
            d["custom_wake_phrases"],
            secondary_langs=d["secondary_languages"],
        )
        return d

    def update(
        self,
        *,
        default_language: Optional[str] = None,
        secondary_languages: Optional[List[str]] = None,
        ui_language: Optional[str] = None,
        auto_detect_speech: Optional[bool] = None,
        custom_wake_phrases: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        with self._lock:
            if default_language is not None:
                raw_dl = str(default_language).strip().lower()
                resolved = resolve_lang_code(raw_dl, default="")
                if not resolved or resolved not in LANGUAGE_REGISTRY:
                    raise ValueError(f"Unsupported language: {default_language!r}")
                self._data["default_language"] = resolved
                # Keep secondary list clean (never duplicate default)
                secs = [s for s in (self._data.get("secondary_languages") or []) if s != resolved]
                if not secs and resolved != "en":
                    secs = ["en"]
                self._data["secondary_languages"] = secs[:4]
            if secondary_languages is not None:
                cur_def = self._data["default_language"]
                clean_secs: List[str] = []
                for item in secondary_languages:
                    c = resolve_lang_code(item, default="")
                    if c and c != cur_def and c not in clean_secs:
                        clean_secs.append(c)
                self._data["secondary_languages"] = clean_secs[:4]
            if ui_language is not None:
                ui = str(ui_language).strip().lower()
                if ui in ("", "auto"):
                    self._data["ui_language"] = "auto"
                else:
                    self._data["ui_language"] = resolve_lang_code(ui, default=self._data["default_language"])
            if auto_detect_speech is not None:
                self._data["auto_detect_speech"] = bool(auto_detect_speech)
            if custom_wake_phrases is not None:
                self._data["custom_wake_phrases"] = [dict(x) for x in custom_wake_phrases if isinstance(x, dict)][:6]
            self._save_locked()
        return self.get()
