"""Tests for the backend audit fixes. They run the real code paths (no mocking of the logic under test)."""
import json
import subprocess
import sys
import warnings

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import config as C
from app import forecast as F
from app import queue_priority as Q
from app.data_prep import build_areas, coordinate_mode, load_tables, validate_coordinates
from app.engine import (ACCEPTED, COMPLETED, PENDING, AlreadyProcessed, Engine, InvalidOption,
                        RecommendationExpired, UnknownRequest, hhmm)
from app.main import app, eng, reset_rate_limiter
from app.simulator import generate_history

ROOT = C.ROOT


# ------------------------------------------------------------------ fixtures
@pytest.fixture(scope="module")
def tables():
    return load_tables()


@pytest.fixture(scope="module")
def engine(tables):
    d, o, a = tables
    return Engine(d, o, a)


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def big_outlet(e):
    return e.outlets.n_dishes.idxmax()


def some_order(e, oid, k=1):
    dd = e.dishes[e.dishes.outlet_id == oid]
    return list(dd.dish_id.iloc[:k]), e.outlets.at[oid, "area"]


def hot_request(client, preference="speed"):
    """Drive the demo to the lunch rush and return a /recommend response that has options."""
    client.post("/demo/start", json={"start": "11:00", "end": "14:00"})
    for _ in range(14):
        client.post("/demo/advance", json={"minutes": 10})
    for h in [r for r in client.get("/outlets").json() if r["status"] == "overloaded"][:15]:
        dish = client.get(f"/outlets/{h['outlet_id']}/menu").json()[0]["dish_id"]
        rec = client.post("/recommend", json={"outlet_id": h["outlet_id"], "dish_ids": [dish],
                                              "customer_area": h["area"], "preference": preference}).json()
        if rec["options"]:
            return rec, h
    pytest.fail("no overloaded outlet produced an alternative")


# ------------------------------------------------------------------ 1. kitchen occupancy
def test_station_busy_until_food_ready(engine):
    oid = big_outlet(engine)
    S = engine.n_stations[oid]
    ids, area = some_order(engine, oid)
    engine.reset(now=720)
    recs = [engine.place_order(oid, ids, area, t=720.0) for _ in range(S)]
    # every station is occupied until ITS food is ready (old model freed the kitchen after the cook's effort only)
    assert sorted(engine.free_at[oid]) == pytest.approx(sorted(r["ready"] for r in recs))
    assert all(r["ready"] >= r["start"] + r["prep"] for r in recs)
    assert all(r["kitchen_wait"] == 0 for r in recs)
    nxt = engine.place_order(oid, ids, area, t=720.0)
    assert nxt["start"] == pytest.approx(min(r["ready"] for r in recs))   # waits for the first free station
    assert nxt["kitchen_wait"] > 0


def test_pending_counts_orders_in_preparation(engine):
    oid = big_outlet(engine)
    ids, area = some_order(engine, oid)
    engine.reset(now=720)
    assert engine.pending(oid, 720.0) == 0
    r = engine.place_order(oid, ids, area, t=720.0)
    assert engine.pending(oid, 721.0) > 0                 # still cooking -> still counted as work
    assert engine.pending(oid, r["ready"]) == pytest.approx(0)
    assert engine.pending(oid, 721.0) > engine.pending(oid, 725.0) > 0   # decreases as the food gets ready


def test_saturated_throughput_matches_nominal_capacity(engine):
    rng = np.random.default_rng(3)
    for oid in list(engine.outlets.index)[::12]:
        engine.reset(now=0)
        dd, area = engine.dishes[engine.dishes.outlet_id == oid], engine.outlets.at[oid, "area"]
        for _ in range(600):
            ids = list(rng.choice(dd.dish_id.to_numpy(), size=int(rng.choice([1, 2, 3], p=[.5, .35, .15])), replace=False))
            engine.place_order(oid, ids, area, t=0.0)
        od = sorted(engine.orders, key=lambda x: x["ready"])
        thr = sum(x["weight"] for x in od[101:401]) / (od[400]["ready"] - od[100]["ready"])
        assert 0.9 <= thr / engine._rate(oid) <= 1.1, oid


