"""Romanian & English Spatial Chat & Command Engine + LLM Context Hook.

Understands natural user requests about rooms, location, navigation, patrol, tagging, and
learning mode, with full diacritic normalization and fuzzy room/landmark matching.

Used by the voice and web chat through ``try_handle_utterance()`` and ``get_llm_context()``.
"""
from __future__ import annotations

import math
import re
import unicodedata
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

if TYPE_CHECKING:
    from .manager import SpatialManager


def normalize_text(text: str) -> str:
    """Lowercase, strip Romanian diacritics, collapse punctuation to single spaces."""
    s = unicodedata.normalize("NFKD", (text or "").strip().lower())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


# Common Romanian inflected room aliases -> canonical stem tokens
_ROOM_ALIASES: Dict[str, List[str]] = {
    "sufragerie": ["sufragerie", "sufrageria", "living", "living room", "camera de zi", "salon"],
    "bucatarie": ["bucatarie", "bucataria", "kitchen"],
    "dormitor": ["dormitor", "dormitorul", "bedroom"],
    "hol": ["hol", "holul", "coridor", "coridorul", "intrare", "hall", "hallway"],
    "birou": ["birou", "biroul", "office", "study"],
    "baie": ["baie", "baia", "bathroom", "toaleta"],
    "balcon": ["balcon", "balconul", "balcony"],
}
_DOCK_WORDS = ("statie", "statia", "incarcat", "incarcare", "dock", "baza", "charger", "charging")
# Words that make "aici e X" / "this is X" the name of a room rather than small talk ("aici e frig")
_PLACE_WORDS = {
    "camera", "camara", "room", "garaj", "garajul", "garage", "debara", "debaraua", "terasa", "terrace", "mansarda",
    "attic", "pivnita", "beci", "basement", "dressing", "dressingul", "closet", "spalatorie", "laundry", "vestibul",
    "pantry", "nursery", "atelier", "atelierul", "workshop", "bucatarioara", "sala", "gym", "biblioteca", "library",
}
_FILLER = {
    "in", "la", "spre", "catre", "pana", "to", "the", "please", "te", "rog", "acum", "now", "si", "apoi", "and", "then", "loona",
}


# YOLO class -> how people call it, and its name in the answers: "spre canapea", "canapeaua e", "the sofa"
_FURNITURE: Dict[str, Tuple[str, str, str, str]] = {
    "couch": (r"canape\w*|sofa\w*|couch", "canapea", "canapeaua", "the sofa"),
    "bed": (r"pat|patul|patului|the bed", "pat", "patul", "the bed"),  # "go to bed" is about sleeping
    "refrigerator": (r"frigider\w*|fridge|refrigerator", "frigider", "frigiderul", "the fridge"),
    "tv": (r"televizor\w*|tv|television", "televizor", "televizorul", "the TV"),
    "toilet": (r"toalet\w*|wc|toilet", "toaletă", "toaleta", "the toilet"),
    "dining table": (r"masa|mesei|dining table|table", "masă", "masa", "the table"),
    "oven": (r"cuptor\w*|aragaz\w*|oven|stove", "cuptor", "cuptorul", "the oven"),
    "sink": (r"chiuvet\w*|sink", "chiuvetă", "chiuveta", "the sink"),
    "potted plant": (r"planta|plantei|floare|floarea|ghiveci\w*|plant|potted plant", "plantă", "planta", "the plant"),
}


def furniture_asked(norm_text: str) -> Optional[Tuple[str, str]]:
    """("go", class) for "du-te la canapea", ("where", class) for "unde e patul", None for anything else."""
    go = re.search(r"\b(du te|mergi|vino|navigheaza|go|come|navigate|drive|head)\b", norm_text)
    for label, (words, *_names) in _FURNITURE.items():
        if go and re.search(rf"\b(?:la|in|spre|catre|langa|to|near|by|at) (?:the )?(?:{words})\b", norm_text[go.end():]):
            return "go", label
        if re.fullmatch(rf"(?:loona )?(?:stii )?(?:unde (?:e|este|se afla|ai vazut)|where is|where s|where did you see) (?:the )?(?:{words})", norm_text):
            return "where", label
    return None


