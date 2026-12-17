"""Live weather integration, tested against a mocked Open-Meteo (the build workspace has no internet access)."""
import json
import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from app import config as C
from app.main import app, state
from app.weather import WeatherService, parse_open_meteo, intensity


def om_item(precip=0.0, code=0, temp=29.5, interval=900, probs=(10, 20, 30, 40)):
    hours = ["2026-12-16T21:00", "2026-12-16T22:00", "2026-12-16T23:00", "2026-12-17T00:00"]
    return {"latitude": 13.08, "longitude": 80.27, "current": {"time": "2026-12-16T21:45", "interval": interval,
            "temperature_2m": temp, "precipitation": precip, "weather_code": code},
            "hourly": {"time": hours, "precipitation_probability": list(probs)}}


class Fake:
    """Mock Open-Meteo: returns one item per requested coordinate; can be switched to fail."""
    def __init__(self, rain_lat_below=None, precip=3.0, code=63):
        self.calls, self.mode, self.rain_lat_below, self.precip, self.code = 0, "ok", rain_lat_below, precip, code
        self.last_params = None

    def __call__(self, request: httpx.Request):
        self.calls += 1
        self.last_params = dict(request.url.params)
        if self.mode == "timeout":
            raise httpx.ConnectTimeout("timed out", request=request)
        if self.mode == "500":
            return httpx.Response(500, text="oops")
        if self.mode == "400":
            return httpx.Response(400, json={"error": True, "reason": "bad variable"})
        if self.mode == "garbage":
            return httpx.Response(200, text="<html>")
        lats = [float(x) for x in request.url.params["latitude"].split(",")]
        items = [om_item(self.precip, self.code) if (self.rain_lat_below is not None and la < self.rain_lat_below)
                 else om_item() for la in lats]
        return httpx.Response(200, json=items if len(items) > 1 else items[0])


def service(fake, t):
    pts = pd.read_csv(C.DATA_DIR / "weather_points.csv")
    return WeatherService(pts, client=httpx.Client(transport=httpx.MockTransport(fake)), clock=lambda: t[0])


@pytest.fixture()
def live(monkeypatch):
    monkeypatch.setattr(C, "WEATHER_MODE", "live")


# ---------- parsing ----------
def test_parse_single_and_list():
    one = parse_open_meteo(om_item(precip=2.0, code=61), 1)[0]
    assert one["raining"] and one["rain_rate_mm_per_h"] == 8.0 and one["intensity"] == "heavy"   # 2 mm in 15 min
    assert one["rain_probability_next_3h"] == 40 and not one["rain_expected_soon"]
    two = parse_open_meteo([om_item(), om_item(code=95)], 2)
    assert not two[0]["raining"] and two[1]["raining"] and two[1]["description"] == "thunderstorm"
    with pytest.raises(Exception):
        parse_open_meteo([om_item()], 2)
    with pytest.raises(Exception):
        parse_open_meteo({"current": {}}, 1)


def test_intensity_bands():
    assert [intensity(x) for x in (0, 1, 3, 9)] == ["none", "light", "moderate", "heavy"]


# ---------- live mode ----------
def test_live_one_batched_call_and_cache(live):
    f, t = Fake(rain_lat_below=13.0), [0.0]
    w = service(f, t)
    rm = w.rain_map()
    assert f.calls == 1 and len(rm) == 36
    assert rm["Velachery"] and not rm["Kilpauk"]                    # 12.98 rains, 13.083 dry
    assert "," in f.last_params["latitude"] and f.last_params["current"]
    for _ in range(5):
        w.rain_map()
    assert f.calls == 1                                             # cached
    t[0] += C.WEATHER_CACHE_S + 1
    w.rain_map()
    assert f.calls == 2                                             # refreshed after the cache time


