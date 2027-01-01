"""Layer-3 Autonomous Proactive Intent Arbitrator for Loona.

Tracks internal motivational drives (social, play, curiosity, fatigue, mood)
purely from live ``loona-hald`` sensor & behavior broadcasts and generates
safe, in-place expressive autonomous intentions during quiet idle periods —
strictly yielding to ALL safety reflexes, cliffs/obstacles, non-upright
postures, user voice/GPT sessions, games, touch, charging, and sleep modes.
"""
from __future__ import annotations

import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, Optional, Tuple

from loona_core import extra_acts
from loona_core.family_store import FamilyDirectory, decode_uid_from_param_hex
from loona_core.languages import resolve_lang_code
from loona_core.locale_loader import get_locale_pack
from .intent_mapper import MODE_FACE, MODE_GROUND


# Canonical sensor event codes observed from loona-hald
EV_PICK_UP = 10002
EV_FALL = 10003
EV_TOUCH = 10004
EV_BREAK_RIGHT_EAR = 10005
EV_LINE_CHARGE = 10010
EV_BASE_CHARGE = 10011
EV_LOW_BATTERY_20 = 10014
EV_PUSH_BODY = 10017
EV_STOP_TOUCH = 11004
EV_BREAK_LEFT_EAR = 11005
EV_PAT_HEAD = 12004
EV_STOP_PAT_HEAD = 13004
EV_MINI_OBSTACLE = 20000
EV_SUDDEN_OBSTACLE = 20001
EV_EDGE_CLIFF = 20008
EV_STUCK = 20012
EV_GIVE_FIVE = 31010
EV_FACE_RECOGNIZED = 30005
EV_GESTURE_CODES = {30010, 30011, 30013, 30014, 30015, 30016, 30019, 30031, 30032, 30035, 30143}
EV_FACE_KNOWN_CODES = {30005, 32005, 33005, 34005, 35005, 36005}
EV_FACE_ANY_CODES = {30000, 30001, 30002, 30003, 30004, 30005, 31001, 31005, 32001, 32005, 33005, 34005, 35005, 36005}
# Somebody is doing something with her. Merely seeing a face, or a wall, is not company
EV_CONTACT_CODES = {
    EV_PICK_UP,
    EV_TOUCH,
    EV_PAT_HEAD,
    EV_PUSH_BODY,
    EV_BREAK_LEFT_EAR,
    EV_BREAK_RIGHT_EAR,
    EV_GIVE_FIVE,
} | EV_GESTURE_CODES
EV_SAFETY_COOLDOWN_CODES = {
    EV_PICK_UP,
    EV_FALL,
    EV_TOUCH,
    EV_PAT_HEAD,
    EV_PUSH_BODY,
    EV_BREAK_LEFT_EAR,
    EV_BREAK_RIGHT_EAR,
    EV_LINE_CHARGE,
    EV_BASE_CHARGE,
    EV_LOW_BATTERY_20,
    EV_SUDDEN_OBSTACLE,
    EV_EDGE_CLIFF,
    EV_STUCK,
}

# Semantic visual classes fed by YOLO scans to bias Layer-3 drives & action choice
_SCENE_HAZARDS = frozenset({"cable", "pet_mess", "scissors", "knife"})
_SCENE_PETS = frozenset({"cat", "dog"})
_SCENE_PLAY_OBJECTS = frozenset({"toy", "ball", "sports ball", "shoe", "sock", "box", "frisbee", "teddy bear"})
_SCENE_COZY = frozenset({"couch", "bed", "pillow"})

# Only ambient roaming/social modes verified in material.db
AUTONOMOUS_ALLOWED_MODES = {MODE_GROUND, MODE_FACE}


@dataclass
class ProactiveConfig:
    enabled: bool = True
    tick_sec: float = 5.0
    min_interval_sec: float = 55.0
    safety_cooldown_sec: float = 15.0
    face_greet_absence_sec: float = 90.0
    pending_ttl_sec: float = 20.0
    min_battery_for_play: int = 25
    proactive_voice: bool = False
    greet_family_by_name: bool = True
    # Left alone, she sings to herself: more and more likely from the first of these to the second ...
    bored_after_sec: float = 120.0
    bored_fully_sec: float = 600.0
    # ... and at least this often once nobody has done anything with her for as long
    bored_song_sec: float = 480.0
    quiet_hours: Tuple[int, int] = (22, 8)  # no extra songs in between, only what she would have done anyway
    seed: int = 0


@dataclass
class DriveState:
    social: float = 0.35      # 0..1 (desire for human connection)
    play: float = 0.45        # 0..1 (desire to show tricks / play)
    curiosity: float = 0.40   # 0..1 (desire to look around)
    fatigue: float = 0.15     # 0..1 (tiredness, rises with activity & low battery)
    mood: float = 0.35        # -1..+1 (emotional valence)

    def clamp(self) -> None:
        self.social = max(0.0, min(1.0, self.social))
        self.play = max(0.0, min(1.0, self.play))
        self.curiosity = max(0.0, min(1.0, self.curiosity))
        self.fatigue = max(0.0, min(1.0, self.fatigue))
        self.mood = max(-1.0, min(1.0, self.mood))

    def to_dict(self) -> Dict[str, float]:
        return {
            "social": round(self.social, 3),
            "play": round(self.play, 3),
            "curiosity": round(self.curiosity, 3),
            "fatigue": round(self.fatigue, 3),
            "mood": round(self.mood, 3),
        }


