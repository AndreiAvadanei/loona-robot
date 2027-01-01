"""Tests for ``loona_core`` outside the SLAM code: music, radio, TTS, stories, memory, intents, WebSocket client,
and the robot's own HTTPS certificate. Nothing here needs the network. Run with ``python3 tests/test_core_providers.py``.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import pathlib
import shutil
import socket
import ssl
import stat
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from typing import Any, Dict, List
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from logging_util import RotatingFileLog, query_logs  # noqa: E402
from loona_core.config import LoonaConfig, load_config  # noqa: E402
from loona_core.http_client import _PinnedIPHTTPConnection  # noqa: E402
from loona_core.intent_engine import LocalIntentEngine  # noqa: E402
from loona_core.json_store import load_json, save_json  # noqa: E402
from loona_core.memory_store import ConversationMemory  # noqa: E402
from loona_core.providers import chat_gemini, tts_elevenlabs  # noqa: E402
from loona_core.providers.music_service import (  # noqa: E402
    MusicDownloader,
    MusicLibrary,
    MusicService,
    extract_youtube_id,
    extract_youtube_url,
    parse_music_command,
)
from loona_core.providers.radio_service import LocalHTTPRadioRelay, list_radio_presets, resolve_radio_station  # noqa: E402
from loona_core.providers.story_service import StoryService  # noqa: E402
from loona_core.providers.stt_elevenlabs import clean_stt_transcript  # noqa: E402
from loona_core.providers.tts_elevenlabs import TTSProvider, localize_builtin_en_prompt  # noqa: E402
from loona_core.providers.weather import LocationNotSet, WeatherProvider  # noqa: E402
from loona_core.ws_client import OP_TEXT, WebSocketClient  # noqa: E402
from web import local_tls  # noqa: E402


def make_cfg(state_dir: pathlib.Path, **over: Any) -> LoonaConfig:
    return load_config(None, overrides={"state_dir": str(state_dir), **over})


class TempDirCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name)


class TestMusicCommands(unittest.TestCase):
    def test_01_distinct_from_builtin_sing(self):
        # Built-in Sing phrases MUST return None so Loona's Sing animation stays intact!
        for phrase in [
            "cântă",
            "cântă ceva",
            "cântă-mi ceva",
            "cântă un cântec",
            "cântă o melodie",
            "cântă un colind",
            "cântăm un colind",
            "pune muzică",
            "sing",
            "sing a song",
            "sing for me",
            "caută mingea",
            "ce faci Loona",
            "desenează o pisică",
        ]:
            self.assertIsNone(parse_music_command(phrase), f"Should NOT intercept built-in/non-music phrase: {phrase!r}")

    def test_02_romanian_and_english_music_search_triggers(self):
        cases = [
            ("Loona, te rog caută melodia Smiley Acasă", ("play", "smiley acasa")),
            ("Caută pe net piesa Queen Bohemian Rhapsody", ("play", "queen bohemian rhapsody")),
            ("Pune melodia Despacito", ("play", "despacito")),
            ("Pune-mi piesa Sub pielea mea", ("play", "sub pielea mea")),
            ("Poți să-mi pui melodia Phoenix Fata verde te rog", ("play", "phoenix fata verde")),
            ("Redă Deschide ușa creștine", ("play", "deschide usa crestine")),
            ("Cântă melodia Vivaldi Spring", ("play", "vivaldi spring")),
            ("Descarcă melodia Eminem Lose Yourself", ("play", "eminem lose yourself")),
            ("Vreau să ascult melodia Carla's Dreams", ("play", "carla s dreams")),
            ("Pune muzică cu Smiley", ("play", "smiley")),
            ("Play song Bohemian Rhapsody", ("play", "bohemian rhapsody")),
            ("Search music Despacito", ("play", "despacito")),
            ("Pune ultima melodie", ("play_cached", "")),
            ("Pune muzică salvată", ("play_cached", "")),
            ("Următoarea melodie", ("play_next", "")),
        ]
        for phrase, expected in cases:
            got = parse_music_command(phrase)
            self.assertEqual(got, expected, f"Mismatch for {phrase!r}: got={got!r}")

    def test_03_voice_stop_triggers(self):
        for phrase in [
            "oprește muzica",
            "Loona stop muzica te rog",
            "închide muzica",
            "gata cu muzica",
            "oprește melodia",
            "stop the music",
            "pause music",
        ]:
            self.assertEqual(parse_music_command(phrase), ("stop", ""), f"Failed stop parse: {phrase!r}")

        # Generic "stop" / "taci" ONLY triggers music stop while music is actively playing!
        self.assertIsNone(parse_music_command("stop", is_playing=False))
        self.assertIsNone(parse_music_command("taci", is_playing=False))
        self.assertEqual(parse_music_command("stop", is_playing=True), ("stop", ""))
        self.assertEqual(parse_music_command("taci", is_playing=True), ("stop", ""))
        self.assertEqual(parse_music_command("oprește-te", is_playing=True), ("stop", ""))
        self.assertEqual(parse_music_command("oprește YouTube"), ("stop", ""))
        self.assertEqual(parse_music_command("stop youtube"), ("stop", ""))

    def test_03b_youtube_natural_romanian_and_english_triggers(self):
        cases = [
            ("Cântă ceva de pe YouTube cu Vaiana", ("play_youtube", "vaiana")),
            ("Loona, cântă ceva de pe YouTube cu Vaiana te rog", ("play_youtube", "vaiana")),
            ("Pune o melodie de pe YouTube cu Smiley", ("play_youtube", "smiley")),
            ("Cântă un colind de pe YouTube", ("play_youtube", "un colind")),
            ("Caută pe YouTube Moana", ("play_youtube", "moana")),
            ("Vreau ceva de Crăciun de pe YouTube", ("play_youtube", "craciun")),
            ("YouTube Vaiana", ("play_youtube", "vaiana")),
            ("Cântă-mi de pe YouTube Cât de departe voi merge", ("play_youtube", "cat de departe voi merge")),
            ("Play Moana on YouTube", ("play_youtube", "moana")),
            ("https://youtu.be/JAq7JJko5aM?si=test123", ("play_youtube", "https://youtu.be/JAq7JJko5aM?si=test123")),
        ]
        for phrase, expected in cases:
            got = parse_music_command(phrase)
            self.assertEqual(got, expected, f"YouTube parse mismatch for {phrase!r}: got={got!r}")

        # Informational questions or bare YouTube mentions must NOT start playback!
        for non_play in [
            "Ce este YouTube?",
            "Cum funcționează YouTube?",
            "Ai YouTube?",
            "YouTube",
            "Deschide YouTube",
            "Pune ceva de pe YouTube",
            "Cântă un colind",
        ]:
            self.assertIsNone(parse_music_command(non_play), f"Should NOT trigger YouTube playback for: {non_play!r}")


class FakeDance:
    """Records what MusicService asks of the dance; stands in for the native one."""

    def __init__(self, enabled: bool, style: str) -> None:
        self.enabled, self.style = enabled, style
        self.calls: List[str] = []

    def configure(self, *, enabled: Any = None, style: Any = None) -> Dict[str, Any]:
        self.enabled = self.enabled if enabled is None else enabled
        self.style = style or self.style
        return self.status()

    def status(self) -> Dict[str, Any]:
        return {"enabled": self.enabled, "style": self.style, "voice_paused": "pause_for_voice" in self.calls}

    def feed_pcm_energy(self, _rms: float) -> bool:
        return False

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda *a, **k: self.calls.append(name)


class TestMusicService(TempDirCase):
    def test_01_library_cache_and_lru(self):
        with tempfile.TemporaryDirectory() as td:
            mdir = pathlib.Path(td) / "music"
            lib = MusicLibrary(mdir, max_cache_mb=20)
            f1 = mdir / "yt_1_smiley_acasa.m4a"
            f1.write_bytes(b"ftypM4A " + b"\x00" * 50000)
            lib.upsert(
                {
                    "id": "yt_1",
                    "title": "Smiley - Acasa",
                    "artist": "Smiley",
                    "source": "youtube",
                    "source_id": "1",
                    "duration_sec": 220,
                    "file": f1.name,
                    "bytes": f1.stat().st_size,
                },
                query="Smiley Acasă",
            )
            # Cache hits with diacritics, without diacritics, and reordered tokens
            self.assertIsNotNone(lib.find_cached("Smiley Acasă"))
            self.assertIsNotNone(lib.find_cached("acasa smiley"))
            self.assertIsNone(lib.find_cached("Queen Bohemian Rhapsody"))
            # Reload from disk
            lib2 = MusicLibrary(mdir, max_cache_mb=20)
            self.assertEqual(len(lib2.list_tracks()), 1)
            self.assertTrue(lib2.delete("yt_1"))
            self.assertFalse(f1.exists())
            self.assertEqual(len(lib2.list_tracks()), 0)

    def test_dance_voice_ducking_and_saved_preferences(self) -> None:
        cfg = make_cfg(self.dir, music={"playback_backend": "mock", "mock_play_seconds": 5.0, "play_chimes": False,
                                        "announce_errors": False, "dance_enabled": True, "dance_style": "gentle"})
        svc = MusicService(cfg, dance_factory=FakeDance)
        song = cfg.music_dir / "yt_test_moana.m4a"
        song.write_bytes(b"ftypM4A " + b"\x00" * 20000)
        svc.library.upsert({"id": "yt_test", "title": "Vaiana", "artist": "Disney", "source": "youtube", "source_id": "test",
                            "duration_sec": 160, "file": song.name, "bytes": song.stat().st_size}, query="vaiana")
        svc.play_track_id("yt_test")
        time.sleep(0.3)
        self.assertTrue(svc.is_active())
        self.assertIn("start_session", svc.dance.calls)
        svc.duck_for_voice(5.0, reason="wakeword")
        self.assertTrue(svc.status()["voice_ducked"])
        self.assertIn("pause_for_voice", svc.dance.calls)
        svc.stop(reason="test_done")
        self.assertIn("stop_session", svc.dance.calls)

        svc.update_config(dance_enabled=True, dance_style="party", volume=0.85)
        again = MusicService(cfg, dance_factory=FakeDance)
        self.assertEqual((again.dance.style, again.dance.enabled), ("party", True))
        self.assertAlmostEqual(again.status()["volume"], 0.85, places=2)

    def test_a_typed_title_is_not_replaced_by_an_unrelated_one(self) -> None:
        safe = MusicDownloader._is_safe_query_rewrite
        self.assertFalse(safe("Satalana", "Moana - Baiană"))
        self.assertFalse(safe("Satalana", "Vaiana"))
        self.assertTrue(safe("satalena", "Satalana"))
        self.assertTrue(safe("Satalana", "Charmonix - Satalana"))

    def test_pick_next_and_prev_walk_full_library_stably(self) -> None:
        lib = MusicLibrary(self.dir / "music_order", max_cache_mb=20)
        ids = ["yt_a", "yt_b", "yt_c", "yt_d"]
        for i, tid in enumerate(ids):
            f = lib.music_dir / f"{tid}.m4a"
            f.write_bytes(b"ftypM4A " + b"\x00" * 4096)
            lib.upsert(
                {
                    "id": tid,
                    "title": f"Song {tid}",
                    "artist": "Test",
                    "source": "youtube",
                    "source_id": tid,
                    "duration_sec": 120,
                    "file": f.name,
                    "bytes": f.stat().st_size,
                    "downloaded_at": 1000 + i * 10,
                }
            )
        # Walk next across all tracks while mark_played() mutates last_played_at each step
        cur = "yt_d"
        visited = [cur]
        for _ in range(len(ids) - 1):
            nxt = lib.pick_next(cur)
            self.assertIsNotNone(nxt)
            cur = nxt["id"]
            lib.mark_played(cur)
            visited.append(cur)
        self.assertEqual(visited, ["yt_d", "yt_c", "yt_b", "yt_a"])
        # Wrap around forward and walk back with prev
        self.assertEqual(lib.pick_next("yt_a")["id"], "yt_d")
        self.assertEqual(lib.pick_prev("yt_d")["id"], "yt_a")
        self.assertEqual(lib.pick_prev("yt_b")["id"], "yt_c")

    def test_default_music_gestures_only_stop_on_fist(self) -> None:
        cfg = make_cfg(self.dir, music={"playback_backend": "mock", "play_chimes": False})
        svc = MusicService(cfg, dance_factory=FakeDance)
        ga = svc.status()["gesture_actions"]
        self.assertEqual(ga["stop"], ["fist"])
        self.assertEqual(ga["next"], [])
        self.assertEqual(ga["prev"], [])
        self.assertEqual(ga["vol_up"], [])
        self.assertEqual(ga["vol_down"], [])
        # Explicit customization still works via update_config
        svc.update_config(gesture_actions={"stop": ["fist"], "next": ["point_right"]})
        self.assertEqual(svc.status()["gesture_actions"]["next"], ["point_right"])


class TestRadioAndYouTube(unittest.TestCase):
    def test_voice_commands(self) -> None:
        self.assertEqual(parse_music_command("pune de pe youtube Queen Bohemian Rhapsody"), ("play_youtube", "queen bohemian rhapsody"))
        self.assertEqual(extract_youtube_id("https://music.youtube.com/watch?v=fJ9rUzIMcZQ&si=abc"), "fJ9rUzIMcZQ")
        self.assertIsNotNone(extract_youtube_url("Uite linkul https://youtu.be/bORzlBW5QFU"))
        for said, station in (("pune Radio ZU", "Radio ZU"), ("pornește Kiss FM", "Kiss FM"), ("pune radio de colinde", "Radio Colinde")):
            kind, query = parse_music_command(said)
            self.assertEqual((kind, resolve_radio_station(query)["name"]), ("play_radio", station))
        self.assertEqual(parse_music_command("oprește radioul"), ("stop", ""))
        self.assertGreaterEqual(len(list_radio_presets()), 10)

    def test_relay_passes_the_stream_through(self) -> None:
        sample = b"ID3" + b"\x00" * 4096

        class Upstream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                return

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "audio/mpeg")
                self.send_header("Content-Length", str(len(sample)))
                self.end_headers()
                self.wfile.write(sample)

        up = http.server.HTTPServer(("127.0.0.1", 0), Upstream)
        self.addCleanup(up.server_close)
        threading.Thread(target=up.handle_request, daemon=True).start()
        relay = LocalHTTPRadioRelay([f"http://127.0.0.1:{up.server_address[1]}/stream.mp3"], threading.Event())
        self.addCleanup(relay.close)
        with urllib.request.urlopen(relay.start(), timeout=4.0) as r:
            self.assertEqual(r.read(), sample)

    def test_relay_waits_for_a_slow_player(self) -> None:
        relay = LocalHTTPRadioRelay(["http://127.0.0.1:1/unreachable"], threading.Event())
        self.addCleanup(relay.close)
        relay.start()
        time.sleep(0.55)
        self.assertTrue(relay._thread is not None and relay._thread.is_alive())


def _make_fake_supertonic_worker(root: pathlib.Path) -> tuple:
    """Create an executable fake supertonic_worker (--serve) and model dir for fast deterministic tests."""
    bin_path = root / "supertonic_worker"
    model_dir = root / "model"
    (model_dir / "onnx").mkdir(parents=True, exist_ok=True)
    (model_dir / "voice_styles").mkdir(parents=True, exist_ok=True)
    (model_dir / "onnx" / "vocoder.onnx").write_bytes(b"fake")
    for v in ("F1", "F2", "M1"):
        (model_dir / "voice_styles" / f"{v}.json").write_text("{}")

    script = f"""#!{sys.executable}