# ------------------------------------------------------------------ 2. consecutive order ETA
def test_consecutive_order_eta_is_monotonic_and_consistent(engine):
    oid = big_outlet(engine)
    ids, area = some_order(engine, oid)
    engine.reset(now=720)
    etas, S = [], engine.n_stations[oid]
    for _ in range(S + 4):
        preview = engine.simulate_order(oid, *engine._order_info(ids)[:2], area, 720.0)
        placed = engine.place_order(oid, ids, area, t=720.0)
        assert preview["eta_min"] == pytest.approx(placed["eta_min"])          # preview == what really happens
        assert placed["delivered"] == pytest.approx(placed["pickup"] + (placed["delivered"] - placed["pickup"]))
        assert placed["pickup"] == pytest.approx(max(placed["ready"], placed["rider_arrival"]))
        assert placed["rider_wait"] == pytest.approx(placed["pickup"] - placed["rider_arrival"])
        assert placed["food_wait"] == pytest.approx(placed["pickup"] - placed["ready"])
        assert min(placed["rider_wait"], placed["food_wait"]) == pytest.approx(0)   # only one side can wait
        etas.append(placed["eta_min"])
    assert all(b >= a - 1e-9 for a, b in zip(etas, etas[1:]))
    assert etas[-1] >= etas[0] + engine._order_info(ids)[1] - 1e-6               # queueing adds at least one prep time


def test_preview_does_not_change_state(engine):
    oid = big_outlet(engine)
    ids, area = some_order(engine, oid)
    engine.reset(now=720)
    before = (list(engine.free_at[oid]), len(engine.arrivals[oid]))
    engine.simulate_order(oid, *engine._order_info(ids)[:2], area, 720.0)
    engine.recommend(oid, ids, area, t=720.0)
    assert (list(engine.free_at[oid]), len(engine.arrivals[oid])) == before


# ------------------------------------------------------------------ 3/4/5. lifecycle, duplicates, invalid ids
def test_duplicate_feedback_is_rejected_and_counted_once(client):
    rec, h = hot_request(client)
    n0 = client.get("/health").json()["orders_placed"]
    body = {"request_id": rec["request_id"], "accepted": True, "option_outlet_id": rec["options"][0]["outlet_id"]}
    first = client.post("/feedback", json=body)
    assert first.status_code == 200 and first.json()["switched"] is True
    again = client.post("/feedback", json=body)
    assert again.status_code == 409 and "COMPLETED" in again.json()["detail"]
    reject_after = client.post("/feedback", json={"request_id": rec["request_id"], "accepted": False})
    assert reject_after.status_code == 409
    assert client.get("/health").json()["orders_placed"] == n0 + 1          # exactly one order placed
    m = client.get("/metrics").json()
    assert m["accepted"] == 1 and m["rejected"] == 0
    assert m["est_saved_min"] == pytest.approx(rec["options"][0]["saving_min"])


def test_lifecycle_states(client):
    rec, h = hot_request(client)
    e = eng()
    assert e.requests[rec["request_id"]]["status"] == PENDING
    out = client.post("/feedback", json={"request_id": rec["request_id"], "accepted": False}).json()
    assert out["request_status"] == COMPLETED and out["decision"] == "REJECTED" and out["switched"] is False
    assert e.requests[rec["request_id"]]["status"] == COMPLETED
    assert e.requests[rec["request_id"]]["order_id"] == out["order_id"]


def test_rejection_counts_once_and_places_original_order(client):
    rec, h = hot_request(client)
    out = client.post("/feedback", json={"request_id": rec["request_id"], "accepted": False}).json()
    assert out["outlet_id"] == h["outlet_id"]
    m = client.get("/metrics").json()
    assert m["rejected"] == 1 and m["accepted"] == 0 and m["est_saved_min"] == 0


def test_invalid_options_do_not_consume_the_request(client):
    rec, h = hot_request(client)
    rid = rec["request_id"]
    assert client.post("/feedback", json={"request_id": rid, "accepted": True, "option_outlet_id": "ZZZ"}).status_code == 422
    assert client.post("/feedback", json={"request_id": rid, "accepted": True}).status_code == 422
    assert eng().requests[rid]["status"] == PENDING                      # still decidable
    ok = client.post("/feedback", json={"request_id": rid, "accepted": True, "option_outlet_id": rec["options"][0]["outlet_id"]})
    assert ok.status_code == 200


def test_accepting_when_nothing_was_offered_is_invalid(client):
    client.post("/demo/start", json={"start": "08:00", "end": "09:00"})
    o = client.get("/outlets").json()[-1]
    d = client.get(f"/outlets/{o['outlet_id']}/menu").json()[0]["dish_id"]
    rec = client.post("/recommend", json={"outlet_id": o["outlet_id"], "dish_ids": [d], "customer_area": o["area"]}).json()
    assert rec["options"] == []
    assert client.post("/feedback", json={"request_id": rec["request_id"], "accepted": True,
                                          "option_outlet_id": o["outlet_id"]}).status_code == 422
    done = client.post("/feedback", json={"request_id": rec["request_id"], "accepted": False})
    assert done.status_code == 200
    assert client.get("/metrics").json()["rejected"] == 0              # nothing was suggested, so nothing was rejected


