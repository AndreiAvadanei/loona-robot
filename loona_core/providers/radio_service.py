"""Live Internet Radio Directory (Romanian Presets + Radio Browser API) & HTTPS Relay.

Designed specifically for Loona's embedded ``ffmpeg`` (which supports ``http`` input
protocol, NOT ``https``):
  - Curated instant-access presets for popular Romanian & mood radio stations
    (Radio ZU, Kiss FM, Magic FM, Europa FM, Rock FM, Digi FM, Virgin Radio,
    Radio România Actualități, Dance FM, Pro FM, Radio Guerrilla, Colinde, Jazz, Chill).
  - Live free search across 40,000+ global stations via Radio Browser public API
    (zero API keys, multi-mirror fallback).
  - ``LocalHTTPRadioRelay``: lightweight ephemeral loopback HTTP server
    (``http://127.0.0.1:<port>/radio``) that fetches any remote HTTP/HTTPS Icecast/
    Shoutcast stream using Python stdlib TLS + redirect handling and feeds raw
    compressed audio straight into Loona's ``ffmpeg`` with clean instant stop.
"""
from __future__ import annotations

import http.server
import re
import ssl
import threading
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

from ..http_client import http_request

_RADIO_BROWSER_MIRRORS = (
    "https://de1.api.radio-browser.info",
    "https://fr1.api.radio-browser.info",
    "https://nl1.api.radio-browser.info",
)

# Verified live Romanian & mood radio streams
RADIO_PRESETS: List[Dict[str, Any]] = [
    {
        "id": "ro_kissfm",
        "name": "Kiss FM",
        "url": "https://live.kissfm.ro/kissfm.aacp",
        "aliases": ["kiss", "kiss fm", "kissfm", "chis fm"],
        "tags": "pop,hits,romania",
        "country": "RO",
        "icon": "💋",
        "preset": True,
    },
    {
        "id": "ro_radiozu",
        "name": "Radio ZU",
        "url": "http://zuicast.digitalag.ro:9420/zu",
        "fallback_urls": ["https://live.radiozu.ro/radiozu.aacp", "http://stream.radiozu.ro:8020/;"],
        "aliases": ["zu", "radio zu", "radiozu", "radio zoo", "zoo"],
        "tags": "pop,hits,romania",
        "country": "RO",
        "icon": "🔥",
        "preset": True,
    },
    {
        "id": "ro_magicfm",
        "name": "Magic FM",
        "url": "https://live.magicfm.ro/magicfm.aacp",
        "aliases": ["magic", "magic fm", "magicfm"],
        "tags": "soft,classics,romania",
        "country": "RO",
        "icon": "✨",
        "preset": True,
    },
    {
        "id": "ro_europafm",
        "name": "Europa FM",
        "url": "https://astreaming.edi.ro:8443/EuropaFM_aac",
        "fallback_urls": ["http://astreaming.edi.ro:8000/EuropaFM_aac"],
        "aliases": ["europa", "europa fm", "europafm"],
        "tags": "news,pop,romania",
        "country": "RO",
        "icon": "🌍",
        "preset": True,
    },
    {
        "id": "ro_rockfm",
        "name": "Rock FM",
        "url": "https://live.rockfm.ro/rockfm.aacp",
        "aliases": ["rock", "rock fm", "rockfm"],
        "tags": "rock,classic rock,romania",
        "country": "RO",
        "icon": "🎸",
        "preset": True,
    },
    {
        "id": "ro_virgin",
        "name": "Virgin Radio",
        "url": "https://astreaming.edi.ro:8443/VirginRadio_aac",
        "fallback_urls": ["http://astreaming.edi.ro:8000/VirginRadio_aac"],
        "aliases": ["virgin", "virgin radio", "virgin romania"],
        "tags": "pop,dance,hits,romania",
        "country": "RO",
        "icon": "🎧",
        "preset": True,
    },
    {
        "id": "ro_digifm",
        "name": "Digi FM",
        "url": "http://edge76.rdsnet.ro:84/digifm/digifm.mp3",
        "aliases": ["digi", "digi fm", "digifm"],
        "tags": "news,pop,romania",
        "country": "RO",
        "icon": "📰",
        "preset": True,
    },
    {
        "id": "ro_profm",
        "name": "Pro FM",
        "url": "http://edge126.rcs-rds.ro/profm/profm.mp3",
        "aliases": ["pro", "pro fm", "profm"],
        "tags": "pop,hits,romania",
        "country": "RO",
        "icon": "🎵",
        "preset": True,
    },
    {
        "id": "ro_dancefm",
        "name": "Dance FM",
        "url": "https://edge126.rcs-rds.ro/profm/dancefm.mp3",
        "aliases": ["dance", "dance fm", "dancefm"],
        "tags": "dance,electronic,club,romania",
        "country": "RO",
        "icon": "💃",
        "preset": True,
    },
    {
        "id": "ro_guerrilla",
        "name": "Radio Guerrilla",
        "url": "https://live.guerrillaradio.ro:8443/guerrilla.aac",
        "aliases": ["guerrilla", "gherila", "radio guerrilla", "radio gherila"],
        "tags": "alternative,indie,talk,romania",
        "country": "RO",
        "icon": "⚡",
        "preset": True,
    },
    {
        "id": "ro_rra",
        "name": "România Actualități",
        "url": "http://89.238.227.6:8006/;",
        "aliases": ["actualitati", "romania actualitati", "radio romania", "stiri"],
        "tags": "news,public,romania",
        "country": "RO",
        "icon": "🏛️",
        "preset": True,
    },
    {
        "id": "ro_colinde",
        "name": "Radio Colinde",
        "url": "https://colinde.radioplay.ro/mp3",
        "aliases": ["colinde", "radio colinde", "de colinde", "craciun", "de craciun", "christmas"],
        "tags": "christmas,colinde,holiday,romania",
        "country": "RO",
        "icon": "🎄",
        "preset": True,
    },
    {
        "id": "ro_deephouse",
        "name": "Deep House RO",
        "url": "http://live.dancemusic.ro:7000/radio.mp3",
        "aliases": ["deep house", "house", "chill", "lounge"],
        "tags": "deep house,chill,electronic",
        "country": "RO",
        "icon": "🌙",
        "preset": True,
    },
    {
        "id": "intl_jazz",
        "name": "Smooth Jazz",
        "url": "https://strm112.1.fm/ajazz_mobile_mp3",
        "aliases": ["jazz", "smooth jazz", "relax", "relaxare"],
        "tags": "jazz,smooth,relax",
        "country": "INTL",
        "icon": "🎷",
        "preset": True,
    },
]


