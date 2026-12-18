"""Live weather for each delivery area (Open-Meteo), with caching, a safe fallback and a demo scenario mode.

How weather is used: the backend ALREADY models rain (the demand forecast has a `rain` input, and the simulation slows
riders when it rains). This module only decides, per area, whether it is raining now, instead of one fixed demo flag.

Modes (see config):
  off       default. Nothing is fetched and behaviour is exactly as before.
  live      Open-Meteo is called (no API key) at most once per WEATHER_CACHE_S for all areas in one request.
  scenario  set by an admin through POST /weather/scenario (e.g. "heavy_rain" for a demo); overrides both.

If the API fails, the last good data is used for up to WEATHER_STALE_MAX_S; after that the area falls back to the
engine's own rain setting and the response says so. A failed call is not retried for WEATHER_RETRY_S seconds, so a
dead API never slows every request.

Weather lookup points (data/weather_points.csv) are approximate locality centres, used only for weather; distances and
delivery times still use the synthetic area coordinates.
"""
import logging
import threading
import time
from datetime import datetime, timezone

import httpx
import pandas as pd

from . import config as C

log = logging.getLogger("weather")

PROVIDER = "open-meteo"
CONDITIONS = {                        # demo scenario -> precipitation in mm per hour (labelled "scenario", not real)
    "clear": 0.0, "light_rain": 1.5, "moderate_rain": 5.0, "heavy_rain": 12.0,
}
RAIN_CODES = set(range(51, 68)) | {80, 81, 82, 95, 96, 97, 99}          # WMO codes: drizzle, rain, showers, thunderstorm
CODE_TEXT = {0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog",
             51: "light drizzle", 53: "drizzle", 55: "dense drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
             61: "light rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
             71: "snow", 73: "snow", 75: "heavy snow", 77: "snow grains", 80: "light showers", 81: "showers",
             82: "violent showers", 85: "snow showers", 86: "snow showers", 95: "thunderstorm", 97: "heavy thunderstorm", 96: "thunderstorm with hail",
             99: "thunderstorm with hail"}


def intensity(mm_per_h: float) -> str:
    """Standard rain-rate bands (light < 2.5, moderate < 7.6, heavy >= 7.6 mm/h)."""
    if mm_per_h is None or mm_per_h <= 0:
        return "none"
    return "light" if mm_per_h < 2.5 else "moderate" if mm_per_h < 7.6 else "heavy"


class WeatherError(Exception):
    pass


def parse_open_meteo(payload, n_points: int) -> list:
    """Open-Meteo returns one object for one location and a list for several. Returns one dict per point."""
    items = payload if isinstance(payload, list) else [payload]
    if len(items) != n_points:
        raise WeatherError(f"expected {n_points} locations, got {len(items)}")
    out = []
    for it in items:
        cur = it.get("current") or {}
        if "precipitation" not in cur or "weather_code" not in cur:
            raise WeatherError("response has no current precipitation / weather_code")
        interval = float(cur.get("interval") or 3600)
        precip = float(cur.get("precipitation") or 0.0)
        rate = precip * 3600.0 / interval if interval > 0 else precip
        code = int(cur["weather_code"])
        soon = None
        hourly = it.get("hourly") or {}
        times, probs = hourly.get("time") or [], hourly.get("precipitation_probability") or []
        if times and probs and cur.get("time"):
            nxt = [p for t, p in zip(times, probs) if t > cur["time"] and p is not None][:3]
            soon = max(nxt) if nxt else None
        out.append(dict(
            raining=bool(precip >= C.RAIN_MM_THRESHOLD or code in RAIN_CODES),
            precipitation_mm=round(precip, 2), rain_rate_mm_per_h=round(rate, 2), intensity=intensity(rate),
            weather_code=code, description=CODE_TEXT.get(code, f"code {code}"),
            temperature_c=cur.get("temperature_2m"), observed_time_local=cur.get("time"),
            rain_probability_next_3h=soon,
            rain_expected_soon=bool(soon is not None and soon >= C.RAIN_PROB_SOON)))
    return out