def display_name(name: str, lang: str) -> str:
    """Default names are stored in Romanian; show them in the reader's language. User-given names stay untouched."""
    if lang == "en":
        m = re.fullmatch(r"Camera (\d+)", name)
        if m:
            return f"Room {m.group(1)}"
        if normalize_text(name) == "statie incarcare":
            return "the charging dock"
    return name


def _room_candidates(room: Dict[str, Any]) -> List[str]:
    rname = normalize_text(str(room.get("name", "")))
    if not rname:
        return []
    out = [rname]
    m = re.fullmatch(r"camera (\d+)", rname)
    if m:
        return [rname, f"room {m.group(1)}"]
    if rname[-1].isdigit():
        return out  # "Dormitor 2" must never answer to "dormitor 1"
    if len(rname) >= 5 and rname[-1] in "aeiu":
        out.append(rname[:-1])  # bucatarie -> bucatari(a)
    for canon, aliases in _ROOM_ALIASES.items():
        if rname == canon or any(re.search(r"\b" + re.escape(a) + r"\b", rname) for a in aliases):
            out.extend(aliases)
    return out


def _find_name(cand: str, norm_text: str) -> Optional["re.Match[str]"]:
    tail = r"\b" if cand[-1].isdigit() else r"[a-z]{0,3}\b(?! \d)"
    return re.search(r"\b" + re.escape(cand) + tail, norm_text)