def _fold_radio(text: str) -> str:
    nfkd = unicodedata.normalize("NFKD", text or "")
    s = "".join(ch for ch in nfkd if unicodedata.category(ch) != "Mn")
    s = re.sub(r"[^\w\s]+", " ", s.lower())
    return re.sub(r"\s+", " ", s).strip()


def list_radio_presets() -> List[Dict[str, Any]]:
    return [
        {
            "id": p["id"],
            "name": p["name"],
            "url": p["url"],
            "tags": p.get("tags", ""),
            "country": p.get("country", "RO"),
            "icon": p.get("icon", "📻"),
            "preset": True,
        }
        for p in RADIO_PRESETS
    ]


def match_radio_preset(query: str) -> Optional[Dict[str, Any]]:
    qf = _fold_radio(query)
    if not qf or qf in ("radio", "radioul", "radiou", "un radio", "post", "post de radio"):
        return dict(RADIO_PRESETS[0])  # Kiss FM default when user just says "pune radioul"
    qf_clean = re.sub(r"^(?:radio|post(?:ul)?(?:\s+de\s+radio)?)\s+", "", qf).strip() or qf
    best = None
    best_score = 0.0
    for p in RADIO_PRESETS:
        names = [_fold_radio(p["name"])] + [_fold_radio(a) for a in p.get("aliases", [])]
        tags = _fold_radio(p.get("tags", ""))
        for nm in names:
            if qf == nm or qf_clean == nm:
                return dict(p)
            if nm and (nm in qf or qf_clean in nm):
                score = 0.9 if nm in qf else 0.75
                if score > best_score:
                    best_score = score
                    best = p
        if qf_clean and qf_clean in tags and best_score < 0.65:
            best_score = 0.65
            best = p
    return dict(best) if best else None


def search_radio_browser(query: str = "", *, country: str = "RO", limit: int = 12, timeout: float = 5.0) -> List[Dict[str, Any]]:
    """Query public Radio Browser API (free, zero keys) with multi-mirror fallback."""
    q = (query or "").strip()
    params: Dict[str, Any] = {
        "limit": max(1, min(30, int(limit))),
        "hidebroken": "true",
        "order": "clickcount",
        "reverse": "true",
    }
    if q:
        params["name"] = q
    elif country:
        params["countrycode"] = country.upper()

    qs = urllib.parse.urlencode(params)
    for mirror in _RADIO_BROWSER_MIRRORS:
        try:
            url = f"{mirror}/json/stations/search?{qs}"
            r = http_request("GET", url, headers={"User-Agent": "Loona/1.0"}, timeout=timeout)
            if r.status != 200:
                continue
            rows = r.json()
            if not isinstance(rows, list):
                continue
            # If name search returned empty, try tag search (e.g. "jazz", "colinde", "rock")
            if not rows and q:
                qs_tag = urllib.parse.urlencode({**{k: v for k, v in params.items() if k != "name"}, "tag": q})
                r2 = http_request("GET", f"{mirror}/json/stations/search?{qs_tag}", headers={"User-Agent": "Loona/1.0"}, timeout=timeout)
                if r2.status == 200 and isinstance(r2.json(), list):
                    rows = r2.json()
            out: List[Dict[str, Any]] = []
            seen_urls = set()
            for st in rows:
                surl = str(st.get("url_resolved") or st.get("url") or "").strip()
                if not surl or surl in seen_urls or not surl.startswith(("http://", "https://")):
                    continue
                seen_urls.add(surl)
                out.append(
                    {
                        "id": f"rb_{str(st.get('stationuuid') or len(out))[:12]}",
                        "name": str(st.get("name") or "Radio").strip(),
                        "url": surl,
                        "tags": str(st.get("tags") or "")[:120],
                        "bitrate": int(st.get("bitrate") or 0),
                        "country": str(st.get("countrycode") or ""),
                        "codec": str(st.get("codec") or ""),
                        "icon": "📻",
                        "preset": False,
                    }
                )
            return out
        except Exception:
            continue
    return []