@pytest.mark.parametrize("mode", ["timeout", "500", "400", "garbage"])
def test_failure_falls_back_and_backs_off(live, mode):
    f, t = Fake(), [0.0]
    f.mode = mode
    w = service(f, t)
    assert w.rain_map() == {}                                       # engine keeps its own rain setting
    v = w.area("Velachery")
    assert not v["available"] and v["error"] and "unavailable" in v["note"]
    w.rain_map(); w.area("Porur")
    assert f.calls == 1                                             # no hammering a dead API
    t[0] += C.WEATHER_RETRY_S + 1
    f.mode = "ok"
    assert len(w.rain_map()) == 36 and f.calls == 2


def test_stale_data_used_then_dropped(live):
    f, t = Fake(rain_lat_below=14), [0.0]
    w = service(f, t)
    assert w.rain_map()["Porur"]
    f.mode = "timeout"
    t[0] += C.WEATHER_CACHE_S + 1
    v = w.area("Porur")
    assert v["available"] and v["stale"] and v["error"]             # old data still used, marked stale
    t[0] += C.WEATHER_STALE_MAX_S
    assert w.rain_map() == {}                                       # too old: dropped


def test_off_mode_never_calls_network():
    f, t = Fake(), [0.0]
    w = service(f, t)
    assert w.active_source() == "off" and w.rain_map() == {} and not w.area("Porur")["available"]
    assert f.calls == 0


def test_api_key_sent_only_when_configured(live, monkeypatch):
    f, t = Fake(), [0.0]
    service(f, t).rain_map()
    assert "apikey" not in f.last_params
    monkeypatch.setattr(C, "WEATHER_API_KEY", "k123")
    f2 = Fake()
    service(f2, t).rain_map()
    assert f2.last_params["apikey"] == "k123"


def test_weather_points_cover_every_area():
    a = set(pd.read_csv(C.AREAS_CSV).area)
    p = pd.read_csv(C.DATA_DIR / "weather_points.csv")
    assert set(p.area) == a and p.lat.between(12.5, 13.5).all() and p.lon.between(79.5, 80.5).all()
    assert set(p.point_source) <= {"approx_locality", "city_default"}


# ---------- API ----------
@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture()
def mocked(client, monkeypatch):
    """Swap in a weather service backed by the fake API (live mode)."""
    monkeypatch.setattr(C, "WEATHER_MODE", "live")
    f, t = Fake(rain_lat_below=14), [0.0]
    old = state["weather"]
    state["weather"] = state["eng"].weather_service = service(f, t)
    yield f
    state["weather"] = state["eng"].weather_service = old
    state["eng"].area_rain = {}


def rush(client, rain=False):
    client.post("/demo/start", json={"start": "11:00", "end": "14:00", "rain": rain})
    for _ in range(14):
        client.post("/demo/advance", json={"minutes": 10})


def test_off_by_default_changes_nothing(client):
    assert client.get("/health").json()["weather"] == "off"
    j = client.get("/weather").json()
    assert j["active_source"] == "off" and len(j["areas"]) == 36 and state["eng"].area_rain == {}


def test_live_weather_api_endpoints(client, mocked):
    j = client.get("/weather").json()
    assert j["active_source"] == "live" and j["provider"] == "open-meteo" and j["areas_with_weather"] == 36
    v = client.get("/weather/Velachery").json()
    assert v["raining"] and v["source"] == "live" and v["intensity"] == "heavy" and v["fetched_at"]
    assert client.get("/weather/Atlantis").status_code == 404


def test_live_rain_raises_forecast_and_load(client, mocked):
    mocked.rain_lat_below = None                                    # dry everywhere first
    state["weather"].fetched_mono = None
    rush(client, rain=False)
    e = state["eng"]
    dry = {o["outlet_id"]: o for o in client.get("/outlets").json()}
    state["weather"].by_coord.clear(); state["weather"].fetched_mono = None
    mocked.rain_lat_below = 14                                      # it is raining everywhere
    wet = {o["outlet_id"]: o for o in client.get("/outlets").json()}
    assert e.area_rain and all(e.area_rain.values())
    more = sum(wet[o]["forecast30"] > dry[o]["forecast30"] for o in dry)
    assert more > len(dry) * 0.5 or e.model is None


