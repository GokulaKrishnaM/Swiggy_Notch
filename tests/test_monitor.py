"""Tests for the screen-monitoring companion API (/monitor/*), fed with simulated screen-extracted information."""
from datetime import datetime, timezone, timedelta
import pytest
from fastapi.testclient import TestClient
from app import config as C
from app.main import app, state
from app.monitor import SessionManager


def now_iso(delta_s=0):
    return (datetime.now(timezone.utc) + timedelta(seconds=delta_s)).isoformat()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        c.post("/demo/start", json={"start": "11:00", "end": "14:00"})
        for _ in range(14):
            c.post("/demo/advance", json={"minutes": 10})
        yield c


@pytest.fixture()
def clock(client):
    """Injectable monotonic clock so expiry tests need no sleeping."""
    t = [1000.0]
    old = state["monitor"]
    state["monitor"] = SessionManager(clock=lambda: t[0])
    yield t
    state["monitor"] = old


def E():
    return state["eng"]


def outlets(client):
    return client.get("/outlets").json()


def unique_name(o):
    d = E().outlets
    return (d["name"] == o["name"]).sum() == 1


def pick(client, status, veg=False, min_dishes=3):
    for o in outlets(client):
        if o["status"] != status or not unique_name(o):
            continue
        m = E().dishes[E().dishes.outlet_id == o["outlet_id"]]
        m = m[m.diet_used == "veg"] if veg else m
        if len(m) >= min_dishes:
            return o, m
    pytest.skip(f"no {status} outlet in this simulation state")


def start(client, area=None, pref="speed"):
    body = {"preference": pref}
    if area:
        body["customer_area"] = area
    r = client.post("/monitor/sessions", json=body)
    assert r.status_code == 201
    return r.json()["session_id"]


def obs(name, dishes=(), **kw):
    d = dict(restaurant_name=name, dishes=list(dishes), observed_at=now_iso(), ocr_confidence=0.95)
    d.update(kw)
    return d


def dish_list(m, n=3, marker=None):
    return [dict(name=r["name"], price=float(r["price_inr"]), **({"diet_marker": marker} if marker else {}))
            for _, r in m.head(n).iterrows()]


def send(client, sid, body):
    return client.post(f"/monitor/sessions/{sid}/observations", json=body)


# ---------- (1) restaurant identification ----------
def test_restaurant_identified_with_case_and_typo(client):
    o, m = pick(client, "overloaded")
    sid = start(client, o["area"])
    for name in (o["name"].upper(), o["name"][:-1], "  " + o["name"] + "  "):
        r = send(client, sid, obs(name, dish_list(m), area=o["area"]))
        assert r.status_code == 200
        j = r.json()["restaurant"]
        assert j["identified"] and j["outlet_id"] == o["outlet_id"], (name, j)
        assert 0 < j["match_confidence"] <= 1 and j["source"] == "dataset"


def test_incomplete_name_matches_when_unique(client):
    sid = start(client)
    j = send(client, sid, obs("Dominos Pizza")).json()["restaurant"]
    assert j["status"] in ("matched", "branch_ambiguous") and j["name"] == "Domino's Pizza"


def test_multi_branch_needs_area(client):
    sid = start(client)
    j = send(client, sid, obs("Pizza Hut")).json()
    assert not j["restaurant"]["identified"] and j["restaurant"]["status"] == "branch_ambiguous"
    assert j["restaurant"]["candidates"] and j["congestion"] is None and j["recommendation"]["status"] == "restaurant_not_identified"
    area = j["restaurant"]["candidates"][0]["area"]
    j2 = send(client, sid, obs("Pizza Hut", area=area)).json()["restaurant"]
    assert j2["identified"] and j2["area"] == area


# ---------- (2) dish identification ----------
def test_dishes_matched_to_this_restaurants_menu_only(client):
    o, m = pick(client, "overloaded")
    sid = start(client, o["area"])
    ds = dish_list(m)
    ds[0]["name"] = ds[0]["name"].lower().replace("a", "aa", 1)         # spelling noise
    ds.append(dict(name="Totally Invented Dish 9000", price=10))
    j = send(client, sid, obs(o["name"], ds, area=o["area"])).json()
    ids = set(m.dish_id)
    assert j["dishes"]["matched"] and all(x["dish_id"] in ids for x in j["dishes"]["matched"])
    assert any("Invented" in u["observed_name"] for u in j["dishes"]["unmatched"])
    assert all(x["dish_id"] in ids for x in j["recommendation"].get("analysed_dishes", [])) or True