def test_expired_and_stale_recommendations(engine):
    oid = big_outlet(engine)
    ids, area = some_order(engine, oid)
    engine.reset(now=720)
    for _ in range(60):                                               # overload the outlet
        engine.place_order(oid, ids, area, t=720.0)
    rec = engine.recommend(oid, ids, area, t=720.0)
    if not rec["options"]:
        pytest.skip("no alternative for this outlet")
    rid = engine.register_request(rec, oid, ids, area, t=720.0)
    opt = rec["options"][0]["outlet_id"]
    with pytest.raises(RecommendationExpired):
        engine.feedback(rid, True, opt, t=720.0 + C.REQUEST_TTL_MIN + 1)
    assert engine.requests[rid]["status"] == PENDING and engine.stats["accepted"] == 0
    engine.feedback(rid, False, t=720.0 + C.REQUEST_TTL_MIN + 1)       # rejecting an old request is still allowed
    assert engine.requests[rid]["status"] == COMPLETED


def test_alternative_that_became_unsafe_is_refused(engine):
    oid = big_outlet(engine)
    ids, area = some_order(engine, oid)
    engine.reset(now=720)
    for _ in range(60):
        engine.place_order(oid, ids, area, t=720.0)
    rec = engine.recommend(oid, ids, area, t=720.0)
    if not rec["options"]:
        pytest.skip("no alternative for this outlet")
    rid = engine.register_request(rec, oid, ids, area, t=720.0)
    alt = rec["options"][0]
    adish, aarea = [d["dish_id"] for d in alt["dishes"]], area
    for _ in range(80):                                                # someone fills the alternative first
        engine.place_order(alt["outlet_id"], adish, aarea, t=721.0)
    from app.engine import RecommendationUnavailable
    with pytest.raises(RecommendationUnavailable):
        engine.feedback(rid, True, alt["outlet_id"], t=721.0)
    assert engine.requests[rid]["status"] == PENDING and engine.stats["accepted"] == 0


def test_unknown_and_malformed_request_ids(client, engine):
    r = client.post("/feedback", json={"request_id": "R99999", "accepted": False})
    assert r.status_code == 404 and r.json()["code"] == "unknown_request"
    for bad in ["../etc", "R 1", "R1;DROP", "x" * 50, ""]:
        assert client.post("/feedback", json={"request_id": bad, "accepted": False}).status_code == 422
    with pytest.raises(UnknownRequest):
        engine.feedback("nope", False)


def test_idempotent_order_placement(client):
    client.post("/demo/start", json={"start": "09:00", "end": "10:00"})
    o = client.get("/outlets").json()[0]
    d = client.get(f"/outlets/{o['outlet_id']}/menu").json()[0]["dish_id"]
    body = {"outlet_id": o["outlet_id"], "dish_ids": [d], "customer_area": o["area"], "client_order_id": "abc-123"}
    a, b = client.post("/orders", json=body).json(), client.post("/orders", json=body).json()
    assert a["order_id"] == b["order_id"]
    assert client.get("/health").json()["orders_placed"] == 1


# ------------------------------------------------------------------ 6. invalid outlet / dish combinations
def test_invalid_outlet_dish_combinations(client):
    outs = [r["outlet_id"] for r in client.get("/outlets").json()[:2]]
    area = client.get("/areas").json()[0]
    dish0 = client.get(f"/outlets/{outs[0]}/menu").json()[0]["dish_id"]
    post = lambda **kw: client.post("/recommend", json={"outlet_id": outs[0], "dish_ids": [dish0], "customer_area": area, **kw})
    assert post(outlet_id=outs[1]).status_code == 422                      # dish belongs to another outlet
    assert post(outlet_id="NOPE").status_code == 404
    assert post(dish_ids=["D99999"]).status_code == 404
    assert post(dish_ids=[dish0, dish0]).status_code == 422                # duplicate dishes
    assert post(dish_ids=[]).status_code == 422
    assert post(dish_ids=[dish0] * 6).status_code == 422
    assert post(customer_area="Atlantis").status_code == 404
    assert post(preference="cheapest").status_code == 422
    assert post(outlet_id="O1; drop").status_code == 422
    assert client.post("/orders", json={"outlet_id": outs[1], "dish_ids": [dish0], "customer_area": area}).status_code == 422


