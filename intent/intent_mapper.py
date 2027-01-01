"""Canonical Intent -> ``loona-hald`` / ``material.db`` Action Mapper.

Bridges ``loona_core.LocalIntentEngine`` (126 English + 76 curated Romanian
intents) directly onto verified ``material.db`` state-411 voice transitions,
direct HAL system controls (volume, brightness, battery, weather, time, dance),
and Mode 200 (``GPT``) conversational sessions, with strict negation &
conversational false-positive guards.
"""
from __future__ import annotations

import json
import pathlib
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from loona_core.extra_acts import EVENTS as EXTRA_ACT_EVENTS
from loona_core.locale_loader import loaded_packs_for_languages
from loona_core.text_norm import normalize_for_match

# Canonical Mode IDs verified directly in material.db 1.2.70
MODE_GROUND = 1
MODE_FACE = 2
MODE_VOICE = 4
MODE_DANCE = 6
MODE_BULLFIGHT = 7
MODE_SLAP_HAND = 8
MODE_STICKY = 20
MODE_FACE_TO_FACE = 30
MODE_LOW_BATTERY = 40
MODE_QUIET = 60
MODE_LASER = 70
MODE_ACCOMPANY = 80
MODE_GUARD = 90
MODE_GPT = 200
MODE_EAR_ABNORMAL = 700
MODE_SHELL_GAME = 911
MODE_GAMEBALL = 912
MODE_SLOT_GAME = 921
MODE_WHACK_MOLE = 922
MODE_FISH_GAME = 923
MODE_LAN_CONTROL = 1000
MODE_SLEEP = 16000
MODE_CHARGE_FG = 18000
MODE_POWEROFF = 20000
MODE_ERROR = 93000

# Key VOICE (Mode 4), DANCE (Mode 6), & GPT (Mode 200) states & event codes verified in material.db
STATE_VOICE_STANDBY = 411
STATE_DANCE_SHOW = 631
STATE_GPT_LISTEN = 20041
STATE_GPT_ANALYSIS = 20051
STATE_GPT_REPLY = 20061
STATE_GPT_OUT = 200401

EV_VC_AROUSAL = 40000
EV_VC_GO_TO_CHARGE = 40004
EV_VC_BRIGHTNESS_DOWN = 40007
EV_VC_VOLUME_DOWN = 40010
EV_VC_BATTERY = 40011
EV_VC_SLEEP = 40012
EV_VC_POWER_OFF = 40013
EV_VC_END_SPEECH = 40100
EV_VC_GPT_QUIT = 49002
EV_APP_DANCE_IN = 60000
EV_GPT_SERVER_FAILED = 88889
EV_GPT_VOICE_REPLY = 88891
EV_GPT_TIMEOUT = 88893
EV_GPT_VOICE_COMPLETE_1 = 88895


def fold_ro(text: str) -> str:
    """Lowercase and fold diacritics/strokes & punctuation for deterministic multi-language matching."""
    return normalize_for_match(text)


_NEGATION_PREFIX_RE = re.compile(
    r"\b(nu|nu vreau|nu mai|nu te|nu fa|nu intra|nu porni|nu merge|nu da|niciodata|fara sa|don t|do not|dont|never|stop trying to)\b"
)
_NUM_RE = re.compile(r"\b(\d{1,3})\b")
_NUM_SET_RE = re.compile(r"\b(?:la|pe|to|at)\s+(\d{1,3})\b")
_VOL_WORD_RE = re.compile(r"\b(volum|volumul|sonor|sonorul|sunetul|volume)\b")
_VOL_GENITIVE_BLOCK_RE = re.compile(r"\b(volumul unei|volumul unui|volumul cub|volumul sfer|sunetul ploii|sunetul marii|sunetul vantului)\b")
_VOL_UP_RE = re.compile(r"\b(mai tare|mai mare|mareste|creste|ridica|urca|louder|volume up|turn up)\b")
_VOL_DOWN_RE = re.compile(r"\b(mai incet|mai mic|micsoreaza|scade|coboara|volume down|turn down|softer|quieter)\b")
_VOL_MAX_RE = re.compile(r"\b(la maxim|maxim|max|full volume)\b")
_VOL_MIN_RE = re.compile(r"\b(la minim|minim|min)\b")
_VOL_MUTE_RE = re.compile(r"\b(mut|mute|fara sunet|opreste sunetul|zero)\b")