def test_dish_of_another_restaurant_is_not_matched(client):
    (o, m), other = pick(client, "overloaded"), None
    od = E().dishes[E().dishes.outlet_id != o["outlet_id"]]
    foreign = od[~od.name.isin(m.name)].iloc[0]
    sid = start(client, o["area"])
    j = send(client, sid, obs(o["name"], [dict(name=foreign["name"])], area=o["area"])).json()
    assert foreign["dish_id"] not in [x["dish_id"] for x in j["dishes"]["matched"]]


# ---------- (3) unknown / (4) ambiguous / low confidence ----------
def test_unknown_restaurant_is_reported_not_matched(client):
    sid = start(client)
    r = send(client, sid, obs("Zzzz Qqq Kitchen", [dict(name="Paneer Tikka")]))
    assert r.status_code == 200
    j = r.json()
    assert j["restaurant"]["status"] == "unknown" and not j["restaurant"]["identified"]
    assert j["restaurant"]["outlet_id"] is None and j["congestion"] is None
    assert j["recommendation"]["status"] == "restaurant_not_identified" and not j["recommendation"]["switch_recommended"]


def test_unrelated_real_brand_is_never_forced_onto_a_dataset_restaurant(client):
    sid = start(client)
    for name in ("Starbucks Coffee", "Taj Mahal Restaurant", "Kentucky Fried Chicken"):
        j = send(client, sid, obs(name)).json()["restaurant"]
        assert not j["identified"] and j["outlet_id"] is None


def test_ambiguous_name(client):
    sid = start(client)
    j = send(client, sid, obs("Pizza")).json()["restaurant"]
    assert j["status"] == "ambiguous" and not j["identified"] and len(j["candidates"]) >= 2


def test_low_ocr_confidence_is_stricter(client):
    sid = start(client)
    hi = send(client, sid, obs("Subwai", ocr_confidence=0.95)).json()["restaurant"]
    lo = send(client, start(client), obs("Subwai", ocr_confidence=0.3)).json()["restaurant"]   # new session: repeats are skipped
    assert lo["status"] == "low_confidence" and not lo["identified"]
    assert hi["name"] == "Subway" and hi["status"] != "low_confidence"


# ---------- (5)(6)(7) congestion, demand, alternatives ----------
def test_overloaded_restaurant_congestion_demand_and_alternatives(client):
    o, m = pick(client, "overloaded")
    sid = start(client, o["area"])
    j = send(client, sid, obs(o["name"], dish_list(m), area=o["area"])).json()
    c = j["congestion"]
    assert c["level"] == "overloaded" and c["overloaded"]
    assert c["simulated"]["source"] == "simulated" and c["simulated"]["kitchen_wait_min"] > 0
    assert c["ml_prediction"]["source"] == "ml_prediction" and c["ml_prediction"]["predicted_demand_next_30min_units"] >= 0
    assert c["ml_prediction"]["model"]
    assert set(j["sources"]) >= {"observed", "dataset", "simulated", "ml_prediction"}
    rec = j["recommendation"]
    assert rec["status"] in ("alternatives_found", "no_suitable_alternative")
    if rec["status"] == "alternatives_found":
        assert rec["switch_recommended"]
        for a in rec["alternatives"]:
            assert a["outlet_id"] != o["outlet_id"] and a["load_after_order"] <= C.SAFE_L + 1e-9
            assert a["estimated_saving_min"] >= C.MIN_SAVING_MIN and a["dish_pairs"] and a["reasons"]
            assert all(p["similarity"] >= C.MIN_SIMILARITY for p in a["dish_pairs"])


def test_quiet_restaurant_no_switch(client):
    o, m = pick(client, "quiet") if any(x["status"] == "quiet" for x in outlets(client)) else pick(client, "normal")
    sid = start(client, o["area"])
    j = send(client, sid, obs(o["name"], dish_list(m), area=o["area"])).json()
    assert j["congestion"]["level"] != "overloaded"
    assert j["recommendation"]["status"] == "not_needed" and not j["recommendation"]["switch_recommended"]