# ------------------------------------------------------------------ 7. synthetic vs real coordinates
def test_default_coordinates_are_synthetic_and_flagged(tables, client):
    d, o, a = tables
    assert (a.coord_source == "synthetic").all() and coordinate_mode(a) == "synthetic"
    assert client.get("/health").json()["coordinate_mode"] == "synthetic"
    rec, _ = hot_request(client)
    assert rec["coordinate_mode"] == "synthetic"
    assert all(opt["distance_km"] is None for opt in rec["options"])      # never present synthetic distances as real


def test_real_coordinates_used_only_when_complete(tables, tmp_path, monkeypatch):
    d, o, a = tables
    names = sorted(o.area.unique())
    real = pd.DataFrame({"area": names, "lat": np.linspace(12.9, 13.2, len(names)), "lon": np.linspace(80.1, 80.3, len(names))})
    f = tmp_path / "real_areas.csv"
    monkeypatch.setattr(C, "REAL_AREAS_CSV", f)
    real.to_csv(f, index=False)
    areas = build_areas(o.area, np.random.default_rng(0))
    assert coordinate_mode(areas) == "real" and (areas.coord_source == "real").all()
    assert areas.set_index("area").loc[names[0], "lat"] == pytest.approx(12.9)
    real.iloc[:-3].to_csv(f, index=False)                                  # incomplete file
    with pytest.warns(UserWarning, match="SYNTHETIC"):
        partial = build_areas(o.area, np.random.default_rng(0))
    assert coordinate_mode(partial) == "synthetic"                          # never mix real and random points


def test_real_mode_exposes_distances(tables):
    d, o, a = tables
    a2 = a.copy()
    a2["coord_source"] = "real"                                              # test fixture only
    e = Engine(d, o, a2)
    assert e.coordinate_mode == "real"
    oid = big_outlet(e)
    ids, area = some_order(e, oid)
    e.reset(now=720)
    for _ in range(80):
        e.place_order(oid, ids, area, t=720.0)
    opts = e.recommend(oid, ids, area, t=720.0)["options"]
    assert opts and all(isinstance(x["distance_km"], float) and x["distance_km"] <= C.MAX_KM + 1e-9 for x in opts)


@pytest.mark.parametrize("lat,lon", [(91, 80), (-91, 80), (13, 181), (13, -181), (np.nan, 80), ("abc", 80)])
def test_invalid_coordinates_rejected(lat, lon):
    with pytest.raises(ValueError):
        validate_coordinates(pd.DataFrame({"area": ["A"], "lat": [lat], "lon": [lon]}))


def test_duplicate_or_missing_columns_rejected():
    with pytest.raises(ValueError):
        validate_coordinates(pd.DataFrame({"area": ["A", "A"], "lat": [1, 2], "lon": [3, 4]}))
    with pytest.raises(ValueError):
        validate_coordinates(pd.DataFrame({"area": ["A"], "lat": [1]}))