def test_scenario_requires_admin_and_overrides(client, mocked, monkeypatch):
    monkeypatch.setattr(C, "ADMIN_API_KEY", "adm")
    assert client.post("/weather/scenario", json={"condition": "heavy_rain"}).status_code == 401
    h = {"X-API-Key": "adm"}
    r = client.post("/weather/scenario", json={"condition": "clear"}, headers=h)
    assert r.status_code == 200 and r.json()["active_source"] == "scenario" and r.json()["areas_raining"] == []
    assert client.get("/weather/Velachery").json()["source"] == "scenario"
    assert client.delete("/weather/scenario", headers=h).json()["active_source"] == "live"


def test_scenario_validation(client):
    assert client.post("/weather/scenario", json={"condition": "tornado"}).status_code == 422
    assert client.post("/weather/scenario", json={"condition": "heavy_rain", "areas": ["Atlantis"]}).status_code == 404
    assert client.post("/weather/scenario", json={"condition": "heavy_rain", "x": 1}).status_code == 422


def test_scenario_partial_areas_and_demo_start_follows_weather(client):
    r = client.post("/weather/scenario", json={"condition": "moderate_rain", "areas": ["Velachery"]}).json()
    try:
        assert r["areas_raining"] == ["Velachery"]
        assert client.get("/weather/Porur").json()["available"] is False
        e = state["eng"]
        e.rain = False
        assert e.rain_at("Velachery") is True and e.rain_at("Porur") is False
        # one-area scenario cannot decide city-wide rain -> request default is kept and labelled
        d = client.post("/demo/start", json={"start": "11:00", "end": "12:00"}).json()
        assert d["rain"] is True and d["rain_source"] == "default"
        client.post("/weather/scenario", json={"condition": "clear"})
        d = client.post("/demo/start", json={"start": "11:00", "end": "12:00"}).json()
        assert d["rain"] is False and d["rain_source"] == "scenario"
        client.post("/weather/scenario", json={"condition": "heavy_rain"})
        d = client.post("/demo/start", json={"start": "11:00", "end": "12:00"}).json()
        assert d["rain"] is True and d["rain_source"] == "scenario"
        d = client.post("/demo/start", json={"start": "11:00", "end": "12:00", "rain": False}).json()
        assert d["rain"] is False and d["rain_source"] == "request"           # explicit request wins
    finally:
        client.delete("/weather/scenario")
        client.get("/health")


def test_heavy_rain_scenario_increases_overload(client):
    rush(client, rain=False)
    before = sum(o["status"] == "overloaded" for o in client.get("/outlets").json())
    client.post("/weather/scenario", json={"condition": "heavy_rain"})
    try:
        after = sum(o["status"] == "overloaded" for o in client.get("/outlets").json())
        assert after >= before
    finally:
        client.delete("/weather/scenario")


def test_monitor_response_has_labelled_weather(client):
    from datetime import datetime, timezone
    rush(client)
    client.post("/weather/scenario", json={"condition": "heavy_rain"})
    try:
        o = next(x for x in client.get("/outlets").json()
                 if (state["eng"].outlets.name == x["name"]).sum() == 1)
        sid = client.post("/monitor/sessions", json={"customer_area": o["area"]}).json()["session_id"]
        j = client.post(f"/monitor/sessions/{sid}/observations", json={
            "restaurant_name": o["name"], "area": o["area"], "observed_at": datetime.now(timezone.utc).isoformat(),
            "ocr_confidence": 0.9}).json()
        w = j["congestion"]["weather"]
        assert w["source"] == "scenario" and w["restaurant_area"]["raining"] and w["used_for_analysis"]["rain_at_restaurant"]
        assert "weather" in j["sources"]
    finally:
        client.delete("/weather/scenario")


def test_monitor_has_no_weather_block_when_off(client):
    from datetime import datetime, timezone
    sid = client.post("/monitor/sessions", json={}).json()["session_id"]
    j = client.post(f"/monitor/sessions/{sid}/observations", json={
        "restaurant_name": "Subway", "area": "Velachery", "observed_at": datetime.now(timezone.utc).isoformat(),
        "ocr_confidence": 0.9}).json()
    assert (j["congestion"] or {}).get("weather") is None
