#!/usr/bin/env python3
"""Choreographies: limits, what may happen at the same time, what the AI may write, and how they are performed."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL_DIR))
sys.path.insert(0, str(HAL_DIR / "tests"))

from intent.intent_mapper import VERIFIED_MATERIAL_DB_EVENTS  # noqa: E402
from loona_core import choreography as ch, extra_acts  # noqa: E402
from test_music_and_character import BrainCase  # noqa: E402


def macro(*steps, **kw):
    return {"name": "T", "steps": list(steps), **kw}


class FakeHald:
    """Answers like loona-hald and remembers what was asked, with the time."""

    def __init__(self, **state) -> None:
        self.log = []
        self.state = {"ok": True, "mode_id": 1, "state_id": 111, "charge_type": 0, "stay": False,
                      "waist_l": 300, "waist_r": 300, "ear_l": 1200, "ear_r": 1200, **state}
        self.drive_err = ""
        self.t0 = time.monotonic()

    def _did(self, name, *args, **kw):
        self.log.append((round(time.monotonic() - self.t0, 3), name, args, kw))

    def names(self):
        return [e[1] for e in self.log]

    def get_state(self):
        return dict(self.state)

    def stay(self, enable=True):
        self._did("stay", enable)
        self.state["stay"] = enable
        self.state.update({"mode_id": 1000, "state_id": 100011} if enable else {"mode_id": 1, "state_id": 111})
        return {"ok": True}

    def manual_drive(self, v, w, ttl_ms=500):
        self._did("drive", v, w)
        return {"ok": False, "err": self.drive_err} if self.drive_err and (v or w) else {"ok": True}

    def set_motors(self, **kw):
        self._did("motors", **kw)
        self.state.update(kw)
        return {"ok": True}

    def set_leds(self, left, right):
        self._did("leds", left, right)
        return {"ok": True}

    def get_face_theme(self):
        return {"ok": True, "theme": {"pack": "super_kitty", "palette": "sakura", "mode": "auto"}}

    def set_face_theme(self, **kw):
        self._did("eyes", **kw)
        return {"ok": True}

    def stop_audio(self):
        self._did("stop_audio")


class TestWhatAStepMayBe(unittest.TestCase):
    def test_every_value_is_brought_inside_its_limits(self) -> None:
        for kind, fields in ch.LIMITS.items():
            for wild in (-10 ** 9, 10 ** 9, "x", None, [], float("nan"), float("inf")):
                step = {"type": kind, "text": "a", "name": "Wolf"}
                step.update({k: wild for k in fields if k not in ("text", "name", "title", "body")})
                out = ch.validate_step(step)
                for key, lim in fields.items():
                    if isinstance(lim, list) and isinstance(lim[0], int):
                        self.assertTrue(lim[0] <= out[key] <= lim[1], (kind, key, wild, out))
                    elif isinstance(lim, list):
                        self.assertIn(out[key], lim)
                self.assertGreaterEqual(ch.step_seconds(out), 0)

    def test_changes_are_told(self) -> None:
        m, notes = ch.check_macro(macro({"type": "drive", "cm": 500}, {"type": "intent", "name": "FlyToTheMoon"},
                                        {"type": "say", "text": "hei"}, {"type": "say", "text": "și eu", "with_prev": True}))
        self.assertEqual([s["type"] for s in m["steps"]], ["drive", "say", "say"])
        self.assertEqual(m["steps"][0]["cm"], 60)
        self.assertNotIn("with_prev", m["steps"][2])
        self.assertEqual([n["step"] for n in notes], [1, 2, 3])
        self.assertEqual(ch.check_macro(m)[1], [], "a checked one needs no more changes")

    def test_together(self) -> None:
        m = ch.validate_macro(macro({"type": "wait", "with_prev": True}, {"type": "say", "text": "a"}, {"type": "leds", "with_prev": True},
                                    {"type": "gesture", "kind": "wiggle", "with_prev": True}, {"type": "turn", "with_prev": True},
                                    {"type": "intent", "name": "Wolf", "with_prev": True}, {"type": "leds", "with_prev": True}))
        self.assertEqual(ch.groups(m["steps"]), [[0], [1, 2, 3], [4], [5], [6]])

    def test_old_motor_numbers(self) -> None:
        m = ch.validate_macro(macro({"type": "move", "wheel_l": 200, "wheel_r": -200, "duration_ms": 300},
                                    {"type": "move", "wheel_l": 100, "wheel_r": 100, "duration_ms": 500},
                                    {"type": "pose", "waist_l": 750, "waist_r": 750, "ear_l": 600, "ear_r": 2650},
                                    {"type": "intent", "name": "ComeForward", "duration_ms": 1200}))
        turn, drive, pose, come = m["steps"]
        self.assertLess(turn["degrees"], 0)
        self.assertGreater(drive["cm"], 0)
        self.assertEqual((pose["head"], pose["tilt"], pose["ear_l"], pose["ear_r"]), (0, 0, 0, 100))
        self.assertEqual(come["type"], "drive")

    def test_the_ones_she_comes_with_need_no_change(self) -> None:
        for m in ch.default_macros():
            self.assertEqual(ch.check_macro(m)[1], [], m["name"])
            self.assertTrue(10 < ch.total_seconds(m["steps"]) < 45)

    def test_store(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = pathlib.Path(td) / "c.json"
            old = {"id": "good_morning", "name": "Bună dimineața!", "voice_trigger": "buna dimineata",
                   "steps": [{"type": "pose", "waist_l": 470}] + [{"type": "leds"}] * 4}
            mine = {"id": "mine", "name": "A mea", "updated_at": 5.0, "steps": [{"type": "move", "wheel_l": 90, "wheel_r": 90}]}
            path.write_text(json.dumps({"version": 1, "macros": [old, mine]}))
            st = ch.ChoreographyStore(path)
            self.assertEqual(len(st.get("good_morning")["steps"]), 7, "an untouched starter becomes the new one")
            self.assertEqual(st.get("mine")["updated_at"], 5.0)
            again = st.save({"name": "A mea", "steps": [{"type": "wait"}]})
            twice = st.save({"name": "A mea", "steps": [{"type": "wait"}]})
            self.assertEqual(len({"mine", again["id"], twice["id"]}), 3, "a new one replaces nothing")
            st.save({**again, "name": "Alta"})
            self.assertEqual(st.get(again["id"])["name"], "Alta")


class TestTricks(unittest.TestCase):
    def test_table(self) -> None:
        self.assertGreater(len(ch.TRICKS), 100)
        for name, t in ch.TRICKS.items():
            self.assertTrue(1 < t["sec"][0] <= t["sec"][1] < 60, name)
            self.assertTrue(t["clips"] and t["label"] and t["label_en"] and t["icon"], name)
            self.assertEqual(t["event"], VERIFIED_MATERIAL_DB_EVENTS.get(name, t["event"]), name)
        for a in extra_acts.ACTS:
            self.assertIn(a["intent"], ch.TRICKS, "run tools/trick_table.py")
            if a["clips"]:
                self.assertEqual(ch.TRICKS[a["intent"]]["clips"], a["clips"])


class TestAiAnswer(unittest.TestCase):
    def test_told_everything_it_may_use(self) -> None:
        text = ch.ai_messages("dansează", current=macro({"type": "wait"}), mode="change")
        for kind in ch.LIMITS:
            self.assertIn(f'"type":"{kind}"', text[0]["content"])
        for name in ch.TRICKS:
            self.assertIn(f"\n{name} | ", text[0]["content"])
        self.assertIn('"wait"', text[1]["content"])

    def test_examples_of_the_prompt_are_real(self) -> None:
        self.assertEqual(set(ch.GESTURES), set(ch._GESTURE_BUSY))
        self.assertEqual(set(ch.LIMITS), set(ch._BUSY) | {"gesture"})

    def test_answer_in_a_fence(self) -> None:
        m, notes, idea = ch.macro_from_ai('```json\n{"idea":"Dansează","name":"D","steps":[{"type":"turn","degrees":2000}]}\n```')
        self.assertEqual((m["steps"][0]["degrees"], idea, len(notes)), (720, "Dansează", 1))
        now = ch.default_macros()[1]
        more = [{"type": "wait"}, {"type": "drive", "cm": 99}]
        for steps in (more, now["steps"] + more):
            m, notes, _ = ch.macro_from_ai(json.dumps({"steps": steps}), current=now, mode="add")
            self.assertEqual([s["type"] for s in m["steps"]], ["wait", "drive"], "only what is new")
            self.assertEqual([n["step"] for n in notes], [2])
        self.assertEqual(len(ch.macro_from_ai(json.dumps({"steps": now["steps"] + more}), current=now, mode="change")[0]["steps"]), 9)
        for bad in ("", "nu pot", "[1]", '{"name":"x"}', '{"name":"x","steps":[{"type":"fly"}]}', '{"steps": ['):
            with self.assertRaises(ValueError):
                ch.macro_from_ai(bad)


class TestPerforming(unittest.TestCase):
    def run_it(self, hald, m, **kw):
        said = []
        r = ch.ChoreographyRunner(
            hald=hald, say_fn=kw.pop("say_fn", lambda text, lang: said.append(text) or time.sleep(0.3) or {"ok": True}),
            intent_fn=kw.pop("intent_fn", lambda name: {"ok": True}), screen_fn=lambda *a: hald._did("screen", *a),
            clear_screen_fn=lambda: hald._did("clear"), **kw)
        return r, r.start(m, blocking=True), said

    def test_together_and_put_back(self) -> None:
        h = FakeHald()
        t0 = time.monotonic()
        r, st, said = self.run_it(h, macro(
            {"type": "eyes", "pack": "neon_fox"}, {"type": "say", "text": "salut"},
            {"type": "leds", "effect": "blink", "duration_ms": 600, "with_prev": True},
            {"type": "gesture", "kind": "wiggle", "times": 1, "with_prev": True},
            {"type": "gesture", "kind": "ears", "times": 1, "with_prev": True},
            {"type": "screen", "title": "X", "duration_ms": 1000}))
        self.assertLess(time.monotonic() - t0, 4.5, "steps of a group overlap")
        self.assertEqual(st["last_error"], "")
        self.assertEqual(said, ["salut"])
        names = h.names()
        self.assertEqual([e[2][0] for e in h.log if e[1] == "stay"], [True, False])
        self.assertEqual([e[3]["pack"] for e in h.log if e[1] == "eyes"], ["neon_fox", "super_kitty"])
        self.assertEqual(names[-1], "stay")
        self.assertIn("clear", names[names.index("screen"):])
        self.assertEqual([e[2] for e in h.log if e[1] == "drive"][-1], (0.0, 0.0))
        turned = [e[2][1] for e in h.log if e[1] == "drive"]
        self.assertTrue(min(turned) < 0 < max(turned))
        for prev, now in zip([e for e in h.log if e[1] == "motors" and "ear_l" in e[3]], [e for e in h.log if e[1] == "motors" and "ear_l" in e[3]][1:]):
            self.assertLess(abs(now[3]["ear_l"] - prev[3]["ear_l"]) / max(0.02, now[0] - prev[0]), 16000, "ears move softly")

    def test_told_to_stay_before(self) -> None:
        h = FakeHald(stay=True)
        self.run_it(h, macro({"type": "wait", "duration_ms": 100}))
        self.assertEqual([e[2][0] for e in h.log if e[1] == "stay"], [True], "she goes on staying")

    def test_on_the_charger_she_does_not_drive(self) -> None:
        h = FakeHald(charge_type=1)
        _, st, _ = self.run_it(h, macro({"type": "turn"}, {"type": "leds", "duration_ms": 200}))
        self.assertNotIn("stay", h.names())
        self.assertEqual({e[2] for e in h.log if e[1] == "drive"}, {(0.0, 0.0)})
        self.assertIn("leds", h.names())
        self.assertEqual([n["step"] for n in st["notes"]], [1])

    def test_edge_and_obstacle(self) -> None:
        h = FakeHald()
        h.drive_err = "edge"
        _, st, _ = self.run_it(h, macro({"type": "drive", "cm": 40}))
        self.assertIn("margine", st["notes"][0]["ro"])
        h = FakeHald()
        _, st, _ = self.run_it(h, macro({"type": "drive", "cm": 40}), clearance_fn=lambda: 90)
        self.assertEqual({e[2] for e in h.log if e[1] == "drive"}, {(0.0, 0.0)})
        self.assertIn("față", st["notes"][0]["ro"])

    def test_a_trick_is_waited_for_and_can_be_cut(self) -> None:
        for sec, cut in ((0.8, 0), (30, 1000)):
            h = FakeHald()

            def play(name, h=h, sec=sec):
                h.state.update({"mode_id": 4, "state_id": 777})
                threading.Timer(sec, lambda: h.state.update({"mode_id": 1000, "state_id": 100011}) if h.state["state_id"] == 777 else None).start()
                return {"ok": True, "handled": True, "state_id": 777}

            t0 = time.monotonic()
            self.run_it(h, macro({"type": "intent", "name": "Wolf", "cut_after_ms": cut}), intent_fn=play)
            self.assertTrue(0.8 <= time.monotonic() - t0 < 2.2, (sec, cut, time.monotonic() - t0))
            self.assertEqual(h.names().count("stay"), 3 if cut else 2)

    def test_stop_in_the_middle(self) -> None:
        h = FakeHald()
        quiet = threading.Event()
        h.stop_audio = lambda: quiet.set()
        r = ch.ChoreographyRunner(hald=h, say_fn=lambda text, lang: {"ok": not quiet.wait(20)}, intent_fn=lambda n: {}, screen_fn=lambda *a: None)
        r.start(macro({"type": "say", "text": "o poveste lungă"}, {"type": "turn", "degrees": 720, "with_prev": True}, {"type": "leds"}))
        time.sleep(1.2)
        self.assertEqual(r.status()["active_steps"], [0, 1])
        t0 = time.monotonic()
        self.assertFalse(r.stop()["running"])
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertNotIn("leds", h.names())
        self.assertEqual(h.log[-1][1:3], ("stay", (False,)))

    def test_speech_is_ready_before_its_turn(self) -> None:
        h = FakeHald()
        got = []
        self.run_it(h, macro({"type": "wait", "duration_ms": 600}, {"type": "say", "text": "a"}, {"type": "say", "text": "b"}),
                    prepare_fn=lambda text, lang: time.sleep(0.2) or text.encode() * 4,
                    say_fn=lambda text, lang, pcm: got.append(pcm) or {"ok": True})
        self.assertEqual(got, [b"aaaa", b"bbbb"])


class TestCompose(BrainCase):
    def ask(self, *answers, **req):
        replies = [a if isinstance(a, Exception) else {"choices": [{"message": {"content": a}}]} for a in answers]
        with mock.patch.object(self.d, "_complete_chat_with_fallback", side_effect=replies) as llm:
            return self.d.compose_macro({"prompt": "fă un spectacol cu un lup", "lang": "ro", **req}), llm

    def test_compose(self) -> None:
        good = json.dumps({"idea": "Un lup!", "name": "Lupul", "steps": [{"type": "intent", "name": "wolf"}, {"type": "drive", "cm": 900}]})
        rep, llm = self.ask("nu e json", good)
        self.assertTrue(rep["ok"])
        self.assertEqual((rep["macro"]["steps"][0]["name"], rep["macro"]["steps"][1]["cm"], rep["idea"]), ("Wolf", 60, "Un lup!"))
        self.assertEqual(len(rep["notes"]), 1)
        self.assertEqual(llm.call_args[0][0]["response_mime_type"], "application/json")
        self.assertEqual(self.ask("x", "y")[0]["err"], "ai_bad_answer")
        self.assertEqual(self.ask(OSError("no net"))[0]["err"], "ai_unavailable")
        self.assertEqual(self.ask(prompt=" ")[0]["err"], "empty_prompt")
        self.assertFalse(any(m["name"] == "Lupul" for m in self.d._macro_store.list_macros()), "nothing is saved by itself")


if __name__ == "__main__":
    unittest.main()