# ------------------------------------------------------------------ 8. forecast model loading
def test_model_loads_in_fresh_process_without_warnings():
    code = "from app.forecast import load_model; m = load_model(); print(type(m).__name__)"
    r = subprocess.run([sys.executable, "-W", "error", "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert "HistGradientBoostingRegressor" in r.stdout


def test_missing_model_gives_clear_error(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "MODEL_PATH", tmp_path / "none.joblib")
    monkeypatch.setattr(C, "META_PATH", tmp_path / "none.json")
    with pytest.raises(F.ModelLoadError, match="not found"):
        F.load_model()


def test_corrupted_model_gives_clear_error(tmp_path, monkeypatch):
    bad = tmp_path / "forecast.joblib"
    bad.write_bytes(b"this is not a model")
    monkeypatch.setattr(C, "MODEL_PATH", bad)
    monkeypatch.setattr(C, "META_PATH", tmp_path / "none.json")
    with pytest.raises(F.ModelLoadError, match="could not be read"):
        F.load_model()


def test_version_mismatch_is_reported_not_suppressed(tmp_path, monkeypatch):
    meta = tmp_path / "meta.json"
    meta.write_text(json.dumps({"sklearn": "0.0.1"}))
    monkeypatch.setattr(C, "META_PATH", meta)
    with pytest.raises(F.ModelLoadError, match="scikit-learn"):
        F.load_model()


def test_engine_survives_missing_model_and_says_so(tables, tmp_path, monkeypatch):
    monkeypatch.setattr(C, "MODEL_PATH", tmp_path / "none.joblib")
    monkeypatch.setattr(C, "META_PATH", tmp_path / "none.json")
    monkeypatch.setattr(C, "AUTO_REBUILD_MODEL", False)
    d, o, a = tables
    e = Engine(d, o, a)
    assert e.model is None and "not found" in e.model_error
    assert len(e.overview(3)) == 3                                          # fallback heuristic keeps the API usable


def test_model_is_rebuilt_when_unusable(tables, tmp_path, monkeypatch):
    monkeypatch.setattr(C, "MODEL_DIR", tmp_path)
    monkeypatch.setattr(C, "MODEL_PATH", tmp_path / "forecast.joblib")
    monkeypatch.setattr(C, "META_PATH", tmp_path / "forecast_meta.json")
    monkeypatch.setattr(C, "METRICS_PATH", tmp_path / "forecast_metrics.json")
    d, o, a = tables
    with pytest.warns(RuntimeWarning, match="rebuilding"):
        model, err = F.ensure_model(d, o, rebuild=True)
    assert err is None and model is not None
    assert json.loads((tmp_path / "forecast_meta.json").read_text())["features"] == F.FEATURES


# ------------------------------------------------------------------ 9. forecast features / leakage
@pytest.fixture(scope="module")
def small_history(tables):
    d, o, a = tables
    return generate_history(o, d, days=4, seed=5), o


def test_training_table_shape_order_and_no_missing_values(small_history):
    hist, outlets = small_history
    tab = F.training_table(hist, outlets)
    assert list(tab[F.FEATURES].columns) == F.FEATURES
    assert not tab[F.FEATURES + ["target"]].isna().any().any()
    assert (hist.sort_values(["day", "outlet_id", "t"]).groupby(["day", "outlet_id"]).t.diff().dropna() == C.WINDOW_MIN).all()


def test_features_never_use_the_future(small_history):
    hist, outlets = small_history
    day, oid, t = 2, outlets.outlet_id.iloc[3], 13 * 60
    base = F.training_table(hist, outlets)
    row = base[(base.day == day) & (base.outlet_id == oid) & (base.t == t)].iloc[0]
    changed = hist.copy()
    fut = (changed.day == day) & (changed.outlet_id == oid) & (changed.t >= t)         # corrupt everything from t on
    changed.loc[fut, "arr"] = changed.loc[fut, "arr"] + 1000.0
    row2 = F.training_table(changed, outlets).query("day == @day and outlet_id == @oid and t == @t").iloc[0]
    assert np.allclose(row[F.FEATURES].astype(float), row2[F.FEATURES].astype(float))   # features unchanged
    assert row2.target == pytest.approx(row.target + 2000.0)                              # target sees the future


def test_lags_do_not_cross_days(small_history):
    hist, outlets = small_history
    tab = F.training_table(hist, outlets)
    first = tab[tab.t == C.OPEN_HOUR * 60]
    assert (first[["w0", "w1", "w2", "w3"]] == 0).all().all()                              # nothing before opening


def test_serving_features_equal_training_features(small_history, tables):
    hist, outlets = small_history
    d, o, a = tables
    e = Engine(d, o, a, model=None)
    oid, day, t = outlets.outlet_id.iloc[5], 1, 13 * 60
    tab = F.training_table(hist, outlets)
    row = tab[(tab.day == day) & (tab.outlet_id == oid) & (tab.t == t)].iloc[0]
    h = hist[(hist.day == day) & (hist.outlet_id == oid)]
    e.reset(now=t, dow=int(h.dow.iloc[0]), rain=bool(h.rain.iloc[0]))
    for _, w in h[(h.t < t) & (h.t >= t - 60)].iterrows():
        e.arrivals[oid].append((w.t + 7.0, w.arr))                 # one arrival per window, mid-window
    if h[h.t == t].event.iloc[0]:
        e.event_outlets[oid] = (t, t + 15)
    live = e._features(oid, float(t))
    for f in F.FEATURES:
        assert live[f] == pytest.approx(float(row[f])), f


def test_time_based_split_and_baselines_reported():
    m = json.loads(C.METRICS_PATH.read_text())
    tr_end, te_start = int(m["train_days"].split("-")[1]), int(m["test_days"].split("-")[0])
    assert tr_end < te_start
    assert {"mae_baseline_last30", "mae_baseline_same_time_mean", "r2_baseline_same_time_mean"} <= set(m)
    assert "SIMULATED" in m["note"]


# ------------------------------------------------------------------ 10. FIFO vs priority scheduling
def make_orders(n=60, seed=1):
    rng = np.random.default_rng(seed)
    out = []
    for i in range(n):
        t = float(i * 0.5)
        out.append(dict(order_id=f"X{i:03d}", placed_at=t, weight=float(rng.uniform(1.5, 6)), prep=float(rng.uniform(5, 25)),
                        rider_arrival=t + float(rng.uniform(6, 12))))
    return out


def test_every_policy_serves_every_order_once():
    orders = make_orders()
    for pol in Q.ALL_POLICIES:
        res = Q.schedule(orders, rate=2.0, stations=3, policy=pol)
        assert sorted(r["order_id"] for r in res) == sorted(o["order_id"] for o in orders)
        assert all(r["start"] >= r["placed_at"] - 1e-9 for r in res)


def test_fifo_never_overtakes_and_metrics_are_sane():
    res = Q.compare_policies(make_orders(), rate=2.0, stations=3, policies=Q.ALL_POLICIES)
    assert res["fifo"]["overtaken_pct"] == 0
    for m in res.values():
        assert 0 < m["fairness_jain"] <= 1 and m["p90_queue_wait"] <= m["max_queue_wait"] + 1e-9
        assert m["p90_pickup_delay"] >= m["avg_pickup_delay"] * 0.5


def test_policies_are_compared_on_identical_orders():
    orders = make_orders()
    frozen = json.dumps(orders)
    Q.compare_policies(orders, 2.0, 3, Q.ALL_POLICIES)
    assert json.dumps(orders) == frozen                                     # inputs untouched, same orders for all


def test_starvation_guard_bounds_waiting():
    # one cheap, old order against a stream of urgent, long-prep orders: unguarded priority keeps skipping it
    orders = [dict(order_id="BLOCK", placed_at=0.0, weight=1.0, prep=10.0, rider_arrival=5.0),   # keeps the station busy
              dict(order_id="OLD", placed_at=0.5, weight=1.0, prep=2.0, rider_arrival=60.0)]
    for i in range(80):
        t = 1.0 + i * 0.6
        orders.append(dict(order_id=f"N{i:03d}", placed_at=t, weight=2.0, prep=24.0, rider_arrival=t + 3))
    free = Q.schedule(orders, rate=2.0, stations=1, policy="priority", guard=20.0)
    guarded = Q.schedule(orders, rate=2.0, stations=1, policy="priority_guarded", guard=20.0)
    wait = lambda res: next(r for r in res if r["order_id"] == "OLD")["queue_wait"]
    longest = max(max(o["prep"], o["weight"] * 1 / 2.0) for o in orders)
    assert wait(guarded) <= 20.0 + longest + 1e-6                            # bounded by guard + one service time
    assert wait(free) > 10 * wait(guarded)                                   # the unguarded policy starves it for ages


def test_priority_formula_ablation_is_reproducible():
    orders = make_orders(80, seed=4)
    v = Q.compare_variants(orders, 1.6, 2, {"a": ("priority", Q.W), "b": ("priority", (Q.W[0], Q.W[1], 0.0, Q.W[3]))})
    assert set(v) == {"a", "b"} and v["a"]["n"] == v["b"]["n"] == 80


def test_queue_endpoint_sorted_and_contains_fifo_rank(client):
    hot_request(client)
    o = client.get("/outlets").json()[0]["outlet_id"]
    q = client.get(f"/outlets/{o}/queue").json()
    assert q["orders"], "busy outlet should have orders in preparation"
    ranks = [x["fifo_rank"] for x in q["orders"]]
    assert len(set(ranks)) == len(ranks) and min(ranks) >= 1               # unique (the list is truncated to 25)
    by_time = sorted(q["orders"], key=lambda x: x["placed_at"])
    assert [x["fifo_rank"] for x in by_time] == sorted(ranks)               # fifo_rank follows placement order
    key = [(-(x["waiting_min"] > C.QUEUE_MAX_WAIT_MIN), -x["priority"]) for x in q["orders"]]
    assert key == sorted(key)


# ------------------------------------------------------------------ 11. evaluation metric consistency
def test_evaluation_accounting_is_consistent(tables):
    import importlib
    sys.path.insert(0, str(ROOT / "scripts"))
    R = importlib.import_module("run_evaluation")
    d, o, a = tables
    e = Engine(d, o, a)
    cfg = dict(dow=3, rain=True, spike_outlets=3, t0=12, t1=13.5)
    res, base, e = R.one_scenario(e, o, d, a, "mini", cfg, 0.7)          # raises AssertionError on any inconsistency
    s = res["suggestions"]
    assert s["accepted"] + s["rejected"] == s["suggested"]
    assert (res["estimated_saved_min_total"] > 0) == (s["accepted"] > 0)       # the old bug: accepted > 0 but saved == 0
    assert res["orders"] == res["without"]["orders"] == res["with_system"]["orders"]
    assert res["without"] == R.summarize_pandas(base)                          # independent recomputation
    assert round(res["switch_rate_pct"], 1) == round(100 * s["accepted"] / res["orders"], 1)


def test_baseline_run_is_deterministic_and_state_is_reset(tables):
    import importlib
    sys.path.insert(0, str(ROOT / "scripts"))
    R = importlib.import_module("run_evaluation")
    from app.simulator import generate_orders
    d, o, a = tables
    e = Engine(d, o, a)
    cfg = dict(dow=3, rain=True, spike_outlets=2, t0=12, t1=13)
    orders = generate_orders(o, d, a, 720, 780, dow=3, rain=True, event_outlets=[])
    r1, _, _ = R.run("baseline", e, orders, {}, cfg, 0.7)
    s1 = R.summarize(r1)
    R.run("system", e, orders, {}, cfg, 0.7)                                   # pollutes state if reset is incomplete
    r2, st, reqs = R.run("baseline", e, orders, {}, cfg, 0.7)
    assert R.summarize(r2) == s1
    assert e.stats["requests"] == 0 and not e.requests                         # reset between scenarios


def test_estimated_saving_is_recorded_on_acceptance(engine):
    oid = big_outlet(engine)
    ids, area = some_order(engine, oid)
    engine.reset(now=720)
    for _ in range(80):
        engine.place_order(oid, ids, area, t=720.0)
    rec = engine.recommend(oid, ids, area, t=720.0)
    if not rec["options"]:
        pytest.skip("no alternative")
    rid = engine.register_request(rec, oid, ids, area, t=720.0)
    out = engine.feedback(rid, True, rec["options"][0]["outlet_id"], t=720.0)
    assert engine.stats["est_saved_min"] > 0
    assert engine.stats["est_saved_min"] == pytest.approx(rec["options"][0]["saving_min"])
    assert out["est_saving_min"] == pytest.approx(rec["options"][0]["saving_min"])


# ------------------------------------------------------------------ 12. API validation, errors, security
@pytest.mark.parametrize("body", [
    {"start": "25:00", "end": "26:00"}, {"start": "9:00", "end": "10:00"}, {"start": "10:00", "end": "09:00"},
    {"start": "10:00", "end": "10:00"}, {"start": "00:00", "end": "23:59"}, {"start": "abc", "end": "10:00"},
    {"start": "10:00", "end": "11:00", "spike_outlets": -1}, {"start": "10:00", "end": "11:00", "spike_outlets": 999},
])
def test_demo_start_validation(client, body):
    assert client.post("/demo/start", json=body).status_code == 422


@pytest.mark.parametrize("body", [{"minutes": 0}, {"minutes": -5}, {"minutes": 500}, {"minutes": "soon"}])
def test_demo_advance_validation(client, body):
    assert client.post("/demo/advance", json=body).status_code == 422


@pytest.mark.parametrize("url", ["/outlets?limit=0", "/outlets?limit=9999", "/outlets?limit=abc", "/dishes/search?q=",
                                 "/dishes/search", "/dishes/search?q=" + "a" * 50, "/dishes/search?q=rice&limit=0"])
def test_query_validation(client, url):
    assert client.get(url).status_code == 422


def test_error_responses_hide_internals(client, monkeypatch):
    with TestClient(app, raise_server_exceptions=False) as c:
        monkeypatch.setattr(type(eng()), "overview", lambda self, limit=None: 1 / 0)
        r = c.get("/outlets")
    assert r.status_code == 500 and r.json() == {"detail": "Internal server error", "code": "internal_error"}
    assert "Traceback" not in r.text and "ZeroDivision" not in r.text
    assert client.get("/no/such/route").status_code == 404


def test_rate_limit(client, monkeypatch):
    monkeypatch.setattr(C, "RATE_LIMIT_PER_MIN", 5)
    reset_rate_limiter()
    codes = [client.get("/areas").status_code for _ in range(7)]
    assert codes[:5] == [200] * 5 and codes[5:] == [429, 429]
    r = client.get("/areas")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) >= 1
    assert client.get("/health").status_code == 200                          # health checks are never limited
    reset_rate_limiter()


def test_admin_protection(client, monkeypatch):
    monkeypatch.setattr(C, "APP_ENV", "production")
    monkeypatch.setattr(C, "ADMIN_API_KEY", "")
    assert client.post("/demo/start", json={}).status_code == 503            # production without a key: disabled
    monkeypatch.setattr(C, "ADMIN_API_KEY", "s3cret")
    assert client.post("/demo/start", json={}).status_code == 401
    assert client.post("/demo/start", json={}, headers={"X-API-Key": "wrong"}).status_code == 401
    assert client.post("/demo/start", json={}, headers={"X-API-Key": "s3cret"}).status_code == 200
    assert client.post("/demo/advance", json={}, headers={"X-API-Key": "s3cret"}).status_code == 200
    assert client.get("/outlets").status_code == 200                         # customer endpoints stay open


def test_dev_mode_keeps_demo_open_without_a_key(client, monkeypatch):
    monkeypatch.setattr(C, "APP_ENV", "dev")
    monkeypatch.setattr(C, "ADMIN_API_KEY", "")
    assert client.post("/demo/start", json={}).status_code == 200


def _cors(env, origin):
    code = ("from fastapi.testclient import TestClient; from app.main import app; c = TestClient(app); "
            f"r = c.options('/health', headers={{'Origin': '{origin}', 'Access-Control-Request-Method': 'GET'}}); "
            "print(r.headers.get('access-control-allow-origin'))")
    import os
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, env={**os.environ, **env})
    assert r.returncode == 0, r.stderr
    return r.stdout.strip().splitlines()[-1]