import base64, json, sys
print(json.dumps({{"ready": True, "load_ms": 12.5, "rss_mb": 261.0, "threads": 3, "sample_rate": 44100}}), flush=True)
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    req = json.loads(line)
    if req.get("cmd") == "quit":
        print(json.dumps({{"ok": True, "bye": True}}), flush=True)
        break
    if req.get("cmd") == "ping":
        print(json.dumps({{"ok": True, "rss_mb": 261.0}}), flush=True)
        continue
    if req.get("text") == "FAIL_ME":
        print(json.dumps({{"ok": False, "error": "simulated worker error"}}), flush=True)
        continue
    pcm = b"\\x01\\x00" * 16000  # 1.0s of 16kHz s16le mono PCM
    print(json.dumps({{
        "ok": True,
        "voice": req.get("voice", "F1"),
        "lang": req.get("lang", "ro"),
        "steps": req.get("steps", 4),
        "total_ms": 420.0,
        "dp_ms": 5.0,
        "enc_ms": 20.0,
        "flow_ms": 280.0,
        "voc_ms": 115.0,
        "audio_s": 1.0,
        "rtf": 0.42,
        "rss_mb": 265.4,
        "pcm_bytes": len(pcm),
        "pcm16_b64": base64.b64encode(pcm).decode("ascii"),
    }}), flush=True)
