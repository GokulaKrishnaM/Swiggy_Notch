import pytest
from fastapi.testclient import TestClient
from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _busy_setup(client):
    client.post("/demo/start", json={"start": "11:00", "end": "14:00"})
    for _ in range(14):
        client.post("/demo/advance", json={"minutes": 10})
    ov = client.get("/outlets").json()
    return ov


def test_health(client):
    r = client.get("/health").json()
    assert r["status"] == "ok" and r["outlets"] > 50 and r["forecast_model"]


def test_unknown_ids_rejected(client):
    assert client.post("/recommend", json={"outlet_id": "NOPE", "dish_ids": ["D00001"], "customer_area": "X"}).status_code == 404
    o = client.get("/outlets").json()[0]["outlet_id"]
    assert client.get(f"/outlets/{o}/menu").status_code == 200


def test_dish_must_belong_to_outlet(client):
    outs = [r["outlet_id"] for r in client.get("/outlets").json()[:2]]
    dish = client.get(f"/outlets/{outs[0]}/menu").json()[0]["dish_id"]
    r = client.post("/recommend", json={"outlet_id": outs[1], "dish_ids": [dish], "customer_area": client.get("/areas").json()[0]})
    assert r.status_code == 422


def test_no_switch_when_quiet(client):
    client.post("/demo/start", json={"start": "08:00", "end": "09:00"})
    o = client.get("/outlets").json()[-1]
    d = client.get(f"/outlets/{o['outlet_id']}/menu").json()[0]["dish_id"]
    r = client.post("/recommend", json={"outlet_id": o["outlet_id"], "dish_ids": [d], "customer_area": o["area"]}).json()
    assert r["should_switch"] is False and r["options"] == []


def test_overload_gives_safe_options_and_feedback(client):
    ov = _busy_setup(client)
    hot = [r for r in ov if r["status"] == "overloaded"]
    assert hot, "stress scenario should overload at least one outlet"
    found = False
    for h in hot[:8]:
        dish = client.get(f"/outlets/{h['outlet_id']}/menu").json()[0]["dish_id"]
        rec = client.post("/recommend", json={"outlet_id": h["outlet_id"], "dish_ids": [dish],
                                              "customer_area": h["area"], "preference": "speed"}).json()
        for opt in rec["options"]:
            found = True
            assert opt["load_after"] <= 0.8 + 1e-9          # safe-limit rule
            assert opt["saving_min"] >= 8 and opt["similarity"] >= 0.35
            assert opt["outlet_id"] != h["outlet_id"]
        if rec["options"]:
            placed = client.post("/feedback", json={"request_id": rec["request_id"], "accepted": True,
                                                    "option_outlet_id": rec["options"][0]["outlet_id"]}).json()
            assert placed["switched"] is True
            # a request that is already COMPLETED can never be decided again (old code allowed this: a bug)
            again = client.post("/feedback", json={"request_id": rec["request_id"], "accepted": True,
                                                   "option_outlet_id": "ZZZ"})
            assert again.status_code == 409
            break
    assert found
    for h in hot[:8]:
        dish = client.get(f"/outlets/{h['outlet_id']}/menu").json()[0]["dish_id"]
        fresh = client.post("/recommend", json={"outlet_id": h["outlet_id"], "dish_ids": [dish],
                                                "customer_area": h["area"], "preference": "speed"}).json()
        if fresh["options"]:
            bad = client.post("/feedback", json={"request_id": fresh["request_id"], "accepted": True,
                                                 "option_outlet_id": "ZZZ"})
            assert bad.status_code == 422
            break
    m = client.get("/metrics").json()
    assert m["accepted"] >= 1


def test_veg_dish_never_replaced_by_nonveg(client):
    e = client.app.state if False else None
    from app.main import eng
    ix = eng().index
    veg = eng().dishes[eng().dishes.diet_used == "veg"].dish_id.iloc[0]
    for o in list(eng().outlets.index)[:20]:
        m = ix.best_in_outlet(veg, o)
        if m:
            assert eng().dish_row.at[m[0], "diet_used"] not in ("non-veg", "egg")


def test_queue_endpoint(client):
    _busy_setup(client)
    o = client.get("/outlets").json()[0]["outlet_id"]
    q = client.get(f"/outlets/{o}/queue").json()
    pr = [x["priority"] for x in q["orders"]]
    assert pr == sorted(pr, reverse=True)
