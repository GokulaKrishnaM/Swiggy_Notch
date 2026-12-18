"""Replay demo days twice (without / with the system) and compare delivery outcomes.

Both runs use IDENTICAL customers (same orders, same random draws). Every number is recomputed
independently and cross-checked; the script stops with an AssertionError if anything is inconsistent.

Customers accept the best suggestion with probability
    p = willing * sigmoid((saving - 10) / 4) * sqrt(similarity)
This is an ASSUMPTION (there is no real user data). The sensitivity table varies `willing`.
All results come from a SIMULATION and are not evidence of real-world performance.
"""
import sys, pathlib, json, math, copy, argparse
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
import numpy as np
import pandas as pd
from app import config as C
from app.data_prep import load_tables
from app.engine import Engine, COMPLETED
from app.simulator import generate_orders
from app.queue_priority import compare_policies, compare_variants, POLICIES, ALL_POLICIES, W

WILLING_DEFAULT = 0.7
SCENARIOS = {                       # t0, t1 in hours
    "stress": dict(dow=3, rain=True, spike_outlets=8, t0=10, t1=15),
    "normal": dict(dow=1, rain=False, spike_outlets=0, t0=10, t1=15),
    "light":  dict(dow=1, rain=False, spike_outlets=0, t0=10, t1=15, demand_scale=0.5),   # half the demand
}


def summarize(orders):
    eta = np.array([o["eta_min"] for o in orders])
    return dict(orders=len(orders), avg_delivery_min=round(float(eta.mean()), 1),
                p90_delivery_min=round(float(np.percentile(eta, 90)), 1),
                late_over_45_pct=round(float((eta > 45).mean() * 100), 1),
                avg_rider_wait_min=round(float(np.mean([o["rider_wait"] for o in orders])), 1),
                avg_kitchen_wait_min=round(float(np.mean([o["kitchen_wait"] for o in orders])), 1),
                overload_events=int(sum(o["load_at_placement"] >= C.OVERLOAD_L for o in orders)))


def summarize_pandas(orders):
    """Independent second implementation of the same metrics (used to cross-check summarize)."""
    df = pd.DataFrame(orders)
    return dict(orders=len(df), avg_delivery_min=round(df.eta_min.mean(), 1),
                p90_delivery_min=round(df.eta_min.quantile(0.9), 1),
                late_over_45_pct=round((df.eta_min > 45).mean() * 100, 1),
                avg_rider_wait_min=round(df.rider_wait.mean(), 1),
                avg_kitchen_wait_min=round(df.kitchen_wait.mean(), 1),
                overload_events=int((df.load_at_placement >= C.OVERLOAD_L).sum()))


def run(mode, eng, orders, ev, cfg, willing):
    eng.reset(now=cfg["t0"] * 60, dow=cfg["dow"], rain=cfg["rain"], event_outlets=ev)
    for od in orders:
        eng.now = od["t"]
        if mode == "baseline":
            eng.place_order(od["outlet_id"], od["dish_ids"], od["customer_area"], t=od["t"],
                            rider_noise=od["rider_noise"], order_id=od["order_id"])
            continue
        rec = eng.recommend(od["outlet_id"], od["dish_ids"], od["customer_area"], od["preference"], t=od["t"])
        rid = eng.register_request(rec, od["outlet_id"], od["dish_ids"], od["customer_area"], t=od["t"])
        chosen = None
        if rec["should_switch"]:
            best = rec["options"][0]
            p = willing / (1 + math.exp(-(best["saving_min"] - 10) / 4)) * math.sqrt(best["similarity"])
            if od["u_accept"] < p:
                chosen = best["outlet_id"]
        eng.feedback(rid, accepted=chosen is not None, option_outlet_id=chosen, t=od["t"],
                     rider_noise=od["rider_noise"], order_id=od["order_id"])
    return list(eng.orders), copy.deepcopy(eng.stats), dict(eng.requests)


