"""Core logic: live kitchen state, load, ETA, recommendations, order placement, request lifecycle.

Kitchen model (per outlet, S parallel stations):
    rate r = capacity / 15                        nominal weight units per minute
    an order occupies ONE station from start until the food is READY:
        duration = max(prep, weight * S / r)      (dish prep time, and the order's share of kitchen effort)
        start    = max(t, earliest station free time);   ready = start + duration;   station free_at = ready
    S is calibrated per outlet so that, with every station busy, throughput equals the nominal capacity.
    pending(t) = sum over stations of max(0, free_at - t) * r / S      (work already committed, in weight units)
    load L = (pending + F30) / (2 * capacity)     F30 = forecast arrivals in next 30 min
Delivery:  pickup = max(ready, rider_arrival);  delivered = pickup + travel

Request lifecycle:  PENDING -> (ACCEPTED | REJECTED) -> COMPLETED   (exactly once; the order is placed at COMPLETED)
"""
import itertools
import logging
import numpy as np
import pandas as pd
from . import config as C
from .data_prep import coordinate_mode
from .forecast import FEATURES, ensure_model, make_features
from .geo import haversine_km, rider_to_pickup_min, travel_min
from .similarity import DishIndex

log = logging.getLogger("engine")
PENDING, ACCEPTED, REJECTED, COMPLETED = "PENDING", "ACCEPTED", "REJECTED", "COMPLETED"


class RequestError(Exception):
    status_code, code = 400, "bad_request"

    def __init__(self, message):
        super().__init__(message)
        self.message = message


class UnknownRequest(RequestError): status_code, code = 404, "unknown_request"
class AlreadyProcessed(RequestError): status_code, code = 409, "already_processed"
class InvalidOption(RequestError): status_code, code = 422, "invalid_option"
class RecommendationUnavailable(RequestError): status_code, code = 409, "recommendation_unavailable"
class RecommendationExpired(RequestError): status_code, code = 410, "recommendation_expired"


def hhmm(minute: float) -> str:
    m = int(minute)
    return f"{m // 60 % 24:02d}:{m % 60:02d}"