class WeatherService:
    def __init__(self, points: pd.DataFrame, client: httpx.Client = None, clock=time.monotonic,
                 wall=lambda: datetime.now(timezone.utc)):
        self.clock, self.wall = clock, wall
        self.client = client
        self.lock = threading.Lock()
        self.area_point = {r.area: (round(float(r.lat), 3), round(float(r.lon), 3), r.point_source)
                           for r in points.itertuples()}
        self.coords = sorted({(la, lo) for la, lo, _ in self.area_point.values()})
        self.by_coord = {}                 # (lat, lon) -> parsed weather
        self.fetched_mono = None
        self.fetched_wall = None
        self.last_error = None
        self.retry_after = 0.0
        self.calls = 0
        self.scenario = None               # dict(condition, areas: set | None, set_at)

    # ---------- mode ----------
    def active_source(self) -> str:
        if self.scenario:
            return "scenario"
        return "live" if C.WEATHER_MODE == "live" else "off"

    # ---------- live fetching ----------
    def _http(self):
        if self.client is None:
            self.client = httpx.Client(timeout=C.WEATHER_TIMEOUT_S)
        return self.client

    def _fetch(self):
        params = dict(latitude=",".join(f"{la}" for la, _ in self.coords),
                      longitude=",".join(f"{lo}" for _, lo in self.coords),
                      current="temperature_2m,precipitation,weather_code",
                      hourly="precipitation_probability", forecast_days=1, timezone="Asia/Kolkata")
        if C.WEATHER_API_KEY:                       # only for Open-Meteo's commercial plan (customer- URL)
            params["apikey"] = C.WEATHER_API_KEY
        self.calls += 1
        r = self._http().get(C.WEATHER_URL, params=params, timeout=C.WEATHER_TIMEOUT_S)
        if r.status_code != 200:
            reason = ""
            try:
                reason = str(r.json().get("reason", ""))[:200]
            except Exception:
                pass
            raise WeatherError(f"HTTP {r.status_code} {reason}".strip())
        try:
            payload = r.json()
        except ValueError as exc:
            raise WeatherError("response is not JSON") from exc
        if isinstance(payload, dict) and payload.get("error"):
            raise WeatherError(str(payload.get("reason", "provider error"))[:200])
        parsed = parse_open_meteo(payload, len(self.coords))
        self.by_coord = dict(zip(self.coords, parsed))
        self.fetched_mono, self.fetched_wall = self.clock(), self.wall()
        self.last_error = None

    def refresh_if_due(self, force=False):
        """Fetch when live mode is on and the cache is old. Never raises: errors are recorded and retried later."""
        if C.WEATHER_MODE != "live":
            return
        with self.lock:
            now = self.clock()
            fresh = self.fetched_mono is not None and now - self.fetched_mono < C.WEATHER_CACHE_S
            if (fresh and not force) or now < self.retry_after:
                return
            try:
                self._fetch()
            except Exception as exc:               # network, timeout, bad payload: keep serving
                self.last_error = f"{type(exc).__name__}: {str(exc)[:200]}"
                self.retry_after = now + C.WEATHER_RETRY_S
                log.warning("weather fetch failed (%s); using cached data or fallback", self.last_error)

    def _age(self):
        return None if self.fetched_mono is None else self.clock() - self.fetched_mono

    def _live_usable(self):
        age = self._age()
        return age is not None and age <= C.WEATHER_STALE_MAX_S

    # ---------- per-area views ----------
    def area(self, area: str) -> dict:
        """Weather for one area, labelled with its source. Unknown area -> KeyError."""
        la, lo, psrc = self.area_point[area]
        src = self.active_source()
        base = dict(area=area, source=src, provider=None, point_source=psrc, raining=None, available=False)
        if src == "scenario":
            sc = self.scenario
            if sc["areas"] is None or area in sc["areas"]:
                rate = CONDITIONS[sc["condition"]]
                return dict(base, provider="scenario", available=True, raining=rate > 0, condition=sc["condition"],
                            rain_rate_mm_per_h=rate, intensity=intensity(rate),
                            note="Demo scenario set by an admin: not real weather.")
            return dict(base, note="Area not covered by the current scenario: engine's own rain setting applies.")
        if src == "off":
            return dict(base, note="Weather is off (WEATHER_MODE=off): engine's own rain setting applies.")
        self.refresh_if_due()
        w = self.by_coord.get((la, lo))
        if w is None or not self._live_usable():
            return dict(base, provider=PROVIDER, error=self.last_error,
                        note="Live weather unavailable: engine's own rain setting applies.")
        age = self._age()
        return dict(base, provider=PROVIDER, available=True, **w, fetched_at=self.fetched_wall.isoformat(),
                    age_s=int(age), stale=age > C.WEATHER_CACHE_S, error=self.last_error)

    def rain_map(self) -> dict:
        """area -> raining, only for areas with usable weather. Empty dict = engine keeps its own rain setting."""
        src = self.active_source()
        if src == "off":
            return {}
        if src == "scenario":
            sc = self.scenario
            raining = CONDITIONS[sc["condition"]] > 0
            return {a: raining for a in self.area_point if sc["areas"] is None or a in sc["areas"]}
        self.refresh_if_due()
        if not self._live_usable():
            return {}
        return {a: self.by_coord[(la, lo)]["raining"] for a, (la, lo, _) in self.area_point.items()
                if (la, lo) in self.by_coord}

    def summary(self) -> dict:
        src = self.active_source()
        rm = self.rain_map()
        return dict(mode=C.WEATHER_MODE, active_source=src,
                    provider=PROVIDER if src == "live" else "scenario" if src == "scenario" else None,
                    scenario=None if not self.scenario else dict(condition=self.scenario["condition"],
                                                                 areas=sorted(self.scenario["areas"]) if self.scenario["areas"] else "all",
                                                                 set_at=self.scenario["set_at"]),
                    fetched_at=self.fetched_wall.isoformat() if self.fetched_wall else None,
                    age_s=None if self._age() is None else int(self._age()), last_error=self.last_error,
                    areas_with_weather=len(rm), areas_raining=sorted(a for a, v in rm.items() if v))

    def city_raining(self):
        """True/False when at least half the areas have weather data, else None."""
        rm = self.rain_map()
        if len(rm) < len(self.area_point) / 2:
            return None
        return sum(rm.values()) >= len(rm) / 2

    # ---------- scenario ----------
    def set_scenario(self, condition: str, areas=None):
        with self.lock:
            self.scenario = dict(condition=condition, areas=set(areas) if areas else None,
                                 set_at=self.wall().isoformat())

    def clear_scenario(self):
        with self.lock:
            self.scenario = None
