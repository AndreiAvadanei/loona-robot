"""Complete binary-verified HTTP endpoint router for stock Loona (1.2.82.MII_app).

Implements every cloud API contract required so stock ``1.2.82.MII_app`` keeps
running its factory movement, autonomy, and behaviors with zero vendor cloud
traffic. All JSON keys, types, and headers match the verified behavior of
``1.2.82.MII_app``.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import pathlib
import secrets
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, Optional

from .botclient import BotClientServer
from .providers import (
    ChatProvider,
    EmbeddingsProvider,
    ImageProvider,
    IntentProvider,
    STTProvider,
    TTSProvider,
    WeatherProvider,
)


@dataclass
class HTTPRequest:
    method: str
    raw_path: str
    path: str
    query: Dict[str, str]
    headers: Dict[str, str]  # lower-cased keys
    body: bytes
    sni: str
    listen_port: int
    service: str
    client_addr: str


@dataclass
class HTTPResponse:
    status: int = 200
    reason: str = "OK"
    headers: Dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    stream: Optional[Iterator[bytes]] = None
    meta: Dict[str, Any] = field(default_factory=dict)


def json_response(
    obj: Any,
    status: int = 200,
    extra_headers: Optional[Dict[str, str]] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> HTTPResponse:
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    hdrs = {"Content-Type": "application/json; charset=utf-8"}
    if extra_headers:
        hdrs.update(extra_headers)
    return HTTPResponse(
        status=status,
        reason="OK" if status == 200 else "Error",
        headers=hdrs,
        body=raw,
        meta=meta or {},
    )


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def mint_jwt(secret: str, sn: str = "LOONA_LOCAL", ttl_seconds: int = 30 * 86400) -> str:
    now = int(time.time())
    hdr = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    payload = _b64url(
        json.dumps(
            {
                "SN": sn,
                "iss": "loona_stock_api_poc",
                "aud": ["Loona"],
                "nbf": now - 3600,
                "exp": now + ttl_seconds,
            },
            separators=(",", ":"),
        ).encode("utf-8")
    )
    signing_input = ("%s.%s" % (hdr, payload)).encode("ascii")
    sig = _b64url(hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest())
    return "%s.%s.%s" % (hdr, payload, sig)


def _parse_json_body(body: bytes) -> Dict[str, Any]:
    if not body:
        return {}
    try:
        obj = json.loads(body.decode("utf-8", "replace"))
        return obj if isinstance(obj, dict) else {"_list": obj}
    except Exception:
        return {}


class GatewayRouter:
    """Routes every domain and port called by stock ``1.2.82.MII_app``."""

    def __init__(
        self,
        cfg: Dict[str, Any],
        botclient: BotClientServer,
        state_dir: pathlib.Path,
        jwt_secret: str,
    ):
        self.cfg = cfg
        self.robot: Dict[str, Any] = dict(cfg.get("robot") or {})
        self.location: Dict[str, Any] = dict(cfg.get("location") or {})
        self.botclient = botclient
        self.state_dir = state_dir
        self.gallery_dir = state_dir / "gallery"
        self.jwt_secret = jwt_secret

        providers = cfg.get("providers") or {}
        self.chat = ChatProvider(providers.get("chat") or {})
        self.intent = IntentProvider(
            providers.get("agent_intent") or {},
            providers.get("resolve_intent") or {},
        )
        self.stt = STTProvider(providers.get("stt") or {})
        self.tts = TTSProvider(providers.get("tts") or {})
        self.image = ImageProvider(providers.get("image") or {})
        self.embeddings = EmbeddingsProvider(providers.get("embeddings") or {})
        self.weather = WeatherProvider(providers.get("weather") or {}, self.location)

    def _effective_host(self, req: HTTPRequest) -> str:
        if req.sni:
            return req.sni.lower().strip(".")
        h = req.headers.get("host", "")
        return h.split(":", 1)[0].lower().strip(".")

    def _save_gallery_image(self, raw: bytes, prompt: str) -> Optional[str]:
        if not raw or not (self.cfg.get("logging") or {}).get("save_generated_images", False):
            return None
        self.gallery_dir.mkdir(parents=True, exist_ok=True)
        fname = "loona_img_%d_%s.jpg" % (int(time.time()), secrets.token_hex(4))
        (self.gallery_dir / fname).write_bytes(raw)
        (self.gallery_dir / (fname + ".json")).write_text(
            json.dumps({"ts": int(time.time()), "file": fname, "prompt": prompt[:500]}, indent=2),
            encoding="utf-8",
        )
        return fname

    def dispatch(self, req: HTTPRequest) -> HTTPResponse:
        host = self._effective_host(req)
        path = req.path

        # 1. Domain-specific external hosts
        if host == "factory.loonaai.com" or path == "/loona/report":
            return json_response(
                {"message": "Loona self report OK", "status": "success"},
                meta={"route": "factory_report"},
            )
        if host == "api.weatherapi.com" or path in ("/v1/current.json", "/v1/forecast.json"):
            include_forecast = "forecast" in path.lower()
            data = self.weather.current_and_forecast(req.query, include_forecast=include_forecast)
            return json_response(data, meta={"route": "weather_forecast" if include_forecast else "weather_current"})
        if host == "joyinside.jd.com" or path in (
            "/device/register",
            "/auth/getToken",
            "/auth/refreshToken",
            "/soulmate/chat/v1",
        ):
            return json_response(
                {"code": 0, "msg": "JoyInside disabled locally", "data": {}},
                meta={"route": "joyinside_stub:" + path},
            )
        if host == "loonaotacdn.keyirobot.cn":
            return HTTPResponse(
                status=404,
                reason="Not Found",
                headers={"Content-Type": "text/plain"},
                body=b"OTA CDN frozen locally",
                meta={"route": "ota_cdn_freeze"},
            )

        # 2. AI Proxy (:8500 or X-target or direct OpenAI/Azure paths)
        if (
            req.service == "ai_proxy_8500"
            or "x-target" in req.headers
            or path.startswith(
                (
                    "/v1/chat/completions",
                    "/v1/images/generations",
                    "/v1/audio/transcriptions",
                    "/v1/embeddings",
                )
            )
            or "application/ssml+xml" in req.headers.get("content-type", "").lower()
        ):
            return self._handle_ai_proxy_8500(req)

        # 3. Wakeauth & remote control (:10088)
        if req.service == "wakeauth_10088" or path.startswith("/api/v2/loona/"):
            return self._handle_wakeauth_10088(req)

        # 4. Remote cloud KVS/Agora credentials (:8701)
        if req.service == "remote_8701" or path.startswith("/loona/v2/"):
            return self._handle_remote_8701(req)

        # 5. Core API (:8001)
        if req.service == "api_8001" or path.startswith(
            (
                "/loona/",
                "/ping",
                "/v2/key/",
                "/key/",
                "/check/",
                "/datapoint/",
                "/switch/",
                "/snapshot/",
                "/loonaLog/",
                "/aiJoyinside/",
                "/tools/",
                "/inference/",
                "/ai/",
                "/upload/",
            )
        ):
            return self._handle_api_8001(req)

        # 6. Cloud state & telemetry API (:443 /api/v1/*)
        if path.startswith("/api/v1/"):
            return self._handle_api_v1_443(req)

        return json_response(
            {"code": 404, "msg": "unhandled local route: %s:%d%s" % (host, req.listen_port, path), "data": {}},
            status=404,
            meta={"route": "not_found"},
        )

    # ---------------- :8001 Core API ----------------
    def _handle_api_8001(self, req: HTTPRequest) -> HTTPResponse:
        p = req.path
        adv_host = str(self.robot.get("advertised_host", "euloona.keyirobot.cn"))
        adv_ai_port = int(self.robot.get("advertised_ai_proxy_port", 8500))
        adv_api_port = int(self.robot.get("advertised_api_port", 8001))

        if p == "/ping":
            return json_response("pong", meta={"route": "ping_8001"})

        if p == "/loona/login":
            tok = mint_jwt(self.jwt_secret, sn="LOONA_LOCAL")
            return json_response({"code": 0, "data": {"token": tok}, "msg": "成功"}, meta={"route": "login"})

        if p == "/v2/key/gpt":
            # CRITICAL: data.code = 1 + valid proxyInfo locks MII_app into proxy mode (:8500)
            # so Chat / Story / Image / TTS never bypass to direct vendor SDKs.
            proxy_base = "https://%s:%d" % (adv_host, adv_ai_port)
            return json_response(
                {
                    "code": 0,
                    "data": {
                        "apikey": "sk-loona-local-gateway-key",
                        "organization": "org-loona-local",
                        "gptModel": "gpt-5-mini",
                        "code": 1,
                        "proxyInfo": [{"ping": proxy_base + "/ping", "proxy": proxy_base}],
                    },
                    "msg": "获取成功",
                },
                meta={"route": "key_gpt"},
            )

        if p == "/v2/key/microsoft":
            # CRITICAL: point asr.info.uri to our :8001/inference/stt so BOTH branches of
            # AzureSttClient::speak_text always send audio to this local gateway.
            return json_response(
                {
                    "code": 0,
                    "data": [
                        {
                            "modelName": "asr",
                            "info": {
                                "key": "loona-local-asr-key",
                                "uri": "https://%s:%d/inference/stt" % (adv_host, adv_api_port),
                                "zoneIdentifier": "local",
                            },
                        },
                        {
                            "modelName": "tts",
                            "info": {
                                "key": "loona-local-tts-key",
                                "uri": "https://local.tts.speech.microsoft.com/",
                                "zoneIdentifier": "local",
                            },
                        },
                    ],
                    "msg": "获取成功",
                },
                meta={"route": "key_microsoft"},
            )

        if p == "/key/google":
            return json_response({"code": 0, "data": {"apikey": "", "proxy": ""}, "msg": "获取成功"}, meta={"route": "key_google"})

        if p == "/aiJoyinside/key":
            return json_response(
                {
                    "code": 0,
                    "data": {
                        "active": bool(self.robot.get("allow_joyinside", False)),
                        "accessKeyID": "",
                        "accessKeySecret": "",
                        "vendorID": "",
                        "appID": "",
                        "version": "",
                        "getTokenURL": "",
                        "refreshTokenURL": "",
                        "registerDeviceURL": "",
                        "directRequestURL": "",
                    },
                    "msg": "获取成功",
                },
                meta={"route": "joyinside_key"},
            )

        if p == "/check/loona":
            body = _parse_json_body(req.body)
            cur_ver = str(body.get("robot_version") or self.robot.get("freeze_version", "1.5.22.MII"))
            now = int(time.time())
            return json_response(
                {
                    "code": 0,
                    "robot_data": {
                        "robot_version": cur_ver,
                        "low_ios_version": "1.0.0",
                        "low_google_version": "1.0.0",
                        "is_alive": 1,
                        "robot_desc": {
                            "title_en": "Local API Gateway Active",
                            "en": "OTA updates are frozen locally.",
                        },
                        "old_version_time": now,
                        "full": False,
                        "new_version_time": now,
                        "force": False,
                        "list": [],
                    },
                    "msg": "成功",
                },
                meta={"route": "ota_check_frozen", "version": cur_ver},
            )

        # ---- Privacy upload gates (exact binary-verified JSON value types!) ----
        if p == "/switch/hellollona":
            allow = bool(self.robot.get("allow_wakeup_audio_upload", False))
            return json_response({"code": 0, "data": {"flag": allow}, "msg": "成功"}, meta={"route": "switch_hellollona"})

        if p == "/snapshot/need":
            # MUST be a bare boolean (not an object); otherwise MII_app throws nlohmann::json::type_error
            allow = bool(self.robot.get("allow_snapshot_upload", False))
            return json_response({"code": 0, "data": allow, "msg": "成功"}, meta={"route": "snapshot_need"})

        if p == "/loonaLog/whisper":
            allow = bool(self.robot.get("allow_whisper_log_upload", False))
            return json_response({"code": 0, "data": {"whisper": allow}, "msg": "成功"}, meta={"route": "whisper_upload_flag"})

        if p == "/upload/check":
            # Returning status=true causes FileUpload to treat the file as already uploaded and skip sending it
            return json_response({"code": 0, "data": {"status": True, "index": []}, "msg": "成功"}, meta={"route": "upload_check_sink"})

        if p in ("/upload/slice", "/upload/finish"):
            return json_response({"code": 0, "data": {}, "msg": "成功"}, meta={"route": "upload_sink"})

        if p == "/datapoint/loona":
            return json_response({"code": 0, "data": {}, "msg": "成功"}, meta={"route": "datapoint_sink"})

        if p == "/datapoint/loonacount":
            cnt = int(self.robot.get("datapoint_batch_count", 50))
            return json_response({"code": 0, "data": {"count": cnt}, "msg": "获取成功"}, meta={"route": "datapoint_count"})

        if p == "/tools/ip2region":
            loc = self.location
            return json_response(
                {
                    "code": 0,
                    "data": {
                        "area": "",
                        "city": str(loc.get("city", "London")),
                        "city_id": "",
                        "country": str(loc.get("country", "United Kingdom")),
                        "country_id": str(loc.get("country_id", "GB")),
                        "district": "",
                        "district_id": "",
                        "ip": "127.0.0.1",
                        "isp": "LocalGateway",
                        "lat": "%.6f" % float(loc.get("lat", 51.5074)),
                        "lng": "%.6f" % float(loc.get("lng", -0.1278)),
                        "long_ip": "2130706433",
                        "region": str(loc.get("region", "London")),
                        "region_id": "",
                    },
                    "msg": "成功",
                },
                meta={"route": "ip2region"},
            )

        # ---- AI inference endpoints on :8001 ----
        if p == "/inference/stt":
            text, meta = self.stt.transcribe(req.headers.get("content-type", ""), req.body)
            return json_response(
                {"combinedPhrases": [{"text": text}]},
                extra_headers={"X-Audio": "audio/wav"},
                meta={"route": "stt", "transcript": text, **meta},
            )

        if p in ("/inference/resolveintent", "/ai/intent"):
            body = _parse_json_body(req.body)
            text = str(body.get("data", ""))
            res = self.intent.resolve_intent(text)
            return json_response(res, meta={"route": "resolve_intent", "input": text, "result": res["data"]})

        if p == "/ai/faq":
            body = _parse_json_body(req.body)
            res = self.intent.lookup_faq(str(body.get("data", "")), str(body.get("lan", "en")))
            return json_response(res, meta={"route": "ai_faq"})

        if p == "/inference/intent":
            body = _parse_json_body(req.body)
            res = self.intent.route_agent_intent(body)
            content = ((res.get("choices") or [{}])[0].get("message") or {}).get("content", "")
            return json_response(res, meta={"route": "agent_intent", "decision": content})

        return json_response({"code": 0, "data": {}, "msg": "成功"}, meta={"route": "api_8001_fallback:" + p})

    # ---------------- :8500 Unified AI Proxy ----------------
    def _handle_ai_proxy_8500(self, req: HTTPRequest) -> HTTPResponse:
        if req.path == "/ping":
            return json_response("pong", meta={"route": "ping_8500"})

        xtarget = req.headers.get("x-target", "").strip()
        target_l = xtarget.lower()
        ct = req.headers.get("content-type", "").lower()

        # 1. Azure TTS SSML -> 16kHz 16-bit signed LE mono PCM
        if "tts.speech.microsoft.com" in target_l or "application/ssml+xml" in ct:
            pcm, meta = self.tts.synthesize_ssml(req.body)
            return HTTPResponse(
                status=200,
                reason="OK",
                headers={"Content-Type": "audio/basic"},
                body=pcm,
                meta={"route": "tts", **meta},
            )

        # 2. Weather fallback via :8500
        if "api.weatherapi.com" in target_l:
            parsed = urllib.parse.urlparse(xtarget)
            q = dict(urllib.parse.parse_qsl(parsed.query))
            data = self.weather.current_and_forecast(q, include_forecast=("forecast" in parsed.path))
            return json_response(data, meta={"route": "weather_via_8500"})

        # 3. OpenAI Image Generation
        if "/images/generations" in target_l or req.path.startswith("/v1/images/generations"):
            body = _parse_json_body(req.body)
            resp_obj, raw = self.image.generate(body)
            saved = self._save_gallery_image(raw, str(body.get("prompt", "")))
            return json_response(resp_obj, meta={"route": "image_gen", "bytes": len(raw), "saved": saved})

        # 4. OpenAI Whisper transcriptions
        if "/audio/transcriptions" in target_l or req.path.startswith("/v1/audio/transcriptions"):
            text, meta = self.stt.transcribe(req.headers.get("content-type", ""), req.body)
            return json_response({"text": text}, meta={"route": "whisper_stt", "transcript": text, **meta})

        # 5. OpenAI Embeddings
        if "/embeddings" in target_l or req.path.startswith("/v1/embeddings"):
            body = _parse_json_body(req.body)
            raw_in = body.get("input", "")
            texts = raw_in if isinstance(raw_in, list) else [str(raw_in)]
            vecs, model = self.embeddings.embed([str(t) for t in texts])
            return json_response(
                {
                    "object": "list",
                    "data": [{"object": "embedding", "index": i, "embedding": v} for i, v in enumerate(vecs)],
                    "model": model,
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                },
                meta={"route": "embeddings", "count": len(vecs), "model": model},
            )

        # 6. OpenAI Chat Completions (stream: true SSE AND stream: false JSON)
        if "/chat/completions" in target_l or req.path.startswith("/v1/chat/completions") or req.path == "/":
            body = _parse_json_body(req.body)
            if bool(body.get("stream", False)):
                stream_iter = self.chat.stream_sse(body)
                return HTTPResponse(
                    status=200,
                    reason="OK",
                    headers={
                        "Content-Type": "text/event-stream; charset=utf-8",
                        "Cache-Control": "no-cache",
                        "X-Accel-Buffering": "no",
                    },
                    stream=stream_iter,
                    meta={"route": "chat_stream"},
                )
            obj = self.chat.complete(body)
            return json_response(obj, meta={"route": "chat_nonstream"})

        return json_response(
            {"error": {"message": "Unsupported X-target: " + xtarget, "type": "invalid_request_error"}},
            status=400,
            meta={"route": "ai_8500_unknown"},
        )

    # ---------------- :10088 Wakeauth ----------------
    def _handle_wakeauth_10088(self, req: HTTPRequest) -> HTTPResponse:
        if req.path == "/api/v2/loona/wakeauth":
            token = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
            self.botclient.register_wake_token(token)
            return json_response({"code": 0, "data": token}, meta={"route": "wakeauth"})
        return json_response({"code": 0, "data": {}, "msg": "成功"}, meta={"route": "wakeauth_fallback:" + req.path})

    # ---------------- :8701 Remote KVS / Agora Block ----------------
    def _handle_remote_8701(self, req: HTTPRequest) -> HTTPResponse:
        if req.path == "/loona/v2/kvsended":
            return json_response({"code": 0, "data": {}, "msg": "成功"}, meta={"route": "kvsended"})
        return json_response(
            {"code": 403, "msg": "Cloud KVS/Agora disabled locally", "data": {}},
            status=403,
            meta={"route": "remote_8701_blocked"},
        )

    # ---------------- :443 State & Telemetry API ----------------
    def _handle_api_v1_443(self, req: HTTPRequest) -> HTTPResponse:
        p = req.path
        if p == "/api/v1/robotinfo/guideinfo":
            return json_response(
                {"result": 200, "msg": "操作成功", "data": {"finish_guide": int(self.robot.get("finish_guide", 100))}},
                meta={"route": "guideinfo"},
            )
        if p == "/api/v1/robotinfo/ispaired":
            # data=null means standalone robot (not buddy-paired)
            return json_response(
                {"result": 200, "msg": "操作成功", "data": self.robot.get("paired_buddy", None)},
                meta={"route": "ispaired"},
            )
        if p == "/api/v1/videoverify/routelexjs":
            return json_response(
                {"result": 200, "msg": "操作成功", "data": {"region": str(self.robot.get("lex_region", "eu-central-1"))}},
                meta={"route": "routelexjs"},
            )
        if p == "/api/v1/Videoverify/cutests":
            return json_response(
                {"result": 403, "msg": "Cloud KVS disabled locally", "data": {}},
                status=403,
                meta={"route": "cutests_blocked"},
            )
        if p == "/api/v1/robot/updssid":
            adv_host = str(self.robot.get("advertised_host", "euloona.keyirobot.cn"))
            return json_response(
                {"result": 200, "msg": "操作成功", "data": {"server_url": adv_host, "list": []}},
                meta={"route": "updssid"},
            )
        if p == "/api/v1/gptcrtimg/updgptimg":
            body = _parse_json_body(req.body)
            if not body and req.body:
                body = dict(urllib.parse.parse_qsl(req.body.decode("utf-8", "replace")))
            img_b64 = body.get("gpt_img") or ""
            saved = None
            if isinstance(img_b64, str) and len(img_b64) > 100:
                try:
                    saved = self._save_gallery_image(base64.b64decode(img_b64), str(body.get("gpt_aticle", "")))
                except Exception:
                    pass
            return json_response({"result": 200, "msg": "操作成功", "data": {"list": []}}, meta={"route": "updgptimg", "saved": saved})

        return json_response({"result": 200, "msg": "操作成功", "data": {"list": []}}, meta={"route": "api_v1_sink:" + p})