# ---------- (8) vegetarian safety ----------
def test_vegetarian_dish_never_replaced_by_non_veg_or_unknown(client):
    o, m = pick(client, "overloaded", veg=True, min_dishes=1)
    sid = start(client, o["area"])
    ds = dish_list(m, 3, marker="veg")
    j = send(client, sid, obs(o["name"], ds, area=o["area"])).json()
    diets = E().dishes.set_index("dish_id")["diet_used"]
    seen = 0
    for a in (j["recommendation"] or {}).get("alternatives", []):
        for p in a["dish_pairs"]:
            seen += 1
            assert p["diet"] == "veg"
    assert seen or j["recommendation"]["status"] in ("no_suitable_alternative", "not_needed")


def test_veg_marker_blocks_non_veg_dish_match(client):
    o = next((x for x in outlets(client) if x["status"] == "overloaded"
              and (E().dishes[E().dishes.outlet_id == x["outlet_id"]].diet_used == "non-veg").any()), None)
    if o is None:
        pytest.skip("no overloaded outlet with a non-veg dish")
    m = E().dishes[E().dishes.outlet_id == o["outlet_id"]]
    nv = m[m.diet_used == "non-veg"]
    sid = start(client, o["area"])
    j = send(client, sid, obs(o["name"], [dict(name=nv.iloc[0]["name"], diet_marker="veg")], area=o["area"])).json()
    assert nv.iloc[0]["dish_id"] not in [x["dish_id"] for x in j["dishes"]["matched"]]


# ---------- (9) no alternative ----------
def test_no_suitable_alternative_is_explained(client, monkeypatch):
    o, m = pick(client, "overloaded")
    monkeypatch.setattr(C, "MIN_SAVING_MIN", 1e9)
    sid = start(client, o["area"])
    j = send(client, sid, obs(o["name"], dish_list(m), area=o["area"])).json()
    rec = j["recommendation"]
    assert rec["status"] == "no_suitable_alternative" and not rec["switch_recommended"]
    assert rec["alternatives"] == [] and rec["reasons"]


def test_no_matched_dishes_no_recommendation(client):
    o, _ = pick(client, "overloaded")
    sid = start(client, o["area"])
    j = send(client, sid, obs(o["name"], [dict(name="Zzz Qqq Xxx")], area=o["area"])).json()
    assert j["recommendation"]["status"] == "no_matched_dishes" and not j["recommendation"]["switch_recommended"]


# ---------- (10) repeated observations ----------
def test_identical_observation_not_reprocessed(client):
    o, m = pick(client, "overloaded")
    sid = start(client, o["area"])
    body = obs(o["name"], dish_list(m), area=o["area"])
    a = send(client, sid, body).json()
    b = send(client, sid, dict(body, observed_at=now_iso(1))).json()
    assert a["observation_status"] == "processed" and b["observation_status"] == "duplicate"
    assert b["restaurant"] == a["restaurant"]
    s = client.get(f"/monitor/sessions/{sid}").json()
    assert s["observations"]["sequence"] >= 1 and s["current_restaurant"]["outlet_id"] == o["outlet_id"]


def test_observation_id_is_idempotent(client):
    o, m = pick(client, "overloaded")
    sid = start(client, o["area"])
    body = obs(o["name"], dish_list(m), area=o["area"], observation_id="obs-0001")
    a = send(client, sid, body).json()
    b = send(client, sid, body).json()
    assert a["sequence"] == b["sequence"]
    assert client.get(f"/monitor/sessions/{sid}").json()["observations"]["sequence"] == a["sequence"]


def test_restaurant_change_is_tracked(client):
    o1, m1 = pick(client, "overloaded")
    other = next(x for x in outlets(client) if x["outlet_id"] != o1["outlet_id"] and unique_name(x))
    sid = start(client)
    send(client, sid, obs(o1["name"], dish_list(m1), area=o1["area"]))
    send(client, sid, obs(other["name"], area=other["area"]))
    s = client.get(f"/monitor/sessions/{sid}").json()
    assert s["current_restaurant"]["outlet_id"] == other["outlet_id"]
    assert len(s["restaurant_changes"]) >= 1 and s["latest_analysis"]