def _match_room_names_in_text(norm_text: str, rooms: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Find all rooms referenced in ``norm_text``, preserving order of mention."""
    exact: List[Tuple[int, int, Dict[str, Any]]] = []
    for room in rooms:
        hits = [m for m in (_find_name(c, norm_text) for c in set(_room_candidates(room)) if len(c) >= 2) if m]
        if hits:
            first = min(hits, key=lambda m: (m.start(), -len(m.group(0))))
            exact.append((first.start(), -len(first.group(0)), room))
    exact.sort(key=lambda it: (it[0], it[1]))
    out: List[Dict[str, Any]] = []
    last_pos = -1
    for pos, _neg, room in exact:
        if pos != last_pos:  # two rooms claiming the same words: the longer name wins
            out.append(room)
            last_pos = pos
    return out


def _only_names_rooms(norm_text: str, rooms: List[Dict[str, Any]]) -> bool:
    """True for a bare "bucatarie" / "kitchen please", false for a sentence that merely mentions a room."""
    rest = norm_text
    for room in rooms:
        for cand in sorted(set(_room_candidates(room)), key=len, reverse=True):
            m = _find_name(cand, rest)
            if m:
                rest = rest[: m.start()] + " " + rest[m.end():]
    return all(w in _FILLER for w in rest.split())


def _match_landmark_in_text(norm_text: str, landmarks: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    for lm in landmarks:
        lname = normalize_text(str(lm.get("name", "")))
        if lname and re.search(r"\b" + re.escape(lname) + r"\b", norm_text):
            return lm
    words = set(norm_text.split())
    for lm in landmarks:
        if lm.get("kind") == "dock" and words.intersection(_DOCK_WORDS):
            return lm
    return None


class SpatialChatEngine:
    """Interprets Romanian & English spatial commands and generates concise, helpful replies."""

    def __init__(self, manager: "SpatialManager") -> None:
        self.manager = manager

    def get_llm_context(self) -> Dict[str, Any]:
        """Structured spatial summary ready to inject into Gemini system prompts."""
        snap = self.manager.get_summary()
        cur_room = snap.get("current_room")
        return {
            "map_name": snap["map_name"],
            "mode": snap["mode"],
            "pose": snap["pose"],
            "localization_confidence": snap["localization_confidence"],
            "current_room": cur_room["name"] if cur_room else "necunoscută",
            "explored_area_m2": snap["stats"]["area_m2"],
            "rooms": [
                {"id": r["room_id"], "name": r["name"], "area_m2": r["area_m2"], "neighbors": r["neighbors"]}
                for r in snap["rooms"]
            ],
            "landmarks": [
                {"name": lm["name"], "kind": lm["kind"], "x": lm["x"], "y": lm["y"]}
                for lm in snap["landmarks"]
            ],
        }

    @staticmethod
    def _why(res: Dict[str, Any], lang: str) -> str:
        """Plain-language reason of a refused command."""
        reason = str(res.get("reason") or "")
        table = {
            "control_refused": ("nu primesc controlul roților acum", "I can't use the wheels right now"),
            "no_map": ("nu am încă o hartă", "I don't have a map yet"),
            "empty_map": ("nu am încă o hartă", "I don't have a map yet"),
            "no_path": ("nu găsesc un drum liber până acolo", "I can't find a clear way there"),
            "no_valid_rooms": ("nu cunosc camerele acelea", "I don't know those rooms"),
            "no_reachable_patrol_room": ("nu pot ajunge în niciuna dintre camere", "I can't reach any of those rooms"),
            "no_dock_landmark": ("nu știu unde e stația de încărcare", "I don't know where the charging dock is"),
        }
        ro, en = table.get(reason, ("ceva nu a mers", "something went wrong"))
        text = en if lang == "en" else ro
        detail = str(res.get("error") or "")
        return f"{text} ({detail})" if detail else text

    def handle_message(self, text: str, lang: str = "ro") -> Dict[str, Any]:
        """Parse and execute a user chat message / voice command (either language is understood).

        ``lang`` picks the language of the reply. Returns ``{"handled": bool, "intent": str, "reply": str,
        "action": dict}``; an intent ending in ``_failed`` means that nothing was started.
        """
        en = lang == "en"

        def out(intent: str, ro: str, en_text: str, action: Optional[Dict[str, Any]] = None, handled: bool = True) -> Dict[str, Any]:
            return {"handled": handled, "intent": intent, "reply": en_text if en else ro, "action": action or {}}

        def shown(name: str) -> str:
            return display_name(name, lang)

        raw = (text or "").strip()
        norm = normalize_text(raw)
        if not norm:
            return out("empty", "Spune-mi o comandă despre casă sau camere.", "Tell me something about the house or its rooms.", handled=False)

        summary = self.manager.get_summary()
        rooms = summary["rooms"]
        landmarks = summary["landmarks"]
        cur_room = summary.get("current_room")

        # 1. Stop / Pause ("opreste muzica" is somebody else's job)
        if re.search(r"\b(opreste|opreste te|stop|pauza|pause|stai pe loc|anuleaza|cancel)\b", norm) and not re.search(
            r"\b(muzica|melodia|cantecul|piesa|music|song|radio|timer|alarma|alarm)\b", norm
        ):
            self.manager.stop_all()
            return out("stop", "M-am oprit.", "I've stopped.", {"type": "stop"})

        # 2. Tag / Name current room by voice/chat ("aici este bucataria", "marcheaza camera asta ca birou")
        m_tag = re.search(
            r"(aici este|aici e|suntem in|camera asta e(?:ste)?|numeste camera(?: asta)?|marcheaza(?: camera asta)? ca"
            r"|(?:tag|name|call)(?: this room)(?: as)?|this room is(?: the)?|this is(?: the)?|we are in(?: the)?)\s+([a-z0-9\s]{2,28})$",
            norm,
        )
        if m_tag:
            lead, tail = m_tag.group(1), m_tag.group(2).strip()
            explicit = bool(re.search(r"camera|numeste|marcheaza|room", lead))
            names_a_place = bool(_PLACE_WORDS.intersection(tail.split())) or any(
                _find_name(a, tail) for aliases in _ROOM_ALIASES.values() for a in aliases
            )
            if explicit or names_a_place:
                return self._tag_room(raw, tail, cur_room, out)

        # 3. Where are you? / Position query
        if re.search(r"\b(unde esti|unde te afli|in ce camera|pozitia|pozitie|where are you|which room|what room|location)\b", norm):
            return self._where(summary, landmarks, cur_room, shown, out)

        # 4. List known rooms / map status
        if re.search(
            r"\b(ce camere|lista camere|cat ai mapat|cat ai explorat|stare harta|starea hartii|list rooms|which rooms|what rooms|map status|how much have you (?:mapped|explored))\b",
            norm,
        ):
            area = summary["stats"]["area_m2"]
            if not rooms:
                return out(
                    "map_status",
                    f"Am explorat {area:.1f} m², dar încă nu am împărțit harta pe camere.",
                    f"I've explored {area:.1f} m², but I haven't split the map into rooms yet.",
                    {"type": "map_status"},
                )
            names = ", ".join(f"{shown(r['name'])} ({r['area_m2']:.1f} m²)" for r in rooms)
            n = len(rooms)
            return out(
                "map_status",
                f"Știu {'o cameră' if n == 1 else f'{n} camere'} ({area:.1f} m² în total): {names}.",
                f"I know {n} {'room' if n == 1 else 'rooms'} ({area:.1f} m² in total): {names}.",
                {"type": "map_status", "rooms": rooms},
            )

        # 5. Start / Continue Learning Mode (including additive/partial!)
        if re.search(
            r"\b(invata casa|invata camera|incepe explorarea|continua explorarea|continua invatarea|exploreaza|extinde harta"
            r"|learning mode|start mapping|keep mapping|continue mapping|start exploring|keep exploring|continue exploring"
            r"|explore|map the (?:house|room|home)|extend the map|additive)\b",
            norm,
        ):
            wants_more = bool(re.search(r"\b(continua|extinde|additive|aditiv|camera|continue|keep|extend|room)\b", norm))
            additive = wants_more and summary["slam"]["keyframes"] > 0
            res = self.manager.start_learning(auto_explore=True, additive=additive)
            if not res.get("ok"):
                why = self._why(res, lang)
                return out("learning_failed", f"Nu pot începe explorarea: {why}.", f"I can't start exploring: {why}.", {"type": "learning_failed", "result": res})
            if additive:
                return out(
                    "learning_additive",
                    "Continui harta: păstrez camerele pe care le știu și explorez ce lipsește.",
                    "Extending the map: I'll keep the rooms I know and explore what's missing.",
                    {"type": "learning_additive", "result": res},
                )
            return out(
                "learning_start", "Încep să explorez casa și să fac harta.", "I'm starting to explore the house and draw the map.",
                {"type": "learning_start", "result": res},
            )

        # 6. Relocalize
        if re.search(r"\b(relocalizeaza|gaseste te|unde m am trezit|relocalize|find yourself|find your place)\b", norm):
            res = self.manager.relocalize()
            if not res.get("ok"):
                why = self._why(res, lang)
                return out("relocalize_failed", f"Nu pot să-mi caut locul pe hartă: {why}.", f"I can't look for my place on the map: {why}.", {"type": "relocalize_failed", "result": res})
            return out(
                "relocalize", "Mă rotesc ca să-mi găsesc locul pe hartă.", "Turning around to find my place on the map.",
                {"type": "relocalize", "result": res},
            )

        mentioned = _match_room_names_in_text(norm, rooms)

        # 7. Patrol / Multi-room tour
        if re.search(r"\b(patruleaza|patrol|fa o tura|tura prin|verifica casa|verifica camerele|tour|check the (?:house|home|rooms))\b", norm):
            ids = [r["room_id"] for r in (mentioned or rooms)]
            if not ids:
                return out(
                    "patrol_failed",
                    "Nu am camere pe hartă de patrulat. Pornește mai întâi explorarea.",
                    "There are no rooms on the map to patrol. Start exploring first.",
                )
            return self._patrol(ids, rooms, lang, shown, out)

        # 8. Furniture recognised by the camera. A pin the user has put on the map under that name comes first.
        wanted = furniture_asked(norm)
        lm = _match_landmark_in_text(norm, landmarks)
        if wanted and (lm is None or wanted[0] == "where"):
            known = self.manager.furniture(wanted[1])
            here = [f for f in known if f["room_id"] in {r["room_id"] for r in mentioned}]
            if known or not mentioned or wanted[0] == "where":
                return self._furniture(wanted, here or known, summary, lang, shown, out)

        # 9. Navigate to Room or Landmark / Charging Dock
        wants_to_go = re.search(
            r"\b(du te|mergi|mergem|vino|hai|treci|navigheaza|verifica|go|come|navigate|move|drive|head|check)\b", norm
        )
        if wants_to_go or (mentioned and _only_names_rooms(norm, rooms)):
            if len(mentioned) >= 2:
                return self._patrol([r["room_id"] for r in mentioned], rooms, lang, shown, out)
            if len(mentioned) == 1:
                target = mentioned[0]
                res = self.manager.navigate_to_room(target["room_id"])
                return self._going(res, shown(target["name"]), lang, out, "navigate_room", {"type": "navigate_room", "room_id": target["room_id"], "result": res})
            if lm is not None:
                res = self.manager.navigate_to_xy(lm["x"], lm["y"], label=lm["name"], is_dock=lm.get("kind") == "dock")
                return self._going(res, shown(lm["name"]), lang, out, "navigate_landmark", {"type": "navigate_landmark", "landmark": lm, "result": res})

        return out(
            "unknown",
            "Nu am înțeles. Poți încerca: «Unde ești?», «Du-te în bucătărie», «Patrulează casa», «Aici este biroul», «Continuă explorarea» sau «Oprește-te».",
            "I didn't get that. You can try: «Where are you?», «Go to the kitchen», «Patrol the house», «This is the office», «Keep exploring» or «Stop».",
            handled=False,
        )

    # ---- one method per longer answer ----

    def _tag_room(self, raw: str, tail: str, cur_room: Optional[Dict[str, Any]], out: Any) -> Dict[str, Any]:
        tokens = re.sub(r"[.!?]+$", "", raw).split()
        # Keep the user's own capitals and diacritics: take the words whose normalized form is the matched tail
        pretty = next((" ".join(tokens[-k:]) for k in range(1, len(tokens) + 1) if normalize_text(" ".join(tokens[-k:])) == tail), tail)
        label = pretty[0].upper() + pretty[1:]
        if cur_room is None:
            self.manager.auto_segment_rooms()
            cur_room = self.manager.get_summary().get("current_room")
        if cur_room is None:
            return out(
                "tag_room_failed",
                "Nu am explorat destul aici ca să pot numi camera. Pornește mai întâi explorarea.",
                "I haven't explored enough here to name this room. Start exploring first.",
            )
        updated = self.manager.rename_room(cur_room["room_id"], label)
        return out(
            "tag_room",
            f"Am notat: aici este «{updated['name']}» ({updated['area_m2']:.1f} m²).",
            f"Got it: this is «{updated['name']}» ({updated['area_m2']:.1f} m²).",
            {"type": "rename_room", "room_id": updated["room_id"], "name": updated["name"]},
        )

    def _where(self, summary: Dict[str, Any], landmarks: List[Dict[str, Any]], cur_room: Any, shown: Any, out: Any) -> Dict[str, Any]:
        p = summary["pose"]
        action = {"type": "report_pose", "room": cur_room, "pose": p}
        if not summary["slam"]["keyframes"]:
            return out("where_am_i", "Nu am încă o hartă, deci nu știu unde sunt.", "I don't have a map yet, so I don't know where I am.", action)
        near_ro = near_en = ""
        if landmarks:
            closest = min(landmarks, key=lambda lm: math.hypot(lm["x"] - p["x"], lm["y"] - p["y"]))
            d = math.hypot(closest["x"] - p["x"], closest["y"] - p["y"])
            if d < 1.8:
                near_ro = f", la vreo {d:.1f} m de {closest['name']}"
                near_en = f", about {d:.1f} m from {shown(closest['name'])}"
        pct = int(round(summary["localization_confidence"] * 100))
        if not summary.get("pose_trusted", True):
            place = f"**{shown(cur_room['name'])}**" if cur_room else ""
            return out(
                "where_am_i",
                f"Nu sunt sigur. Ultima dată eram în {place}{near_ro}." if place else "Nu sunt sigur unde sunt pe hartă.",
                f"I'm not sure. Last time I was in {place}{near_en}." if place else "I'm not sure where I am on the map.",
                action,
            )
        if cur_room:
            name = f"**{shown(cur_room['name'])}**"
            return out("where_am_i", f"Sunt în {name}{near_ro} (siguranță {pct}%).", f"I'm in {name}{near_en} ({pct}% sure).", action)
        return out(
            "where_am_i", f"Sunt într-o zonă fără nume{near_ro} (siguranță {pct}%).", f"I'm in an area without a name{near_en} ({pct}% sure).", action
        )

    def _furniture(self, wanted: Tuple[str, str], known: List[Dict[str, Any]], summary: Dict[str, Any], lang: str, shown: Any, out: Any) -> Dict[str, Any]:
        kind, label = wanted
        _words, to_ro, the_ro, the_en = _FURNITURE[label]
        if not known:
            if not summary["slam"]["keyframes"]:
                how_ro, how_en = "Nu am încă o hartă a casei.", "I don't have a map of the home yet."
            elif summary["slam_options"]["objects"]:
                how_ro, how_en = "Lasă-mă să mai explorez.", "Let me explore some more."
            else:
                how_ro = "Pornește «Recunoaște mobila» în pagina hărții, apoi lasă-mă să explorez."
                how_en = "Turn on «Recognise furniture» on the map page, then let me explore."
            return out("furniture_unknown", f"Nu știu încă unde e {the_ro}. {how_ro}", f"I don't know yet where {the_en} is. {how_en}")
        f = known[0]
        if kind == "go":
            name = the_en if lang == "en" else to_ro
            res = self.manager.navigate_to_xy(f["x"], f["y"], label=to_ro)
            return self._going(res, name, lang, out, "navigate_landmark", {"type": "navigate_landmark", "furniture": f, "result": res})
        where_ro = f" în **{f['room']}**" if f["room"] else " pe hartă"
        where_en = f" in **{shown(f['room'])}**" if f["room"] else " on the map"
        if summary.get("pose_trusted", True):
            where_ro += f", cam la {f['distance_m']:.1f} m de mine".replace(".", ",")
            where_en += f", about {f['distance_m']:.1f} m from me"
        return out(
            "where_furniture", f"{the_ro.capitalize()} e{where_ro}.", f"{the_en[0].upper()}{the_en[1:]} is{where_en}.",
            {"type": "where_furniture", "furniture": f},
        )

    def _patrol(self, ids: List[int], rooms: List[Dict[str, Any]], lang: str, shown: Any, out: Any) -> Dict[str, Any]:
        res = self.manager.start_patrol(ids)
        if not res.get("ok"):
            why = self._why(res, lang)
            return out("patrol_failed", f"Nu pot porni patrula: {why}.", f"I can't start the patrol: {why}.", {"type": "patrol_failed", "room_ids": ids, "result": res})
        by_id = {r["room_id"]: shown(r["name"]) for r in rooms}
        names = " → ".join(by_id.get(rid, str(rid)) for rid in res["room_ids"])
        skipped = ", ".join(by_id.get(rid, str(rid)) for rid in res.get("skipped") or [])
        return out(
            "patrol",
            f"Pornesc patrula: {names}." + (f" Nu pot ajunge în: {skipped}." if skipped else ""),
            f"Starting the patrol: {names}." + (f" I can't reach: {skipped}." if skipped else ""),
            {"type": "patrol", "room_ids": res["room_ids"], "result": res},
        )

    def _going(self, res: Dict[str, Any], name: str, lang: str, out: Any, intent: str, action: Dict[str, Any]) -> Dict[str, Any]:
        if not res.get("ok"):
            why = self._why(res, lang)
            return out("navigate_failed", f"Nu pot merge spre **{name}**: {why}.", f"I can't go to **{name}**: {why}.", {**action, "type": "navigate_failed"})
        if res.get("relocalizing"):
            return out(
                intent, f"Mă uit întâi în jur ca să știu unde sunt, apoi merg spre **{name}**.",
                f"I'll look around first to see where I am, then head to **{name}**.", action,
            )
        return out(intent, f"Pornesc spre **{name}**.", f"On my way to **{name}**.", action)