def native(x):
    """Convert numpy scalars to plain Python so every response is JSON-safe."""
    if isinstance(x, dict):
        return {k: native(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [native(v) for v in x]
    if isinstance(x, np.generic):
        return x.item()
    return x


class Engine:
    def __init__(self, dishes, outlets, areas, model="auto", now=11 * 60, dow=3, rain=False):
        self.dishes = dishes.reset_index(drop=True)
        self.outlets = outlets.set_index("outlet_id")
        self.areas = areas.set_index("area")
        self.coordinate_mode = coordinate_mode(areas) if "coord_source" in areas.columns else "synthetic"
        self.index = DishIndex(self.dishes)
        self.dish_row = self.dishes.set_index("dish_id")
        self._w = self.dish_row.weight.astype(float).to_dict()
        self._prep = self.dish_row.prep_min.astype(float).to_dict()
        self._price = self.dish_row.price_inr.astype(float).to_dict()
        self._rating = self.dish_row.rating.astype(float).to_dict()
        self._xy = {a: (float(r.lat), float(r.lon)) for a, r in self.areas.iterrows()}
        self._dist_cache = {}
        if isinstance(model, str) and model == "auto":
            self.model, self.model_error = ensure_model(self.dishes, self.outlets.reset_index())
        else:
            self.model, self.model_error = model, None
        if self.model is None:
            log.warning("forecast model unavailable (%s): falling back to 'last 30 minutes' heuristic", self.model_error)
        self.n_stations = self._calibrate_stations()
        self.seq = itertools.count(1)
        self.area_rain = {}            # area -> raining, from live weather or a scenario; empty = use self.rain
        self.weather_service = None
        self.reset(now, dow, rain)

    def rain_at(self, area) -> bool:
        """Rain for one area: live weather / scenario when available, otherwise the engine-wide demo setting."""
        return bool(self.area_rain.get(area, self.rain))

    # ---------- kitchen calibration ----------
    def _rate(self, oid):
        return self.outlets.at[oid, "capacity"] / C.WINDOW_MIN

    def _calibrate_stations(self):
        """Smallest S whose saturated throughput reaches STATION_TARGET of the nominal capacity."""
        from .simulator import ORDER_SIZE_P
        rng = np.random.default_rng(C.SEED)
        out = {}
        for oid, g in self.dishes.groupby("outlet_id"):
            w, p = g.weight.to_numpy(float), g.prep_min.to_numpy(float)
            pr = (g.rating_count.fillna(0).to_numpy(float) + 1) ** 0.5
            pr = pr / pr.sum()
            ks = rng.choice([1, 2, 3], size=600, p=ORDER_SIZE_P)
            ow, op = np.empty(600), np.empty(600)
            for i, k in enumerate(ks):
                idx = rng.choice(len(g), size=k, p=pr)
                ow[i], op[i] = w[idx].sum(), p[idx].max()
            rate, chosen = self._rate(oid), C.MAX_STATIONS
            for s in range(1, C.MAX_STATIONS + 1):
                throughput = s / np.maximum(op, ow * s / rate).mean() * ow.mean()
                if throughput >= C.STATION_TARGET * rate:
                    chosen = s
                    break
            out[oid] = chosen
        return out

    # ---------- state ----------
    def reset(self, now=11 * 60, dow=3, rain=False, event_outlets=None):
        self.now, self.dow, self.rain = float(now), dow, rain
        self.event_outlets = dict(event_outlets or {})          # outlet_id -> (start_min, end_min)
        self.free_at = {o: [0.0] * self.n_stations[o] for o in self.outlets.index}   # station free times
        self.arrivals = {o: [] for o in self.outlets.index}      # (t, weight)
        self.orders = []                                        # every placed order (dicts)
        self.client_orders = {}                                 # idempotency keys for POST /orders
        self.requests = {}
        self.seq = itertools.count(1)
        self.stats = dict(requests=0, suggested=0, accepted=0, rejected=0, completed=0, est_saved_min=0.0)
        self.stream, self.stream_pos = [], 0

    def pending(self, oid, t=None):
        t = self.now if t is None else t
        free, S = self.free_at[oid], self.n_stations[oid]
        return sum(max(0.0, f - t) for f in free) * self._rate(oid) / S

    def kitchen_wait(self, oid, t=None):
        """Minutes until a station is free for a new order."""
        t = self.now if t is None else t
        return max(0.0, min(self.free_at[oid]) - t)

    def _window_sums(self, oid, t):
        w = [0.0] * 4
        for (ta, wt) in reversed(self.arrivals[oid]):
            age = t - ta
            if age < 0:
                continue
            k = int(age // C.WINDOW_MIN)
            if k >= 4:
                break
            w[k] += wt
        return w

    def _event_flag(self, oid, t):
        ev = self.event_outlets.get(oid)
        return int(ev is not None and ev[0] <= t < ev[1])

    def _features(self, oid, t):
        """Forecast feature row for one outlet (same function as training: see forecast.make_features)."""
        w = self._window_sums(oid, t)
        r = self.outlets.loc[oid]
        return make_features(w[0], w[1], w[2], w[3], t, self.dow, self.rain_at(r.area), self._event_flag(oid, t),
                             r.capacity, r.rho)

    def forecast_many(self, oids, t=None):
        """Forecast arrivals (weight units) in the next 30 minutes for several outlets in one call."""
        t = self.now if t is None else t
        if self.model is None:
            return {o: sum(self._window_sums(o, t)[:2]) for o in oids}
        rows = [self._features(o, t) for o in oids]
        pred = np.maximum(0.0, self.model.predict(pd.DataFrame(rows)[FEATURES]))
        return dict(zip(oids, pred.tolist()))

    # ---------- load ----------
    def load_many(self, oids, extra=None, t=None):
        t = self.now if t is None else t
        extra = extra or {}
        f = self.forecast_many(oids, t)
        out = {}
        for o in oids:
            cap = float(self.outlets.at[o, "capacity"])
            p = float(self.pending(o, t))
            out[o] = dict(load=(p + f[o] + extra.get(o, 0.0)) / (2 * cap), pending=p, forecast30=f[o], capacity=cap)
        return out

    @staticmethod
    def status(load):
        return "overloaded" if load >= C.OVERLOAD_L else "busy" if load >= C.BUSY_L else "normal"

    # ---------- order maths ----------
    def _order_info(self, dish_ids):
        return (sum(self._w[d] for d in dish_ids), max(self._prep[d] for d in dish_ids),
                sum(self._price[d] for d in dish_ids))

    def _dist(self, area_a, area_b):
        key = (area_a, area_b)
        if key not in self._dist_cache:
            (la, lo), (lb, lob) = self._xy[area_a], self._xy[area_b]
            self._dist_cache[key] = haversine_km(la, lo, lb, lob)
        return self._dist_cache[key]

    def simulate_order(self, oid, weight, prep, customer_area, t, rider_noise=0.0, commit=False):
        rate, S = self._rate(oid), self.n_stations[oid]
        free = self.free_at[oid]
        j = min(range(S), key=free.__getitem__)                    # earliest-free station
        start = max(t, free[j])
        duration = max(prep, weight * S / rate)
        ready = start + duration
        o_area = self.outlets.at[oid, "area"]
        rain_o = self.rain_at(o_area)
        rider_arrival = t + max(1.0, rider_to_pickup_min(self.areas.at[o_area, "riders_base"], rain_o) + rider_noise)
        raw_ready = ready
        pickup = max(ready, rider_arrival)
        travel = travel_min(self._dist(o_area, customer_area), pickup, rain_o or self.rain_at(customer_area))
        delivered = pickup + travel
        if delivered - t > C.MAX_ETA_MIN:
            delivered = t + C.MAX_ETA_MIN
            pickup = max(rider_arrival, delivered - travel)
            ready = min(ready, pickup)
            start = max(t, ready - duration)
        res = dict(start=start, ready=ready, rider_arrival=rider_arrival, pickup=pickup, delivered=delivered,
                   kitchen_wait=start - t, rider_wait=pickup - rider_arrival, food_wait=pickup - ready,
                   eta_min=delivered - t, cook_min=duration)
        if commit:
            free[j] = raw_ready                                    # station stays busy until the food is ready
            self.arrivals[oid].append((t, weight))
        return res

    def place_order(self, oid, dish_ids, customer_area, t=None, rider_noise=0.0, order_id=None, meta=None,
                    client_order_id=None):
        if client_order_id is not None and client_order_id in self.client_orders:
            return self.client_orders[client_order_id]             # idempotent replay: never place twice
        t = self.now if t is None else t
        weight, prep, price = self._order_info(dish_ids)
        load_before = self.load_many([oid], t=t)[oid]["load"]
        res = self.simulate_order(oid, weight, prep, customer_area, t, rider_noise, commit=True)
        rec = native(dict(order_id=order_id or f"A{next(self.seq):05d}", outlet_id=oid, dish_ids=list(dish_ids),
                          customer_area=customer_area, placed_at=t, weight=weight, prep=prep, price=price,
                          load_at_placement=load_before, **res, **(meta or {})))
        self.orders.append(rec)
        if client_order_id is not None:
            self.client_orders[client_order_id] = rec
        return rec

    # ---------- recommendation ----------
    def _match_options(self, oid, dish_ids, sims, strict=frozenset()):
        match, sim_list = [], []
        for d in dish_ids:
            m = self.index.best_in_outlet(d, oid, sims[d], strict_veg=d in strict)
            if m is None:
                return None, 0.0
            match.append(m[0]); sim_list.append(m[1])
        return match, float(np.mean(sim_list))

    def recommend(self, outlet_id, dish_ids, customer_area, preference="balanced", top_k=C.TOP_K, t=None,
                  strict_diet=False, veg_dish_ids=None):
        """strict_diet / veg_dish_ids (used by the monitoring companion): a veg dish may only be replaced by a dish
        labelled veg; veg_dish_ids marks dishes the screen showed as veg even if the dataset label is unknown."""
        t = self.now if t is None else t
        strict = set(veg_dish_ids or [])
        if strict_diet:
            strict |= {d for d in dish_ids if self.index.diet[self.index.pos[d]] == "veg"}
        w_sim, w_price, w_rate, w_head, w_speed = C.PREF_WEIGHTS.get(preference, C.PREF_WEIGHTS["balanced"])
        weight, prep, price = self._order_info(dish_ids)
        cur = self.load_many([outlet_id], t=t)[outlet_id]
        eta_cur = self.simulate_order(outlet_id, weight, prep, customer_area, t)
        base = dict(current=dict(outlet_id=outlet_id, name=self.outlets.at[outlet_id, "name"],
                                 load=round(cur["load"], 2), status=self.status(cur["load"]),
                                 eta_min=round(eta_cur["eta_min"], 1), price=round(price, 0)),
                    options=[], should_switch=False, coordinate_mode=self.coordinate_mode)
        if cur["load"] < C.OVERLOAD_L:
            base["reason"] = "Kitchen is not overloaded, no switch needed."
            return native(base)

        cands = [o for o in self.outlets.index if o != outlet_id
                 and self._dist(customer_area, self.outlets.at[o, "area"]) <= C.MAX_KM]
        loads = self.load_many(cands, t=t)
        sims = {d: self.index.sims(d) for d in dish_ids}
        real = self.coordinate_mode == "real"
        options = []
        for o in cands:
            match, sim = self._match_options(o, dish_ids, sims, strict)
            if match is None or sim < C.MIN_SIMILARITY:
                continue
            w2, p2, price2 = self._order_info(match)
            cap = loads[o]["capacity"]
            load_after = (loads[o]["pending"] + loads[o]["forecast30"] + w2) / (2 * cap)
            if load_after > C.SAFE_L:                      # safe limit: do not move the overload elsewhere
                continue
            e = self.simulate_order(o, w2, p2, customer_area, t)
            saving = eta_cur["eta_min"] - e["eta_min"]
            if saving < C.MIN_SAVING_MIN:
                continue
            ratings = [self._rating[d] for d in match if not np.isnan(self._rating[d])]
            rating = float(np.mean(ratings)) if ratings else C.DEFAULT_RATING
            s_price = max(0.0, 1 - abs(price2 - price) / max(price, 1.0))
            s_rate = min(1.0, max(0.0, (rating - 3.0) / 2.0))
            s_head = max(0.0, 1 - load_after / C.SAFE_L)
            s_speed = min(1.0, saving / max(eta_cur["eta_min"], 1.0))
            score = w_sim * sim + w_price * s_price + w_rate * s_rate + w_head * s_head + w_speed * s_speed
            incentive = "Free delivery" if saving >= 15 else "Rs 20 off" if saving >= 10 else None
            km = self._dist(customer_area, self.outlets.at[o, "area"])
            options.append(dict(
                outlet_id=o, name=self.outlets.at[o, "name"], area=self.outlets.at[o, "area"],
                dishes=[dict(dish_id=d, name=self.dish_row.at[d, "name"], price=self._price[d]) for d in match],
                similarity=round(sim, 2), price=round(price2, 0), price_diff=round(price2 - price, 0),
                rating=round(rating, 1), eta_min=round(e["eta_min"], 1), saving_min=round(saving, 1),
                load_after=round(load_after, 2), incentive=incentive, score=round(score, 3),
                distance_km=round(km, 1) if real else None))      # synthetic coordinates: no distance claimed
        options.sort(key=lambda x: -x["score"])
        base["options"] = options[:top_k]
        base["should_switch"] = bool(base["options"])
        base["reason"] = ("Kitchen is overloaded, similar faster options found." if options
                          else "Kitchen is overloaded but no safe similar alternative was found.")
        return native(base)

    # ---------- request lifecycle ----------
    def register_request(self, rec, outlet_id, dish_ids, customer_area, t=None):
        t = self.now if t is None else t
        rid = f"R{self.stats['requests'] + 1:05d}"
        self.requests[rid] = dict(outlet_id=outlet_id, dish_ids=list(dish_ids), customer_area=customer_area, rec=rec,
                                  status=PENDING, decision=None, created_at=t, order_id=None)
        self.stats["requests"] += 1
        if rec["should_switch"]:
            self.stats["suggested"] += 1
        if len(self.requests) > C.MAX_STORED_REQUESTS:             # bound memory: drop oldest finished requests
            for k in [k for k, v in self.requests.items() if v["status"] == COMPLETED][:len(self.requests) // 10]:
                del self.requests[k]
        return rid

    def _option_available(self, req, opt, t):
        """Re-check, at decision time, that the offered alternative is still safe and still faster."""
        o = opt["outlet_id"]
        dish_ids = [d["dish_id"] for d in opt["dishes"]]
        w2, p2, _ = self._order_info(dish_ids)
        ld = self.load_many([o], t=t)[o]
        load_after = (ld["pending"] + ld["forecast30"] + w2) / (2 * ld["capacity"])
        if load_after > C.SAFE_L + 1e-9:
            return False
        weight, prep, _ = self._order_info(req["dish_ids"])
        cur = self.simulate_order(req["outlet_id"], weight, prep, req["customer_area"], t)
        alt = self.simulate_order(o, w2, p2, req["customer_area"], t)
        return cur["eta_min"] - alt["eta_min"] >= C.MIN_SAVING_MIN - 1e-9

    def feedback(self, request_id, accepted, option_outlet_id=None, t=None, rider_noise=0.0, order_id=None):
        """Decide a recommendation exactly once. Validation happens BEFORE any state is changed."""
        req = self.requests.get(request_id)
        if req is None:
            raise UnknownRequest(f"unknown request_id {request_id}")
        if req["status"] != PENDING:
            extra = f" (order {req['order_id']})" if req["order_id"] else ""
            raise AlreadyProcessed(f"request {request_id} was already {req['status']}{extra}")
        t = self.now if t is None else t
        opts = {o["outlet_id"]: o for o in req["rec"]["options"]}
        if accepted:
            if not opts:
                raise InvalidOption("no alternative was offered for this request")
            if option_outlet_id not in opts:
                raise InvalidOption(f"option_outlet_id must be one of {list(opts)}")
            if t - req["created_at"] > C.REQUEST_TTL_MIN:
                raise RecommendationExpired(f"recommendation expired after {C.REQUEST_TTL_MIN} minutes; request a new one")
            if not self._option_available(req, opts[option_outlet_id], t):
                raise RecommendationUnavailable("this alternative is no longer available (kitchen load changed)")
        # ---- all checks passed: apply the decision once ----
        if accepted:
            opt = opts[option_outlet_id]
            req["status"], req["decision"] = ACCEPTED, ACCEPTED
            self.stats["accepted"] += 1
            self.stats["est_saved_min"] += opt["saving_min"]
            placed = self.place_order(option_outlet_id, [d["dish_id"] for d in opt["dishes"]], req["customer_area"], t=t,
                                      rider_noise=rider_noise, order_id=order_id,
                                      meta=dict(switched=True, from_outlet=req["outlet_id"], request_id=request_id,
                                                est_saving_min=opt["saving_min"]))
        else:
            req["status"], req["decision"] = REJECTED, REJECTED
            if req["rec"]["should_switch"]:
                self.stats["rejected"] += 1
            placed = self.place_order(req["outlet_id"], req["dish_ids"], req["customer_area"], t=t,
                                      rider_noise=rider_noise, order_id=order_id,
                                      meta=dict(switched=False, request_id=request_id))
        req["status"], req["order_id"] = COMPLETED, placed["order_id"]
        self.stats["completed"] += 1
        return dict(placed, request_status=COMPLETED, decision=req["decision"])

    # ---------- demo clock ----------
    def load_stream(self, orders):
        self.stream, self.stream_pos = orders, 0

    def advance(self, minutes):
        """Move the clock; background orders from the demo stream are placed at their original outlets."""
        self.now += minutes
        n = 0
        while self.stream_pos < len(self.stream) and self.stream[self.stream_pos]["t"] <= self.now:
            od = self.stream[self.stream_pos]
            self.place_order(od["outlet_id"], od["dish_ids"], od["customer_area"], t=od["t"],
                             rider_noise=od["rider_noise"], order_id=od["order_id"])
            self.stream_pos += 1
            n += 1
        return n

    def overview(self, limit=None):
        loads = self.load_many(list(self.outlets.index))
        rows = []
        for o, v in loads.items():
            r = self.outlets.loc[o]
            rows.append(dict(outlet_id=o, name=r["name"], area=r.area, capacity=int(r.capacity),
                             load=round(float(v["load"]), 2), status=self.status(float(v["load"])),
                             pending_weight=round(float(v["pending"]), 1), forecast30=round(float(v["forecast30"]), 1),
                             kitchen_wait_min=round(self.kitchen_wait(o), 1)))
        rows.sort(key=lambda x: -x["load"])
        return rows[:limit] if limit else rows
