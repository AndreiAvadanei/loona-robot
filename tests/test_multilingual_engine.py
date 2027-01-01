#!/usr/bin/env python3
"""Comprehensive end-to-end regression and feature test suite for Loona's universal
multilingual architecture (36 full UI+NLU packs + 75+ TinyASR/Cloud languages +
Supertonic 3 / ElevenLabs routing + live TH1520 wake phrases + WebApp/Intentd persistence).
"""

import datetime
import gzip
import hashlib
import http.server
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

HAL_DIR = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HAL_DIR))

from intent.hald_client import HaldClient
from intent.intent_mapper import IntentMapper
from intent.loona_intentd import LoonaIntentDaemon
from intent.stt_tinyasr import TinyASRLocalSTT, TinyASRModelManager, TinyLIDDetector
from loona_core.config import load_config
from loona_core.intent_engine import LocalIntentEngine
from loona_core.languages import (
    FULL_PACK_LANGUAGES,
    LANGUAGE_REGISTRY,
    LanguageSettingsStore,
    get_language,
    list_languages,
    resolve_lang_code,
)
from loona_core.locale_loader import clear_locale_cache, get_locale_pack
from loona_core.providers.chat_gemini import apply_default_language_messages, needs_live_web_search
from loona_core.providers.music_service import MusicService
from loona_core.providers.radio_service import list_radio_presets
from loona_core.providers.story_service import StoryService
from loona_core.providers.stt_elevenlabs import STTProvider
from loona_core.providers.tts_elevenlabs import TTSProvider, localize_builtin_en_prompt
from loona_core.providers.tts_supertonic import (
    SUPERTONIC_LANGUAGES,
    SUPERTONIC_VOICES,
    normalize_supertonic_lang,
)
from loona_core.spatial.spatial_chat import furniture_asked
from loona_core.text_lang import norm_lang, text_lang
from loona_core.text_norm import (
    ascii_fold_for_lcd,
    clean_tts_text,
    fold_diacritics,
    fold_latin_strokes,
    normalize_for_match,
    script_bucket,
)
from loona_core.wake_phonemes import (
    LANGUAGE_WAKE_PHRASES,
    MAX_TH1520_PAYLOAD_BYTES,
    compose_wake_phrases,
    estimate_payload_bytes,
    text_to_th1520_phonemes,
    validate_phonemes,
)
from tools.i18n_validate import validate_all
from web.loona_webapp import LoonaWebApp
from web.screen_renderer import render_message_card


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_socket(path: str, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(path):
            try:
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(0.5)
                s.connect(path)
                s.close()
                return True
            except OSError:
                pass
        time.sleep(0.05)
    return False


def _http_json(url: str, *, method: str = "GET", payload=None, timeout: float = 8.0):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        exc.close()
        try:
            parsed = json.loads(body)
        except Exception:
            parsed = {"raw": body}
        return exc.code, parsed


class TestMultilingualCoreAndPacks(unittest.TestCase):
    def test_strict_validator_all_36_packs(self):
        errors = validate_all(strict_all_36=True)
        self.assertEqual(errors, [], f"i18n_validate --strict errors: {errors[:10]}")

    def test_registry_coverage_and_aliases(self):
        self.assertEqual(len(FULL_PACK_LANGUAGES), 36)
        self.assertGreaterEqual(len(LANGUAGE_REGISTRY), 75)
        self.assertEqual(resolve_lang_code("pl-PL"), "pl")
        self.assertEqual(resolve_lang_code("zh-CN"), "zh")
        self.assertEqual(resolve_lang_code("no"), "nb")
        self.assertEqual(resolve_lang_code("iw"), "he")
        self.assertEqual(resolve_lang_code("ro_RO"), "ro")
        self.assertEqual(resolve_lang_code("unknown-xx", default="ro"), "ro")
        langs = list_languages()
        self.assertEqual(len(langs), len(LANGUAGE_REGISTRY))
        for code in FULL_PACK_LANGUAGES:
            prof = get_language(code)
            self.assertTrue(prof.has_full_pack, code)
            self.assertTrue(prof.native_name, code)
            self.assertTrue(prof.iso639_3, code)

    def test_unicode_folding_and_script_buckets(self):
        self.assertEqual(fold_latin_strokes("Łódź ł"), "Lódź l")
        self.assertEqual(fold_diacritics("Łódź ł"), "Lodz l")
        self.assertEqual(normalize_for_match("Cześć Łódź! Włącz muzykę"), "czesc lodz wlacz muzyke")
        self.assertEqual(normalize_for_match("Grüße Straße"), "grusse strasse")
        self.assertEqual(normalize_for_match("Đakovo đ"), "dakovo d")
        self.assertEqual(normalize_for_match("Øresund Æble Cœur"), "oresund aeble coeur")
        self.assertEqual(normalize_for_match("İstanbul ışık"), "istanbul isik")
        # Non-Latin scripts stay intact, including Kanji-first Japanese, NFD Kana/Hangul, Halfwidth Katakana, & Arabic/Hindi punct
        import unicodedata
        self.assertIn("こんにちは", normalize_for_match("こんにちは！"))
        self.assertIn("안녕", normalize_for_match("안녕 루나!"))
        self.assertEqual(script_bucket("こんにちは"), "kana")
        self.assertEqual(script_bucket("今日天気はどう？"), "kana")
        self.assertEqual(script_bucket("音楽を流して"), "kana")
        self.assertEqual(script_bucket("ｶﾞｷﾞｸﾞ ﾙｰﾅ"), "kana")
        self.assertEqual(normalize_for_match("ｶﾞｷﾞｸﾞ ﾙｰﾅ"), "ガギグ ルーナ")
        self.assertEqual(normalize_for_match(unicodedata.normalize("NFD", "がぎぐげご")), "がぎぐげご")
        self.assertEqual(normalize_for_match(unicodedata.normalize("NFD", "안녕하세요")), "안녕하세요")
        self.assertEqual(normalize_for_match("مَرْحَبًا لُـــونَا، كَيْفَ حَالُكِ؟"), "مرحبا لونا كيف حالك")
        self.assertEqual(normalize_for_match("नमस्ते।"), "नमस्ते")
        self.assertEqual(script_bucket("안녕하세요"), "hangul")
        self.assertEqual(script_bucket("你好世界"), "cjk")
        self.assertEqual(script_bucket("مرحبا"), "arabic")
        self.assertEqual(script_bucket("שלום"), "hebrew")
        self.assertEqual(script_bucket("नमस्ते"), "devanagari")
        self.assertEqual(script_bucket("สวัสดี"), "thai")
        self.assertEqual(script_bucket("Γεια σου"), "greek")
        self.assertEqual(script_bucket("Привіт"), "cyrillic")
        self.assertEqual(ascii_fold_for_lcd("Cześć Łódź! 21°C", allowed="°"), "CZESC LODZ! 21°C")
        self.assertIn("Łódź", clean_tts_text("  Cześć\tŁódź!  "))

    def test_language_settings_store_persistence_and_default_ro(self):
        with tempfile.TemporaryDirectory() as td:
            store = LanguageSettingsStore(td)
            snap = store.get()
            # Existing robots without language_settings.json MUST stay on "ro"
            self.assertEqual(snap["default_language"], "ro")
            self.assertEqual(snap["effective_ui_language"], "ro")

            upd = store.update(
                default_language="pl",
                secondary_languages=["en", "ro"],
                ui_language="pl",
                auto_detect_speech=True,
                custom_wake_phrases=[{"label": "Servus Loona", "phonemes": "s eh r v uw s l uw n ah"}],
            )
            self.assertEqual(upd["default_language"], "pl")
            self.assertEqual(upd["effective_ui_language"], "pl")
            self.assertTrue(upd["auto_detect_speech"])
            self.assertTrue(any(p.get("custom") for p in upd["wake_phrases"]))

            # Reload from disk in a brand-new store instance (simulating daemon restart)
            store2 = LanguageSettingsStore(td)
            snap2 = store2.get()
            self.assertEqual(snap2["default_language"], "pl")
            self.assertEqual(snap2["secondary_languages"], ["en", "ro"])
            self.assertEqual(snap2["ui_language"], "pl")
            self.assertTrue(snap2["auto_detect_speech"])
            self.assertEqual(len(snap2["custom_wake_phrases"]), 1)

    def test_locale_packs_runtime_spot_checks(self):
        clear_locale_cache()
        sample_dt = datetime.datetime(2026, 6, 15, 14, 5)
        for code in ("ro", "en", "pl", "de", "fr", "es", "ja", "ko", "zh", "ar", "he", "hi", "th", "ru", "uk", "el", "tr", "vi"):
            pack = get_locale_pack(code)
            self.assertEqual(pack.code, code)
            self.assertTrue(pack.format_time(sample_dt), code)
            self.assertTrue(pack.format_distance(2.3), code)
            self.assertTrue(pack.wmo_text("Clear sky"), code)
            self.assertGreaterEqual(len(pack.extra_acts), 50, code)
            self.assertGreaterEqual(len(pack.objects), 67, code)
            self.assertGreaterEqual(len(pack.radio_presets), 2, code)


class TestMultilingualDetectionAndNLU(unittest.TestCase):
    def test_detect_text_lang_across_scripts_and_diacritics(self):
        cases = [
            ("Bună dimineața, ce faci?", "ro", "ro"),
            ("Good morning, how are you?", "ro", "en"),
            ("Cześć Loona, włącz muzykę proszę!", "pl", "pl"),
            ("Guten Morgen, wie geht es dir?", "de", "de"),
            ("Bonjour Loona, raconte une histoire!", "fr", "fr"),
            ("こんにちはルナ、元気ですか？", "ro", "ja"),
            ("안녕하세요 루나, 음악 틀어줘!", "ro", "ko"),
            ("你好露娜，今天天气怎么样？", "ro", "zh"),
            ("مرحبا لونا، كيف حالك؟", "ro", "ar"),
            ("שלום לונה, מה שלומך?", "ro", "he"),
            ("नमस्ते लूना, आज का मौसम कैसा है?", "ro", "hi"),
            ("สวัสดีลูน่า วันนี้อากาศเป็นอย่างไร", "ro", "th"),
            ("Γεια σου Λούνα, τι κάνεις;", "ro", "el"),
            ("Привіт Луна, яка сьогодні погода?", "ro", "uk"),
            ("Привет Луна, какая сегодня погода?", "ro", "ru"),
            ("今日天気はどう？", "ro", "ja"),
            ("音楽を流して", "ro", "ja"),
            ("Dobrý den, jaký je dnes čas?", "ro", "cs"),
            ("Dobrý deň, aký je čas?", "ro", "sk"),
            ("Como estão as informações hoje?", "ro", "pt"),
            ("Õhtu on käes, mängi muusikat!", "ro", "et"),
            ("Labas, ką darai?", "ro", "lt"),
            ("İstanbul", "ro", "tr"),
        ]
        for text, default, expected in cases:
            got = text_lang(text, default=default)
            self.assertEqual(got, expected, f"text={text!r} default={default} got={got}")
        self.assertEqual(norm_lang("pl-PL"), "pl")

    def test_polish_and_ro_en_intent_routing_zero_regression(self):
        cfg = load_config(None, create_dirs=False)
        eng = LocalIntentEngine(cfg)
        eng.reload_languages(["pl", "ro", "en"])
        # RO & EN baseline untouched
        m_en = eng.resolve_intent("go to sleep")
        self.assertEqual(m_en.get("data", {}).get("intent"), "Sleep")
        m_ro = eng.resolve_intent("culcă-te la somn")
        self.assertEqual(m_ro.get("data", {}).get("intent"), "Sleep")

        # Polish commands match cleanly even with Ł/ł and diacritics
        m_pl_sleep = eng.resolve_intent("idź spać")
        self.assertEqual(m_pl_sleep.get("data", {}).get("intent"), "Sleep")
        m_pl_dance = eng.resolve_intent("zatańcz dla mnie")
        self.assertEqual(m_pl_dance.get("data", {}).get("intent"), "Dance")

        # Extra acts work in RO, EN, and PL
        self.assertEqual(eng.match_extra_act("cântă podul de piatră"), "SongPodulDePiatra")
        self.assertEqual(eng.match_extra_act("sing the stone bridge"), "SongPodulDePiatra")
        self.assertEqual(eng.match_extra_act("zaśpiewaj kamienny most"), "SongPodulDePiatra")

        # IntentMapper shortcuts & negations in Polish and Romanian
        mapper = IntentMapper(languages=["pl", "ro", "en"])
        self.assertEqual(mapper.map_intent("głośniej", "").kind, "local_volume")
        self.assertEqual(mapper.map_intent("ciszej", "").kind, "local_volume")
        self.assertEqual(mapper.map_intent("która godzina", "").kind, "local_time")
        self.assertEqual(mapper.map_intent("jaka jest pogoda", "").kind, "local_weather")
        a_vol = mapper.map_intent("ustaw głośność na 65", "")
        self.assertEqual(a_vol.kind, "local_volume")
        self.assertEqual(a_vol.params.get("set"), 65)
        # RO shortcuts still work 100%
        self.assertEqual(mapper.map_intent("mai tare", "").kind, "local_volume")
        self.assertEqual(mapper.map_intent("cât e ceasul", "").kind, "local_time")
        # Negations guard against accidental action execution
        self.assertEqual(mapper.map_intent("nie śpij", "Sleep", 0.9).kind, "chat")
        self.assertEqual(mapper.map_intent("nu dormi", "Sleep", 0.9).kind, "chat")

    def test_domain_services_multilingual(self):
        # Spatial furniture extraction in Polish & Romanian
        self.assertEqual(furniture_asked(normalize_for_match("idź do kanapy"), lang="pl"), ("go", "couch"))
        self.assertEqual(furniture_asked(normalize_for_match("du-te la canapea"), lang="ro"), ("go", "couch"))

        # Radio presets per language
        pl_stations = list_radio_presets(lang="pl")
        self.assertGreaterEqual(len(pl_stations), 4)
        self.assertTrue(any(s.get("country") == "PL" for s in pl_stations))
        ro_stations = list_radio_presets(lang="ro")
        self.assertTrue(any(s.get("country") == "RO" for s in ro_stations))

        # Music & Story triggers in Polish and Romanian
        with tempfile.TemporaryDirectory() as td:
            cfg = load_config(None, create_dirs=False)
            cfg.state_dir = pathlib.Path(td)
            music = MusicService(cfg)
            music.set_languages(["pl", "ro", "en"])
            self.assertIsNotNone(music.intercept_voice_text("zatrzymaj muzykę"))
            self.assertIsNotNone(music.intercept_voice_text("oprește muzica"))

            # Story voice pattern matching via active locale pack (illustrated story)
            pack_pl = get_locale_pack("pl")
            self.assertTrue(any(p.search(normalize_for_match("opowiedz ilustrowaną bajkę o smoku")) for p in pack_pl.story_voice_patterns))
            story = StoryService(cfg, chat_provider=None, image_provider=None)
            story.set_languages(["pl", "ro", "en"])
            self.assertEqual(story._languages[0], "pl")

    def test_qa_regressions_thai_arabic_latvian_cjk_russian_portuguese(self):
        cfg = load_config(None, create_dirs=False)
        # 1. Thai เปิด ("open/play") must NOT be hijacked by ปิด ("close/stop")
        with tempfile.TemporaryDirectory() as td:
            cfg_th = load_config(None, create_dirs=False)
            cfg_th.state_dir = pathlib.Path(td)
            ms = MusicService(cfg_th)
            ms.set_languages(["th", "en"])
            ms.play_query = lambda q, **kw: {"ok": True, "action": "play", "query": q}
            ms.play_radio = lambda q="", **kw: {"ok": True, "action": "play_radio", "query": q}
            r_song = ms.intercept_voice_text("เปิดเพลงโมสาร์ท")
            self.assertIsNotNone(r_song)
            self.assertEqual(r_song.get("action"), "play")
            r_radio = ms.intercept_voice_text("เปิดวิทยุ")
            self.assertIsNotNone(r_radio)
            self.assertEqual(r_radio.get("action"), "play_radio")
            r_stop = ms.intercept_voice_text("ปิดเพลง")
            self.assertIsNotNone(r_stop)
            self.assertEqual(r_stop.get("action"), "stop")

        # 2. Arabic ئ folded to ي must match Surprise, FireTruck, Follow, Wolf, draw, charge, music stop
        eng = LocalIntentEngine(cfg)
        eng.reload_languages(["ar", "en"])
        self.assertEqual(eng.match_extra_act("فاجئني"), "Surprise")
        self.assertEqual(eng.match_extra_act("سيارة مطافئ"), "FireTruck")
        self.assertEqual(eng.resolve_intent("امش ورائي")["data"]["intent"], "Follow")
        self.assertEqual(eng.resolve_intent("قلد الذئب")["data"]["intent"], "Wolf")
        ar_draw = json.loads(eng.route_agent_intent({"messages": [{"role": "user", "content": "أنشئ صورة قطة"}]})["choices"][0]["message"]["content"])
        self.assertEqual(ar_draw["Best_agent"], "draw_agent")
        ar_chg = json.loads(eng.route_agent_intent({"messages": [{"role": "user", "content": "الشحن التلقائي"}]})["choices"][0]["message"]["content"])
        self.assertEqual(ar_chg["Best_agent"], "charge_setting_agent")

        # 3. Latvian "pa labi" must resolve to TurnRight, NOT Romanian EndGPT / close_agent
        eng.reload_languages(["lv", "en"])
        self.assertEqual(eng.resolve_intent("pa labi")["data"]["intent"], "TurnRight")
        lv_route = eng._fast_agent_route("pa labi")
        self.assertIsNone(lv_route)

        # 4. Spatial "where is the couch?" in it, ja, th
        self.assertEqual(furniture_asked(normalize_for_match("dov'è il divano"), lang="it"), ("where", "couch"))
        self.assertEqual(furniture_asked(normalize_for_match("ソファはどこ"), lang="ja"), ("where", "couch"))
        self.assertEqual(furniture_asked(normalize_for_match("โซฟาอยู่ไหน"), lang="th"), ("where", "couch"))

        # 5. Russian "пожалуйста танцуй" -> local_dance
        ru_map = IntentMapper(languages=["ru", "en"])
        self.assertEqual(ru_map.map_intent("пожалуйста танцуй", "", 0.0).kind, "local_dance")

        # 6. Japanese "見える？" -> visual_tool; Chinese single-glyph & "你画我猜" -> PlayAndGuess (not draw_agent)
        eng.reload_languages(["ja", "en"])
        self.assertEqual(eng._fast_agent_route("見える？"), {"Best_agent": "chat_agent", "Tool_requirement": "visual_tool"})
        eng.reload_languages(["zh", "en"])
        self.assertEqual(eng.resolve_intent("左")["data"]["intent"], "TurnLeft")
        self.assertEqual(eng.resolve_intent("你画我猜")["data"]["intent"], "PlayAndGuess")
        self.assertIsNone(eng._fast_agent_route("你画我猜"))
        self.assertEqual(eng._fast_agent_route("画一只猫"), {"Best_agent": "draw_agent", "Tool_requirement": "none_tool"})
        self.assertEqual(eng._fast_agent_route("画个猫"), {"Best_agent": "draw_agent", "Tool_requirement": "none_tool"})

        # 6b. Fast agent routing must NOT be suppressed by exact Imaging / AutoChargeSetting phrases across EN/RO/PL/AR
        eng.reload_languages(["ro", "en", "pl", "ar"])
        self.assertEqual(eng._fast_agent_route("draw a cat"), {"Best_agent": "draw_agent", "Tool_requirement": "none_tool"})
        self.assertEqual(eng._fast_agent_route("încărcare automată"), {"Best_agent": "charge_setting_agent", "Tool_requirement": "none_tool"})
        self.assertEqual(eng._fast_agent_route("automatyczne ładowanie"), {"Best_agent": "charge_setting_agent", "Tool_requirement": "none_tool"})
        self.assertEqual(eng._fast_agent_route("الشحن التلقائي"), {"Best_agent": "charge_setting_agent", "Tool_requirement": "none_tool"})

        # 7. Finnish & Swedish have full 85 core intents; Portuguese "{n} times" preserves {n} at 0 & 1
        self.assertGreaterEqual(len(get_locale_pack("fi").intents), 85)
        self.assertGreaterEqual(len(get_locale_pack("sv").intents), 85)
        pt_ui = json.loads((HAL_DIR / "web/static/i18n/pt.json").read_text(encoding="utf-8"))
        self.assertIn("{n}", pt_ui["{n} times"]["zero"])
        self.assertIn("{n}", pt_ui["{n} times"]["one"])


class TestAudioAndAIProviders(unittest.TestCase):
    def test_supertonic_and_elevenlabs_routing(self):
        self.assertEqual(len(SUPERTONIC_LANGUAGES), 31)
        self.assertEqual(len(SUPERTONIC_VOICES), 10)
        voice_map = {v["id"]: v for v in SUPERTONIC_VOICES}
        for v in ("F1", "F2", "F3", "F4", "F5", "M1", "M2", "M3", "M4", "M5"):
            self.assertIn(v, voice_map)
            self.assertTrue(voice_map[v].get("label_en"))
        self.assertEqual(normalize_supertonic_lang("pl"), "pl")
        self.assertEqual(normalize_supertonic_lang("ja"), "ja")
        self.assertEqual(normalize_supertonic_lang("he"), "en")  # unsupported falls back

        # Built-in prompt localization keeps RO unchanged and localizes PL/DE
        ro_msg, ro_hit = localize_builtin_en_prompt("Sorry, I didn't hear you clearly.", "ro")
        pl_msg, pl_hit = localize_builtin_en_prompt("Sorry, I didn't hear you clearly.", "pl")
        self.assertTrue(ro_hit)
        self.assertTrue(pl_hit)
        self.assertNotEqual(ro_msg, "Sorry, I didn't hear you clearly.")
        self.assertNotEqual(pl_msg, "Sorry, I didn't hear you clearly.")
        self.assertNotEqual(ro_msg, pl_msg)

        # ElevenLabs STT dynamic ISO 639-3 & keyterms
        cfg = load_config(None, create_dirs=False)
        stt = STTProvider(cfg)
        self.assertEqual(stt._effective_language_code(), "ron")  # default RO untouched
        stt.set_language("pl")
        self.assertEqual(stt._effective_language_code(), "pol")
        stt.set_language("ja")
        self.assertEqual(stt._effective_language_code(), "jpn")
        stt.set_language("ro")
        self.assertEqual(stt._effective_language_code(), "ron")

        # Chat web-search trigger & system prompt helper
        self.assertTrue(
            needs_live_web_search(
                [{"role": "user", "content": "ile kosztuje złoto dzisiaj?"}],
                langs=["pl", "ro", "en"],
            )
        )
        self.assertTrue(
            needs_live_web_search(
                [{"role": "user", "content": "care e cursul euro azi?"}],
                langs=["ro", "en"],
            )
        )
        msgs = apply_default_language_messages([{"role": "user", "content": "Cześć"}], {"default": "pl"})
        self.assertTrue(any("Polish" in str(m.get("content", "")) for m in msgs))

        # TTSProvider chooses eleven_v3 for non-Flash languages like Hebrew
        self.assertEqual(get_language("pl").elevenlabs_model, "eleven_flash_v2_5")
        self.assertEqual(get_language("he").elevenlabs_model, "eleven_v3")
        self.assertEqual(get_language("th").elevenlabs_model, "eleven_v3")
        _ = TTSProvider(cfg)  # constructs cleanly

    def test_tinyasr_catalog_download_sha256_and_delete(self):
        with tempfile.TemporaryDirectory() as td:
            raw_payload = b"FAKE_TINYASR_MODEL_DATA_FOR_UNIT_TEST" * 16
            gz_payload = gzip.compress(raw_payload)
            good_sha = hashlib.sha256(gz_payload).hexdigest()

            class _Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    if self.path == "/good.tzf.gz":
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(gz_payload)))
                        self.end_headers()
                        self.wfile.write(gz_payload)
                    elif self.path == "/bad.tzf.gz":
                        bad = b"corrupted"
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(bad)))
                        self.end_headers()
                        self.wfile.write(bad)
                    else:
                        self.send_response(404)
                        self.end_headers()

                def log_message(self, fmt, *args):
                    pass

            srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                cat_path = pathlib.Path(td) / "catalog.json"
                cat_path.write_text(
                    json.dumps(
                        {
                            "version": 1,
                            "models": {
                                "ro-romgleza-v1": {
                                    "id": "ro-romgleza-v1",
                                    "filename": "ro-romgleza-v1.tzf",
                                    "languages": ["ro"],
                                    "size": 100,
                                    "bundled": True,
                                },
                                "pl-test": {
                                    "id": "pl-test",
                                    "filename": "pl-test.tzf",
                                    "languages": ["pl"],
                                    "size": len(gz_payload),
                                    "sha256": good_sha,
                                    "url": f"http://127.0.0.1:{port}/good.tzf.gz",
                                    "bundled": False,
                                },
                                "pl-bad": {
                                    "id": "pl-bad",
                                    "filename": "pl-bad.tzf",
                                    "languages": ["pl"],
                                    "size": 9,
                                    "sha256": "0" * 64,
                                    "url": f"http://127.0.0.1:{port}/bad.tzf.gz",
                                    "bundled": False,
                                },
                            },
                            "tinylid": {
                                "id": "tinylid",
                                "filename": "tinylid.bin",
                                "size": 3878012,
                                "languages": 78,
                            },
                        }
                    ),
                    encoding="utf-8",
                )
                models_dir = pathlib.Path(td) / "models"
                models_dir.mkdir()
                mgr = TinyASRModelManager(models_dir=str(models_dir), catalog_path=cat_path)
                # Localhost HTTP download succeeds when SHA-256 matches
                dest = mgr.download_model("pl-test")
                self.assertTrue(dest.is_file())
                self.assertEqual(dest.read_bytes(), raw_payload)
                # Corrupted payload rejected
                with self.assertRaises(Exception):
                    mgr.download_model("pl-bad")
                self.assertIsNone(mgr.find_installed("pl-bad"))
                # Bundled model cannot be deleted
                with self.assertRaises(ValueError):
                    mgr.delete_model("ro-romgleza-v1")
                # Downloaded model deletes cleanly
                self.assertTrue(mgr.delete_model("pl-test"))
                self.assertIsNone(mgr.find_installed("pl-test"))
                # TinyLIDDetector safe fallback when missing
                lid = TinyLIDDetector(models_dir=str(models_dir))
                self.assertEqual(lid.detect(b""), ("", 0.0))
            finally:
                srv.shutdown()
                srv.server_close()

        # Real catalog has all 39 models + tinylid
        real_mgr = TinyASRModelManager()
        real_models = real_mgr.list_catalog_models()
        self.assertGreaterEqual(len(real_models), 39)
        self.assertIn("tinylid", real_mgr.tinylid_status()["id"])
        stt_local = TinyASRLocalSTT(language="ro")
        stt_local.set_language("pl")
        self.assertEqual(stt_local.language, "pl")