@dataclass
class ProactiveDecision:
    reason: str
    intent_name: str
    event_code: int
    say_text: str = ""
    drives: Dict[str, float] = field(default_factory=dict)
    action_kind: str = "voice_event"  # "voice_event" | "roam_ground"
    person_name: str = ""


def personality_prompt(target_behavior: int, lang: str = "ro") -> str:
    """How the personality chosen in the app sounds in a conversation."""
    code = resolve_lang_code(lang, default="ro")
    key = str(int(target_behavior) % 10)
    if key not in ("0", "1", "2"):
        return ""
    pack = get_locale_pack(code)
    out = str(pack.personality.get(key) or "")
    if not out:
        en = code != "ro"
        fallback = {
            "0": ("Ai o fire calmă: vorbești blând și puțin, de obicei o singură propoziție.",
                  "Your personality is calm: you speak gently and little, usually a single sentence."),
            "1": ("Ai o fire vorbăreață: ești plină de energie, faci glume și adaugi câte o întrebare sau o remarcă haioasă.",
                  "Your personality is talkative: full of energy, you joke and add a question or a funny remark."),
            "2": ("Ai o fire afectuoasă: ești tandră, arăți că îți pasă de oameni și te bucuri mult că ești cu ei.",
                  "Your personality is affectionate: tender, you show that you care about people and love being with them."),
        }
        out = fallback[key][1 if en else 0]
    if int(target_behavior) >= 10:
        astro = str(pack.personality.get("astronaut") or "")
        if not astro:
            astro = (
                " În plus, te crezi astronaut și uneori pomenești de spațiu."
                if code == "ro"
                else " You also imagine you are an astronaut and sometimes mention space."
            )
        out += astro
    return out


