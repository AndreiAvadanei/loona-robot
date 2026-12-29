#!/usr/bin/env python3
"""Offline Mode keeps its promise: no story text, picture prompt or spoken sentence goes to a cloud AI."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL_DIR))

from intent.loona_intentd import LoonaIntentDaemon  # noqa: E402
from loona_core.config import load_config  # noqa: E402
from loona_core.providers import tts_elevenlabs  # noqa: E402


class TestOfflineMode(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = pathlib.Path(tmp.name)
        self.d = LoonaIntentDaemon(
            hald_socket=str(root / "h.sock"), perc_socket=str(root / "p.sock"), ctl_socket=str(root / "i.sock"),
            state_dir=str(root / "state"), log_dir=str(root / "logs"), mock_providers=True,
        )
        self.chat, self.image = mock.MagicMock(), mock.MagicMock()
        self.chat.complete.side_effect = self.image.generate.side_effect = OSError("no network in tests")
        self.d._story.chat, self.d._story.image = self.chat, self.image

    def _ask(self, cmd: str, **req: object) -> dict:
        with mock.patch.object(self.d, "mock_providers", False):
            return self.d._dispatch_ctl_rpc(json.dumps({"id": 1, "cmd": cmd, "speak": False, "show_on_screen": False, **req}))

    def test_a_story_begun_online_does_not_go_on_in_the_cloud(self) -> None:
        self.d._cfg.providers["chat"]["backend"] = "gemini"
        story = self._ask("stories_start", theme="un dragon")["story"]
        self.assertTrue(self.chat.complete.called and self.image.generate.called)
        self.chat.reset_mock(), self.image.reset_mock()
        self.d.set_offline_mode(True)
        for rep in (self._ask("stories_continue", story_id=story["id"], choice="x"), self._ask("stories_start", theme="alt dragon")):
            self.assertEqual((rep["ok"], rep["err"]), (False, "offline_mode_active"))
        self.assertFalse(self.chat.complete.called or self.image.generate.called)

    def test_a_model_at_home_writes_but_nobody_draws(self) -> None:
        self.d._cfg.providers["chat"].update(backend="ollama", ollama_url="http://192.168.1.50:11434")
        self.d.set_offline_mode(True)
        self.assertTrue(self._ask("stories_start", theme="un dragon")["ok"])
        self.assertTrue(self.chat.complete.called)
        self.assertFalse(self.image.generate.called)

    def test_the_cloud_voice_stays_silent(self) -> None:
        cfg = load_config(None, overrides={"state_dir": str(self.root / "tts"), "providers": {"tts": {"backend": "elevenlabs"}}})
        tts = tts_elevenlabs.TTSProvider(cfg)
        self.d._tts = tts
        self.d.set_offline_mode(True)  # no voice of her own is installed here, so ElevenLabs stays the chosen one
        with mock.patch.dict("os.environ", {"ELEVENLABS_API_KEY": "test"}), mock.patch.object(tts_elevenlabs, "http_request") as net:
            with self.assertRaisesRegex(RuntimeError, "offline_mode_active"):
                tts._synth_elevenlabs("Bună!", "ro", "")
            self.assertFalse(net.called)
        self.d.set_offline_mode(False)
        self.assertFalse(tts.offline)


if __name__ == "__main__":
    unittest.main(verbosity=2)
