"""Interactive Illustrated Storybook service for Loona.

Combines:
  - Gemini 3.6 Flash (or configured chat provider) for multi-chapter interactive
    Romanian stories with 3 branching choices per chapter
  - Gemini 3.1 Flash-Lite Image (or configured image provider) to illustrate
    each chapter and save it to ``state/gallery/``
  - Optional live push of each chapter's illustration to Loona's ``240x320`` screen
  - Optional ElevenLabs Antonia Romanian narration directly out of Loona's speaker
  - Persistent local story library in ``state/stories/stories.json``
"""
from __future__ import annotations

import base64
import json
import pathlib
import re
import secrets
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from ..config import LoonaConfig
from ..json_store import load_json, save_json
from ..languages import resolve_lang_code
from ..locale_loader import get_locale_pack, language_prompt_label, loaded_packs_for_languages
from ..text_lang import norm_lang
from ..text_norm import normalize_for_match

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.S)
_JSON_OBJ_RE = re.compile(r"\{.*\}", re.S)
_EMOTION_TAG_RE = re.compile(r"\{[a-zA-Z0-9_ -]{1,24}\}")

_VOICE_STORY_PATTERNS = (
    re.compile(r"^(?:spune(?:-|\s)?mi|fa|incepe|porneste|creeaza)\s+o\s+poveste\s+(?:ilustrata|interactiva)(?:\s+despre\s+(.+))?$"),
    re.compile(r"^poveste\s+(?:ilustrata|interactiva)(?:\s+despre\s+(.+))?$"),
)


def _strip_accents_lower(text: str) -> str:
    return normalize_for_match(text)


def _parse_story_json(raw_text: str) -> Optional[Dict[str, Any]]:
    txt = str(raw_text or "").strip()
    if not txt:
        return None
    m = _CODE_FENCE_RE.search(txt)
    if m:
        txt = m.group(1).strip()
    try:
        obj = json.loads(txt)
        if isinstance(obj, dict) and obj.get("narration"):
            return obj
    except Exception:
        pass
    m2 = _JSON_OBJ_RE.search(txt)
    if m2:
        try:
            obj = json.loads(m2.group(0))
            if isinstance(obj, dict) and obj.get("narration"):
                return obj
        except Exception:
            pass
    return None