def verify(orders_in, base, sysd, stats, requests):
    """Cross-check every metric; raise AssertionError on any inconsistency."""
    ids = [o["order_id"] for o in orders_in]
    assert [o["order_id"] for o in base] == ids == [o["order_id"] for o in sysd], "runs do not contain the same orders"
    assert len(set(ids)) == len(ids), "duplicate order ids"
    switched = [o for o in sysd if o.get("switched")]
    assert stats["requests"] == len(orders_in) == stats["completed"], "every request must complete exactly once"
    assert stats["accepted"] + stats["rejected"] == stats["suggested"], "accepted + rejected must equal suggested"
    assert stats["accepted"] == len(switched), "accepted count must equal switched orders"
    assert all(r["status"] == COMPLETED for r in requests.values())
    est = sum(o["est_saving_min"] for o in switched)
    assert abs(est - stats["est_saved_min"]) < 1e-6, "estimated saved minutes must equal the sum over accepted switches"
    assert (stats["accepted"] == 0) == (stats["est_saved_min"] == 0), "accepted switches but zero saved minutes"
    assert summarize(base) == summarize_pandas(base) and summarize(sysd) == summarize_pandas(sysd), "metric mismatch"
    return est, switched


def one_scenario(eng, outlets, dishes, areas, name, cfg, willing):
    top = outlets.sort_values("rho", ascending=False).outlet_id.head(cfg["spike_outlets"]).tolist()
    ev = {o: (12.5 * 60, 14 * 60) for o in top}
    orders = generate_orders(outlets, dishes, areas, cfg["t0"] * 60, cfg["t1"] * 60, dow=cfg["dow"],
                             rain=cfg["rain"], event_outlets=top, demand_scale=cfg.get("demand_scale", 1.0))
    frozen = copy.deepcopy(orders)
    base, _, _ = run("baseline", eng, orders, ev, cfg, willing)
    assert orders == frozen, "baseline run modified the input orders"
    sysd, stats, reqs = run("system", eng, orders, ev, cfg, willing)
    assert orders == frozen, "system run modified the input orders"
    est, switched = verify(orders, base, sysd, stats, reqs)
    b, s = summarize(base), summarize(sysd)
    beta = {o["order_id"]: o["eta_min"] for o in base}
    paired_all = float(np.mean([beta[o["order_id"]] - o["eta_min"] for o in sysd]))
    paired_sw = float(np.mean([beta[o["order_id"]] - o["eta_min"] for o in switched])) if switched else 0.0
    return dict(orders=len(orders), without=b, with_system=s,
                switch_rate_pct=round(len(switched) / len(sysd) * 100, 1),
                suggestions=dict(suggested=stats["suggested"], accepted=stats["accepted"], rejected=stats["rejected"]),
                estimated_saved_min_total=round(est, 1),
                estimated_saved_min_per_accepted=round(est / stats["accepted"], 1) if stats["accepted"] else 0.0,
                realized_saved_min_per_switched_order=round(paired_sw, 1),
                realized_avg_improvement_all_orders_min=round(paired_all, 1)), base, eng