class TestTH1520WakeAndFullStackHTTP(unittest.TestCase):
    def test_wake_phrases_all_36_and_g2p(self):
        for code in FULL_PACK_LANGUAGES:
            self.assertIn(code, LANGUAGE_WAKE_PHRASES, code)
            composed = compose_wake_phrases(code)
            self.assertGreaterEqual(len(composed), 3, code)
            self.assertLessEqual(estimate_payload_bytes(composed), MAX_TH1520_PAYLOAD_BYTES, code)
            for p in composed:
                ok, _ = validate_phonemes(p["phonemes"])
                self.assertTrue(ok, f"{code}: {p}")

        for phrase in ("Cześć Loona", "Čau Loona", "Šalom Loona", "Servus Loona", "Hej Loona", "Salut Loona", "Привет Луна", "Γεια σου Λούνα"):
            ph = text_to_th1520_phonemes(phrase)
            ok, norm = validate_phonemes(ph)
            self.assertTrue(ok, f"{phrase} -> {ph} ({norm})")
        self.assertTrue(text_to_th1520_phonemes("Čau Loona").startswith("ch aw "))
        self.assertTrue(text_to_th1520_phonemes("Šalom Loona").startswith("sh "))

    def test_lcd_screen_renderer_multilingual_folding(self):
        for title, body in (
            ("CZEŚĆ ŁÓDŹ!", "Włącz muzykę · 21°C"),
            ("GRÜSSE", "Straße Đakovo Øresund Æble Cœur"),
        ):
            _, bmp = render_message_card(title, body, theme="cyan")
            self.assertTrue(bmp.startswith(b"BM"))
            self.assertGreater(len(bmp), 1000)

    def test_live_hald_intentd_webapp_multilingual_flow(self):
        from tests.rootfs_paths import default_rootfs, find_material_db

        hald_bin = HAL_DIR / "build" / "host" / "loona-hald"
        db_path = find_material_db(default_rootfs(HAL_DIR))
        if not hald_bin.is_file() or not db_path.is_file():
            self.skipTest("build/host/loona-hald or material.db not available")

        with tempfile.TemporaryDirectory(prefix="loona_ml_e2e_") as td:
            td_p = pathlib.Path(td)
            hald_sock = f"/tmp/loona_ml_hald_{os.getpid()}.sock"
            intent_sock = f"/tmp/loona_ml_intent_{os.getpid()}.sock"
            perc_sock = f"/tmp/loona_ml_perc_{os.getpid()}.sock"
            for p in (hald_sock, intent_sock, perc_sock):
                try:
                    os.unlink(p)
                except FileNotFoundError:
                    pass

            hald_proc = subprocess.Popen(
                [
                    str(hald_bin),
                    "--mock-hw",
                    "--socket", hald_sock,
                    "--perc-socket", perc_sock,
                    "--db", str(db_path),
                    "--materials", str(db_path.parent),
                    "--log-dir", str(td_p / "logs"),
                    "--playback-scale", "0.02",
                    "--seed", "11",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            intent_daemon = None
            webapp = None
            try:
                self.assertTrue(_wait_socket(hald_sock), "loona-hald did not start")

                # 1. Live HaldClient.set_wake_phrases IPC against mock loona-hald (valid + C++ 39-phoneme rejection)
                hc = HaldClient(hald_sock)
                pl_phrases = compose_wake_phrases("pl")
                rep_wp = hc.set_wake_phrases(pl_phrases)
                self.assertTrue(rep_wp.get("ok"), rep_wp)
                self.assertEqual(rep_wp.get("applied"), len(pl_phrases))
                # C++ boundary must reject unknown non-TH1520 phoneme tokens directly
                rep_bad_ph = hc.set_wake_phrases([{"phonemes": "foo bar baz", "thresh_offset": 0.0, "major": 1}])
                self.assertFalse(rep_bad_ph.get("ok"), rep_bad_ph)
                hc.stop()

                # 2. Start mock LoonaIntentDaemon + LoonaWebApp sharing state_dir
                state_dir = td_p / "state"
                state_dir.mkdir(parents=True, exist_ok=True)
                intent_daemon = LoonaIntentDaemon(
                    hald_socket=hald_sock,
                    perc_socket=perc_sock,
                    ctl_socket=intent_sock,
                    memory_path=str(state_dir / "memory.json"),
                    state_dir=str(state_dir),
                    log_dir=str(td_p / "logs"),
                    mock_providers=True,
                    wake_settle_ms=10,
                    echo_tail_ms=0,
                )
                intent_daemon.start()
                self.assertTrue(_wait_socket(intent_sock), "loona-intentd did not start")

                port = _free_port()
                webapp = LoonaWebApp(
                    host="127.0.0.1",
                    port=port,
                    hald_socket=hald_sock,
                    perc_socket=perc_sock,
                    intent_socket=intent_sock,
                    log_dir=str(td_p / "logs"),
                    mock_providers=True,
                )
                webapp.start()
                base = f"http://127.0.0.1:{port}"

                # 3. /static/i18n/<lang>.json serving + path traversal protection
                st_en, en_i18n = _http_json(f"{base}/static/i18n/en.json")
                self.assertEqual(st_en, 200)
                self.assertGreaterEqual(len(en_i18n), 1363)
                st, pl_i18n = _http_json(f"{base}/static/i18n/pl.json")
                self.assertEqual(st, 200)
                self.assertEqual(len(pl_i18n), len(en_i18n))
                self.assertIn("Normal", pl_i18n)
                self.assertIn("Text", pl_i18n)
                st_ar, ar_i18n = _http_json(f"{base}/static/i18n/ar.json")
                self.assertEqual(st_ar, 200)
                self.assertEqual(len(ar_i18n), len(en_i18n))
                st_bad, _ = _http_json(f"{base}/static/i18n/..%2Findex.html")
                self.assertIn(st_bad, (400, 404))

                # 4. GET /api/language starts at default "ro"
                st, lang_init = _http_json(f"{base}/api/language")
                self.assertEqual(st, 200)
                self.assertEqual(lang_init["default_language"], "ro")
                self.assertEqual(len(lang_init["full_pack_languages"]), 36)

                # 5. POST /api/language switches to Polish ("pl") and persists to disk
                st, lang_pl = _http_json(
                    f"{base}/api/language",
                    method="POST",
                    payload={
                        "default_language": "pl",
                        "secondary_languages": ["en"],
                        "ui_language": "pl",
                        "auto_detect_speech": True,
                    },
                )
                self.assertEqual(st, 200)
                self.assertEqual(lang_pl["default_language"], "pl")
                self.assertEqual(lang_pl["effective_ui_language"], "pl")
                self.assertTrue(lang_pl["auto_detect_speech"])
                # Persisted on disk in intentd's state_dir!
                reloaded = LanguageSettingsStore(state_dir).get()
                self.assertEqual(reloaded["default_language"], "pl")
                self.assertEqual(reloaded["ui_language"], "pl")

                # 6. GET /api/stt/models returns full catalog + rich tinylid metadata
                st, stt_st = _http_json(f"{base}/api/stt/models")
                self.assertEqual(st, 200)
                self.assertTrue(stt_st["ok"])
                self.assertGreaterEqual(len(stt_st["models"]), 39)
                self.assertIn("installed", stt_st["tinylid"])
                self.assertIn("size_mb", stt_st["tinylid"])
                self.assertEqual(stt_st.get("default_language"), "pl")

                # 7. POST /api/wake-phrases preview + custom phrase save -> hald
                st, prev = _http_json(
                    f"{base}/api/wake-phrases",
                    method="POST",
                    payload={"preview_text": "Cześć Loona"},
                )
                self.assertEqual(st, 200)
                self.assertTrue(prev["valid"])
                self.assertTrue(prev["phonemes"])

                st, saved_wp = _http_json(
                    f"{base}/api/wake-phrases",
                    method="POST",
                    payload={
                        "custom_wake_phrases": [
                            {"label": "Servus Loona", "phonemes": "s eh r v uw s l uw n ah"}
                        ]
                    },
                )
                self.assertEqual(st, 200)
                self.assertTrue(saved_wp["ok"])
                self.assertTrue(any(p.get("custom") for p in saved_wp["phrases"]))
                self.assertGreater(saved_wp.get("applied", 0), 0)

                # 8. Polish chat command works end-to-end while active language is "pl" (BOTH with and WITHOUT explicit lang!)
                st, chat_pl = _http_json(
                    f"{base}/api/chat",
                    method="POST",
                    payload={"text": "głośniej", "lang": "pl"},
                )
                self.assertEqual(st, 200)
                self.assertTrue(chat_pl.get("ok"))
                self.assertIn("głośność", str(chat_pl.get("reply") or "").lower())

                # 8b. When user omits "lang" completely (voice / default client), EVERYTHING uses the persisted default ("pl")!
                st, chat_no_lang = _http_json(
                    f"{base}/api/chat",
                    method="POST",
                    payload={"text": "która godzina"},
                )
                self.assertEqual(st, 200)
                self.assertTrue(chat_no_lang.get("ok"))
                # Must reply in Polish (NOT Romanian "Este ora..." and NOT English "It's ...")
                rep_time = str(chat_no_lang.get("reply") or "")
                self.assertFalse(rep_time.startswith(("Este ora", "It's ")), f"Expected Polish time reply, got: {rep_time!r}")

                # Radio presets follow default_language ("pl")
                st, rad_pl = _http_json(f"{base}/api/radio/presets")
                self.assertEqual(st, 200)
                self.assertTrue(any(s.get("country") == "PL" for s in rad_pl.get("stations") or []), rad_pl)

                # Chat LLM system prompt, Gemini Live active lang, & Supertonic lang all follow default_language ("pl")
                sys_pl = intent_daemon._build_chat_messages("hej")[0]["content"]
                self.assertIn("Polish", sys_pl)
                self.assertEqual(intent_daemon._live_voice._active_lang(), "pl")
                self.assertEqual(intent_daemon._tts.status()["supertonic"]["lang"], "pl")
                self.assertEqual(webapp.default_language(), "pl")

                # 8c. Full intentd restart preserves "pl" across ALL subsystems (chat, time, radio, Live Voice, Supertonic, TH1520)!
                intent_daemon.stop()
                intent_daemon = LoonaIntentDaemon(
                    hald_socket=hald_sock,
                    perc_socket=perc_sock,
                    ctl_socket=intent_sock,
                    memory_path=str(state_dir / "memory.json"),
                    state_dir=str(state_dir),
                    log_dir=str(td_p / "logs"),
                    mock_providers=True,
                    wake_settle_ms=10,
                    echo_tail_ms=0,
                )
                intent_daemon.start()
                self.assertTrue(_wait_socket(intent_sock))
                self.assertEqual(intent_daemon._lang_store.default_language, "pl")
                self.assertEqual(intent_daemon._live_voice._active_lang(), "pl")
                self.assertEqual(intent_daemon._tts.status()["supertonic"]["lang"], "pl")
                st, lang_after_restart = _http_json(f"{base}/api/language")
                self.assertEqual(st, 200)
                self.assertEqual(lang_after_restart["default_language"], "pl")
                st, rad_after = _http_json(f"{base}/api/radio/presets")
                self.assertEqual(st, 200)
                self.assertTrue(any(s.get("country") == "PL" for s in rad_after.get("stations") or []))
                st, chat_after = _http_json(f"{base}/api/chat", method="POST", payload={"text": "bateria"})
                self.assertEqual(st, 200)
                self.assertFalse(str(chat_after.get("reply") or "").startswith(("Mai am ", "My battery")), chat_after)

                # 9. Switch back to "ro" cleanly
                st, lang_ro = _http_json(
                    f"{base}/api/language",
                    method="POST",
                    payload={"default_language": "ro", "ui_language": "auto"},
                )
                self.assertEqual(st, 200)
                self.assertEqual(lang_ro["default_language"], "ro")
                self.assertEqual(intent_daemon._live_voice._active_lang(), "ro")
                self.assertEqual(intent_daemon._tts.status()["supertonic"]["lang"], "ro")

                # 10. Boot-time TH1520 wake-phrase sync for persisted secondary language
                intent_daemon.stop()
                LanguageSettingsStore(state_dir).update(default_language="ro", secondary_languages=["pl"])
                intent_daemon = LoonaIntentDaemon(
                    hald_socket=hald_sock,
                    perc_socket=perc_sock,
                    ctl_socket=intent_sock,
                    memory_path=str(state_dir / "memory.json"),
                    state_dir=str(state_dir),
                    log_dir=str(td_p / "logs"),
                    mock_providers=True,
                    wake_settle_ms=10,
                    echo_tail_ms=0,
                )
                intent_daemon.start()
                self.assertTrue(_wait_socket(intent_sock))
                hc2 = HaldClient(hald_sock)
                try:
                    st_boot = hc2.get_state()
                    expected_ro_pl = LanguageSettingsStore(state_dir).get()["wake_phrases"]
                    self.assertEqual(len(expected_ro_pl), 12)  # 3 EN + 7 RO + 1 custom + 1 PL
                    self.assertEqual(st_boot.get("th1520_kws_phrases"), len(expected_ro_pl))
                finally:
                    hc2.stop()
            finally:
                if webapp is not None:
                    webapp.stop()
                if intent_daemon is not None:
                    intent_daemon.stop()
                hald_proc.terminate()
                try:
                    hald_proc.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    hald_proc.kill()
                for p in (hald_sock, intent_sock, perc_sock):
                    try:
                        os.unlink(p)
                    except FileNotFoundError:
                        pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