def test_cors_restricted_in_production_open_in_dev():
    prod = {"APP_ENV": "production", "CORS_ORIGINS": "https://shop.example.com"}
    assert _cors(prod, "https://shop.example.com") == "https://shop.example.com"
    assert _cors(prod, "https://evil.example.com") == "None"
    assert _cors({"APP_ENV": "production", "CORS_ORIGINS": ""}, "https://shop.example.com") == "None"
    assert _cors({"APP_ENV": "dev"}, "http://localhost:5173") in ("*", "http://localhost:5173")


def test_response_models_keep_the_existing_contract(client):
    rec, _ = hot_request(client)
    assert {"request_id", "clock", "current", "options", "should_switch", "reason"} <= set(rec)
    assert {"outlet_id", "name", "load", "status", "eta_min", "price"} <= set(rec["current"])
    opt = rec["options"][0]
    assert {"outlet_id", "name", "area", "dishes", "similarity", "price", "price_diff", "rating", "eta_min",
            "saving_min", "load_after", "incentive", "score"} <= set(opt)
    h = client.get("/health").json()
    assert {"status", "outlets", "dishes", "forecast_model", "clock", "orders_placed"} <= set(h)
    assert {"outlet_id", "name", "area", "capacity", "load", "status", "pending_weight", "forecast30",
            "kitchen_wait_min"} <= set(client.get("/outlets").json()[0])
    m = client.get("/metrics").json()
    assert {"requests", "suggested", "accepted", "rejected", "est_saved_min", "switch_rate_pct_of_suggestions",
            "orders_placed", "overloaded_outlets_now"} <= set(m)
    placed = client.post("/feedback", json={"request_id": rec["request_id"], "accepted": True,
                                            "option_outlet_id": opt["outlet_id"]}).json()
    assert {"order_id", "outlet_id", "dish_ids", "customer_area", "placed_at", "weight", "prep", "price", "eta_min",
            "delivered", "ready", "rider_arrival", "pickup", "kitchen_wait", "rider_wait", "food_wait",
            "load_at_placement", "switched", "from_outlet"} <= set(placed)


