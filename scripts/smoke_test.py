"""Start the API in a FRESH process, call every endpoint and the full recommendation workflow, scan the log.

    python scripts/smoke_test.py
"""
import os, sys, time, subprocess, pathlib, json
import httpx

ROOT = pathlib.Path(__file__).resolve().parent.parent
PORT = int(os.getenv("SMOKE_PORT", "8765"))
BASE = f"http://127.0.0.1:{PORT}"
checks = []


def check(name, ok, detail=""):
    checks.append((name, bool(ok), detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail and not ok else ""))


def main():
    env = {**os.environ, "APP_ENV": "dev", "RATE_LIMIT_PER_MIN": "0", "PYTHONWARNINGS": "default"}
    log = open(ROOT / "smoke_server.log", "w")
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)], cwd=ROOT,
                           stdout=log, stderr=subprocess.STDOUT, env=env)
    try:
        c = httpx.Client(base_url=BASE, timeout=30)
        for _ in range(60):
            try:
                if c.get("/health").status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.5)
        h = c.get("/health").json()
        check("GET /health", h["status"] == "ok" and h["forecast_model"] and h["model_error"] is None, h)
        check("coordinate mode reported", h["coordinate_mode"] in ("synthetic", "real"))
        check("GET /areas", len(c.get("/areas").json()) > 10)
        check("GET /forecast/metrics", "mae_model" in c.get("/forecast/metrics").json())
        check("POST /demo/start", c.post("/demo/start", json={"start": "11:00", "end": "14:00"}).status_code == 200)
        for _ in range(14):
            c.post("/demo/advance", json={"minutes": 10})
        outs = c.get("/outlets").json()
        check("GET /outlets", len(outs) == 72 and outs[0]["load"] >= outs[-1]["load"])
        hot = [o for o in outs if o["status"] == "overloaded"]
        check("lunch rush overloads some outlets", len(hot) > 0, len(hot))
        check("GET /outlets?limit=3", len(c.get("/outlets", params={"limit": 3}).json()) == 3)
        o = hot[0]
        menu = c.get(f"/outlets/{o['outlet_id']}/menu").json()
        check("GET /outlets/{id}/menu", len(menu) > 0)
        check("GET /dishes/search", len(c.get("/dishes/search", params={"q": "biryani"}).json()) > 0)
        q = c.get(f"/outlets/{o['outlet_id']}/queue").json()
        check("GET /outlets/{id}/queue", len(q["orders"]) > 0)
        recs = []
        for h_ in hot[:15]:
            d = c.get(f"/outlets/{h_['outlet_id']}/menu").json()[0]["dish_id"]
            r = c.post("/recommend", json={"outlet_id": h_["outlet_id"], "dish_ids": [d], "customer_area": h_["area"]}).json()
            if r["options"]:
                recs.append(r)
            if len(recs) == 2:
                break
        check("POST /recommend returns safe alternatives", len(recs) == 2 and all(op["load_after"] <= 0.8 for r in recs for op in r["options"]))
        a, b = recs
        orders0 = c.get("/health").json()["orders_placed"]
        acc = c.post("/feedback", json={"request_id": a["request_id"], "accepted": True, "option_outlet_id": a["options"][0]["outlet_id"]})
        check("POST /feedback accept", acc.status_code == 200 and acc.json()["switched"] and acc.json()["request_status"] == "COMPLETED")
        dup = c.post("/feedback", json={"request_id": a["request_id"], "accepted": True, "option_outlet_id": a["options"][0]["outlet_id"]})
        check("duplicate accept rejected (409)", dup.status_code == 409, dup.text)
        rej = c.post("/feedback", json={"request_id": b["request_id"], "accepted": False})
        check("POST /feedback reject", rej.status_code == 200 and rej.json()["switched"] is False)
        check("repeat reject rejected (409)", c.post("/feedback", json={"request_id": b["request_id"], "accepted": False}).status_code == 409)
        check("exactly two orders placed", c.get("/health").json()["orders_placed"] == orders0 + 2)
        m = c.get("/metrics").json()
        check("metrics counted once", m["accepted"] == 1 and m["rejected"] == 1 and m["est_saved_min"] > 0, m)
        po = c.post("/orders", json={"outlet_id": o["outlet_id"], "dish_ids": [menu[0]["dish_id"]], "customer_area": o["area"], "client_order_id": "smoke-1"})
        po2 = c.post("/orders", json={"outlet_id": o["outlet_id"], "dish_ids": [menu[0]["dish_id"]], "customer_area": o["area"], "client_order_id": "smoke-1"})
        check("POST /orders idempotent", po.status_code == 200 and po.json()["order_id"] == po2.json()["order_id"])
        check("unknown request -> 404", c.post("/feedback", json={"request_id": "R99999", "accepted": False}).status_code == 404)
        check("bad input -> 422", c.post("/demo/start", json={"start": "25:00", "end": "26:00"}).status_code == 422)
        # ---- screen-monitoring companion (fresh process, real HTTP)
        from datetime import datetime, timezone
        now = lambda: datetime.now(timezone.utc).isoformat()
        sr = c.post("/monitor/sessions", json={"customer_area": o["area"], "preference": "speed"})
        check("POST /monitor/sessions", sr.status_code == 201, sr.text)
        sid = sr.json()["session_id"]
        body = {"restaurant_name": o["name"].upper(), "area": o["area"], "observed_at": now(), "ocr_confidence": 0.93, "rating": 4.1,
                "dishes": [{"name": m_["name"], "price": m_["price_inr"]} for m_ in menu[:3]]}
        ob = c.post(f"/monitor/sessions/{sid}/observations", json=body)
        j = ob.json()
        check("monitor: restaurant identified", ob.status_code == 200 and j["restaurant"]["outlet_id"] == o["outlet_id"], j.get("restaurant"))
        check("monitor: congestion + ML demand labelled", j["congestion"]["level"] in ("busy", "overloaded", "normal", "quiet")
              and j["congestion"]["ml_prediction"]["source"] == "ml_prediction" and j["congestion"]["simulated"]["source"] == "simulated")
        check("monitor: recommendation present", j["recommendation"]["status"] in ("alternatives_found", "no_suitable_alternative", "not_needed"))
        again = c.post(f"/monitor/sessions/{sid}/observations", json=dict(body, observed_at=now())).json()
        check("monitor: identical screen not reprocessed", again["observation_status"] == "duplicate")
        unk = c.post(f"/monitor/sessions/{sid}/observations", json={"restaurant_name": "Zzzz Qqq", "observed_at": now(), "ocr_confidence": 0.9}).json()
        check("monitor: unknown restaurant reported", unk["restaurant"]["status"] == "unknown" and unk["restaurant"]["outlet_id"] is None)
        check("monitor: screenshot field rejected", c.post(f"/monitor/sessions/{sid}/observations", json=dict(body, screenshot="AAAA")).status_code == 422)
        check("monitor: stop session", c.delete(f"/monitor/sessions/{sid}").json()["state"] == "stopped")
        check("monitor: stopped session refuses observations", c.post(f"/monitor/sessions/{sid}/observations", json=body).status_code == 409)
        check("monitor: session is not a food order", c.get("/health").json()["orders_placed"] == orders0 + 3)
        # ---- weather (no internet needed: off by default, then a demo scenario)
        wj = c.get("/weather").json()
        check("GET /weather (off by default)", wj["active_source"] == "off" and len(wj["areas"]) == 36, wj.get("active_source"))
        base = sum(x["status"] == "overloaded" for x in c.get("/outlets").json())
        sc = c.post("/weather/scenario", json={"condition": "heavy_rain"})
        check("POST /weather/scenario", sc.status_code == 200 and len(sc.json()["areas_raining"]) == 36, sc.text[:200])
        check("GET /weather/{area} in scenario", c.get("/weather/Velachery").json()["intensity"] == "heavy")
        wet = sum(x["status"] == "overloaded" for x in c.get("/outlets").json())
        check("heavy rain does not reduce overload", wet >= base, f"{base}->{wet}")
        check("DELETE /weather/scenario", c.delete("/weather/scenario").json()["active_source"] == "off")
        check("unknown outlet -> 404", c.get("/outlets/NOPE/menu").status_code == 404)
    finally:
        srv.terminate()
        try:
            srv.wait(10)
        except subprocess.TimeoutExpired:
            srv.kill()
        log.close()
    text = (ROOT / "smoke_server.log").read_text()
    bad = [l for l in text.splitlines() if any(k in l for k in ("Traceback", "Warning", "ERROR", "Error"))]
    check("server log has no warnings, errors or tracebacks", not bad, bad[:3])
    failed = [n for n, ok, _ in checks if not ok]
    print(f"\n{len(checks) - len(failed)}/{len(checks)} checks passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