def queue_analysis(eng, base):
    """FIFO vs priority policies on identical orders, grouped by how loaded each kitchen was."""
    rows = []
    for oid in sorted(set(o["outlet_id"] for o in base)):
        ko = [o for o in base if o["outlet_id"] == oid and 12.5 * 60 <= o["placed_at"] < 13.5 * 60]
        if len(ko) < 8:
            continue
        res = compare_policies(ko, eng._rate(oid), eng.n_stations[oid], ALL_POLICIES)
        rows.append(dict(outlet_id=oid, n=len(ko), kwait=float(np.mean([o["kitchen_wait"] for o in ko])), **{
            f"{p}.{k}": v for p, m in res.items() for k, v in m.items()}))
    df = pd.DataFrame(rows)
    df["band"] = pd.cut(df.kwait, [-1, 3, 10, 1e9], labels=["light (<3 min wait)", "moderate (3-10)", "heavy (>10)"])
    keys = ["avg_queue_wait", "p90_queue_wait", "max_queue_wait", "avg_pickup_delay", "p90_pickup_delay",
            "fairness_jain", "overtaken_pct"]
    out = {}
    for band, g in df.groupby("band", observed=True):
        out[str(band)] = dict(outlets=len(g), orders_per_outlet=round(float(g.n.mean()), 1),
                              **{p: {k: round(float(g[f"{p}.{k}"].mean()), 2) for k in keys} for p in ALL_POLICIES})
    out["outlets_where_priority_beats_fifo_on_avg_pickup_delay"] = f"{int((df['priority.avg_pickup_delay'] < df['fifo.avg_pickup_delay']).sum())}/{len(df)}"
    out["outlets_where_guarded_beats_fifo_on_avg_pickup_delay"] = f"{int((df['priority_guarded.avg_pickup_delay'] < df['fifo.avg_pickup_delay']).sum())}/{len(df)}"
    # ablation on the heavily loaded kitchens: which part of the priority formula causes the difference?
    variants = {"fifo": ("fifo", W), "priority (current)": ("priority", W),
                "priority without prep term": ("priority", (W[0], W[1], 0.0, W[3])),
                "wait term only": ("priority", (1.0, 0.0, 0.0, 0.0)),
                "shortest-prep-first (reference)": ("spt", W)}
    heavy = [r for r in rows if r["kwait"] > 10]
    abl = {k: [] for k in variants}
    for r in heavy:
        ko = [o for o in base if o["outlet_id"] == r["outlet_id"] and 12.5 * 60 <= o["placed_at"] < 13.5 * 60]
        for k, m in compare_variants(ko, eng._rate(r["outlet_id"]), eng.n_stations[r["outlet_id"]], variants).items():
            abl[k].append(m)
    out["ablation_heavy_kitchens"] = {k: {m: round(float(np.mean([x[m] for x in v])), 2) for m in
                                          ("avg_pickup_delay", "p90_pickup_delay", "max_queue_wait", "overtaken_pct")}
                                      for k, v in abl.items()}
    sat = [o["kitchen_wait"] > 30 for o in base if o["kitchen_wait"] > 10 and 12.5 * 60 <= o["placed_at"] < 13.5 * 60]
    out["share_of_heavy_orders_with_saturated_wait_term_pct"] = round(100 * float(np.mean(sat)), 1)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-sensitivity", action="store_true", help="skip the willingness-to-switch sensitivity runs")
    ap.add_argument("--sensitivity-only", action="store_true", help="only add the sensitivity runs to an existing evaluation.json")
    args = ap.parse_args()
    dishes, outlets, areas = load_tables()
    eng = Engine(dishes, outlets, areas)
    path = C.DATA_DIR / "evaluation.json"
    if args.sensitivity_only:
        result = json.loads(path.read_text())
    else:
        result = dict(note="SIMULATION results: not evidence of real-world performance.", willing_default=WILLING_DEFAULT,
                      coordinate_mode=eng.coordinate_mode, scenarios={})
        for name, cfg in SCENARIOS.items():
            res, base, eng = one_scenario(eng, outlets, dishes, areas, name, cfg, WILLING_DEFAULT)
            result["scenarios"][name] = res
            print(f"\n== {name} day: {res['orders']} orders ==")
            print(f"{'metric':26}{'without':>10}{'with':>10}")
            for k in res["without"]:
                print(f"{k:26}{res['without'][k]:>10}{res['with_system'][k]:>10}")
            print(f"switch rate {res['switch_rate_pct']}% | suggested/accepted/rejected {res['suggestions']} | "
                  f"est. saved {res['estimated_saved_min_total']} min ({res['estimated_saved_min_per_accepted']}/accepted) | "
                  f"realized {res['realized_saved_min_per_switched_order']} min per switched order | "
                  f"avg improvement over ALL orders {res['realized_avg_improvement_all_orders_min']} min")
            if name == "stress":
                result["queue_policies"] = queue_analysis(eng, base)
        print("\nqueue policies:", json.dumps(result["queue_policies"], indent=1))
        path.write_text(json.dumps(result, indent=2))
    if not args.no_sensitivity:
        result["sensitivity_stress_willing"] = {}
        for w in (0.3, 1.0):
            res, _, eng = one_scenario(eng, outlets, dishes, areas, "stress", SCENARIOS["stress"], w)
            result["sensitivity_stress_willing"][str(w)] = dict(
                avg_delivery_without=res["without"]["avg_delivery_min"], avg_delivery_with=res["with_system"]["avg_delivery_min"],
                switch_rate_pct=res["switch_rate_pct"], realized_avg_improvement_all_orders_min=res["realized_avg_improvement_all_orders_min"])
            print(f"sensitivity willing={w}: {result['sensitivity_stress_willing'][str(w)]}")
        path.write_text(json.dumps(result, indent=2))
    print("\nall consistency checks passed; wrote", path)


if __name__ == "__main__":
    main()
