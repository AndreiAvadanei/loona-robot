"""OpenAI ``/v1/images/generations`` adapter backed by Gemini 3.1 Flash Lite Image.

Loona's ``DrawAgent`` posts JSON to ``:8500`` with:
  ``X-target: https://api.openai.com/v1/images/generations``
  ``{"model":"gpt-image-1-mini","prompt":"...","size":"1024x1024","output_format":"jpeg"}``
and reads ``data[0].b64_json`` as a JPEG image to display on its screen.

``gemini-3.1-flash-lite-image`` (and ``gemini-3.1-flash-image``) returns native
``image/jpeg`` directly (~2.7s), eliminating PNG->JPEG transcode overhead on
the robot CPU! Falls back to ``/usr/bin/ffmpeg`` only if a model returns PNG/WebP.
"""
from __future__ import annotations

import base64
import pathlib
import subprocess
import tempfile
import time
from typing import Any, Dict, Tuple

from ..config import LoonaConfig, resolve_secret
from ..http_client import http_request

# Tiny valid 16x16 blue JPEG used ONLY in mock/offline tests (no network needed)
_MOCK_JPEG_B64 = (
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAQABAAEAASIA"
    "AhEBAxEB/8QAFQABAQAAAAAAAAAAAAAAAAAAAAb/xAAUEAEAAAAAAAAAAAAAAAAAAAAA/8QAFQEB"
    "AQAAAAAAAAAAAAAAAAAAAAX/xAAUEQEAAAAAAAAAAAAAAAAAAAAA/9oADAMBAAIRAxEAPwCdAB//"
    "2Q=="
)


def _convert_to_jpeg(raw_bytes: bytes, mime: str, max_size: int = 1024) -> bytes:
    """Pass through native JPEG directly; transcode PNG/WebP via ffmpeg only when needed."""
    if mime == "image/jpeg" and raw_bytes[:2] == b"\xff\xd8":
        return raw_bytes
    ext = "png" if "png" in mime else ("webp" if "webp" in mime else "bin")
    with tempfile.TemporaryDirectory() as td:
        inp = pathlib.Path(td) / f"in.{ext}"
        out = pathlib.Path(td) / "out.jpg"
        inp.write_bytes(raw_bytes)
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(inp),
                "-vf",
                f"scale='min({max_size},iw)':'min({max_size},ih)':force_original_aspect_ratio=decrease",
                "-q:v",
                "4",
                str(out),
            ],
            check=True,
            timeout=20,
        )
        return out.read_bytes()


class ImageProvider:
    def __init__(self, cfg: LoonaConfig):
        self.cfg = cfg.providers["image"]

    def generate(self, req_json: Dict[str, Any]) -> Tuple[Dict[str, Any], bytes]:
        prompt = str(req_json.get("prompt") or "A cute blue and white robot puppy").strip()
        backend = str(self.cfg.get("backend", "gemini")).lower()

        if backend == "mock":
            jpg = base64.b64decode(_MOCK_JPEG_B64)
            return {
                "created": int(time.time()),
                "data": [{"b64_json": _MOCK_JPEG_B64, "revised_prompt": prompt}],
            }, jpg

        api_key = resolve_secret(str(self.cfg.get("gemini_api_key_env", "GEMINI_API_KEY")))
        if not api_key:
            raise RuntimeError(f"Missing env var {self.cfg.get('gemini_api_key_env', 'GEMINI_API_KEY')}")

        model = str(self.cfg.get("gemini_model", "gemini-3.1-flash-lite-image"))
        timeout = float(self.cfg.get("timeout_seconds", 45.0))
        max_size = int(self.cfg.get("max_size", 1024))

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["IMAGE"]},
        }
        r = http_request("POST", url, json_body=body, headers={"x-goog-api-key": api_key}, timeout=timeout)
        r.raise_for_status()
        data = r.json()

        img_bytes = b""
        img_mime = "image/jpeg"
        for cand in data.get("candidates") or []:
            for part in (cand.get("content") or {}).get("parts") or []:
                if isinstance(part, dict) and "inlineData" in part:
                    inline = part["inlineData"]
                    img_mime = str(inline.get("mimeType") or "image/jpeg").lower()
                    img_bytes = base64.b64decode(inline["data"])
                    break
            if img_bytes:
                break

        if not img_bytes:
            raise RuntimeError(f"Gemini image model {model} returned no inlineData image")

        jpg = _convert_to_jpeg(img_bytes, img_mime, max_size=max_size)
        b64 = base64.b64encode(jpg).decode("ascii")
        return {
            "created": int(time.time()),
            "data": [{"b64_json": b64, "revised_prompt": prompt}],
        }, jpg
