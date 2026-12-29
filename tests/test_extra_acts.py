#!/usr/bin/env python3
"""Our own songs, scenes and games: asked for in many ways, never mistaken for something else, files all in place."""
from __future__ import annotations

import pathlib
import sys
import unittest
from unittest import mock

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL_DIR))
sys.path.insert(0, str(HAL_DIR / "tests"))

from intent.intent_mapper import MODE_FACE, MODE_GROUND  # noqa: E402
from intent.native_live_voice import _ACTION_MAP  # noqa: E402
from intent.object_curiosity import ObjectCuriosityConfig, ObjectCuriosityEngine  # noqa: E402
from intent.proactive_loop import ProactiveArbitrator, ProactiveConfig  # noqa: E402
from loona_core import extra_acts  # noqa: E402
from test_music_and_character import BrainCase  # noqa: E402

ASKED = {
    "Cântă podul de piatră": "SongPodulDePiatra",
    "Loona, cântă-mi te rog melodia Podul de piatră!": "SongPodulDePiatra",
    "vreau să cânți Alunelu": "SongAlunelu",
    "cântă melodia de la Tetris": "SongBlocks",
    "Poți să cânți Frère Jacques?": "SongFrereJacques",
    "sing Old MacDonald": "SongOldMacDonald",
    "cântă la cucaracha": "SongCucaracha",
    "fă o față haioasă": "CrazyFaces",
    "Loona, fă fețe caraghioase": "CrazyFaces",
    "fă ca o mașină de curse": "RaceCar",
    "fă ca trenul": "Train",
    "dă cu zarul": "Dice",
    "Loona dă cu zarul te rog": "Dice",
    "piatră, hârtie, foarfecă!": "RockPaperScissors",
    "Globule magic, o să ningă mâine?": "MagicBall",
    "învârte-te până amețești": "Dizzy",
    "fă ceva haios": "Surprise",
    "surprinde-mă": "Surprise",
    "Make me laugh!": "Surprise",
    "cucu bau": "Boo",
    "cine clipește primul?": "StaringContest",
    "cântă ca la operă": "OperaDiva",
    "fă ca pompierii": "FireTruck",
}
NOT_ASKED = [
    "cântă", "cântă ceva", "cântă un colind", "sing a song", "dansează", "învârte-te", "strâmbă-te", "fă un spectacol",
    "am sughiț", "de ce sughițăm?", "nu mai sforăi", "nu mai cânta podul de piatră", "ce este o rachetă?",
    "cum funcționează un tren?", "când vine trenul?", "povestește-mi despre podul de piatră", "pune melodia Alunelu",
    "te-ai stricat?", "fă ochii roz", "fă-te mort", "dă cu banul", "cine sunt eu?", "hai la fermă", "spune-mi o poveste",
    "cine este regele muntelui?", "arată-mi o figurină",
]


class TestExtraActs(BrainCase):
    def test_enough_acts_with_their_clips(self) -> None:
        acts = extra_acts.ACTS
        self.assertGreaterEqual(len(acts), 25)
        for key in ("intent", "event_code"):
            self.assertEqual(len({a[key] for a in acts}), len(acts), key)
        folder = extra_acts.DATA_DIR / "acts"
        self.assertEqual((folder / "acts.tsv").read_text(), extra_acts.manifest(acts), "run make_acts.py --manifest")
        clips = [c for a in acts for c in a["clips"]]
        self.assertEqual(sorted(clips), sorted(p.name for p in folder.iterdir() if p.is_dir()))
        for c in clips:
            for ext in ("mp4", "txt"):
                self.assertGreater((folder / c / f"{c}.{ext}").stat().st_size, 1000, f"{c}.{ext}")

    def test_every_phrase_reaches_its_act(self) -> None:
        engine = self.d._intent_engine
        for a in extra_acts.ACTS:
            for phrase in (*a["phrases_ro"], *a["phrases_en"]):
                self.assertEqual(engine.match_extra_act(phrase), a["intent"], phrase)

    def test_asked_in_other_words(self) -> None:
        self.d._music = music = mock.MagicMock()
        self.d._hald.inject_event.return_value = {"ok": True, "handled": True}
        for text, intent in ASKED.items():
            with self.subTest(text):
                r = self.d.process_utterance(text, speak_confirm=False)
                self.assertEqual(r.get("intent"), intent)
                self.d._hald.inject_event.assert_called_with(extra_acts.EVENTS[intent])
        music.intercept_voice_text.assert_not_called()

    def test_other_things_stay_as_they_were(self) -> None:
        for text in NOT_ASKED:
            with self.subTest(text):
                self.assertEqual(self.d._intent_engine.match_extra_act(text), "")

    def test_live_conversation_can_use_them(self) -> None:
        self.assertEqual(_ACTION_MAP["song_twinkle"], ("voice_intent", "SongTwinkle"))
        self.assertLessEqual(set(extra_acts.EVENTS), {name for _, name in _ACTION_MAP.values()})

    def test_she_chooses_them_by_herself(self) -> None:
        own = set(extra_acts.EVENTS)
        for mode, invites in ((MODE_GROUND, False), (MODE_FACE, True)):
            arb = ProactiveArbitrator(ProactiveConfig(seed=7))
            names = []
            for _ in range(300):
                arb._drives.play, arb._drives.fatigue, arb._unanswered_face_tricks = 1.0, 0.1, 0
                dec = arb.evaluate(mode_id=mode, battery_pct=90, charge_type=0, busy=False, tts_playing=False,
                                   capturing=False, force=True)
                names.append(dec.intent_name)
                if dec.intent_name in own:
                    self.assertEqual(dec.event_code, extra_acts.EVENTS[dec.intent_name])
            ours = [n for n in names if n in own]
            self.assertTrue(90 < len(ours) < 210, len(ours))
            self.assertGreaterEqual(len(set(ours)), 18)
            self.assertFalse({"RaceCar", "Train", "FireTruck"} & set(ours), "they drive about")
            self.assertEqual("RockPaperScissors" in ours, invites)
            self.assertTrue(all(a != b for a, b in zip(names, names[1:])), "never the same twice in a row")

    def test_objects_remind_her_of_them(self) -> None:
        cur = ObjectCuriosityEngine(ObjectCuriosityConfig(seed=3))
        states = set()
        for _ in range(40):
            dec = cur.ingest_scan({"ok": True, "infer_ms": 5.0, "luma": 110.0, "edge": 18.0, "dark": False, "blur": False,
                                   "detections": [{"label": "train", "conf": 0.95, "cx": 0.5, "cy": 0.5, "area": 0.1}]},
                                  force_react=True)
            if dec and dec.intent_name == "Train":
                states.add(dec.direct_state_id)
        self.assertEqual(states, set(extra_acts.STATES["Train"]))


if __name__ == "__main__":
    unittest.main()