def resolve_radio_station(query_or_url: str, *, name: str = "") -> Dict[str, Any]:
    """Resolve a direct stream URL, Romanian preset name, or Radio Browser search query."""
    raw = (query_or_url or "").strip()
    if raw.startswith(("http://", "https://")):
        return {
            "id": "radio_custom",
            "name": (name or urllib.parse.urlparse(raw).hostname or "Radio Live").strip(),
            "url": raw,
            "tags": "custom",
            "country": "",
            "icon": "📻",
            "preset": False,
        }
    preset = match_radio_preset(raw)
    if preset is not None:
        return preset
    hits = search_radio_browser(raw, limit=5)
    if hits:
        return hits[0]
    raise RuntimeError(f"Nu am găsit niciun post de radio pentru {raw!r}")


class LocalHTTPRadioRelay:
    """Ephemeral 127.0.0.1 HTTP relay for HTTPS/HTTP Icecast & Shoutcast radio streams.

    Loona's embedded ``ffmpeg`` lacks the ``https`` input protocol; this relay opens
    the upstream radio URL with Python stdlib TLS + redirect support and streams
    raw audio bytes over ``http://127.0.0.1:<port>/radio`` so ``ffmpeg`` decodes
    MP3 / AAC / AAC+ / Opus streams cleanly and terminates instantaneously on stop.
    """

    def __init__(self, stream_urls: List[str], stop_event: threading.Event):
        self.stream_urls = [u for u in stream_urls if u]
        self.stop_event = stop_event
        self._srv: Optional[http.server.HTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0
        self.active_url: str = ""
        self.last_error: str = ""

    @property
    def local_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/radio"

    def start(self) -> str:
        relay = self

        class _RelayHandler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, fmt, *args):
                return

            def do_GET(self):
                resp = None
                last_err = ""
                ctx = ssl.create_default_context()
                for cand_url in relay.stream_urls:
                    if relay.stop_event.is_set():
                        return
                    try:
                        req = urllib.request.Request(
                            cand_url,
                            headers={
                                "User-Agent": "Loona/1.0 (Radio)",
                                "Icy-MetaData": "0",
                                "Accept": "*/*",
                            },
                        )
                        try:
                            resp = urllib.request.urlopen(req, timeout=10.0, context=ctx)
                        except urllib.error.URLError as err:
                            if not isinstance(err.reason, ssl.SSLError):
                                raise
                            # Some Romanian radio Icecast servers use legacy/self-signed certs
                            unverified = ssl._create_unverified_context()
                            resp = urllib.request.urlopen(req, timeout=10.0, context=unverified)
                        relay.active_url = cand_url
                        break
                    except Exception as exc:
                        last_err = str(exc)
                        continue

                if resp is None:
                    relay.last_error = last_err or "Cannot connect to radio stream"
                    self.send_response(502)
                    self.end_headers()
                    return

                try:
                    ct = resp.headers.get("Content-Type") or "audio/mpeg"
                    self.send_response(200)
                    self.send_header("Content-Type", ct)
                    self.end_headers()
                    while not relay.stop_event.is_set():
                        chunk = resp.read(8192)
                        if not chunk:
                            break
                        try:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            break
                finally:
                    try:
                        resp.close()
                    except Exception:
                        pass

        class _ReusableHTTP(http.server.HTTPServer):
            allow_reuse_address = True

        self._srv = _ReusableHTTP(("127.0.0.1", 0), _RelayHandler)
        self._srv.timeout = 0.4
        self.port = int(self._srv.server_address[1])

        def _serve():
            srv = self._srv
            if srv is None:
                return
            # Stay alive across 0.4s accept timeouts AND allow ffmpeg probe+stream reconnects
            # until stop_event is explicitly set by MusicService.stop() / playback end.
            while not self.stop_event.is_set():
                try:
                    srv.handle_request()
                except OSError:
                    break

        self._thread = threading.Thread(target=_serve, name=f"loona-radio-relay-{self.port}", daemon=True)
        self._thread.start()
        return self.local_url

    def close(self) -> None:
        self.stop_event.set()
        if self._srv is not None:
            try:
                self._srv.server_close()
            except Exception:
                pass
            self._srv = None