class ProactiveArbitrator:
    """Thread-safe internal drive engine & safety-gated autonomous intent selector."""

    # Strictly safe in-place expressive tricks (NO blind forward drive / Jump off tables!)
    PLAYFUL_ACTIONS = [
        ("ActCute", 47019),    # Verified VC_CUTE in material.db
        ("Show", 45001),
        ("TurnAround", 40023),
        ("RightHand", 40029),  # Verified VC_LIFT_RIGHT_LEG in material.db
        ("Cat", 43001),
        ("Dog", 43002),
    ]
    # Rich, safe in-place tricks directly supported on Mode 2 state 211 (F_stare_at_1)
    FACE_PLAYFUL_ACTIONS = [
        ("ActCute", 47019),    # VC_CUTE (2607)
        ("Show", 45001),       # VC_PLAY_SHOW (30+ songs, beatbox, animals, magic!)
        ("Cat", 43001),        # VC_CAT (25001/25002)
        ("Dog", 43002),        # VC_DOG (25003/25004)
        ("RightHand", 40029),  # VC_LIFT_RIGHT_LEG (22070)
        ("TurnAround", 40023), # VC_CIRCLE (22010)
        ("Kiss", 47018),       # VC_KISS (2606)
        ("Bee", 47021),        # VC_BEE (2608)
    ]
    # The affectionate one has no animations of her own in the factory files; this is what makes her different
    TENDER_ACTIONS = [("ActCute", 47019), ("Welcome", 47014)]
    TENDER_FACE_ACTIONS = [("ActCute", 47019), ("Kiss", 47018)]
    # Our own songs, silly scenes and invitations to play. Not the ones that drive about: nobody may be watching the table
    OWN_SONGS = [(a["intent"], a["event_code"]) for a in extra_acts.ACTS if a["group"] == "song"]
    FACTORY_SONG = ("Sing", extra_acts.SING)
    SONG_NAMES = {n for n, _ in OWN_SONGS} | {"Sing"}
    OWN_SCENES = [
        (a["intent"], a["event_code"])
        for a in extra_acts.ACTS
        if a["group"] == "scene" and a["intent"] not in ("RaceCar", "Train", "FireTruck", "Boo", "Snore")
    ]
    OWN_FACE = [(n, extra_acts.EVENTS[n]) for n in ("Boo", "RockPaperScissors", "StaringContest") if n in extra_acts.EVENTS]
    OWN_LULLABIES = [(n, extra_acts.EVENTS[n]) for n in ("SongTwinkle", "SongFrereJacques") if n in extra_acts.EVENTS]
    # How long each personality waits between two ideas, relative to min_interval_sec, and how fast she gets playful
    PACE = {0: (2.0, 0.6), 1: (1.0, 1.0), 2: (1.2, 1.0)}
    CURIOUS_ACTIONS = [
        ("TurnLeft", 40016),
        ("TurnRight", 40017),
        ("TurnBack", 40018),
    ]
    AFFECTION_ACTIONS = [
        ("ActCute", 47019),
        ("Welcome", 47014),
    ]

    def __init__(
        self,
        cfg: Optional[ProactiveConfig] = None,
        *,
        family_dir: Optional[FamilyDirectory] = None,
        reply_lang_fn: Optional[Callable[[], str]] = None,
    ):
        self.cfg = cfg or ProactiveConfig()
        self._family_dir = family_dir
        self._reply_lang_fn = reply_lang_fn
        self._lock = threading.Lock()
        self._rng = random.Random(self.cfg.seed if self.cfg.seed else None)
        self._drives = DriveState()
        self._personality = 1
        now = time.monotonic()
        self._last_tick_mono = now
        self._last_action_mono = now - self.cfg.min_interval_sec * 0.5
        self._last_safety_mono = 0.0
        self._last_mini_obstacle_mono = 0.0
        self._last_stuck_penalty_mono = 0.0
        self._last_scene_boost_mono = 0.0
        self._scene_bias = ""
        self._scene_bias_label = ""
        self._scene_bias_mono = 0.0
        self._scene_bias_ttl = 60.0
        self._last_face_seen_mono = 0.0
        self._last_seen_by_person: Dict[str, float] = {}
        self._last_voice_mono = 0.0
        self._last_contact_mono = now
        self._last_song_mono = now
        self._touch_start_mono = 0.0
        self._pending_affection_ts = 0.0
        self._pending_face_greet_ts = 0.0
        self._pending_face_greet_members: List[Dict[str, Any]] = []
        self._unanswered_face_tricks = 0
        self._last_intent_name = ""
        self._recent_own: Deque[str] = deque(maxlen=20)
        self._executed_count = 0
        self._suppressed_count = 0
        self._last_suppress_reason = ""
        self._last_decision: Optional[Dict[str, Any]] = None

    def _pick_varied(self, pool: list) -> tuple:
        if len(pool) <= 1:
            return pool[0]
        filtered = [item for item in pool if item[0] != self._last_intent_name]
        return self._rng.choice(filtered if filtered else pool)

    def _boredom(self, now: float) -> float:
        """0 with company, 1 after ten minutes in which nobody spoke to her, touched her or showed her anything."""
        start, end = self.cfg.quiet_hours
        hour = time.localtime().tm_hour
        if (start <= hour or hour < end) if start > end else (start <= hour < end):
            return 0.0
        alone = now - self._last_contact_mono - self.cfg.bored_after_sec
        return max(0.0, min(1.0, alone / max(1.0, self.cfg.bored_fully_sec - self.cfg.bored_after_sec)))

    def _pick_song(self, *, tender: bool) -> tuple:
        own = [item for item in (self.OWN_LULLABIES if tender else self.OWN_SONGS) if item[0] not in self._recent_own]
        if not own or self._rng.random() < 0.15:
            return self.FACTORY_SONG
        picked = self._rng.choice(own)
        self._recent_own.append(picked[0])
        return picked

    def _pick_playful(self, factory: list, *, tender: bool, face: bool, boredom: float = 0.0) -> tuple:
        """Half of the time something from the factory, half of the time something of our own, none of it twice in a row.

        The longer she has been alone, the more often it is a song."""
        if self._rng.random() < 0.12 * boredom:
            return self._pick_song(tender=tender)
        if tender:
            own = self.OWN_LULLABIES
        else:  # first the kind, or the longer list would always win
            own = self._rng.choice([self.OWN_SONGS, self.OWN_SCENES] + ([self.OWN_FACE] if face else []))
        own = [item for item in own if item[0] not in self._recent_own]
        if not own or self._rng.random() >= (0.25 if tender else 0.5):
            return self._pick_varied(factory)
        picked = self._rng.choice(own)
        self._recent_own.append(picked[0])
        return picked

    def set_enabled(self, enabled: bool) -> None:
        with self._lock:
            self.cfg.enabled = bool(enabled)

    def set_personality(self, behavior: int) -> None:
        """0 calm (fewer ideas), 1 talkative, 2 affectionate (more cuddles, quicker to greet)."""
        with self._lock:
            self._personality = behavior if behavior in self.PACE else 1

    def set_greet_family_by_name(self, enabled: bool) -> None:
        with self._lock:
            self.cfg.greet_family_by_name = bool(enabled)

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": self.cfg.enabled,
                "greet_family_by_name": self.cfg.greet_family_by_name,
                "min_interval_sec": self.cfg.min_interval_sec,
                "personality": self._personality,
                "drives": self._drives.to_dict(),
                "alone_sec": round(time.monotonic() - self._last_contact_mono),
                "scene_bias": self._active_scene_bias_locked(time.monotonic())[0],
                "scene_bias_label": self._active_scene_bias_locked(time.monotonic())[1],
                "executed_count": self._executed_count,
                "suppressed_count": self._suppressed_count,
                "last_suppress_reason": self._last_suppress_reason,
                "last_decision": dict(self._last_decision) if self._last_decision else None,
            }

    def _active_scene_bias_locked(self, now: float) -> Tuple[str, str]:
        if self._scene_bias and (now - self._scene_bias_mono) <= self._scene_bias_ttl:
            return self._scene_bias, self._scene_bias_label
        return "", ""

    def observe_scene(self, detections: list, *, now_mono: Optional[float] = None) -> None:
        """Feed quality-filtered YOLO detections into Layer-3 drives & action bias (debounced)."""
        if not detections:
            return
        now = time.monotonic() if now_mono is None else float(now_mono)
        # Filter out low-confidence or tiny/full-frame glitches so raw detections never poison proactive drives
        filtered: list = []
        for d in detections:
            if not isinstance(d, dict):
                continue
            lbl = str(d.get("label") or "").strip().lower()
            if not lbl or lbl in ("person", "rug"):
                continue
            conf = float(d.get("conf", 0.0) or 0.0)
            min_c = 0.55 if lbl in _SCENE_HAZARDS else 0.45
            if conf < min_c:
                continue
            if "area" in d and d["area"] is not None:
                area = float(d["area"])
                if area < 0.015 or area > 0.85:
                    continue
            filtered.append(lbl)
        if not filtered:
            return

        bias = ""
        bias_label = ""
        ttl = 55.0
        for lbl in filtered:
            if lbl in _SCENE_HAZARDS:
                bias, bias_label, ttl = "hazard", lbl, 35.0
                break
        if not bias:
            for lbl in filtered:
                if lbl in _SCENE_PETS:
                    bias, bias_label, ttl = "pet", lbl, 65.0
                    break
        if not bias:
            for lbl in filtered:
                if lbl in _SCENE_PLAY_OBJECTS:
                    bias, bias_label, ttl = "play_object", lbl, 60.0
                    break
        if not bias:
            for lbl in filtered:
                if lbl in _SCENE_COZY:
                    bias, bias_label, ttl = "cozy", lbl, 45.0
                    break

        with self._lock:
            if bias:
                cur_bias, _ = self._active_scene_bias_locked(now)
                # Never overwrite a fresh hazard/pet/play bias with passive furniture
                if not (bias == "cozy" and cur_bias in ("hazard", "pet", "play_object")):
                    self._scene_bias = bias
                    self._scene_bias_label = bias_label
                    self._scene_bias_mono = now
                    self._scene_bias_ttl = ttl
            # Debounce drive nudges (>= 8s) so frequent 4-5s scans don't saturate drives
            if (now - self._last_scene_boost_mono) < 8.0:
                return
            self._last_scene_boost_mono = now
            if bias == "hazard":
                self._drives.play -= 0.06
                self._drives.curiosity += 0.04
            elif bias == "pet":
                self._drives.play += 0.10
                self._drives.curiosity += 0.08
                self._drives.mood += 0.06
            elif bias == "play_object":
                self._drives.play += 0.09
                self._drives.curiosity += 0.10
                self._drives.mood += 0.04
            elif bias == "cozy":
                self._drives.mood += 0.02
            self._drives.clamp()

    def on_voice_interaction(self) -> None:
        """Called whenever a voice command or GPT turn runs."""
        now = time.monotonic()
        with self._lock:
            self._last_voice_mono = self._last_contact_mono = now
            self._last_action_mono = now
            self._pending_affection_ts = 0.0
            self._pending_face_greet_ts = 0.0
            self._pending_face_greet_member = None
            self._unanswered_face_tricks = 0
            self._drives.social = max(0.0, self._drives.social - 0.35)
            self._drives.mood = min(1.0, self._drives.mood + 0.15)
            self._drives.clamp()

    # Idle roaming / waiting states safe to inspect objects (never cut off petting/greetings/self-play)
    IDLE_GROUND_STATES = {0, 111, 112, 113, 114, 115, 116, 117, 118, 119, 1110, 131, 132, 133}
    # Small-obstacle states (171..179, 1710..1790): safe ONLY for event-driven floor object inspection
    MINI_OBSTACLE_STATES = {
        171, 172, 173, 174, 175, 176, 177, 178, 179,
        1710, 1720, 1730, 1740, 1750, 1760, 1770, 1780, 1790,
    }
    IDLE_FACE_STATES = {0, 211}

    def is_safe_for_object_curiosity(
        self,
        *,
        mode_id: int,
        state_id: int = 0,
        battery_pct: int,
        charge_type: int,
        busy: bool,
        tts_playing: bool,
        capturing: bool,
        posture: int = 0,
        face_idle_sec: float = 22.0,
        min_battery_pct: int = 22,
        obstacle_inspect: bool = False,
        force: bool = False,
    ) -> tuple:
        """Check whether safety/reflex gates allow an autonomous floor/household object interaction."""
        now = time.monotonic()
        with self._lock:
            if busy:
                return False, "session_busy"
            if tts_playing:
                return False, "tts_playing"
            if capturing:
                return False, "mic_capturing"
            if charge_type > 0:
                return False, "charging"
            if posture != 0:
                return False, f"posture_{posture}"
            if mode_id not in AUTONOMOUS_ALLOWED_MODES:
                return False, f"mode_{mode_id}"
            if battery_pct <= min_battery_pct:
                return False, f"low_battery_{battery_pct}"
            if not force:
                allowed_ground = (
                    (self.IDLE_GROUND_STATES | self.MINI_OBSTACLE_STATES)
                    if obstacle_inspect
                    else self.IDLE_GROUND_STATES
                )
                if mode_id == MODE_GROUND and state_id not in allowed_ground:
                    return False, f"ground_busy_state_{state_id}"
                if mode_id == MODE_FACE and state_id not in self.IDLE_FACE_STATES:
                    return False, f"face_busy_state_{state_id}"
                if (now - self._last_safety_mono) < self.cfg.safety_cooldown_sec:
                    return False, "safety_cooldown"
                if (now - self._last_voice_mono) < self.cfg.safety_cooldown_sec:
                    return False, "voice_cooldown"
                # In MODE_FACE, wait until the human has been idle for a bit so we don't interrupt active staring/chat
                if mode_id == MODE_FACE:
                    recent_human = max(self._last_voice_mono, self._last_safety_mono)
                    if recent_human > 0 and (now - recent_human) < face_idle_sec:
                        return False, "face_recent_interaction"
            return True, ""

    def note_object_interaction(self) -> None:
        """Record that Loona just had a funny interaction with a household object."""
        now = time.monotonic()
        with self._lock:
            self._last_action_mono = self._last_contact_mono = now
            self._scene_bias = ""
            self._scene_bias_label = ""
            self._drives.curiosity = max(0.0, self._drives.curiosity - 0.30)
            self._drives.play = max(0.0, self._drives.play - 0.20)
            self._drives.mood = min(1.0, self._drives.mood + 0.08)
            self._drives.clamp()

    def on_hald_event(self, ev: Dict[str, Any]) -> None:
        """Ingest a live ``loona-hald`` broadcast event to update drives & safety timers."""
        name = str(ev.get("event", ""))
        now = time.monotonic()
        with self._lock:
            if name in ("mode_changed", "play_rsp"):
                old_mode = int(ev.get("old_mode", 0) or 0)
                new_mode = int(ev.get("new_mode", ev.get("mode_id", 0)) or 0)
                if old_mode in (16000, 17000, 18000) or new_mode in (16000, 17000, 18000):
                    # Sleep / charging is not awake alone-time; avoid singing 1s after waking up
                    self._last_contact_mono = now
                if new_mode in (4, 200):
                    self._last_voice_mono = self._last_contact_mono = now
                elif new_mode == MODE_GROUND:
                    self._unanswered_face_tricks = 0
                elif new_mode in (16000, 17000, 18000):
                    self._pending_affection_ts = 0.0
                    self._pending_face_greet_ts = 0.0
                    self._pending_face_greet_member = None
                    self._unanswered_face_tricks = 0
            elif name == "kws_wakeup":
                # Ignore rejected ambient-noise wakeups (passed=False) so background speech
                # does not perpetually suppress proactive behavior.
                if ev.get("passed", True):
                    self._last_voice_mono = self._last_contact_mono = now
                    self._last_safety_mono = now
                    self._unanswered_face_tricks = 0
            elif name == "sensor_event":
                code = int(ev.get("code", 0) or 0)
                handled = ev.get("handled")
                ev_mode = int(ev.get("mode_id", 0) or 0)
                # Phantom STUCK (20012) artifact from objdet while stationary in MODE_FACE
                # (or any unhandled 20012) must NEVER poison safety_cooldown, mood, or fatigue!
                if code == EV_STUCK and (handled is False or ev_mode == MODE_FACE):
                    return
                if code == EV_MINI_OBSTACLE and handled is not False:
                    # Small floor obstacle (shoe/toy/sock/cable): do NOT poison object-curiosity safety cooldown!
                    # Record a brief window for generic proactive tricks and nudge curiosity upward.
                    self._last_mini_obstacle_mono = now
                    self._drives.curiosity += 0.08
                elif code in EV_SAFETY_COOLDOWN_CODES:
                    if not (handled is False and code in (EV_SUDDEN_OBSTACLE, EV_STUCK)):
                        self._last_safety_mono = now
                if code in EV_CONTACT_CODES:
                    self._last_contact_mono = now
                if code == EV_TOUCH:
                    self._touch_start_mono = now
                    self._unanswered_face_tricks = 0
                    self._drives.mood += 0.18
                    self._drives.social -= 0.20
                elif code == EV_STOP_TOUCH:
                    if self._touch_start_mono > 0 and (now - self._touch_start_mono) >= 2.0:
                        self._pending_affection_ts = now
                    self._touch_start_mono = 0.0
                elif code == EV_PAT_HEAD:
                    self._unanswered_face_tricks = 0
                    self._drives.mood += 0.10
                    self._drives.play += 0.08
                elif code == EV_GIVE_FIVE:
                    self._unanswered_face_tricks = 0
                    self._drives.mood += 0.20
                    self._drives.play -= 0.25
                elif code in EV_GESTURE_CODES:
                    self._unanswered_face_tricks = 0
                    self._last_action_mono = now
                    self._drives.mood += 0.12
                    self._drives.play -= 0.15
                elif code == EV_STUCK:
                    # Debounce genuine driving STUCK mood/fatigue penalty (max once per 30s)
                    if (now - self._last_stuck_penalty_mono) >= 30.0:
                        self._last_stuck_penalty_mono = now
                        self._drives.mood -= 0.08
                        self._drives.fatigue += 0.03
                        self._pending_affection_ts = 0.0
                elif code in (EV_PICK_UP, EV_FALL, EV_EDGE_CLIFF, EV_BREAK_LEFT_EAR, EV_BREAK_RIGHT_EAR):
                    self._drives.mood -= 0.12
                    self._drives.fatigue += 0.05
                    self._pending_affection_ts = 0.0
                elif code in EV_FACE_ANY_CODES:
                    overall_absence = (now - self._last_face_seen_mono) if self._last_face_seen_mono > 0 else 9999.0
                    self._drives.mood += 0.08
                    if code in EV_FACE_KNOWN_CODES:
                        self._last_face_seen_mono = now
                        member: Optional[Dict[str, Any]] = None
                        if self._family_dir is not None:
                            uid = decode_uid_from_param_hex(str(ev.get("param_hex") or "")) if code == EV_FACE_RECOGNIZED else None
                            member = self._family_dir.record_seen(
                                uid=uid,
                                role_code=(None if code == EV_FACE_RECOGNIZED else code),
                                now_mono=now,
                            )
                        # Ignore unrecognized/stranger (-1) 30005 frames without a valid family match
                        if code == EV_FACE_RECOGNIZED and member is None:
                            self._drives.clamp()
                            return
                        has_uid = member is not None and int(member.get("uid", -1)) >= 0
                        pkey = f"uid:{member['uid']}" if has_uid else f"role:{code}"
                        person_absence = (
                            (now - self._last_seen_by_person[pkey])
                            if pkey in self._last_seen_by_person
                            else (9999.0 if has_uid else overall_absence)
                        )
                        self._last_seen_by_person[pkey] = now
                        is_named = bool(member and str(member.get("name") or "").strip())
                        # Named family members reappearing after absence are never starved when 10-20 Hz
                        # body/face detections or greeting another family member reduced social earlier!
                        min_social = 0.0 if is_named else (0.10 if self._personality == 2 else 0.35)
                        if person_absence >= self.cfg.face_greet_absence_sec and self._drives.social >= min_social:
                            self._pending_face_greet_ts = now
                            entry = dict(member) if member else {"uid": -1, "name": "", "role_index": -1}
                            entry["_pkey"] = pkey
                            if not any(m.get("_pkey") == pkey for m in self._pending_face_greet_members):
                                self._pending_face_greet_members.append(entry)
                    else:
                        self._last_face_seen_mono = now
                self._drives.clamp()

    def evaluate(
        self,
        *,
        mode_id: int,
        battery_pct: int,
        charge_type: int,
        busy: bool,
        tts_playing: bool,
        capturing: bool,
        posture: int = 0,
        force: bool = False,
    ) -> Optional[ProactiveDecision]:
        """Advance internal drives and optionally propose a single safe autonomous intent."""
        now = time.monotonic()
        with self._lock:
            dt = max(0.0, min(60.0, now - self._last_tick_mono))
            self._last_tick_mono = now

            # Smooth drive evolution per minute (only grow boredom/play when idle in GROUND/FACE!)
            dt_min = dt / 60.0
            if charge_type > 0 or mode_id in (16000, 18000):
                self._drives.fatigue -= 0.15 * dt_min
            elif mode_id in AUTONOMOUS_ALLOWED_MODES and not busy:
                self._drives.social += 0.12 * dt_min
                self._drives.play += 0.16 * dt_min * self.PACE[self._personality][1]
                self._drives.curiosity += 0.18 * dt_min
                # Drift fatigue gently toward a battery-proportional baseline so brief spikes
                # recover naturally instead of permanently pinning fatigue at 1.0 off-charger.
                target_fatigue = 0.78 if battery_pct <= 25 else max(0.10, (100.0 - float(battery_pct)) / 150.0)
                self._drives.fatigue += (target_fatigue - self._drives.fatigue) * min(1.0, 0.18 * dt_min)
            else:
                # Active voice/GPT/games/dance satisfy play & social drives
                self._drives.play -= 0.10 * dt_min
                self._drives.social -= 0.08 * dt_min
            self._drives.mood += (0.25 - self._drives.mood) * min(1.0, 0.08 * dt_min)
            self._drives.clamp()

            # Expire stale pending triggers past TTL so they never fire 30 min later in an empty room
            ttl = max(5.0, float(self.cfg.pending_ttl_sec))
            if self._pending_face_greet_ts > 0 and (now - self._pending_face_greet_ts) > ttl:
                self._pending_face_greet_ts = 0.0
                self._pending_face_greet_members.clear()
            if self._pending_affection_ts > 0 and (now - self._pending_affection_ts) > ttl:
                self._pending_affection_ts = 0.0

            if not self.cfg.enabled and not force:
                return None

            # Hard safety & reflex priority gate (NEVER bypassed even when force=True!)
            block_reason = ""
            if busy:
                block_reason = "session_busy"
            elif tts_playing:
                block_reason = "tts_playing"
            elif capturing:
                block_reason = "mic_capturing"
            elif charge_type > 0:
                block_reason = "charging"
            elif posture != 0:
                block_reason = f"posture_{posture}"
            elif mode_id not in AUTONOMOUS_ALLOWED_MODES:
                block_reason = f"mode_{mode_id}"
            elif battery_pct <= 18:
                block_reason = f"low_battery_{battery_pct}"

            if block_reason:
                self._last_suppress_reason = block_reason
                self._suppressed_count += 1
                return None

            if not force:
                if (now - self._last_safety_mono) < self.cfg.safety_cooldown_sec:
                    self._last_suppress_reason = "safety_cooldown"
                    self._suppressed_count += 1
                    return None
                if self._last_mini_obstacle_mono > 0 and (now - self._last_mini_obstacle_mono) < 3.0:
                    self._last_suppress_reason = "mini_obstacle_settle"
                    self._suppressed_count += 1
                    return None
                if (now - self._last_voice_mono) < self.cfg.safety_cooldown_sec:
                    self._last_suppress_reason = "voice_cooldown"
                    self._suppressed_count += 1
                    return None
                req_gap = self.cfg.min_interval_sec * self.PACE[self._personality][0]
                if self._pending_face_greet_ts > 0:
                    # Do not let a 55-80s general boredom interval outlive pending_ttl_sec (20s) or
                    # starve a 2nd/3rd family member arriving right after the 1st!
                    req_gap = min(req_gap, 4.0)
                if (now - self._last_action_mono) < req_gap:
                    return None

            decision: Optional[ProactiveDecision] = None
            tender = self._personality == 2 and self._rng.random() < 0.5
            boredom = self._boredom(now)
            alone_or_silent = min(now - self._last_contact_mono, now - self._last_song_mono)
            scene_bias, scene_label = self._active_scene_bias_locked(now)

            # 1. Warm greeting when recognized family face(s) reappear after absence
            if self._pending_face_greet_ts > 0:
                self._pending_face_greet_ts = 0.0
                members = list(self._pending_face_greet_members)
                self._pending_face_greet_members.clear()
                lang = "ro"
                if self._reply_lang_fn is not None:
                    try:
                        lang = str(self._reply_lang_fn() or "ro")
                    except Exception:
                        lang = "ro"
                names = []
                for m in members:
                    dn = FamilyDirectory.display_name(m, lang=lang)
                    if dn and dn not in names:
                        names.append(dn)
                person_name = ", ".join(names)
                has_explicit_name = any(bool(str(m.get("name") or "").strip()) for m in members)
                if (has_explicit_name and self.cfg.greet_family_by_name) or self.cfg.proactive_voice:
                    say = FamilyDirectory.greeting_text_many(members, lang=lang)
                else:
                    say = ""
                decision = ProactiveDecision(
                    reason="greet_known_face",
                    intent_name="Welcome",
                    event_code=47014,
                    say_text=say,
                    drives=self._drives.to_dict(),
                    person_name=person_name,
                )
                self._drives.social = max(0.0, self._drives.social - 0.35)

            # 2. Affection bloom right after prolonged head petting
            elif self._pending_affection_ts > 0:
                self._pending_affection_ts = 0.0
                nm, code = self._rng.choice(self.AFFECTION_ACTIONS)
                decision = ProactiveDecision(
                    reason="affection_bloom",
                    intent_name=nm,
                    event_code=code,
                    drives=self._drives.to_dict(),
                )
                self._drives.mood = min(1.0, self._drives.mood + 0.15)

            # 2b. Visual hazard bias (cable / pet_mess): turn away gently instead of spinning in place
            elif scene_bias == "hazard" and mode_id == MODE_GROUND and not force:
                nm, code = self._pick_varied(self.CURIOUS_ACTIONS)
                decision = ProactiveDecision(
                    reason=f"scene_hazard_avoid:{scene_label}",
                    intent_name=nm,
                    event_code=code,
                    drives=self._drives.to_dict(),
                )
                self._scene_bias = ""
                self._drives.curiosity = max(0.0, self._drives.curiosity - 0.25)

            # 3. Nobody has done anything with her for minutes and she has not sung either: a song, to pass the time
            elif (
                boredom > 0
                and alone_or_silent >= self.cfg.bored_song_sec * self.PACE[self._personality][0]
                and battery_pct >= self.cfg.min_battery_for_play
                and not (mode_id == MODE_FACE and self._unanswered_face_tricks >= 2)  # then she goes exploring first
            ):
                nm, code = self._pick_song(tender=tender)
                decision = ProactiveDecision(
                    reason="bored_song",
                    intent_name=nm,
                    event_code=code,
                    drives=self._drives.to_dict(),
                )
                if mode_id == MODE_FACE:
                    self._unanswered_face_tricks += 1
                self._drives.play = max(0.0, self._drives.play - 0.30)

            # 3a. Playful expressive in-place impulse when energized in GROUND mode (boosted when floor toys/pets seen)
            elif (
                force
                or (
                    self._drives.play >= (0.62 if scene_bias in ("play_object", "pet") else 0.72)
                    and self._drives.fatigue < 0.75
                )
            ) and (mode_id == MODE_GROUND and battery_pct >= self.cfg.min_battery_for_play):
                if scene_bias == "pet":
                    pet_pool = [("Cat", 43001), ("ActCute", 47019)] if scene_label == "cat" else [("Dog", 43002), ("ActCute", 47019)]
                    nm, code = self._pick_varied(pet_pool)
                    why = f"scene_pet_play:{scene_label}"
                    self._scene_bias = ""
                else:
                    nm, code = self._pick_playful(self.TENDER_ACTIONS if tender else self.PLAYFUL_ACTIONS, tender=tender, face=False, boredom=boredom)
                    why = f"scene_play:{scene_label}" if scene_bias == "play_object" else "playful_impulse"
                    if scene_bias == "play_object":
                        self._scene_bias = ""
                decision = ProactiveDecision(
                    reason=why,
                    intent_name=nm,
                    event_code=code,
                    drives=self._drives.to_dict(),
                )
                self._drives.play = max(0.0, self._drives.play - 0.50)
                self._drives.fatigue = min(1.0, self._drives.fatigue + 0.06)

            # 3b. Break boring F_stare_at_1 loops in FACE mode: perform 1-2 varied playful tricks
            #     for the human in front of Loona, then wander off to explore in GROUND if ignored
            #     (or sooner when YOLO spotted a toy/shoe/pet on the floor!).
            elif mode_id == MODE_FACE and (
                force
                or self._drives.curiosity >= (0.58 if scene_bias in ("play_object", "pet") else 0.72)
                or (self._drives.play >= 0.65 and self._drives.fatigue < 0.78)
            ):
                roam_after = 1 if scene_bias in ("play_object", "pet") else 2
                if self._unanswered_face_tricks >= roam_after or battery_pct < self.cfg.min_battery_for_play:
                    decision = ProactiveDecision(
                        reason=f"scene_explore:{scene_label}" if scene_bias in ("play_object", "pet") else "face_bored_roam",
                        intent_name="RoamExplore",
                        event_code=0,
                        drives=self._drives.to_dict(),
                        action_kind="roam_ground",
                    )
                    self._unanswered_face_tricks = 0
                    self._scene_bias = ""
                    self._drives.curiosity = max(0.0, self._drives.curiosity - 0.45)
                    self._drives.play = max(0.0, self._drives.play - 0.25)
                else:
                    nm, code = self._pick_playful(
                        self.TENDER_FACE_ACTIONS if tender else self.FACE_PLAYFUL_ACTIONS, tender=tender, face=True, boredom=boredom
                    )
                    decision = ProactiveDecision(
                        reason="face_playful_impulse",
                        intent_name=nm,
                        event_code=code,
                        drives=self._drives.to_dict(),
                    )
                    self._unanswered_face_tricks += 1
                    self._drives.play = max(0.0, self._drives.play - 0.45)
                    self._drives.curiosity = max(0.0, self._drives.curiosity - 0.25)
                    self._drives.fatigue = min(1.0, self._drives.fatigue + 0.05)

            # 4. Curious look-around nudge when idle in GROUND mode
            elif (force or self._drives.curiosity >= 0.78) and mode_id == MODE_GROUND:
                nm, code = self._pick_varied(self.CURIOUS_ACTIONS)
                decision = ProactiveDecision(
                    reason="curious_explore",
                    intent_name=nm,
                    event_code=code,
                    drives=self._drives.to_dict(),
                )
                self._drives.curiosity = max(0.0, self._drives.curiosity - 0.55)

            if decision is not None:
                self._drives.clamp()
                self._last_action_mono = now
                self._last_intent_name = decision.intent_name
                if decision.intent_name in self.SONG_NAMES:
                    self._last_song_mono = now
                self._executed_count += 1
                self._last_suppress_reason = ""
                self._last_decision = {
                    "ts": round(time.time(), 2),
                    "reason": decision.reason,
                    "intent_name": decision.intent_name,
                    "event_code": decision.event_code,
                    "action_kind": decision.action_kind,
                    "drives": decision.drives,
                }
            return decision