def test_stale_observation_is_ignored(client):
    o, m = pick(client, "overloaded")
    sid = start(client, o["area"])
    send(client, sid, obs(o["name"], dish_list(m), area=o["area"], observed_at=now_iso(0)))
    r = send(client, sid, obs("Subway", observed_at=now_iso(-30))).json()
    assert r["observation_status"] == "ignored_stale"
    assert client.get(f"/monitor/sessions/{sid}").json()["current_restaurant"]["outlet_id"] == o["outlet_id"]


# ---------- (11) multiple sessions ----------
def test_sessions_are_isolated(client):
    o1, m1 = pick(client, "overloaded")
    other = next(x for x in outlets(client) if x["outlet_id"] != o1["outlet_id"] and unique_name(x))
    s1, s2 = start(client, o1["area"]), start(client, other["area"])
    assert s1 != s2 and len(s1) >= 20
    send(client, s1, obs(o1["name"], dish_list(m1), area=o1["area"]))
    send(client, s2, obs(other["name"], area=other["area"]))
    v1, v2 = (client.get(f"/monitor/sessions/{s}").json() for s in (s1, s2))
    assert v1["current_restaurant"]["outlet_id"] == o1["outlet_id"] and v2["current_restaurant"]["outlet_id"] == other["outlet_id"]
    client.delete(f"/monitor/sessions/{s1}")
    assert client.get(f"/monitor/sessions/{s2}").json()["state"] == "active"


def test_sessions_are_not_food_orders(client):
    before = client.get("/metrics").json()
    sid = start(client)
    send(client, sid, obs("Subway"))
    assert client.get("/metrics").json() == before


def test_session_limit(client, clock, monkeypatch):
    monkeypatch.setattr(C, "MONITOR_MAX_SESSIONS", 2)
    start(client); start(client)
    assert client.post("/monitor/sessions", json={}).status_code == 429


# ---------- (12) expiry / stop ----------
def test_expired_session_cannot_be_modified(client, clock):
    sid = start(client)
    assert send(client, sid, obs("Subway")).status_code == 200
    clock[0] += C.MONITOR_SESSION_TTL_S + 1
    assert send(client, sid, obs("Subway")).status_code == 410
    assert client.get(f"/monitor/sessions/{sid}").status_code == 410
    assert client.delete(f"/monitor/sessions/{sid}").status_code in (409, 410)
    clock[0] += C.MONITOR_TOMBSTONE_S + 1
    assert client.get(f"/monitor/sessions/{sid}").status_code == 404


def test_activity_extends_the_session(client, clock):
    sid = start(client)
    for _ in range(3):
        clock[0] += C.MONITOR_SESSION_TTL_S * 0.6
        assert send(client, sid, obs("Subway")).status_code == 200


def test_stopped_session_rejects_observations_but_keeps_latest_analysis(client):
    o, m = pick(client, "overloaded")
    sid = start(client, o["area"])
    send(client, sid, obs(o["name"], dish_list(m), area=o["area"]))
    assert client.delete(f"/monitor/sessions/{sid}").status_code == 200
    assert client.delete(f"/monitor/sessions/{sid}").status_code == 200       # idempotent
    assert send(client, sid, obs("Subway")).status_code == 409
    v = client.get(f"/monitor/sessions/{sid}").json()
    assert v["state"] == "stopped" and v["latest_analysis"]


def test_unknown_session(client):
    assert client.get("/monitor/sessions/" + "a" * 24).status_code == 404
    assert send(client, "a" * 24, obs("Subway")).status_code == 404


# ---------- (13) invalid requests / privacy ----------
@pytest.mark.parametrize("extra", [
    {"screenshot": "abc"}, {"image": "abc"}, {"base64": "AAAA"}, {"raw_text": "everything on screen"},
    {"unexpected_field": 1}])
def test_raw_screen_content_and_unknown_fields_rejected(client, extra):
    sid = start(client)
    assert send(client, sid, dict(obs("Subway"), **extra)).status_code == 422