class StoryService:
    """Multi-chapter illustrated interactive storybook manager."""

    def __init__(
        self,
        cfg: LoonaConfig,
        chat_provider,
        image_provider,
        music_service=None,
        gallery_saver: Optional[Callable[[bytes, str, Optional[Dict[str, Any]]], Optional[str]]] = None,
        audit_cb=None,
    ):
        self.cfg = cfg
        self.chat = chat_provider
        self.image = image_provider
        self.music = music_service
        self._gallery_saver = gallery_saver
        self._audit = audit_cb or (lambda _ev: None)
        self._screen_provider: Optional[Callable[[], Any]] = None
        self.images_allowed: Callable[[], bool] = lambda: True  # False in Offline Mode: pictures come from the cloud

        self.stories_dir = cfg.state_dir / "stories"
        self.stories_dir.mkdir(parents=True, exist_ok=True)
        self._db_path = self.stories_dir / "stories.json"
        self._lock = threading.Lock()
        self._stories: Dict[str, Dict[str, Any]] = {}
        self._languages: List[str] = [resolve_lang_code((cfg.language or {}).get("default") or "ro", default="ro")]
        self._load()

    def set_languages(self, langs: List[str]) -> None:
        self._languages = [resolve_lang_code(x, default="ro") for x in (langs or ["ro"]) if x] or ["ro"]

    def set_screen_provider(self, fn: Callable[[], Any]) -> None:
        self._screen_provider = fn

    def _load(self) -> None:
        raw = load_json(self._db_path)
        if isinstance(raw, dict):
            self._stories = raw

    def _save_locked(self) -> None:
        save_json(self._db_path, self._stories)

    def list_stories(self) -> List[Dict[str, Any]]:
        with self._lock:
            items = list(self._stories.values())
        items.sort(key=lambda s: float(s.get("updated_at") or s.get("created_at") or 0), reverse=True)
        out = []
        for s in items:
            chs = s.get("chapters") or []
            last = chs[-1] if chs else {}
            out.append(
                {
                    "id": s["id"],
                    "title": s.get("title", "Poveste"),
                    "theme": s.get("theme", ""),
                    "hero": s.get("hero", ""),
                    "age": s.get("age", 7),
                    "chapter_count": len(chs),
                    "completed": bool(s.get("completed", False)),
                    "cover_image": (chs[0].get("image_file") if chs else None) or last.get("image_file"),
                    "updated_at": s.get("updated_at", 0),
                }
            )
        return out

    def get_story(self, story_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            st = self._stories.get(str(story_id))
            return json.loads(json.dumps(st)) if st else None

    def delete_story(self, story_id: str) -> bool:
        with self._lock:
            if str(story_id) not in self._stories:
                return False
            del self._stories[str(story_id)]
            self._save_locked()
            return True

    def _generate_chapter_json(
        self,
        *,
        theme: str,
        hero: str,
        age: int,
        chapter_num: int,
        max_chapters: int,
        history_summary: str = "",
        choice_text: str = "",
        lang: str = "ro",
    ) -> Dict[str, Any]:
        is_final = chapter_num >= max_chapters
        code = norm_lang(lang)
        ro = code == "ro"
        en = code == "en"
        loc_pack = None if (ro or en) else get_locale_pack(code)
        loc_story = (loc_pack.story if loc_pack is not None else {}) or {}
        hero_desc = hero or (
            "Loona, cățelușul robot curajos"
            if ro
            else ("Loona, the brave robot puppy" if en else str(loc_story.get("default_hero") or "Loona, the brave robot puppy"))
        )
        if ro:
            sys_prompt = (
                "Ești un povestitor magic pentru copii în limba română. "
                "Răspunde STRICT cu un obiect JSON valid (fără text în afara JSON-ului, fără emoji-uri), "
                "având exact cheile:\n"
                "  \"title\": titlul poveștii în română,\n"
                "  \"chapter_title\": titlul scurt al capitolului în română,\n"
                "  \"narration\": textul capitolului în română (3-5 propoziții calde, expresive, ușor de citit cu voce tare),\n"
                "  \"image_prompt\": o descriere vizuală vie în engleză pentru o ilustrație de carte de povești (storybook watercolor / Pixar style, bright colors, no text in image),\n"
                "  \"choices\": listă cu exact 3 alegeri scurte și distractive în română pentru ce să facă eroul mai departe (sau listă goală [] dacă is_ending este true),\n"
                "  \"is_ending\": boolean (true doar dacă povestea se încheie frumos în acest capitol)."
            )
            if chapter_num == 1:
                user_prompt = (
                    f"Începe Capitolul 1 din {max_chapters} al unei povești interactive pentru un copil de {age} ani.\n"
                    f"Tema: {theme}.\n"
                    f"Eroul principal: {hero_desc}.\n"
                    f"Fă finalul capitolului plin de suspans blând și oferă 3 alegeri clare."
                )
            else:
                ending_note = (
                    "Acesta este ULTIMUL capitol: încheie povestea într-un mod fericit, cald și memorabil, cu is_ending=true și choices=[]."
                    if is_final
                    else f"Continuă povestea în Capitolul {chapter_num} din {max_chapters} și oferă 3 alegeri noi (is_ending=false)."
                )
                user_prompt = (
                    f"Tema poveștii: {theme}. Eroul: {hero_desc}. Vârsta: {age} ani.\n"
                    f"Rezumat până acum:\n{history_summary}\n\n"
                    f"Alegerea copilului: {choice_text}\n"
                    f"{ending_note}"
                )
        elif en:
            sys_prompt = (
                "You are a magical storyteller for children, writing in English. "
                "Answer STRICTLY with one valid JSON object (no text outside the JSON, no emoji) "
                "with exactly these keys:\n"
                "  \"title\": the title of the story,\n"
                "  \"chapter_title\": a short title for this chapter,\n"
                "  \"narration\": the text of the chapter (3-5 warm, expressive sentences that are easy to read aloud),\n"
                "  \"image_prompt\": a vivid visual description for a storybook illustration (storybook watercolor / Pixar style, bright colors, no text in image),\n"
                "  \"choices\": a list of exactly 3 short, fun choices for what the hero does next (or an empty list [] when is_ending is true),\n"
                "  \"is_ending\": boolean (true only when the story comes to a happy end in this chapter)."
            )
            if chapter_num == 1:
                user_prompt = (
                    f"Begin Chapter 1 of {max_chapters} of an interactive story for a {age}-year-old child.\n"
                    f"Theme: {theme}.\n"
                    f"Main hero: {hero_desc}.\n"
                    f"End the chapter with gentle suspense and offer 3 clear choices."
                )
            else:
                ending_note = (
                    "This is the LAST chapter: end the story in a happy, warm and memorable way, with is_ending=true and choices=[]."
                    if is_final
                    else f"Continue the story in Chapter {chapter_num} of {max_chapters} and offer 3 new choices (is_ending=false)."
                )
                user_prompt = (
                    f"Theme of the story: {theme}. Hero: {hero_desc}. Age: {age}.\n"
                    f"The story so far:\n{history_summary}\n\n"
                    f"The child chose: {choice_text}\n"
                    f"{ending_note}"
                )
        else:
            ll = language_prompt_label(code)
            sys_prompt = (
                f"You are a magical storyteller for children, writing strictly in natural {ll}. "
                "Answer STRICTLY with one valid JSON object (no text outside the JSON, no emoji) "
                "with exactly these keys:\n"
                f"  \"title\": the title of the story in {ll},\n"
                f"  \"chapter_title\": a short title for this chapter in {ll},\n"
                f"  \"narration\": the text of the chapter in {ll} (3-5 warm, expressive sentences easy to read aloud),\n"
                "  \"image_prompt\": a vivid visual description in English for a storybook illustration (storybook watercolor / Pixar style, bright colors, no text in image),\n"
                f"  \"choices\": a list of exactly 3 short, fun choices in {ll} for what the hero does next (or an empty list [] when is_ending is true),\n"
                "  \"is_ending\": boolean (true only when the story comes to a happy end in this chapter)."
            )
            if chapter_num == 1:
                user_prompt = (
                    f"Begin Chapter 1 of {max_chapters} of an interactive story in {ll} for a {age}-year-old child.\n"
                    f"Theme: {theme}.\n"
                    f"Main hero: {hero_desc}.\n"
                    f"End the chapter with gentle suspense and offer 3 clear choices in {ll}."
                )
            else:
                ending_note = (
                    f"This is the LAST chapter: end the story in {ll} in a happy, warm and memorable way, with is_ending=true and choices=[]."
                    if is_final
                    else f"Continue the story in {ll} in Chapter {chapter_num} of {max_chapters} and offer 3 new choices in {ll} (is_ending=false)."
                )
                user_prompt = (
                    f"Theme of the story: {theme}. Hero: {hero_desc}. Age: {age}.\n"
                    f"The story so far:\n{history_summary}\n\n"
                    f"The child chose: {choice_text}\n"
                    f"{ending_note}"
                )

        req_body: Dict[str, Any] = {
            "model": "gpt-5-mini",
            "stream": False,
            "skip_language_override": True,
            "response_mime_type": "application/json",
            "temperature": 0.85,
            "max_tokens": 700,
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            resp = self.chat.complete(req_body)
            raw = str(((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        except Exception:
            raw = ""

        parsed = _parse_story_json(raw)
        if parsed:
            narration = _EMOTION_TAG_RE.sub("", str(parsed.get("narration") or "")).strip()
            choices_raw = parsed.get("choices") if isinstance(parsed.get("choices"), list) else []
            choices = [str(c).strip() for c in choices_raw if str(c).strip()][:3]
            ending = bool(parsed.get("is_ending", is_final)) or is_final
            if ending:
                choices = []
            elif not choices:
                if ro:
                    choices = [
                        "Urmează poteca luminoasă",
                        "Întreabă un prieten din pădure",
                        "Folosește gadgetul secret al Loonei",
                    ]
                elif en:
                    choices = [
                        "Follow the glowing path",
                        "Ask a friend from the forest",
                        "Use Loona's secret gadget",
                    ]
                else:
                    loc_ch = [str(c).strip() for c in (loc_story.get("default_choices") or []) if str(c).strip()][:3]
                    choices = loc_ch or [
                        "Follow the glowing path",
                        "Ask a friend from the forest",
                        "Use Loona's secret gadget",
                    ]
            ch_pref = "Capitolul" if ro else ("Chapter" if en else str(loc_story.get("chapter_prefix") or "Chapter"))
            t_pref = "Aventura despre" if ro else ("The adventure of" if en else str(loc_story.get("title_prefix") or "The adventure of"))
            return {
                "title": str(parsed.get("title") or f"{t_pref} {theme}").strip(),
                "chapter_title": str(parsed.get("chapter_title") or f"{ch_pref} {chapter_num}").strip(),
                "narration": narration,
                "image_prompt": str(
                    parsed.get("image_prompt")
                    or f"Warm colorful children storybook illustration about {theme} featuring cute robot dog {hero_desc}, no text"
                ).strip(),
                "choices": choices,
                "is_ending": ending,
            }

        # Deterministic child-friendly fallback (also makes offline/mock tests super clean)
        if en:
            return self._offline_chapter_en(theme, hero_desc, chapter_num, choice_text, is_final)
        if not ro:
            return self._offline_chapter_locale(code, loc_story, theme, hero_desc, chapter_num, choice_text, is_final)
        clean_raw = _EMOTION_TAG_RE.sub("", raw).strip()
        if is_final:
            narration = (
                f"Cu mult curaj și un zâmbet mare, {hero_desc} a ales să {choice_text or 'meargă înainte'} "
                f"și a descoperit comoara magică din povestea despre {theme}. "
                f"Toți prietenii au sărbătorit sub cerul plin de stele, iar aventura s-a încheiat cu bine!"
            )
            choices = []
        elif chapter_num == 1:
            narration = (
                f"A fost odată ca niciodată {hero_desc}, care a pornit într-o aventură minunată despre {theme}. "
                f"La marginea unei poienițe strălucitoare, a găsit o hartă secretă și o ușă albastră care cânta încet. "
                f"Oare ce ar trebui să facă acum?"
            )
            choices = [
                "Deschide ușa albastră muzicală",
                "Urmează urmele strălucitoare de pe hartă",
                "Cheamă un prieten magic în ajutor",
            ]
        else:
            narration = (
                f"{hero_desc} a ales: {choice_text}. Deodată, drumul s-a luminat cu scântei aurii, "
                f"iar în față a apărut o nouă provocare plină de surprize în lumea despre {theme}. "
                + (f"({clean_raw[:120]})" if clean_raw and "loona heard:" not in clean_raw.lower() else "Ce facem mai departe?")
            )
            choices = [
                "Explorează castelul de nori",
                "Caută cheia de cristal",
                "Pornește spre finalul aventurii",
            ]
        return {
            "title": f"Aventura lui {hero_desc.split(',')[0]}: {theme}",
            "chapter_title": f"Capitolul {chapter_num}",
            "narration": narration,
            "image_prompt": f"Colorful children storybook illustration, {theme}, cute robot puppy hero, chapter {chapter_num}, magical lighting, no text",
            "choices": choices,
            "is_ending": is_final,
        }

    @staticmethod
    def _offline_chapter_en(theme: str, hero_desc: str, chapter_num: int, choice_text: str, is_final: bool) -> Dict[str, Any]:
        choices: List[str] = []
        if is_final:
            narration = (
                f"With a lot of courage and a big smile, {hero_desc} made a choice: {choice_text or 'keep going'}. "
                f"There it was, the magic treasure from the story of {theme}! "
                f"All the friends celebrated under a sky full of stars, and the adventure ended well."
            )
        elif chapter_num == 1:
            narration = (
                f"Once upon a time {hero_desc} set off on a wonderful adventure: {theme}. "
                f"At the edge of a shining meadow there was a secret map, and a blue door that sang softly. "
                f"What should happen next?"
            )
            choices = ["Open the singing blue door", "Follow the glowing trail on the map", "Call a magic friend for help"]
        else:
            narration = (
                f"{hero_desc} made a choice: {choice_text}. Suddenly golden sparks lit up the road, "
                f"and a new challenge full of surprises appeared in the world of {theme}. What do we do next?"
            )
            choices = ["Explore the castle of clouds", "Look for the crystal key", "Set off for the end of the adventure"]
        return {
            "title": f"{hero_desc.split(',')[0]}'s adventure: {theme}",
            "chapter_title": f"Chapter {chapter_num}",
            "narration": narration,
            "image_prompt": f"Colorful children storybook illustration, {theme}, cute robot puppy hero, chapter {chapter_num}, magical lighting, no text",
            "choices": choices,
            "is_ending": is_final,
        }

    @staticmethod
    def _offline_chapter_locale(
        code: str,
        loc_story: Dict[str, Any],
        theme: str,
        hero_desc: str,
        chapter_num: int,
        choice_text: str,
        is_final: bool,
    ) -> Dict[str, Any]:
        del code
        ch_pref = str(loc_story.get("chapter_prefix") or "Chapter")
        t_pref = str(loc_story.get("title_prefix") or "The adventure of")
        def_choices = [str(c).strip() for c in (loc_story.get("default_choices") or []) if str(c).strip()][:3]
        if not def_choices:
            def_choices = ["Follow the glowing path", "Ask a friend from the forest", "Use Loona's secret gadget"]
        choices: List[str] = [] if is_final else list(def_choices)
        if is_final:
            narration = f"{hero_desc}: {choice_text or theme}. {t_pref} {theme}!"
        elif chapter_num == 1:
            narration = f"{t_pref} {theme} — {hero_desc}!"
        else:
            narration = f"{ch_pref} {chapter_num}: {hero_desc} — {choice_text or theme}."
        return {
            "title": f"{t_pref} {theme}",
            "chapter_title": f"{ch_pref} {chapter_num}",
            "narration": narration,
            "image_prompt": f"Colorful children storybook illustration, {theme}, cute robot puppy hero, chapter {chapter_num}, magical lighting, no text",
            "choices": choices,
            "is_ending": is_final,
        }

    def _render_illustration(self, prompt: str, story_id: str, chapter_num: int) -> tuple:
        """Generate JPEG illustration and persist into gallery; returns (filename_or_None, jpeg_bytes_or_None)."""
        if self.image is None or not self.images_allowed():
            return None, None
        try:
            resp_obj, jpg = self.image.generate({"prompt": prompt, "size": "1024x1024"})
            if not jpg and isinstance(resp_obj, dict):
                b64 = ((resp_obj.get("data") or [{}])[0]).get("b64_json")
                if b64:
                    jpg = base64.b64decode(b64)
            if not jpg:
                return None, None
            fname = None
            if self._gallery_saver:
                fname = self._gallery_saver(
                    jpg,
                    prompt,
                    {"source": "story", "story_id": story_id, "chapter_num": chapter_num},
                )
            else:
                ts = int(time.time())
                fname = f"loona_story_{ts}_{secrets.token_hex(4)}.jpg"
                (self.cfg.gallery_dir / fname).write_bytes(jpg)
                (self.cfg.gallery_dir / (fname + ".json")).write_text(
                    json.dumps(
                        {"ts": ts, "file": fname, "prompt": prompt[:500], "meta": {"source": "story", "story_id": story_id, "chapter_num": chapter_num}},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            return fname, jpg
        except Exception as exc:
            self._audit({"service": "story", "event": "illustration_error", "error": str(exc)})
            return None, None

    def _present_chapter_async(
        self,
        narration: str,
        jpg_bytes: Optional[bytes],
        caption: str,
        *,
        speak: bool,
        show_on_screen: bool,
        lang: str = "ro",
    ) -> None:
        if show_on_screen and jpg_bytes and self._screen_provider:
            def _push_screen():
                try:
                    sc = self._screen_provider()
                    if sc is not None:
                        sc.show_image(jpg_bytes, caption=caption, push_to_robot=True)
                except Exception as exc:
                    self._audit({"service": "story", "event": "screen_push_error", "error": str(exc)})
            threading.Thread(target=_push_screen, name="loona-story-screen", daemon=True).start()

        if speak and narration and self.music is not None:
            def _narrate():
                try:
                    self.music.speak_text(narration, **({"lang": lang} if lang != "ro" else {}))
                except Exception as exc:
                    self._audit({"service": "story", "event": "speak_error", "error": str(exc)})
            threading.Thread(target=_narrate, name="loona-story-speak", daemon=True).start()

    def start_story(
        self,
        theme: str,
        *,
        hero: str = "",
        age: int = 7,
        max_chapters: int = 4,
        speak: bool = True,
        show_on_screen: bool = True,
        lang: str = "ro",
    ) -> Dict[str, Any]:
        lang = norm_lang(lang)
        if lang == "ro":
            def_theme = "o aventură magică în pădurea stelelor"
        elif lang == "en":
            def_theme = "a magical adventure in the forest of stars"
        else:
            def_theme = str((get_locale_pack(lang).story or {}).get("default_theme") or "a magical adventure in the forest of stars")
        clean_theme = str(theme or "").strip() or def_theme
        clean_hero = str(hero or "").strip()
        age_val = max(3, min(16, int(age or 7)))
        max_ch = max(2, min(8, int(max_chapters or 4)))
        story_id = f"story_{int(time.time())}_{secrets.token_hex(3)}"

        ch_data = self._generate_chapter_json(
            theme=clean_theme,
            hero=clean_hero,
            age=age_val,
            chapter_num=1,
            max_chapters=max_ch,
            lang=lang,
        )
        img_file, jpg = self._render_illustration(ch_data["image_prompt"], story_id, 1)
        now = time.time()
        chapter = {
            "chapter_num": 1,
            "chapter_title": ch_data["chapter_title"],
            "narration": ch_data["narration"],
            "choice_made": None,
            "image_prompt": ch_data["image_prompt"],
            "image_file": img_file,
            "choices": ch_data["choices"],
            "is_ending": bool(ch_data["is_ending"]),
            "created_at": now,
        }
        story = {
            "id": story_id,
            "title": ch_data["title"],
            "theme": clean_theme,
            "hero": clean_hero or "Loona",
            "age": age_val,
            "lang": lang,
            "max_chapters": max_ch,
            "completed": bool(ch_data["is_ending"]),
            "created_at": now,
            "updated_at": now,
            "chapters": [chapter],
        }
        with self._lock:
            self._stories[story_id] = story
            self._save_locked()

        self._present_chapter_async(
            chapter["narration"],
            jpg,
            chapter["chapter_title"],
            speak=speak,
            show_on_screen=show_on_screen,
            lang=lang,
        )
        self._audit({"service": "story", "event": "story_started", "story_id": story_id, "theme": clean_theme, "image": img_file})
        return json.loads(json.dumps(story))

    def continue_story(
        self,
        story_id: str,
        choice_text: str,
        *,
        speak: bool = True,
        show_on_screen: bool = True,
    ) -> Dict[str, Any]:
        choice = str(choice_text or "").strip()
        if not choice:
            raise ValueError("missing 'choice'")
        with self._lock:
            st = self._stories.get(str(story_id))
            if not st:
                raise KeyError(f"Story not found: {story_id}")
            st_copy = json.loads(json.dumps(st))

        chapters = st_copy.get("chapters") or []
        next_num = len(chapters) + 1
        max_ch = int(st_copy.get("max_chapters", 4))
        lang = norm_lang(st_copy.get("lang"))  # a story stays in the language it began in
        ch_pref = (
            "Capitolul"
            if lang == "ro"
            else ("Chapter" if lang == "en" else str((get_locale_pack(lang).story or {}).get("chapter_prefix") or "Chapter"))
        )
        history_summary = "\n".join(
            f"{ch_pref} {c['chapter_num']} ({c.get('chapter_title', '')}): {c.get('narration', '')}"
            for c in chapters[-3:]
        )

        ch_data = self._generate_chapter_json(
            theme=st_copy["theme"],
            hero=st_copy.get("hero", "Loona"),
            age=int(st_copy.get("age", 7)),
            chapter_num=next_num,
            max_chapters=max_ch,
            history_summary=history_summary,
            choice_text=choice,
            lang=lang,
        )
        img_file, jpg = self._render_illustration(ch_data["image_prompt"], story_id, next_num)
        now = time.time()
        chapter = {
            "chapter_num": next_num,
            "chapter_title": ch_data["chapter_title"],
            "narration": ch_data["narration"],
            "choice_made": choice,
            "image_prompt": ch_data["image_prompt"],
            "image_file": img_file,
            "choices": ch_data["choices"],
            "is_ending": bool(ch_data["is_ending"]),
            "created_at": now,
        }
        with self._lock:
            st_live = self._stories[str(story_id)]
            st_live["chapters"].append(chapter)
            st_live["completed"] = bool(ch_data["is_ending"])
            st_live["updated_at"] = now
            self._save_locked()
            out = json.loads(json.dumps(st_live))

        self._present_chapter_async(
            chapter["narration"],
            jpg,
            chapter["chapter_title"],
            speak=speak,
            show_on_screen=show_on_screen,
            lang=lang,
        )
        self._audit({"service": "story", "event": "story_continued", "story_id": story_id, "chapter": next_num, "image": img_file})
        return out

    def read_chapter(self, story_id: str, chapter_num: Optional[int] = None, *, show_on_screen: bool = True) -> Dict[str, Any]:
        st = self.get_story(story_id)
        if not st:
            raise KeyError(f"Story not found: {story_id}")
        chapters = st.get("chapters") or []
        if not chapters:
            raise ValueError("Story has no chapters")
        target = chapters[-1]
        if chapter_num is not None:
            for c in chapters:
                if int(c.get("chapter_num", 0)) == int(chapter_num):
                    target = c
                    break
        jpg = None
        if target.get("image_file"):
            fp = self.cfg.gallery_dir / pathlib.Path(str(target["image_file"])).name
            if fp.exists():
                jpg = fp.read_bytes()
        self._present_chapter_async(
            str(target.get("narration") or ""),
            jpg,
            str(target.get("chapter_title") or st.get("title") or ""),
            speak=True,
            show_on_screen=show_on_screen,
            lang=norm_lang(st.get("lang")),
        )
        return {"ok": True, "story_id": story_id, "chapter_num": target["chapter_num"]}

    def intercept_voice_text(self, text: str) -> Optional[Dict[str, Any]]:
        """Trigger an illustrated interactive story when user explicitly asks by voice."""
        norm = _strip_accents_lower(text)
        if not norm:
            return None
        for pat in _VOICE_STORY_PATTERNS:
            m = pat.match(norm)
            if m:
                theme = (m.group(1) or "").strip() if m.lastindex else ""
                # Run asynchronously so /inference/resolveintent returns immediately without timing out
                threading.Thread(
                    target=lambda t=theme: self.start_story(t or "Loona și prietenii ei", speak=True, show_on_screen=True, lang="ro"),
                    name="loona-voice-story",
                    daemon=True,
                ).start()
                return {"action": "story_start", "theme": theme or "Loona și prietenii ei"}

        for pack in loaded_packs_for_languages(self._languages):
            if pack.code == "ro":
                continue
            for pat in pack.story_voice_patterns:
                m = pat.match(norm) or pat.search(norm)
                if m:
                    theme = (m.group(1) or "").strip() if m.lastindex else ""
                    def_t = str((pack.story or {}).get("default_theme") or "Loona")
                    eff_t = theme or def_t
                    pcode = pack.code
                    threading.Thread(
                        target=lambda t=eff_t, lc=pcode: self.start_story(t, speak=True, show_on_screen=True, lang=lc),
                        name="loona-voice-story",
                        daemon=True,
                    ).start()
                    return {"action": "story_start", "theme": eff_t, "lang": pcode}
        return None