_BRIGHT_WORD_RE = re.compile(r"\b(luminozitate|luminozitatea|ecran|ecranul|brightness|display)\b")
_BRIGHT_GENITIVE_BLOCK_RE = re.compile(r"\b(ecranul televizor|ecranul telefon|ecranul laptop|ecranul calc)\b")
_BRIGHT_UP_RE = re.compile(r"\b(mai mare|mareste|creste|mai luminos|brighter|up)\b")
_BRIGHT_DOWN_RE = re.compile(r"\b(mai mica|micsoreaza|scade|mai intunecat|dimmer|darker|down)\b")

_DANCE_CMD_RE = re.compile(
    r"^(?:loona\s+|hei loona\s+|te rog\s+|poti sa\s+|hai\s+)?(?:sa\s+)?(danseaza|dansezi|fa un dans|hai la dans|baga un dans|dance|let s dance|boogie)(?:\s+loona|\s+te rog|\s+pentru mine)?$"
)
_BATT_CMD_RE = re.compile(
    r"\b(cata baterie|cat la suta baterie|nivelul bateriei|nivel baterie|arata bateria|cat mai ai baterie|battery level|how much battery|show battery)\b|^baterie$|^bateria$"
)
_BATT_BLOCK_RE = re.compile(r"\b(costa|cumpar|telefon|telecomanda|masin|aa|aaa|litiu)\b")
_WEATHER_CMD_RE = re.compile(
    r"\b(cum e vremea|cum este vremea|ce vreme e|ce vreme este|prognoza meteo|prognoza|ploua azi|o sa ploua|weather today|what s the weather|how s the weather)\b|^vremea$"
)
_TIME_CMD_RE = re.compile(
    r"\b(cat e ceasul|cat este ceasul|ce ora e|ce ora este|ce zi e azi|ce zi este azi|ce data e azi|ce data este|what time is it|current time|what day is today)\b"
)
_CHARGE_CMD_RE = re.compile(
    r"\b(mergi la incarcat|du te la incarcat|hai la incarcat|incarca te|la incarcare|go to charge|go charge|recharge)\b"
)
_SLEEP_CMD_RE = re.compile(
    r"\b(culca te|mergi la culcare|du te la culcare|treci pe somn|noapte buna|go to sleep|sleep mode|go standby)\b|^dormi$|^somn$"
)
_VISION_CMD_RE = re.compile(
    r"\b(ce vezi|ce e in fata ta|ce este in fata ta|ce tin in mana|ce am in mana|uita te aici|fa o poza|fa mi o poza|faci o poza|descrie ce vezi|what do you see|look here|take a photo|take a picture)\b"
)
_LIVE_START_RE = re.compile(
    r"\b(porneste modul live|intra in modul live|modul live|conversatie live|hai sa vorbim live|vorbim live|start live mode|live voice)\b"
)
_LIVE_STOP_RE = re.compile(
    r"\b(opreste modul live|iesi din modul live|inchide modul live|stop live mode|end live)\b"
)
_PARROT_START_RE = re.compile(
    r"^(?:papagal|papagalul|parrot)$"
    r"|\b("
    r"(?:porneste|activeaza|intra\s+in|incepe|treci\s+(?:pe|in))\s+(?:mod(?:ul)?\s+)?papagal\w*"
    r"|mod(?:ul)?\s+papagal\w*"
    r"|fii\s+(?:un\s+)?papagal|fa\s+ca\s+(?:un\s+)?papagal|joc(?:ul)?\s+(?:de\s+a\s+|cu\s+)?papagal\w*|de\s+a\s+papagal\w*"
    r"|repeta\s+dupa\s+mine|imita\s+ma|voce\s+(?:amuzanta|pitigaiata|subtire|de\s+papagal)"
    r"|(?:start|turn\s+on|enable|activate|enter)\s+parrot(?:\s+mode)?"
    r"|parrot\s+mode|be\s+a\s+parrot|act\s+like\s+a\s+parrot|play\s+parrot"
    r"|repeat\s+after\s+me|copy\s+me|mimic\s+me|(?:funny|squeaky|high\s+pitched?)\s+voice\s+mode"
    r")\b"
)
_PARROT_STOP_RE = re.compile(
    r"\b("
    r"(?:opreste|dezactiveaza|iesi\s+din|inchide|gata\s+cu)\s+(?:mod(?:ul)?\s+)?papagal\w*"
    r"|nu\s+mai\s+fi\s+papagal|nu\s+mai\s+repeta(?:\s+dupa\s+mine)?|opreste\s+repetarea"
    r"|(?:stop|turn\s+off|disable|exit|end|close|quit)\s+parrot(?:\s+mode)?"
    r"|no\s+more\s+parrot|stop\s+(?:copying|mimicking|repeating(?:\s+after)?)\s+me|don\s*t\s+(?:copy|mimic|repeat\s+after)\s+me"
    r")\b"
)
_PARROT_HELIUM_RE = re.compile(r"\b(heliu|helium)\b")
_PARROT_CARTOON_RE = re.compile(r"\b(desene|cartoon|talking\s+tom)\b")

