#!/usr/bin/env python3
"""Which language Loona answers in, and that "answer in writing" really stays silent."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import types
import unittest
from typing import Any, Dict, List
from unittest import mock

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL_DIR))

from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from loona_core.providers.tts_elevenlabs import _select_voice_id  # noqa: E402
from loona_core.text_lang import text_lang  # noqa: E402


class TestTextLanguage(unittest.TestCase):
    def test_the_words_decide(self) -> None:
        for text in ("Spune o gluma scurta", "Ce vezi?", "Bună dimineața!", "du-te in bucatarie", "Pisica se cheama Luna"):
            self.assertEqual(text_lang(text, "en"), "ro", text)
        for text in ("Tell me a short joke", "What do you see?", "Good morning!", "go to the kitchen", "What’s up"):
            self.assertEqual(text_lang(text, "ro"), "en", text)

    def test_the_page_decides_only_when_the_words_do_not(self) -> None:
        for text in ("Loona 2", "", "pizza"):
            self.assertEqual((text_lang(text, "en"), text_lang(text, "ro"), text_lang(text, "??")), ("en", "ro", "ro"))


class TestVoice(unittest.TestCase):
    def test_an_english_sentence_keeps_her_voice(self) -> None:
        cfg: Dict[str, Any] = {"voice_map": {"ro": "HERS", "en-US": "OTHER"}}
        lang_cfg = {"force_tts_language": True, "tts_language_code": "ro", "tts_voice_id": "HERS"}
        self.assertEqual(_select_voice_id(cfg, lang_cfg, "en-US", ""), ("HERS", "ro"))  # the stock app always says en-US
        self.assertEqual(_select_voice_id(cfg, lang_cfg, "en-US", "", "en"), ("HERS", "en"))


class TestReplies(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        self.d = LoonaIntentDaemon(
            hald_socket=str(root / "h.sock"), perc_socket=str(root / "p.sock"), ctl_socket=str(root / "i.sock"),
            state_dir=str(root / "state"), log_dir=str(root / "logs"), mock_providers=True,
        )
        hald = mock.MagicMock()
        hald.state_snapshot.return_value = types.SimpleNamespace(mode_id=1, state_id=121, battery_pct=80, charge_type=0, personality=1)
        hald.play_audio_pcm.return_value = {"ok": True, "seq": 1}
        hald.get_state.return_value = {"battery_pct": 80, "charge_type": 0}
        hald.get_volume.return_value = 50
        hald.set_volume.return_value = {"ok": True}
        hald.wait_for_event_seq.return_value = {"event": "audio_done", "seq": 1}
        self.hald = self.d._hald = hald
        self.asked: List[Dict[str, Any]] = []
        self.spoken: List[Any] = []

        def answer(req: Dict[str, Any]) -> Dict[str, Any]:
            self.asked.append(req)
            return {"choices": [{"message": {"content": "{joy} Hi!"}}]}

        def synth(ssml: bytes, *, asked_lang: Any = None) -> Any:
            self.spoken.append(asked_lang)
            return b"\0" * 320, {}

        self.d._complete_chat_with_fallback = answer  # type: ignore[method-assign]
        self.d._tts.synthesize_ssml = synth  # type: ignore[method-assign]

    def ask(self, cmd: str = "utterance", **req: Any) -> Dict[str, Any]:
        return self.d._dispatch_ctl_rpc(json.dumps({"id": 1, "cmd": cmd, **req}))

    def test_answer_follows_the_text(self) -> None:
        for text, page, english in (
            ("Tell me something nice about you", "en", True),
            ("Spune-mi ceva frumos despre tine", "en", False),
            ("Tell me something nice about you", "ro", True),
            ("Spune-mi ceva frumos despre tine", None, False),
            ("Tell me something nice about you", None, False),  # spoken, or an older page: as before
        ):
            with self.subTest(text=text, page=page):
                self.asked.clear(), self.spoken.clear()
                r = self.ask(text=text, lang=page)
                self.assertTrue(r["ok"], r)
                system = self.asked[0]["messages"][0]["content"]
                self.assertEqual("natural English" in system, english)
                self.assertEqual(bool(self.asked[0].get("skip_language_override")), english)
                self.assertEqual(self.spoken, ["en" if english else None])
        self.assertEqual(self.d._reply_lang(), "ro", "one English question must not change how she talks afterwards")

    def test_written_answer_is_silent_and_does_not_disturb_her(self) -> None:
        r = self.ask(text="Tell me something nice about you", lang="en", speak=False)
        self.assertEqual((r["ok"], r["reply"], r["spoken"]), (True, "Hi!", False))
        self.assertEqual(self.spoken, [])
        for call in ("play_audio_pcm", "switch_state", "switch_mode"):
            getattr(self.hald, call).assert_not_called()

    def test_short_confirmations(self) -> None:
        r = self.ask(text="setează volumul la 45", lang="en")
        self.assertEqual(r.get("reply"), "Am setat volumul la 45 la sută.", r)
        with self.d._replying_in("en"):
            action = types.SimpleNamespace(kind="local_volume", intent_name="", event_code=0, params={"set": 45})
            self.assertEqual(self.d._handle_local_shortcut(action, speak_confirm=False)["reply"], "Volume is at 45 percent.")

    def test_say_uses_the_language_of_the_sentence(self) -> None:
        self.ask("say", text="Good morning, it is play time!", lang="en")
        self.ask("say", text="Bună dimineața!", lang="en")
        self.assertEqual(self.spoken, ["en", None])

    def test_a_story_stays_in_the_language_it_began_in(self) -> None:
        en = self.ask("stories_start", theme="A friendly dragon in the forest", lang="en", speak=False)["story"]
        ro = self.ask("stories_start", theme="Un dragon prietenos", lang="en", speak=False)["story"]
        self.assertEqual((en["lang"], en["chapters"][0]["chapter_title"]), ("en", "Chapter 1"))
        self.assertEqual((ro["lang"], ro["chapters"][0]["chapter_title"]), ("ro", "Capitolul 1"))
        nxt = self.ask("stories_continue", story_id=en["id"], choice="Du-te acasă", lang="ro", speak=False)["story"]
        self.assertEqual(nxt["chapters"][1]["chapter_title"], "Chapter 2")


if __name__ == "__main__":
    unittest.main(verbosity=2)
