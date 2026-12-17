"""Order simulator: (1) window history for training the forecaster, (2) individual orders for a demo day."""
import numpy as np
import pandas as pd
from . import config as C
from .geo import haversine_km

ORDER_SIZE_P = (0.5, 0.35, 0.15)   # chance an order has 1, 2 or 3 dishes
PREF_P = {"balanced": 0.5, "speed": 0.25, "price": 0.15, "quality": 0.10}


def hour_factor(minute: float) -> float:
    return C.HOUR_PROFILE.get(int(minute // 60), 0.05)


def day_multiplier(dow: int, minute: float, rain: bool) -> float:
    m = 1.0
    h = int(minute // 60)
    if dow >= 5:
        m *= 1.1 if 12 <= h <= 14 else (1.2 if 19 <= h <= 21 else 1.0)
    if rain:
        m *= 1.15
    return m


def outlet_order_weights(dishes_by_outlet: dict, rng, n: int = 1500):
    """Pool of possible order weights per outlet (sum of 1-3 dish weights)."""
    pools = {}
    for oid, d in dishes_by_outlet.items():
        w = d.weight.to_numpy(float)
        p = (d.rating_count.fillna(0).to_numpy(float) + 1) ** 0.5
        p = p / p.sum()
        k = rng.choice([1, 2, 3], size=n, p=ORDER_SIZE_P)
        pools[oid] = np.array([rng.choice(w, size=x, p=p).sum() for x in k])
    return pools


def generate_history(outlets, dishes, days: int = C.HISTORY_DAYS, seed: int = C.SEED) -> pd.DataFrame:
    """Arrival weight per outlet per 15-minute window for `days` days."""
    rng = np.random.default_rng(seed)
    by_o = {o: g for o, g in dishes.groupby("outlet_id")}
    pools = outlet_order_weights(by_o, rng)
    rows = []
    for day in range(days):
        dow = day % 7
        rain = rng.random() < 0.2
        for _, o in outlets.iterrows():
            pool = pools[o.outlet_id]
            avg_w = pool.mean()
            ev = (19 * 60, 21 * 60) if rng.random() < 0.06 else None
            for t in range(C.OPEN_HOUR * 60, C.CLOSE_HOUR * 60, C.WINDOW_MIN):
                event = int(ev is not None and ev[0] <= t < ev[1])
                lam_units = o.rho * o.capacity * hour_factor(t) * day_multiplier(dow, t, rain) * (1.5 if event else 1.0)
                n = rng.poisson(lam_units / avg_w)
                arr = float(rng.choice(pool, size=n).sum()) if n else 0.0
                rows.append((day, dow, o.outlet_id, t, arr, int(rain), event))
    return pd.DataFrame(rows, columns=["day", "dow", "outlet_id", "t", "arr", "rain", "event"])


def generate_orders(outlets, dishes, areas, t0: float, t1: float, dow: int = 3, rain: bool = True,
                    event_outlets=None, event_window=(12.5 * 60, 14 * 60), event_mult: float = 1.6,
                    seed: int = 7, demand_scale: float = 1.0):
    """Individual orders between minute t0 and t1 for one demo day.

    event_outlets: outlet ids that get a demand spike inside event_window (a local event / viral dish).
    Each order carries pre-drawn random numbers so baseline and system runs see identical customers.
    """
    rng = np.random.default_rng(seed)
    event_outlets = set(event_outlets or [])
    by_o = {o: g.reset_index(drop=True) for o, g in dishes.groupby("outlet_id")}
    arear = areas.set_index("area")
    area_names = list(areas.area)
    near = {}
    for a in area_names:
        la, lo = arear.loc[a, ["lat", "lon"]]
        near[a] = [b for b in area_names if haversine_km(la, lo, *arear.loc[b, ["lat", "lon"]]) <= C.MAX_KM]
    prefs, pp = list(PREF_P), list(PREF_P.values())
    orders = []
    for _, o in outlets.iterrows():
        d = by_o[o.outlet_id]
        p = (d.rating_count.fillna(0).to_numpy(float) + 1) ** 0.5
        p = p / p.sum()
        avg_w = d.weight.mean() * 1.65
        for t in np.arange(t0, t1, C.WINDOW_MIN):
            mult = day_multiplier(dow, t, rain)
            if o.outlet_id in event_outlets and event_window[0] <= t < event_window[1]:
                mult *= event_mult
            lam = demand_scale * o.rho * o.capacity * hour_factor(t) * mult / avg_w
            for _ in range(rng.poisson(lam)):
                k = int(rng.choice([1, 2, 3], p=ORDER_SIZE_P))
                idx = rng.choice(len(d), size=k, replace=False, p=p) if k <= len(d) else [0]
                orders.append({
                    "t": float(t + rng.uniform(0, C.WINDOW_MIN)), "outlet_id": o.outlet_id,
                    "dish_ids": [d.dish_id[i] for i in idx],
                    "customer_area": str(rng.choice(near.get(o.area, [o.area]))),
                    "preference": str(rng.choice(prefs, p=pp)),
                    "u_accept": float(rng.random()), "rider_noise": float(rng.normal(0, 1.5)),
                })
    orders.sort(key=lambda x: x["t"])
    for i, od in enumerate(orders):
        od["order_id"] = f"S{i + 1:05d}"
    return orders