# Intents that should enter/stay in conversational Mode 200 (GPT)
CHAT_ROUTED_INTENTS = {
    "GPT",
    "TellStory",
    "Count",
    "LearningLanguage",
    "LearningWords",
    "SituationalDialogues",
    "Advise",
    "Imaging",
    "LuckyNumber",
    "PlayAndGuess",
    "AutoChargeSetting",  # Avoids material.db state 413 dead-end freeze
}

# Verified ground-truth material.db event_code overrides (fixes 12 wrong/swapped APK voice_intents.json IDs!)
VERIFIED_MATERIAL_DB_EVENTS: Dict[str, int] = {
    "GoToCharge": EV_VC_GO_TO_CHARGE,     # 40004 (APK UI had 10001)
    "PowerDisplay": EV_VC_BATTERY,        # 40011
    "Sleep": EV_VC_SLEEP,                 # 40012
    "PowerOff": EV_VC_POWER_OFF,          # 40013
    "TurnDowmVolume": EV_VC_VOLUME_DOWN,  # 40010
    "TurnDownBrightness": EV_VC_BRIGHTNESS_DOWN,  # 40007
    "EndGPT": EV_VC_GPT_QUIT,             # 49002
    "ComeForward": 40014,
    "BackUp": 40015,
    "TurnLeft": 40016,
    "TurnRight": 40017,
    "TurnBack": 40018,
    "TurnAround": 40023,
    "RightEar": 40026,
    "RightHand": 40029,                   # VC_LIFT_RIGHT_LEG (was 40026 RightEar!)
    "Jump": 40030,
    "Follow": 41002,
    "Accompany": 41003,                   # VC_ACCOMPANY_IN (APK had 41004!)
    "EndAccompany": 41004,                # VC_ACCOMPANY_QUIT (APK had 41005!)
    "GuardianMode": 41005,                # VC_GUARD_IN (APK had 41003!)
    "BeQuiet": 41006,
    "Snow": 42002,                        # VC_SNOW (APK had 42003 VC_RAIN!)
    "Earthquake": 42010,                  # VC_IN_EARTHQUAKE (APK had 42009 VC_WATER!)
    "Immobility": 42021,                  # VC_IMMOBILITY (APK swapped!)
    "Incarcerous": 42022,                 # VC_INCARCEROUS (APK swapped!)
    "Cat": 43001,
    "Dog": 43002,
    "Show": 45001,
    "Sing": 45002,
    "BBOX": 45003,
    "Pirate": 45004,
    "Cowboy": 45005,                      # VC_COWBOY (APK had 45004 VC_PIRATE!)
    "Fishing": 46002,
    "Jackpot": 46003,                     # VC_TIGER_MECHINE -> Mode 921 (APK had 46002 Fishing!)
    "Gameball": 46007,
    "WhackAMole": 46008,
    "ShellGame": 46009,
    "LaserChase": 46011,
    "HandSlap": 46013,
    "Bullfight": 46015,
    "Welcome": 47014,
    "ActCute": 47019,                     # VC_CUTE (was 47006 Lucky Number 4!)
    "Introduce": 47024,                   # VC_INTRODUCE (APK had 47023!)
    **EXTRA_ACT_EVENTS,                   # our own songs, scenes and games: loona_core/data/extra_acts.json
}