"""
    bin_path.write_text(script, encoding="utf-8")
    bin_path.chmod(bin_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return str(bin_path), str(model_dir)


class TestLocalSwitchableTTS(unittest.TestCase):
    def test_01_live_switch_persistence_preload_unload_and_benchmark(self):
        with tempfile.TemporaryDirectory() as td:
            root = pathlib.Path(td)
            w_bin, m_dir = _make_fake_supertonic_worker(root)
            state_dir = root / "state"
            cfg = load_config(
                None,
                overrides={
                    "state_dir": str(state_dir),
                    "providers": {
                        "tts": {
                            "backend": "elevenlabs",
                            "supertonic_worker_bin": w_bin,
                            "supertonic_model_dir": m_dir,
                            "supertonic_voice": "F1",
                            "supertonic_steps": 4,
                            "supertonic_threads": 3,
                        }
                    },
                }
            )
            tts = TTSProvider(cfg)
            try:
                st = tts.status()
                self.assertEqual(st["backend"], "elevenlabs")
                self.assertTrue(st["supertonic"]["installed"])
                self.assertFalse(st["supertonic"]["running"])

                # Switch live to Supertonic F2 and preload
                st2 = tts.update_config(backend="supertonic", supertonic_voice="F2", supertonic_steps=3, preload=True)
                self.assertEqual(st2["backend"], "supertonic")
                self.assertEqual(st2["supertonic"]["voice"], "F2")
                self.assertEqual(st2["supertonic"]["steps"], 3)
                self.assertTrue(st2["supertonic"]["running"])
                self.assertAlmostEqual(st2["supertonic"]["rss_mb"], 261.0, places=1)

                # Synthesize SSML via Supertonic
                ssml = b"<speak version='1.0' xml:lang='en-US'>Bun\xc4\x83! Sunt Loona.</speak>"
                pcm, meta = tts.synthesize_ssml(ssml)
                self.assertEqual(len(pcm), 32000)
                self.assertEqual(meta["backend"], "supertonic")
                self.assertEqual(meta["voice"], "F2")

                # Silent benchmark
                b = tts.benchmark("Salut!", voice="F1", steps=4)
                self.assertTrue(b["ok"] and b["silent"])
                self.assertEqual(b["pcm_bytes"], 32000)
                self.assertEqual(b["meta"]["voice"], "F1")

                # Persistence across new TTSProvider instance
                cfg2 = load_config(
                    None,
                    overrides={
                        "state_dir": str(state_dir),
                        "providers": {
                            "tts": {
                                "backend": "elevenlabs",
                                "supertonic_worker_bin": w_bin,
                                "supertonic_model_dir": m_dir,
                            }
                        },
                    }
                )
                tts2 = TTSProvider(cfg2)
                try:
                    self.assertEqual(tts2.status()["backend"], "supertonic")
                    self.assertEqual(tts2.status()["supertonic"]["voice"], "F2")
                    self.assertEqual(tts2.status()["supertonic"]["steps"], 3)
                finally:
                    tts2.close()

                # Switching back to elevenlabs automatically unloads local worker RAM
                st3 = tts.update_config(backend="elevenlabs")
                self.assertEqual(st3["backend"], "elevenlabs")
                self.assertFalse(st3["supertonic"]["running"])
                self.assertEqual(st3["supertonic"]["rss_mb"], 0.0)
            finally:
                tts.close()


class TestLanguage(TempDirCase):
    def test_speech_and_chat_default_to_romanian(self) -> None:
        cfg = make_cfg(self.dir)
        lang = cfg.language
        self.assertEqual(lang["default"], "ro")
        msgs = chat_gemini.apply_default_language_messages(
            [{"role": "system", "content": "You are an intelligent pet robot dog named loona."}, {"role": "user", "content": "How are you?"}], lang)
        self.assertIn("Romanian", msgs[0]["content"])
        self.assertIn("{joy}", msgs[0]["content"])
        summary = [{"role": "user", "content": "Extract memory_summary and important_events as JSON"}]
        self.assertEqual(chat_gemini.apply_default_language_messages(summary, lang), summary)
        self.assertEqual(tts_elevenlabs._select_voice_id(cfg.providers["tts"], lang, "en-US", "en-US-AvaNeural"),
                         (cfg.providers["tts"]["default_voice_id"], "ro"))

    def test_builtin_english_prompts_are_spoken_in_romanian(self) -> None:
        text, changed = localize_builtin_en_prompt("Sorry, I didn't hear you clearly.", "ro")
        self.assertTrue(changed)
        self.assertIn("nu te-am auzit", text.lower())
        text, changed = localize_builtin_en_prompt(
            "The weather today is sunny. The minimum temperature is 2 degrees Celsius. The maxmum temperature is 10 degrees Celsius.", "ro")
        self.assertTrue(changed)
        for part in ("Vremea azi", "2 grade", "10 grade"):
            self.assertIn(part, text)
        self.assertEqual(localize_builtin_en_prompt("Salut, mă bucur să te văd!", "ro"), ("Salut, mă bucur să te văd!", False))

    def test_transcripts_lose_sound_tags(self) -> None:
        for raw, clean in (("[zgomot]", ""), ("[sunet de apă] [zgomot pe fundal]", ""), ("[sunet de pisică] Bună Loona!", "Bună Loona!"), ("...", "")):
            self.assertEqual(clean_stt_transcript(raw), clean)


class TestIntents(TempDirCase):
    def test_romanian_commands_reach_the_right_intent(self) -> None:
        eng = LocalIntentEngine(make_cfg(self.dir, providers={"resolve_intent": {"backend": "exact"}, "agent_intent": {"backend": "heuristic"}}))
        for phrase in ("Gata", "Gata, la revedere!", "Pa, Loona", "Oprește-te", "Ieși din chat", "Nu mai vorbim", "Stop", "Exit chat"):
            self.assertEqual(eng.resolve_intent(phrase)["data"]["intent"], "EndGPT", phrase)
        for phrase, expected in (
            ("Plimbă-te pe aici", "ComeForward"),
            ("Poți să te plimbi pe aici?", "ComeForward"),
            ("Loona, te rog vino aici", "ComeForward"),
            ("Poți să vii aici?", "ComeForward"),
            ("Fă-te mort!", "PlayDead"),
            ("Poți să te faci mort?", "PlayDead"),
            ("Poți să spui o poveste?", "TellStory"),
            ("Poți să-mi spui o poveste?", "TellStory"),
            ("Cum e vremea azi?", "Weather"),
            ("Fă ca o pisică", "Cat"),
            ("Poți să faci ca o pisică?", "Cat"),
            ("Fă un spectacol", "Show"),
            ("Poți să cânți ceva?", "Sing"),
            ("Du-te la încărcat", "GoToCharge"),
            ("Bate palma", "FistBump"),
            ("Câtă baterie ai?", "PowerDisplay"),
            ("Oprește-te de tot", "PowerOff"),
            ("Ce faci, Loona?", ""),  # normal Romanian greeting stays in chat!
            ("I like a cat", ""),  # type=0 negative counter-example must NOT fire Cat!
            ("It's pretty clear", ""),  # filler must NOT false-fire Advise!
            ("Desenează un Moș Crăciun", ""),  # draw_agent owns this, not Christmas animation!
            ("Ce țin în mână?", ""),  # visual_tool owns this!
        ):
            self.assertEqual(eng.resolve_intent(phrase)["data"]["intent"], expected, phrase)


class TestSongSearch(TempDirCase):
    def test_choices_for_an_artist_certainty_for_a_song(self) -> None:
        dl = MusicService(make_cfg(self.dir)).downloader
        hits = {
            "smiley": [("Smiley - Acasa", "HaHaHa Production"), ("Smiley - Vals", "HaHaHa Production")],
            "queen bohemian rhapsody": [("Queen - Bohemian Rhapsody (Official Video)", "Queen Official"),
                                        ("Bohemian Rhapsody Piano Cover", "Piano Man")],
        }

        def fake(query: str, limit: int = 6) -> List[Dict[str, Any]]:
            return [{"source_id": str(i) * 11, "id": f"yt_{i}", "title": t, "artist": a, "duration_sec": 200, "url": f"https://youtu.be/{i}"}
                    for i, (t, a) in enumerate(hits[query.lower()])][:limit]

        with mock.patch.object(dl, "search_youtube", fake):
            some, sure = dl.search_with_confidence("Smiley"), dl.search_with_confidence("Queen Bohemian Rhapsody")
        self.assertEqual(([c["choice"] for c in some["candidates"]], some["high_confidence_match"]), ([1, 2], False))
        self.assertTrue(sure["high_confidence_match"])

    def test_sound_that_can_not_be_decoded_is_reported(self) -> None:
        for name in ("ffmpeg", "aplay"):
            exe = self.dir / "bin" / name
            exe.parent.mkdir(exist_ok=True)
            exe.write_text("#!/bin/sh\nexit 1\n", encoding="ascii")
            exe.chmod(0o755)
        svc = MusicService(make_cfg(self.dir / "state", music={"playback_backend": "alsa_loop2jack", "play_chimes": False}))
        song = svc.library.music_dir / "yt_junk.m4a"
        song.write_bytes(b"junk" * 1000)
        svc.library.upsert({"id": "yt_junk", "title": "Junk", "artist": "", "source": "youtube", "source_id": "junk",
                            "duration_sec": 5, "file": song.name, "bytes": song.stat().st_size}, query="junk")
        with mock.patch.dict(os.environ, {"PATH": f"{self.dir / 'bin'}:{os.environ['PATH']}"}):
            svc.play_track_id("yt_junk")
            deadline = time.monotonic() + 5
            while svc.is_active() and time.monotonic() < deadline:
                time.sleep(0.05)
            time.sleep(0.1)
        self.assertIn("Nu am putut reda", svc.status()["last_error"])


class TestWebSearch(unittest.TestCase):
    def test_only_fresh_facts_are_searched(self) -> None:
        def ask(*msgs: str) -> bool:
            return chat_gemini.needs_live_web_search([{"role": "user", "content": m} for m in msgs])

        self.assertTrue(ask("Care sunt ultimele știri de azi?"))
        self.assertTrue(ask("Cât este cursul euro azi?"))
        self.assertTrue(ask("What is the latest news today?"))
        self.assertFalse(ask("Salut Loona, ce mai faci?"))
        self.assertFalse(chat_gemini.needs_live_web_search(
            [{"role": "system", "content": "memory_summary"}, {"role": "user", "content": "ultimele stiri"}]))
        body = chat_gemini._build_gemini_body({"messages": [{"role": "user", "content": "Caută pe net ultimele știri din România"}]},
                                              "gemini-3.6-flash", {"enable_web_search": True, "gemini_thinking_level": "minimal"})
        self.assertEqual(body.get("tools"), [{"google_search": {}}])

    def test_sources_are_listed_once(self) -> None:
        chunks = [{"web": {"uri": u, "title": t}} for u, t in (
            ("https://news.example/1", "Știri Azi"), ("https://news.example/1", "Duplicate"), ("https://bnr.example/curs", "Curs BNR"))]
        got = chat_gemini._extract_grounding_sources({"candidates": [{"groundingMetadata": {"groundingChunks": chunks}}]})
        self.assertEqual([s["title"] for s in got], ["Știri Azi", "Curs BNR"])


class TestStories(TempDirCase):
    def test_a_two_chapter_story(self) -> None:
        class Offline:  # no chat and no drawing: the built-in chapters are used
            def __getattr__(self, name: str) -> Any:
                def fail(*_a: Any, **_k: Any) -> Any:
                    raise OSError("offline")
                return fail

        svc = StoryService(make_cfg(self.dir), Offline(), Offline())
        story = svc.start_story(theme="un dragon prietenos", hero="Loona", age=7, max_chapters=2, speak=False, show_on_screen=False)
        self.assertEqual((len(story["chapters"]), len(story["chapters"][0]["choices"])), (1, 3))
        ended = svc.continue_story(story["id"], story["chapters"][0]["choices"][0], speak=False, show_on_screen=False)
        self.assertTrue(ended["completed"])
        self.assertTrue(ended["chapters"][1]["is_ending"])
        again = StoryService(make_cfg(self.dir), Offline(), Offline())
        self.assertEqual([s["id"] for s in again.list_stories()], [story["id"]])
        self.assertTrue(again.delete_story(story["id"]))
        self.assertEqual(again.list_stories(), [])


class TestWeather(TempDirCase):
    def test_no_place_or_no_network_never_invents_a_weather(self) -> None:
        cfg = make_cfg(self.dir)
        cfg.providers["weather"]["backend"] = "open_meteo"
        cfg.location.update({"city": "", "lat": None, "lng": None})
        with self.assertRaises(LocationNotSet):
            WeatherProvider(cfg).current_and_forecast(include_forecast=True)
        cfg.location.update({"city": "Paris", "lat": 48.85, "lng": 2.35})
        with mock.patch("loona_core.providers.weather.http_request", side_effect=OSError("offline")):
            with self.assertRaises(OSError):
                WeatherProvider(cfg).current_and_forecast(include_forecast=True)


class TestMemory(TempDirCase):
    def test_turns_and_notes_survive_a_restart(self) -> None:
        path = self.dir / "memory.json"
        mem = ConversationMemory(path)
        mem.add_turn("user", "Mâine mergem la munte cu telecabina!")
        mem.add_note("Lui Ana îi place piesa din Vaiana", category="family")
        again = ConversationMemory(path)
        self.assertIn("telecabina", again.format_for_prompt())
        self.assertIn("Vaiana", again.format_for_prompt())
        again.clear(clear_notes=False)
        left = ConversationMemory(path).summary()
        self.assertEqual((left["turn_count"], left["note_count"]), (0, 1))


class TestStateFiles(TempDirCase):
    def test_a_damaged_file_is_kept_aside_not_erased(self) -> None:
        path = self.dir / "memory.json"
        ConversationMemory(path).add_note("Ne place marea", category="family")
        whole = path.read_text(encoding="utf-8")
        path.write_text(whole[:-8], encoding="utf-8")  # what a power cut may leave
        ConversationMemory(path).add_turn("user", "Salut")
        self.assertIn("Ne place marea", (self.dir / "memory.json.bad").read_text(encoding="utf-8"))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["turns"][0]["text"], "Salut")

    def test_a_failed_save_leaves_the_old_file_and_nothing_else(self) -> None:
        path = self.dir / "x.json"
        save_json(path, {"a": 1})
        with self.assertRaises(TypeError):
            save_json(path, {"a": object()})
        self.assertEqual((load_json(path), [p.name for p in self.dir.iterdir()]), ({"a": 1}, ["x.json"]))
        self.assertIsNone(load_json(self.dir / "none.json"))


class TestLogs(TempDirCase):
    def test_lines_from_before_the_clock_was_set_survive_the_rotation(self) -> None:
        log = RotatingFileLog(self.dir, "intentd.log")
        log.write_raw_line("the reason of the crash")
        os.utime(str(self.dir / "intentd.log"), (100, 100))  # the robot wakes up in 1970
        with log._lock:
            log._rotate_locked(time.time())
        kept = [p for p in self.dir.iterdir() if p.name.startswith("intentd.log.")]
        self.assertEqual([p.read_text(encoding="utf-8").strip() for p in kept], ["the reason of the crash"])

    def test_only_our_own_logs_can_be_read(self) -> None:
        (self.dir / "logs").mkdir()
        (self.dir / "other.log").write_text("2026-01-01 00:00:00.000 [INFO ] [x] private\n", encoding="utf-8")
        for name in ("../other", str(self.dir / "other")):
            self.assertEqual(query_logs(self.dir / "logs", component=name)["entries"], [])


class TestWebSocketClient(unittest.TestCase):
    def test_a_slow_network_does_not_break_a_frame(self) -> None:
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        a.settimeout(0.05)  # what the reading thread sets on the shared socket
        data = b"x" * 3_000_000
        got: List[int] = []

        def slow_reader() -> None:
            time.sleep(0.4)
            while sum(got) < len(data):
                got.append(len(b.recv(65536)))

        th = threading.Thread(target=slow_reader, daemon=True)
        th.start()
        WebSocketClient._sendall_raw(a, data, deadline_s=10.0)
        th.join(timeout=5.0)
        self.assertEqual(sum(got), len(data))

    def test_fragments_and_ping(self) -> None:
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)
        seen: List[Any] = []

        def frame(op: int, data: bytes, fin: bool = True) -> bytes:
            return bytes([(0x80 if fin else 0) | op, len(data)]) + data

        def client_frame(rd: Any) -> Any:
            h = rd.read(2)
            n = h[1] & 0x7F
            if n == 126:
                n = struct.unpack("!H", rd.read(2))[0]
            mask = rd.read(4)
            return h[0] & 0x0F, bool(h[1] & 0x80), bytes(b ^ mask[i & 3] for i, b in enumerate(rd.read(n)))

        def serve() -> None:
            conn, _ = srv.accept()
            with conn, conn.makefile("rb") as rd:
                key = ""
                while True:
                    line = rd.readline().decode("latin-1").strip()
                    if not line:
                        break
                    if line.lower().startswith("sec-websocket-key:"):
                        key = line.split(":", 1)[1].strip()
                accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())
                seen.append(client_frame(rd))
                conn.sendall(frame(0x1, b'{"setup', fin=False) + frame(0x9, b"hi") + frame(0x0, b'Complete":{}}'))
                seen.append(client_frame(rd))

        th = threading.Thread(target=serve, daemon=True)
        th.start()
        ws = WebSocketClient(f"ws://127.0.0.1:{srv.getsockname()[1]}/ws")
        ws.connect()
        self.addCleanup(ws.close)
        ws.send_json({"setup": {"model": "models/test"}})
        op, data = ws.recv(timeout=3.0)
        self.assertEqual((op, json.loads(data.decode("utf-8"))), (OP_TEXT, {"setupComplete": {}}))
        th.join(timeout=3.0)
        self.assertEqual(json.loads(seen[0][2].decode("utf-8")), {"setup": {"model": "models/test"}})
        self.assertEqual(seen[1], (0xA, True, b"hi"))  # the ping in the middle of the message was answered

    def test_a_pause_inside_a_message_does_not_lose_our_place(self) -> None:
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        ws = WebSocketClient("ws://127.0.0.1/ws")
        ws._sock = a

        def serve() -> None:
            b.sendall(b"\x81\x05he")
            time.sleep(0.6)
            b.sendall(b"llo\x01\x02wo")  # and a second message in two pieces, with a pause between them
            time.sleep(0.6)
            b.sendall(b"\x80\x03rld")

        th = threading.Thread(target=serve, daemon=True)
        th.start()
        self.assertEqual([ws.recv(timeout=0.3), ws.recv(timeout=0.3)], [(OP_TEXT, b"hello"), (OP_TEXT, b"world")])
        with self.assertRaises(socket.timeout):
            ws.recv(timeout=0.1)  # nothing new: just the end of the wait
        th.join(timeout=5.0)

    def test_pinned_address_keeps_the_host_name(self) -> None:
        c = _PinnedIPHTTPConnection("example.com", 80, connect_ip="127.0.0.1", timeout=2.0)
        self.assertEqual((c.host, c._connect_ip), ("example.com", "127.0.0.1"))


@unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
class TestLocalCertificate(TempDirCase):
    def handshake(self, cert: pathlib.Path, key: pathlib.Path, name: str) -> Dict[str, Any]:
        """Connect the way a phone does: trusting only the downloaded certificate and checking the address."""
        sctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        sctx.load_cert_chain(str(cert), str(key))
        cctx = ssl.create_default_context(cafile=str(self.dir / local_tls.CA_CERT))
        a, b = socket.socketpair()
        with a, b:
            a.settimeout(5.0)
            b.settimeout(5.0)

            def serve() -> None:
                try:
                    with sctx.wrap_socket(a, server_side=True) as s:
                        s.recv(1)
                except (OSError, ssl.SSLError):
                    pass

            th = threading.Thread(target=serve, daemon=True)
            th.start()
            with cctx.wrap_socket(b, server_hostname=name) as c:
                info = c.getpeercert()
                c.sendall(b"x")
            th.join(timeout=5.0)
        return info

    def test_a_phone_that_installed_it_accepts_the_page(self) -> None:
        cert, key, fresh = local_tls.ensure_server_cert(self.dir, "192.168.1.50")
        self.assertTrue(fresh)
        for name in ("192.168.1.50", "loona.local"):
            self.handshake(cert, key, name)
        with self.assertRaises(ssl.SSLCertVerificationError):
            self.handshake(cert, key, "192.168.1.51")
        info = self.handshake(cert, key, "loona.local")
        days = (ssl.cert_time_to_seconds(info["notAfter"]) - ssl.cert_time_to_seconds(info["notBefore"])) / 86400
        self.assertLessEqual(days, 825)  # iPhones refuse longer ones
        for f in self.dir.glob("*.key"):
            self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o600, f.name)

    def test_only_a_new_address_makes_a_new_certificate(self) -> None:
        cert, _key, _ = local_tls.ensure_server_cert(self.dir, "192.168.1.50")
        ca, first = (self.dir / local_tls.CA_CERT).read_bytes(), cert.read_bytes()
        self.assertFalse(local_tls.ensure_server_cert(self.dir, "192.168.1.50")[2])
        self.assertEqual(cert.read_bytes(), first)
        cert, key, fresh = local_tls.ensure_server_cert(self.dir, "192.168.1.77")
        self.assertTrue(fresh)
        self.assertEqual((self.dir / local_tls.CA_CERT).read_bytes(), ca)  # phones keep trusting it
        self.handshake(cert, key, "192.168.1.77")

    def test_a_key_of_another_certificate_is_replaced(self) -> None:
        cert, key, _ = local_tls.ensure_server_cert(self.dir, "192.168.1.50")
        local_tls._openssl("genrsa", "-out", str(key), "2048")  # a power cut between the two files
        cert, key, fresh = local_tls.ensure_server_cert(self.dir, "192.168.1.50")
        self.assertTrue(fresh)
        self.handshake(cert, key, "192.168.1.50")

    def test_a_radio_with_its_own_certificate_still_plays(self) -> None:
        cert, key, _ = local_tls.ensure_server_cert(self.dir, "127.0.0.1")

        class Radio(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a: Any) -> None:
                pass

            def do_GET(self) -> None:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"music")

        srv = http.server.HTTPServer(("127.0.0.1", 0), Radio)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(cert), str(key))
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        relay = LocalHTTPRadioRelay([f"https://127.0.0.1:{srv.server_address[1]}/"], threading.Event())
        self.addCleanup(relay.close)
        with urllib.request.urlopen(relay.start(), timeout=10) as r:
            self.assertEqual(r.read(), b"music")

    def test_the_web_app_serves_https_and_the_certificate(self) -> None:
        from web.loona_webapp import LoonaWebApp

        def free_port() -> int:
            with socket.create_server(("127.0.0.1", 0)) as s:
                return s.getsockname()[1]

        cfg_file = self.dir / "config.json"
        cfg_file.write_text(json.dumps({"state_dir": str(self.dir / "state")}), encoding="utf-8")
        port, tls_port = free_port(), free_port()
        with mock.patch("web.loona_webapp._detect_lan_ip", return_value="127.0.0.1"):
            app = LoonaWebApp(host="127.0.0.1", port=port, https_port=tls_port, mock_providers=True, log_dir=self.dir / "logs",
                              config_path=str(cfg_file), hald_socket=str(self.dir / "h"), perc_socket=str(self.dir / "p"),
                              intent_socket=str(self.dir / "i"))
            app.start()
            self.addCleanup(app.stop)
            for _ in range(100):
                if app._httpsd is not None:
                    break
                time.sleep(0.1)
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/ca.pem", timeout=5.0) as r:
                self.assertEqual(r.headers["Content-Type"], "application/x-x509-ca-cert")
                ca = r.read()
            self.assertIn(b"BEGIN CERTIFICATE", ca)
            self.assertNotIn(b"PRIVATE", ca)
            ctx = ssl.create_default_context(cadata=ca.decode("ascii"))
            with urllib.request.urlopen(f"https://127.0.0.1:{tls_port}/health", timeout=5.0, context=ctx) as r:
                self.assertTrue(json.loads(r.read())["ok"])


if __name__ == "__main__":
    unittest.main()
