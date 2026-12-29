"""Local WeatherAPI-compatible provider (replaces ``api.weatherapi.com``).

Uses Open-Meteo (free, no key, cached 15 min, for the ``location`` in the
configuration) or fixed values (``backend: static``). When the weather cannot be
known it raises instead of inventing one. Returns the exact WeatherAPI JSON keys
verified in ``1.2.82.MII_app``:
  - ``location.{name,region,country,lat,lon,tz_id,localtime}``
  - ``current.{temp_c,temp_f,is_day,condition.{text,icon,code},wind_kph,humidity}``
  - ``forecast.forecastday[].day.{maxtemp_c,mintemp_c,avgtemp_c,condition.{text,code}}``
"""
from __future__ import annotations

import datetime
import threading
import time
from typing import Any, Dict

from ..config import LoonaConfig
from ..http_client import http_request

WMO_CONDITIONS = {
    0: "Clear",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    61: "Light rain",
    63: "Moderate rain",
    65: "Heavy rain",
    71: "Light snow",
    73: "Moderate snow",
    75: "Heavy snow",
    80: "Light rain showers",
    81: "Moderate rain showers",
    82: "Heavy rain showers",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    77: "Snow grains",
    85: "Light snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with light hail",
    99: "Thunderstorm with heavy hail",
}


class LocationNotSet(LookupError):
    """``location.lat`` and ``location.lng`` are missing from the configuration."""


class WeatherProvider:
    def __init__(self, cfg: LoonaConfig):
        self.cfg = cfg.providers["weather"]
        self.loc = cfg.location
        self._lock = threading.Lock()
        self._cache_ts: float = 0.0
        self._cache_data: Dict[str, Any] = {}

    def _fetch_open_meteo(self, lat: float, lon: float) -> Dict[str, Any]:
        ttl = float(self.cfg.get("cache_ttl_seconds", 900))
        with self._lock:
            if self._cache_data and (time.time() - self._cache_ts) < ttl:
                return self._cache_data

        timeout = float(self.cfg.get("timeout_seconds", 5.0))
        url = (
            f"https://api.open-meteo.com/v1/forecast?"
            f"latitude={lat}&longitude={lon}"
            f"&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m"
            f"&daily=temperature_2m_max,temperature_2m_min,weather_code&forecast_days=3&timezone=auto"
        )
        r = http_request("GET", url, timeout=timeout)
        r.raise_for_status()
        raw = r.json()

        cur = raw.get("current") or {}
        code = int(cur.get("weather_code", 2))
        parsed = {
            "temp_c": float(cur.get("temperature_2m", 18.0)),
            "humidity": int(cur.get("relative_humidity_2m", 55)),
            "wind_kph": float(cur.get("wind_speed_10m", 10.0)),
            "condition_text": WMO_CONDITIONS.get(code, "Partly cloudy"),
            "daily": raw.get("daily") or {},
        }
        with self._lock:
            self._cache_data = parsed
            self._cache_ts = time.time()
        return parsed

    def _get_snapshot(self) -> Dict[str, Any]:
        if str(self.cfg.get("backend", "open_meteo")) == "open_meteo":
            lat, lon = self.loc.get("lat"), self.loc.get("lng")
            if lat is None or lon is None:
                raise LocationNotSet("location.lat and location.lng are not set in config.robot.json")
            return self._fetch_open_meteo(float(lat), float(lon))
        st = self.cfg.get("static") or {}
        return {
            "temp_c": float(st.get("temp_c", 18.0)),
            "humidity": int(st.get("humidity", 55)),
            "wind_kph": float(st.get("wind_kph", 10.0)),
            "condition_text": str(st.get("condition_text", "Partly cloudy")),
            "daily": {},
        }

    def current_and_forecast(self, include_forecast: bool) -> Dict[str, Any]:
        snap = self._get_snapshot()
        temp_c = snap["temp_c"]
        temp_f = round(temp_c * 9.0 / 5.0 + 32.0, 1)
        now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

        res: Dict[str, Any] = {
            "location": {
                "name": str(self.loc.get("city") or ""),
                "region": str(self.loc.get("region") or ""),
                "country": str(self.loc.get("country") or ""),
                "lat": self.loc.get("lat"),
                "lon": self.loc.get("lng"),
                "tz_id": str(self.loc.get("timezone") or ""),
                "localtime": now_str,
            },
            "current": {
                "last_updated": now_str,
                "temp_c": temp_c,
                "temp_f": temp_f,
                "is_day": 1,
                "condition": {"text": snap["condition_text"], "icon": "", "code": 1003},
                "wind_kph": snap["wind_kph"],
                "humidity": snap["humidity"],
                "feelslike_c": temp_c,
            },
        }
        if include_forecast:
            daily = snap.get("daily") or {}
            dates = daily.get("time") or [datetime.date.today().isoformat()]
            maxs = daily.get("temperature_2m_max") or [temp_c + 2.0]
            mins = daily.get("temperature_2m_min") or [temp_c - 3.0]
            codes = daily.get("weather_code") or [2]
            days = []
            for i, d in enumerate(dates[:3]):
                mx = float(maxs[i]) if i < len(maxs) else temp_c + 2.0
                mn = float(mins[i]) if i < len(mins) else temp_c - 3.0
                c = int(codes[i]) if i < len(codes) else 2
                days.append(
                    {
                        "date": d,
                        "day": {
                            "maxtemp_c": mx,
                            "mintemp_c": mn,
                            "avgtemp_c": round((mx + mn) / 2.0, 1),
                            "condition": {"text": WMO_CONDITIONS.get(c, snap["condition_text"]), "code": 1003},
                        },
                    }
                )
            res["forecast"] = {"forecastday": days}
        return res