@dataclass
class IntentAction:
    """Resolved execution plan for a single user utterance."""

    kind: str  # native_voice_event | local_volume | local_brightness | local_battery | local_weather | local_time | local_dance | exit_gpt | poweroff | chat
    intent_name: str = ""
    event_code: int = 0
    mode_id: int = 0
    confidence: float = 0.0
    params: Dict[str, Any] = field(default_factory=dict)


class IntentMapper:
    """Maps resolved canonical intent names & multilingual phrases to HAL actions."""

    def __init__(
        self,
        voice_intents_path: Optional[pathlib.Path] = None,
        log_cb: Any = None,
        languages: Optional[List[str]] = None,
    ):
        self.intent_to_event: Dict[str, int] = {}
        self._log_cb = log_cb
        self._languages: List[str] = []
        self._extra_negations: Tuple[re.Pattern, ...] = ()
        self._extra_shortcuts: Dict[str, Tuple[re.Pattern, ...]] = {}
        self._load_tricks_events(pathlib.Path(__file__).resolve().parent.parent / "loona_core" / "data" / "tricks.json")
        if voice_intents_path is not None and voice_intents_path.exists():
            self._load_voice_intents(voice_intents_path)
        self._apply_verified_overrides()
        self.set_languages(languages or ["ro", "en"])

    def set_languages(self, langs: List[str]) -> None:
        """Load negation and local-shortcut regexes for the active languages (keeping RO/EN baseline intact)."""
        neg_list: List[re.Pattern] = []
        sc_map: Dict[str, List[re.Pattern]] = {}
        for pack in loaded_packs_for_languages(langs or ["ro", "en"]):
            if pack.code in ("ro", "en"):
                continue
            neg_list.extend(pack.negation_patterns)
            for key, raw_pat in (pack.shortcuts or {}).items():
                pats = raw_pat if isinstance(raw_pat, list) else [raw_pat]
                for p in pats:
                    if not p:
                        continue
                    try:
                        sc_map.setdefault(str(key), []).append(re.compile(str(p), re.UNICODE))
                    except re.error:
                        continue
        self._languages = list(langs or ["ro", "en"])
        self._extra_negations = tuple(neg_list)
        self._extra_shortcuts = {k: tuple(v) for k, v in sc_map.items()}

    def _sc_search(self, base: re.Pattern, key: str, folded: str) -> Optional["re.Match[str]"]:
        m = base.search(folded)
        if m:
            return m
        for pat in self._extra_shortcuts.get(key, ()):
            m = pat.search(folded)
            if m:
                return m
        return None

    def _sc_match(self, base: re.Pattern, key: str, folded: str) -> Optional["re.Match[str]"]:
        m = base.match(folded)
        if m:
            return m
        for pat in self._extra_shortcuts.get(key, ()):
            m = pat.match(folded)
            if m:
                return m
        return None

    def _sc_fullmatch_extra(self, key: str, folded: str) -> bool:
        for pat in self._extra_shortcuts.get(key, ()):
            if pat.fullmatch(folded):
                return True
        return False

    def _load_tricks_events(self, path: pathlib.Path) -> None:
        """Seed event codes from our local tricks table so all built-in tricks work even without voice_intents.json."""
        if not path.is_file():
            return
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for name, meta in raw.items():
                    if isinstance(meta, dict):
                        eid = int(meta.get("event") or 0)
                        if name and eid > 0:
                            self.intent_to_event[str(name)] = eid
        except Exception as exc:
            if self._log_cb is not None:
                self._log_cb("WARN", "intent_mapper", f"Failed loading {path}: {exc}")

    def _load_voice_intents(self, path: pathlib.Path) -> None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            for item in raw.get("intents") or []:
                name = str(item.get("intent") or "").strip()
                eid = int(item.get("intent_id") or 0)
                if name and eid > 0:
                    self.intent_to_event[name] = eid
        except Exception as exc:
            if self._log_cb is not None:
                self._log_cb("WARN", "intent_mapper", f"Failed loading {path}: {exc}")

    def _apply_verified_overrides(self) -> None:
        # Hard-assign verified ground-truth material.db codes (overwriting known APK bugs!)
        for k, v in VERIFIED_MATERIAL_DB_EVENTS.items():
            self.intent_to_event[k] = v

    def _is_negated(self, folded: str) -> bool:
        if _NEGATION_PREFIX_RE.search(folded):
            return True
        return any(p.search(folded) for p in self._extra_negations)

    def _parse_local_shortcut(self, folded: str, intent_name: str) -> Optional[IntentAction]:
        wc = len(folded.split())
        neg = self._is_negated(folded)

        vol_word = self._sc_search(_VOL_WORD_RE, "vol_word", folded)
        vol_up = self._sc_search(_VOL_UP_RE, "vol_up", folded)
        vol_down = self._sc_search(_VOL_DOWN_RE, "vol_down", folded)
        vol_max = self._sc_search(_VOL_MAX_RE, "vol_max", folded)
        vol_min = self._sc_search(_VOL_MIN_RE, "vol_min", folded)
        vol_mute = self._sc_search(_VOL_MUTE_RE, "vol_mute", folded)
        num_set = self._sc_search(_NUM_SET_RE, "num_set", folded)

        # 1. Volume commands (requires short command-like phrasing, blocks math/nature genitives)
        is_vol_phrase = (
            wc <= 8
            and not _VOL_GENITIVE_BLOCK_RE.search(folded)
            and (
                (vol_word and (vol_up or vol_down or vol_max or vol_min or vol_mute or num_set or (wc <= 4 and _NUM_RE.search(folded))))
                or bool(re.match(r"^(?:da\s+|fa\s+)?(mai tare|mai incet|volum mai mare|volum mai mic|volum la \d+|mut|mute)$", folded))
                or (
                    wc <= 3
                    and (
                        self._sc_fullmatch_extra("vol_up", folded)
                        or self._sc_fullmatch_extra("vol_down", folded)
                        or self._sc_fullmatch_extra("vol_mute", folded)
                    )
                )
            )
        )
        if not neg and (is_vol_phrase or (intent_name == "TurnDowmVolume" and wc <= 7 and not _VOL_GENITIVE_BLOCK_RE.search(folded))):
            m_num = num_set or (_NUM_RE.search(folded) if vol_word else None)
            if vol_mute:
                return IntentAction(kind="local_volume", intent_name="TurnDowmVolume", event_code=EV_VC_VOLUME_DOWN, confidence=0.98, params={"set": 0})
            if vol_max:
                return IntentAction(kind="local_volume", intent_name="TurnDowmVolume", event_code=EV_VC_VOLUME_DOWN, confidence=0.98, params={"set": 100})
            if vol_min:
                return IntentAction(kind="local_volume", intent_name="TurnDowmVolume", event_code=EV_VC_VOLUME_DOWN, confidence=0.98, params={"set": 10})
            if m_num and m_num.lastindex:
                val = max(0, min(100, int(m_num.group(1))))
                return IntentAction(kind="local_volume", intent_name="TurnDowmVolume", event_code=EV_VC_VOLUME_DOWN, confidence=0.98, params={"set": val})
            if vol_up and not vol_down:
                return IntentAction(kind="local_volume", intent_name="TurnDowmVolume", event_code=EV_VC_VOLUME_DOWN, confidence=0.97, params={"delta": 20})
            return IntentAction(kind="local_volume", intent_name="TurnDowmVolume", event_code=EV_VC_VOLUME_DOWN, confidence=0.97, params={"delta": -20})

        # 2. Brightness commands
        br_word = self._sc_search(_BRIGHT_WORD_RE, "bright_word", folded)
        br_up = self._sc_search(_BRIGHT_UP_RE, "bright_up", folded)
        br_down = self._sc_search(_BRIGHT_DOWN_RE, "bright_down", folded)
        is_br_phrase = (
            wc <= 8
            and not _BRIGHT_GENITIVE_BLOCK_RE.search(folded)
            and br_word
            and (br_up or br_down or vol_max or vol_min or num_set or (wc <= 4 and _NUM_RE.search(folded)))
        )
        if not neg and (is_br_phrase or (intent_name == "TurnDownBrightness" and wc <= 7 and not _BRIGHT_GENITIVE_BLOCK_RE.search(folded))):
            m_num = num_set or (_NUM_RE.search(folded) if br_word else None)
            if vol_max:
                return IntentAction(kind="local_brightness", intent_name="TurnDownBrightness", event_code=EV_VC_BRIGHTNESS_DOWN, confidence=0.98, params={"set": 100})
            if vol_min:
                return IntentAction(kind="local_brightness", intent_name="TurnDownBrightness", event_code=EV_VC_BRIGHTNESS_DOWN, confidence=0.98, params={"set": 10})
            if m_num and m_num.lastindex:
                val = max(10, min(100, int(m_num.group(1))))
                return IntentAction(kind="local_brightness", intent_name="TurnDownBrightness", event_code=EV_VC_BRIGHTNESS_DOWN, confidence=0.98, params={"set": val})
            if br_up and not br_down:
                return IntentAction(kind="local_brightness", intent_name="TurnDownBrightness", event_code=EV_VC_BRIGHTNESS_DOWN, confidence=0.97, params={"delta": 20})
            return IntentAction(kind="local_brightness", intent_name="TurnDownBrightness", event_code=EV_VC_BRIGHTNESS_DOWN, confidence=0.97, params={"delta": -20})

        # 3. Battery level (rejects non-robot battery questions like "cât costă o baterie AA")
        if not _BATT_BLOCK_RE.search(folded) and (
            self._sc_search(_BATT_CMD_RE, "battery", folded) or (intent_name == "PowerDisplay" and wc <= 6)
        ):
            return IntentAction(kind="local_battery", intent_name="PowerDisplay", event_code=EV_VC_BATTERY, confidence=0.98)

        # 4. Weather
        if not neg and wc <= 8 and (self._sc_search(_WEATHER_CMD_RE, "weather", folded) or intent_name == "Weather"):
            return IntentAction(kind="local_weather", intent_name="Weather", confidence=0.98)

        # 5. Date / Time
        if wc <= 8 and (self._sc_search(_TIME_CMD_RE, "time", folded) or intent_name == "Date"):
            return IntentAction(kind="local_time", intent_name="Date", confidence=0.98)

        # 6. Dance (imperative only — rejects 3rd-person "dansează cineva la tv")
        if not neg and (self._sc_match(_DANCE_CMD_RE, "dance", folded) or (intent_name == "Dance" and wc <= 4)):
            return IntentAction(kind="local_dance", intent_name="Dance", event_code=EV_APP_DANCE_IN, mode_id=MODE_DANCE, confidence=0.98)

        # 7. Camera Vision ("ce vezi?" / "fă o poză") & Gemini Live Voice toggle
        if not neg and wc <= 12 and self._sc_search(_VISION_CMD_RE, "vision", folded):
            take_photo = bool(
                re.search(r"\b(poza|photo|picture)\b", folded)
                or any(p.search(folded) for p in self._extra_shortcuts.get("photo_word", ()))
            )
            wants_see = bool(
                re.search(r"\b(vezi|descrie|see|look)\b", folded)
                or any(p.search(folded) for p in self._extra_shortcuts.get("see_word", ()))
            )
            return IntentAction(
                kind="local_vision",
                intent_name="CameraVision",
                confidence=0.98,
                params={"take_photo_only": take_photo and not wants_see},
            )
        if not neg and wc <= 8 and self._sc_search(_LIVE_STOP_RE, "live_stop", folded):
            return IntentAction(kind="local_live_stop", intent_name="LiveStop", confidence=0.98)
        if not neg and wc <= 8 and self._sc_search(_LIVE_START_RE, "live_start", folded):
            return IntentAction(kind="local_live_start", intent_name="LiveStart", confidence=0.98)

        # 7b. Parrot / Papagal Mode (100% offline squeaky/high-pitched repeat mode)
        if wc <= 10 and self._sc_search(_PARROT_STOP_RE, "parrot_stop", folded):
            return IntentAction(kind="local_parrot_stop", intent_name="ParrotStop", confidence=0.99)
        if not neg and wc <= 10 and self._sc_search(_PARROT_START_RE, "parrot_start", folded):
            p_params: Dict[str, Any] = {}
            if _PARROT_HELIUM_RE.search(folded):
                p_params["style"] = "helium"
            elif _PARROT_CARTOON_RE.search(folded):
                p_params["style"] = "cartoon"
            return IntentAction(kind="local_parrot_start", intent_name="ParrotStart", confidence=0.99, params=p_params)

        # 8. Charge / Sleep (strictly blocked when negated!)
        if not neg and wc <= 6 and (intent_name == "GoToCharge" or self._sc_search(_CHARGE_CMD_RE, "charge", folded)):
            return IntentAction(kind="native_voice_event", intent_name="GoToCharge", event_code=EV_VC_GO_TO_CHARGE, confidence=0.98)
        if not neg and wc <= 5 and (intent_name == "Sleep" or self._sc_search(_SLEEP_CMD_RE, "sleep", folded)):
            return IntentAction(kind="native_voice_event", intent_name="Sleep", event_code=EV_VC_SLEEP, confidence=0.98)

        return None

    def map_intent(
        self,
        utterance: str,
        resolved_intent: str,
        confidence: float = 0.0,
        agent_decision: Optional[Dict[str, str]] = None,
    ) -> IntentAction:
        """Turn ``(utterance, resolved_intent, agent_decision)`` into an ``IntentAction``."""
        folded = fold_ro(utterance)
        intent_name = str(resolved_intent or "").strip()

        # 1. Explicit exit check
        if intent_name == "EndGPT" or (agent_decision and agent_decision.get("Best_agent") == "close_agent"):
            return IntentAction(kind="exit_gpt", intent_name="EndGPT", event_code=EV_VC_GPT_QUIT, confidence=max(confidence, 0.99))

        # 2. Local HAL/utility shortcuts (with negation + conversational guards)
        shortcut = self._parse_local_shortcut(folded, intent_name)
        if shortcut is not None:
            return shortcut

        # 3. Negated robot command (e.g. "nu vreau să dormi", "nu te duce la încărcat") -> Chat!
        if self._is_negated(folded) and intent_name in ("Sleep", "GoToCharge", "PowerOff", "TurnDowmVolume", "TurnDownBrightness"):
            return IntentAction(kind="chat", intent_name="GPT", mode_id=MODE_GPT, confidence=0.5)

        # 4. PowerOff safety guard
        if intent_name == "PowerOff":
            return IntentAction(kind="poweroff", intent_name="PowerOff", event_code=EV_VC_POWER_OFF, confidence=confidence)

        # 5. Conversational / story / math / language intents -> Mode 200 (GPT)
        if intent_name in CHAT_ROUTED_INTENTS:
            return IntentAction(kind="chat", intent_name=intent_name, mode_id=MODE_GPT, confidence=confidence)

        # 6. Native material.db state-411 voice command (105+ tricks, animals, spells, games, movements!)
        if intent_name and intent_name in self.intent_to_event:
            return IntentAction(
                kind="native_voice_event",
                intent_name=intent_name,
                event_code=self.intent_to_event[intent_name],
                confidence=confidence,
            )

        # 7. Default: natural Romanian AI conversation in Mode 200 (GPT)
        return IntentAction(
            kind="chat",
            intent_name=intent_name or "GPT",
            mode_id=MODE_GPT,
            confidence=confidence,
            params={"agent_decision": dict(agent_decision or {})},
        )