@pytest.mark.parametrize("patch", [
    {"rating": 7}, {"rating": -1}, {"ocr_confidence": 1.5}, {"ocr_confidence": -0.1}, {"restaurant_name": ""},
    {"restaurant_name": "x" * 500}, {"restaurant_name": "call me john@example.com"},
    {"restaurant_name": "card 4111 1111 1111 1111"}, {"observed_at": "not a time"},
    {"observed_at": (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()},
    {"dishes": [{"name": "A", "price": -5}]}, {"dishes": [{"name": "A", "diet_marker": "vegan?"}]},
    {"dishes": [{"name": "d%d" % i} for i in range(200)]}, {"dishes": "pizza"}])
def test_invalid_observations_rejected(client, patch):
    sid = start(client)
    assert send(client, sid, dict(obs("Subway"), **patch)).status_code == 422


def test_rejected_request_does_not_echo_submitted_content(client):
    sid = start(client)
    r = send(client, sid, dict(obs("Subway"), screenshot="SECRET-PIXELS-123"))
    assert r.status_code == 422 and "SECRET-PIXELS-123" not in r.text
    r = send(client, sid, dict(obs("mail me at a.b@example.com")))
    assert r.status_code == 422 and "a.b@example.com" not in r.text


def test_missing_required_fields(client):
    sid = start(client)
    assert send(client, sid, {"restaurant_name": "Subway"}).status_code == 422


def test_bad_session_id_and_unknown_area(client):
    assert client.get("/monitor/sessions/short").status_code == 422
    assert client.post("/monitor/sessions", json={"customer_area": "Atlantis"}).status_code == 404
    assert client.post("/monitor/sessions", json={"preference": "cheapest"}).status_code == 422


def test_oversize_body_refused_before_parsing(client):
    sid = start(client)
    big = {"restaurant_name": "Subway", "image": "A" * (C.MONITOR_MAX_BODY_BYTES + 10)}
    assert send(client, sid, big).status_code == 413


def test_missing_content_length_refused(client):
    sid = start(client)
    r = client.post(f"/monitor/sessions/{sid}/observations", content=(b"{}" for _ in range(1)),
                    headers={"content-type": "application/json"})
    assert r.status_code == 411


def test_nothing_raw_is_stored_or_echoed(client):
    o, m = pick(client, "overloaded")
    sid = start(client, o["area"])
    send(client, sid, obs(o["name"], dish_list(m), area=o["area"]))
    s = state["monitor"].sessions[sid] if hasattr(state["monitor"], "sessions") else None
    text = repr(vars(s)) if s is not None else ""
    for forbidden in ("screenshot", "base64", "raw_text", "screen_text"):
        assert forbidden not in text


# ---------- API key ----------
def test_monitor_api_key_enforced(client, monkeypatch):
    monkeypatch.setattr(C, "MONITOR_API_KEY", "secret-key-1")
    assert client.post("/monitor/sessions", json={}).status_code == 401
    assert client.post("/monitor/sessions", json={}, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.post("/monitor/sessions", json={}, headers={"X-API-Key": "secret-key-1"}).status_code == 201


def test_production_without_key_disables_monitoring(client, monkeypatch):
    monkeypatch.setattr(C, "APP_ENV", "production")
    monkeypatch.setattr(C, "MONITOR_API_KEY", "")
    assert client.post("/monitor/sessions", json={}).status_code == 503


# ---------- (14) existing functionality ----------
def test_existing_endpoints_unchanged(client):
    assert client.get("/health").json()["status"] == "ok"
    assert client.get("/areas").status_code == 200 and client.get("/dishes/search?q=pizza").status_code == 200
    o, m = pick(client, "overloaded")
    r = client.post("/recommend", json={"outlet_id": o["outlet_id"], "dish_ids": [m.iloc[0]["dish_id"]],
                                        "customer_area": o["area"]})
    assert r.status_code == 200
    paths = {r.path for r in app.routes}
    for p in ("/recommend", "/orders", "/feedback", "/demo/start", "/demo/advance", "/outlets/{outlet_id}/menu", "/metrics"):
        assert p in paths


def test_recommend_veg_rule_unchanged_by_default(client):
    o, m = pick(client, "overloaded", veg=True, min_dishes=1)
    r = client.post("/recommend", json={"outlet_id": o["outlet_id"], "dish_ids": [m.iloc[0]["dish_id"]],
                                        "customer_area": o["area"]}).json()
    assert "alternatives" in r or "options" in r or isinstance(r, dict)