def test_all_original_routes_still_exist():
    original = {("GET", "/health"), ("GET", "/areas"), ("GET", "/outlets"), ("GET", "/outlets/{outlet_id}/menu"),
                ("GET", "/outlets/{outlet_id}/queue"), ("GET", "/dishes/search"), ("POST", "/recommend"),
                ("POST", "/orders"), ("POST", "/feedback"), ("GET", "/metrics"), ("GET", "/forecast/metrics"),
                ("POST", "/demo/start"), ("POST", "/demo/advance")}
    have = {(m, r.path) for r in app.routes if hasattr(r, "methods") for m in r.methods}
    assert original <= have


def test_hhmm_helper():
    assert hhmm(0) == "00:00" and hhmm(13 * 60 + 5) == "13:05"

def test_overload_eta_capped_at_one_hour(engine):
    oid = big_outlet(engine)
    ids, area = some_order(engine, oid)
    engine.reset(now=720)
    for _ in range(engine.n_stations[oid] * 5):
        placed = engine.place_order(oid, ids, area, t=720.0)
        assert placed['eta_min'] <= C.MAX_ETA_MIN + 1e-9
    rec = engine.recommend(oid, ids, area, t=720.0)
    assert rec['current']['status'] == 'overloaded'
    assert rec['current']['eta_min'] <= 60.0
