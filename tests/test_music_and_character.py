#!/usr/bin/env python3
"""Music goes on over mapping and driving, and the choices about her character are kept and used."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import types
import unittest
from typing import Any, Dict
from unittest import mock

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL_DIR))

from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from intent.native_music_dance import NativeMusicDanceController  # noqa: E402
from intent.proactive_loop import ProactiveArbitrator, ProactiveConfig  # noqa: E402
from loona_core.memory_store import ConversationMemory  # noqa: E402


class BrainCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(prefix="lmc_", dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.d = self.brain()

    def brain(self) -> LoonaIntentDaemon:
        r = self.root
        d = LoonaIntentDaemon(
            hald_socket=str(r / "h.sock"), perc_socket=str(r / "p.sock"), ctl_socket=str(r / "i.sock"),
            state_dir=str(r / "state"), log_dir=str(r / "logs"), mock_providers=True,
        )
        self.state = types.SimpleNamespace(mode_id=1, state_id=121, battery_pct=80, charge_type=0, personality=1, reconnects=0)
        d._hald = mock.MagicMock()
        d._hald.state_snapshot.return_value = self.state
        return d

    def ask(self, cmd: str, **req: Any) -> Dict[str, Any]:
        return self.d._dispatch_ctl_rpc(json.dumps({"id": 1, "cmd": cmd, **req}))


class TestMusicOverMotion(BrainCase):
    def setUp(self) -> None:
        super().setUp()
        self.music = self.d._music = mock.MagicMock()
        self.music.is_active.return_value = True
        self.music.status.return_value = {"state": "playing"}
        self.music.play_radio.return_value = {"state": "playing"}
        self.d._spatial = mock.MagicMock()
        self.d._spatial.mode = "learning_auto"

    def test_mapping_starts_and_resumes_with_the_music_on(self) -> None:
        self.d._on_spatial_acquire_preempt("start_learning")
        self.music.stop.assert_not_called()
        self.assertTrue(self.d._spatial_may_resume())

    def test_music_started_while_mapping_does_not_stop_the_map(self) -> None:
        self.assertTrue(self.ask("radio_play", station="Radio ZU")["ok"])
        self.d._spatial.stop_all.assert_not_called()

    def test_her_sounds_are_told_about_the_music_at_once(self) -> None:
        self.d._on_music_track_change({"event": "playing", "track": {"title": "A"}})
        self.d._on_music_track_change({"event": "stopped"})  # the previous song's end, reported late
        self.music.is_active.return_value = False
        self.d._on_music_track_change({"event": "stopped"})
        said = [c.kwargs["music_playing"] for c in self.d._hald.set_face_theme.call_args_list]
        self.assertEqual(said, [True, True, False])

    def test_every_dance_move_gives_way(self) -> None:
        hald = mock.MagicMock()
        dance = NativeMusicDanceController(hald, style="party", now_playing_screen=False)
        dance.start_loading_reaction()
        dance.start_session()
        for step in range(2):
            for style in ("leds_only", "gentle", "party"):
                dance._execute_beat(style, step, 0.5)
        dance.pause_for_voice()
        dance.stop_session()
        self.assertGreaterEqual(hald.set_motors.call_count, 9)
        for c in hald.set_motors.call_args_list:
            self.assertTrue(c.kwargs.get("background"), c)


class TestCharacter(BrainCase):
    def test_her_own_ideas_stay_off_after_a_restart(self) -> None:
        self.ask("proactive_config", enabled=False)
        self.assertFalse(self.brain()._proactive.cfg.enabled)
        self.ask("proactive_config", enabled=True)
        self.assertTrue(self.brain()._proactive.cfg.enabled)

    def test_the_personality_is_heard_in_conversation(self) -> None:
        heard = {}
        for p in (0, 1, 2, 12):
            self.state.personality = p
            heard[p] = self.d._build_chat_messages("Ce faci?")[0]["content"]
        self.assertEqual(len(set(heard.values())), 4)
        self.assertIn("afectuoasă", heard[2])
        self.assertIn("astronaut", heard[12])
        self.d._live_voice.hald = self.d._hald
        self.assertIn("astronaut", self.d._live_voice._build_system_instruction())

    def test_the_personality_decides_how_often_and_what(self) -> None:
        def ideas(behavior: int) -> list:
            now = [1000.0]
            with mock.patch("intent.proactive_loop.time.monotonic", lambda: now[0]):
                arb = ProactiveArbitrator(ProactiveConfig(seed=7))
                arb.set_personality(behavior)
                out = []
                for _ in range(1440):  # two hours, a look every 5 s
                    now[0] += 5.0
                    dec = arb.evaluate(mode_id=1, battery_pct=80, charge_type=0, busy=False, tts_playing=False, capturing=False)
                    if dec:
                        out.append(dec.intent_name)
            return out

        calm, chatty, tender = ideas(0), ideas(1), ideas(2)
        self.assertLess(len(calm), 0.8 * len(chatty))
        share = lambda xs: sum(x in ("ActCute", "Welcome") for x in xs) / len(xs)  # noqa: E731
        self.assertGreater(share(tender), 1.5 * share(chatty))

    def test_every_family_note_reaches_the_conversation(self) -> None:
        mem = ConversationMemory(self.root / "m.json")
        for i in range(mem.max_notes):
            mem.add_note(f"nota numarul {i}.")
        text = mem.format_for_prompt()
        for i in range(mem.max_notes):
            self.assertIn(f"nota numarul {i}.", text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
