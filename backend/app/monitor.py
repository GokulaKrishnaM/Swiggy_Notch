"""Screen-monitoring companion support: structured observations -> restaurant identification -> congestion analysis.

The companion (a future Android app) sends ONLY structured text it extracted from the screen: restaurant name, visible
dish names / prices / veg marker, rating, timestamp and OCR confidence. Screenshots or raw screen text are rejected, never
stored. A monitoring session is NOT a food order: nothing here places orders or changes kitchen state.

Every block of an analysis says where its data comes from:
    observed       what the companion read from the screen
    dataset        the restaurant / menu tables
    simulated      the kitchen simulation (the workload is simulated, not real)
    ml_prediction  the demand forecast model (trained on simulated history)
"""
import hashlib
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from typing import List, Literal, Optional

from pydantic import (BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator)
from typing_extensions import Annotated

from . import config as C
from .engine import RequestError, hhmm
from .matching import RestaurantMatcher, match_dishes, normalize

ACTIVE, STOPPED, EXPIRED = "active", "stopped", "expired"
SOURCES = {
    "observed": "text the companion extracted from the user's screen (never images)",
    "dataset": "restaurant and menu tables (menu data is real, scraped; capacity is simulated)",
    "simulated": "kitchen workload from the simulation model at the simulated clock",
    "ml_prediction": "demand forecast model trained on simulated history",
    "weather": "live weather from Open-Meteo, or a demo scenario set by an admin (see congestion.weather.source)",
}
FORBIDDEN_KEYS = {"image", "images", "screenshot", "screenshots", "frame", "frames", "video", "base64", "bitmap",
                  "photo", "raw_text", "ocr_text", "full_text", "screen_text", "screen", "pixels"}
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_LONG_DIGITS = re.compile(r"(?:\d[ -]?){10,}")
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
SessionId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_\-]{20,64}$")]
IdStr = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_\-]{1,40}$")]
AreaText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]


# ------------------------------------------------------------------ errors (mapped to JSON by the app)
class SessionNotFound(RequestError): status_code, code = 404, "session_not_found"
class SessionExpired(RequestError): status_code, code = 410, "session_expired"
class SessionStopped(RequestError): status_code, code = 409, "session_stopped"
class TooManySessions(RequestError): status_code, code = 429, "too_many_sessions"
class ObservationLimit(RequestError): status_code, code = 429, "observation_limit_reached"
class InvalidObservation(RequestError): status_code, code = 422, "invalid_observation"


# ------------------------------------------------------------------ request schemas
def _no_personal_data(v: Optional[str]):
    if v is not None and (_EMAIL.search(v) or _LONG_DIGITS.search(v)):
        raise ValueError("text looks like personal data (email, phone or card number) and is not accepted")
    return v


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def no_raw_screen_content(cls, data):
        if isinstance(data, dict):
            bad = sorted(k for k in data if str(k).lower() in FORBIDDEN_KEYS)
            if bad:
                raise ValueError(f"raw screen content is not accepted ({', '.join(bad)}): send only the structured fields")
        return data


class ObservedDish(_Strict):
    name: Text
    price: Optional[float] = Field(None, ge=0, le=100000)
    diet_marker: Optional[Literal["veg", "non-veg", "egg"]] = None        # the veg / non-veg symbol shown beside the dish

    _clean = field_validator("name")(lambda cls, v: _no_personal_data(v))


class ObservationIn(_Strict):
    restaurant_name: Text
    area: Optional[AreaText] = None                       # visible locality of the branch, if the screen shows one
    dishes: List[ObservedDish] = Field(default_factory=list, max_length=40)
    rating: Optional[float] = Field(None, ge=0, le=5)
    observed_at: datetime
    ocr_confidence: float = Field(ge=0, le=1)
    observation_id: Optional[IdStr] = None                # optional idempotency key

    _clean = field_validator("restaurant_name", "area")(lambda cls, v: _no_personal_data(v))


class SessionStartIn(_Strict):
    customer_area: Optional[AreaText] = None              # delivery area (needed for delivery-time estimates)
    preference: Literal["balanced", "speed", "price", "quality"] = "balanced"


# ------------------------------------------------------------------ sessions
class Session:
    def __init__(self, sid, now_mono, now_wall, customer_area, preference):
        self.id, self.state = sid, ACTIVE
        self.created_wall, self.created_mono = now_wall, now_mono
        self.last_activity = now_mono
        self.ended_at = None
        self.customer_area, self.preference = customer_area, preference
        self.sequence = 0
        self.counters = dict(processed=0, duplicates=0, stale=0, rejected_replays=0)
        self.last_fingerprint, self.last_observed_at = None, None
        self.current = None                               # currently detected restaurant (identified only)
        self.changes: List[dict] = []                     # bounded history of restaurant changes
        self.unidentified_streak = 0
        self.latest: Optional[dict] = None
        self.context: Optional[dict] = None               # cached identification used to refresh duplicate observations
        self.seen_ids: "OrderedDict[str, dict]" = OrderedDict()

    def purge(self):
        """Drop all observation-derived data (on expiry)."""
        self.latest = self.context = self.current = None
        self.changes, self.seen_ids = [], OrderedDict()
        self.last_fingerprint = None


def fingerprint(obs: ObservationIn) -> str:
    """Content hash that ignores timestamp / OCR confidence: identical screens give identical fingerprints."""
    body = dict(r=normalize(obs.restaurant_name), a=normalize(obs.area or ""),
                d=sorted((normalize(d.name), round(d.price, 2) if d.price is not None else None, d.diet_marker)
                         for d in obs.dishes),
                g=round(obs.rating, 1) if obs.rating is not None else None)
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


class SessionManager:
    def __init__(self, clock=time.monotonic, wall=lambda: datetime.now(timezone.utc)):
        self.clock, self.wall = clock, wall
        self.sessions = {}
        self.lock = threading.RLock()

    # -- housekeeping: runs lazily on every call (no background thread)
    def sweep(self):
        now = self.clock()
        for s in list(self.sessions.values()):
            if s.state == ACTIVE and now - s.last_activity > C.MONITOR_SESSION_TTL_S:
                s.state, s.ended_at = EXPIRED, now
                s.purge()
            elif s.state != ACTIVE and now - (s.ended_at or now) > C.MONITOR_TOMBSTONE_S:
                del self.sessions[s.id]

    def start(self, customer_area, preference):
        with self.lock:
            self.sweep()
            if sum(1 for s in self.sessions.values() if s.state == ACTIVE) >= C.MONITOR_MAX_SESSIONS:
                raise TooManySessions("too many active monitoring sessions, try again later")
            sid = secrets.token_urlsafe(24)
            s = Session(sid, self.clock(), self.wall(), customer_area, preference)
            self.sessions[sid] = s
            return s

    def get(self, sid, *, allow_stopped=False) -> Session:
        self.sweep()
        s = self.sessions.get(sid)
        if s is None:
            raise SessionNotFound("unknown monitoring session")
        if s.state == EXPIRED:
            raise SessionExpired("monitoring session expired after inactivity; start a new one")
        if s.state == STOPPED and not allow_stopped:
            raise SessionStopped("monitoring session was stopped")
        return s

    def stop(self, sid) -> Session:
        with self.lock:
            s = self.get(sid, allow_stopped=True)
            if s.state == ACTIVE:
                s.state, s.ended_at = STOPPED, self.clock()
                s.seen_ids = OrderedDict()
                s.context = None
            return s

    def view(self, sid) -> dict:
        with self.lock:
            return session_view(self.get(sid, allow_stopped=True), self.clock())

    # -- the main operation
    def observe(self, sid, obs: ObservationIn, analyzer: "Analyzer") -> dict:
        with self.lock:
            s = self.get(sid)
            now = self.clock()
            s.last_activity = now
            wall = self.wall()
            at = obs.observed_at if obs.observed_at.tzinfo else obs.observed_at.replace(tzinfo=timezone.utc)
            if at > wall + timedelta(seconds=C.MONITOR_CLOCK_SKEW_S):
                raise InvalidObservation("observed_at is in the future")
            if at < s.created_wall - timedelta(seconds=60):
                raise InvalidObservation("observed_at is before the monitoring session started")
            if obs.observation_id and obs.observation_id in s.seen_ids:          # client retry: same answer, nothing recounted
                s.counters["rejected_replays"] += 1
                return dict(s.seen_ids[obs.observation_id], idempotent_replay=True)
            if s.sequence + s.counters["duplicates"] + s.counters["stale"] >= C.MONITOR_MAX_OBSERVATIONS:
                raise ObservationLimit("observation limit reached for this session; start a new session")
            if s.last_observed_at is not None and at < s.last_observed_at:
                s.counters["stale"] += 1
                return self._remember(s, obs, self._envelope(s, "ignored_stale", analyzer.engine, None,
                                                             note="older than the latest observation; state not changed"))
            s.last_observed_at = at
            fp = fingerprint(obs)
            if fp == s.last_fingerprint and s.latest is not None:               # identical screen: do not re-identify
                s.counters["duplicates"] += 1
                if s.context and (s.context.get("clock") != analyzer.engine.now          # simulated workload moved
                                  or s.context.get("rain_key") != analyzer.rain_key(s.context)):   # or the weather changed
                    analysis = analyzer.refresh(s.context, s)
                    s.latest = self._envelope(s, "duplicate", analyzer.engine, analysis, refreshed=True)
                else:
                    s.latest = dict(s.latest, observation_status="duplicate", refreshed=False)
                return self._remember(s, obs, s.latest)
            analysis, ctx = analyzer.run(obs, s)
            s.sequence += 1
            s.counters["processed"] += 1
            s.last_fingerprint, s.context = fp, ctx
            changed = self._track(s, analysis, at)
            s.latest = self._envelope(s, "processed", analyzer.engine, analysis, restaurant_changed=changed)
            return self._remember(s, obs, s.latest)

    def _remember(self, s, obs, response):
        if obs.observation_id:
            s.seen_ids[obs.observation_id] = response
            while len(s.seen_ids) > 50:
                s.seen_ids.popitem(last=False)
        return response

    def _track(self, s: Session, analysis: dict, at) -> bool:
        r = analysis["restaurant"]
        if r["identified"]:
            new = dict(outlet_id=r["outlet_id"], name=r["name"], area=r["area"])
            prev = s.current
            s.unidentified_streak = 0
            s.current = dict(new, since_sequence=prev["since_sequence"] if prev and prev["outlet_id"] == new["outlet_id"] else s.sequence)
            if prev is None or prev["outlet_id"] != new["outlet_id"]:
                self._log_change(s, prev, new, at)
                return True
            return False
        s.unidentified_streak += 1                       # one bad frame must not flip the state
        if s.current and s.unidentified_streak >= C.MONITOR_UNIDENTIFIED_RESET:
            self._log_change(s, s.current, None, at)
            s.current = None
            return True
        return False

    def _log_change(self, s, prev, new, at):
        s.changes.append(dict(sequence=s.sequence, observed_at=at.isoformat(),
                              from_restaurant=prev and {k: prev[k] for k in ("outlet_id", "name", "area")},
                              to_restaurant=new))
        del s.changes[:-50]

    def _envelope(self, s, status, engine, analysis, **extra):
        out = dict(session_id=s.id, sequence=s.sequence, observation_status=status,
                   current_restaurant=s.current, analysis_clock=hhmm(engine.now), sources=SOURCES,
                   coordinate_mode=engine.coordinate_mode, **extra)
        if analysis is not None:
            out.update(analysis)
        elif s.latest is not None:                         # keep the previous analysis visible
            out.update({k: s.latest[k] for k in ("observed", "restaurant", "dishes", "congestion", "recommendation", "warnings")
                        if k in s.latest})
        return out


def session_view(s: Session, now_mono: float) -> dict:
    left = max(0, int(C.MONITOR_SESSION_TTL_S - (now_mono - s.last_activity))) if s.state == ACTIVE else 0
    return dict(session_id=s.id, state=s.state, created_at=s.created_wall.isoformat(), customer_area=s.customer_area,
                preference=s.preference, expires_in_s=left, observations=dict(s.counters, sequence=s.sequence),
                current_restaurant=s.current, restaurant_changes=s.changes, latest_analysis=s.latest)


# ------------------------------------------------------------------ analysis
class Analyzer:
    """Identify the restaurant and dishes, then reuse the engine's load model, forecast and recommender."""

    def __init__(self, engine, matcher: RestaurantMatcher):
        self.engine, self.matcher = engine, matcher

    # ---- identification
    def run(self, obs: ObservationIn, session: Session):
        e, warnings = self.engine, []
        observed = dict(source="observed", restaurant_name=obs.restaurant_name, area=obs.area, rating=obs.rating,
                        observed_at=obs.observed_at.isoformat(), ocr_confidence=obs.ocr_confidence,
                        dishes=[dict(name=d.name, price=d.price, diet_marker=d.diet_marker) for d in obs.dishes])
        r = self.matcher.identify(obs.restaurant_name, obs.ocr_confidence)
        restaurant = dict(source="dataset", identified=False, status=r["status"], outlet_id=None, name=None, brand=None,
                          area=None, match_score=r["score"], match_confidence=None, ocr_confidence=obs.ocr_confidence,
                          basis=None, closest=r["ranked"][:3], candidates=r.get("candidates"), message=None)
        if r["status"] != "matched":
            restaurant["message"] = {
                "unknown": "This restaurant cannot be identified: nothing in the dataset resembles it.",
                "low_confidence": f"This restaurant cannot be identified with enough confidence (closest dataset name: "
                                  f"'{r['name']}', score {r['score']:.2f}). No analysis was made.",
                "ambiguous": "The name matches several restaurants equally well. No analysis was made; send a fuller name.",
            }[r["status"]]
            return self._finish(observed, restaurant, None, None, None, warnings), None
        outlet, basis, cands = self.matcher.resolve_branch(r["name"], obs.area, [d.name for d in obs.dishes])
        restaurant.update(name=r["name"], basis=basis)
        if outlet is None:
            restaurant.update(status="branch_ambiguous" if basis == "branch_ambiguous" else "branch_not_found",
                              candidates=[dict(outlet_id=c["outlet_id"], area=c["area"]) for c in cands],
                              message=("The restaurant is identified but it has several branches in the dataset and the screen "
                                       "did not show which one. Send the visible area." if basis == "branch_ambiguous" else
                                       "The restaurant is identified but the visible area matches none of its branches in the "
                                       "dataset. No analysis was made."))
            return self._finish(observed, restaurant, None, None, None, warnings), None
        oid = outlet["outlet_id"]
        menu = e.dishes[e.dishes.outlet_id == oid]
        ocr_factor = 0.5 + 0.5 * obs.ocr_confidence
        restaurant.update(identified=True, outlet_id=oid, name=outlet["name"], brand=outlet["brand"], area=outlet["area"],
                          match_confidence=round(r["score"] * (0.9 if basis == "dish_evidence" else 1.0) * ocr_factor, 3),
                          message=f"Identified from the dataset ({basis.replace('_', ' ')}).")
        if obs.rating is not None:
            ds = float(outlet["avg_rating"])
            restaurant["rating_check"] = dict(observed=obs.rating, dataset_average=ds,
                                              consistent=abs(obs.rating - ds) <= 0.7)
        # ---- dishes
        matched, ambiguous, unmatched = match_dishes(
            [dict(name=d.name, price=d.price, diet_marker=d.diet_marker) for d in obs.dishes], menu)
        dishes = dict(source="dataset", matched=matched, ambiguous=ambiguous, unmatched=unmatched,
                      observed_count=len(obs.dishes), matched_count=len(matched))
        if len(obs.dishes) >= 3 and not matched:
            warnings.append("None of the visible dishes were found on this restaurant's menu: the restaurant match may be wrong "
                            "or the menu changed.")
            restaurant["match_confidence"] = round(restaurant["match_confidence"] * 0.5, 3)
        if unmatched or ambiguous:
            warnings.append(f"{len(unmatched)} dish(es) unmatched and {len(ambiguous)} ambiguous were not used for recommendations.")
        analysed = matched[:C.MONITOR_MAX_ANALYSED_DISHES]
        if len(matched) > len(analysed):
            warnings.append(f"Only the first {len(analysed)} matched dishes were analysed.")
        ctx = dict(outlet_id=oid, dish_ids=[m["dish_id"] for m in analysed],
                   veg_ids=[m["dish_id"] for m in analysed if m.get("observed_diet_marker") == "veg"],
                   clock=e.now, customer_area=session.customer_area or outlet["area"], preference=session.preference,
                   customer_area_given=bool(session.customer_area))
        if not session.customer_area:
            warnings.append("customer_area was not given when the session started: delivery times assume the customer is in the "
                            "restaurant's own area.")
        cong, rec = self.assess(ctx)
        return self._finish(observed, restaurant, dishes, cong, rec, warnings), ctx

    def refresh(self, ctx, session):
        """Same screen, new simulated clock: recompute congestion and recommendation only."""
        cong, rec = self.assess(ctx)
        ctx["clock"] = self.engine.now
        ctx["rain_key"] = self.rain_key(ctx)
        latest = session.latest or {}
        return dict(observed=latest.get("observed"), restaurant=latest.get("restaurant"), dishes=latest.get("dishes"),
                    congestion=cong, recommendation=rec, warnings=latest.get("warnings", []))

    @staticmethod
    def _finish(observed, restaurant, dishes, cong, rec, warnings):
        if rec is None:
            rec = dict(source="simulated + dataset", status="restaurant_not_identified", switch_recommended=False,
                       alternatives=[], reasons=["The restaurant was not identified, so no analysis or recommendation was made."])
        return dict(observed=observed, restaurant=restaurant, dishes=dishes, congestion=cong, recommendation=rec,
                    warnings=warnings)

    # ---- congestion + recommendation (reuses the existing engine)
    def rain_key(self, ctx):
        e = self.engine
        return (e.rain_at(e.outlets.at[ctx["outlet_id"], "area"]), e.rain_at(ctx["customer_area"]))

    def weather_block(self, ctx):
        """Weather at the restaurant and at the customer, labelled with its source. None when weather is off."""
        e = self.engine
        ws = e.weather_service
        if ws is None or ws.active_source() == "off":
            return None
        o_area = e.outlets.at[ctx["outlet_id"], "area"]
        keep = ("source", "provider", "available", "raining", "intensity", "rain_rate_mm_per_h", "description",
                "temperature_c", "rain_probability_next_3h", "rain_expected_soon", "condition", "fetched_at", "age_s",
                "stale", "point_source", "note")
        view = lambda a: {k: v for k, v in ws.area(a).items() if k in keep}
        return dict(source=ws.active_source(), restaurant_area=dict(area=o_area, **view(o_area)),
                    customer_area=dict(area=ctx["customer_area"], **view(ctx["customer_area"])),
                    used_for_analysis=dict(rain_at_restaurant=e.rain_at(o_area), rain_at_customer=e.rain_at(ctx["customer_area"])),
                    effect="Rain is an input to the demand forecast and slows riders in the simulation; "
                           "the size of both effects comes from the simulation, not from measured data.")

    def assess(self, ctx):
        e, oid = self.engine, ctx["outlet_id"]
        ctx["rain_key"] = self.rain_key(ctx)
        ld = e.load_many([oid])[oid]
        level = e.status(ld["load"])
        cap = ld["capacity"]
        kitchen_wait = e.kitchen_wait(oid)
        eta = None
        if ctx["dish_ids"]:
            w, p, _ = e._order_info(ctx["dish_ids"])
            eta = round(e.simulate_order(oid, w, p, ctx["customer_area"], e.now)["eta_min"], 1)
        cong = dict(
            level=level, overloaded=level == "overloaded", clock=hhmm(e.now),
            simulated=dict(source="simulated", load=round(ld["load"], 2), pending_work_units=round(ld["pending"], 1),
                           kitchen_wait_min=round(kitchen_wait, 1), capacity_units_per_15min=int(cap),
                           estimated_delivery_min_for_visible_dishes=eta),
            ml_prediction=dict(source="ml_prediction", predicted_demand_next_30min_units=round(ld["forecast30"], 1),
                               predicted_demand_vs_30min_capacity=round(ld["forecast30"] / (2 * cap), 2),
                               model="gradient_boosting_forecast" if e.model is not None else "heuristic_fallback_last_30_min"),
            thresholds=dict(busy=C.BUSY_L, overloaded=C.OVERLOAD_L, safe_alternative_load=C.SAFE_L,
                            min_saving_min=C.MIN_SAVING_MIN),
            note="Workload is simulated; it is not the real kitchen state of the restaurant.")
        wb = self.weather_block(ctx)
        if wb is not None:
            cong["weather"] = wb
        return cong, self.recommend(ctx, ld, level, kitchen_wait, eta)

    def recommend(self, ctx, ld, level, kitchen_wait, eta):
        e, oid = self.engine, ctx["outlet_id"]
        name = e.outlets.at[oid, "name"]
        base = dict(source="simulated + dataset similarity", status="not_needed", switch_recommended=False,
                    alternatives=[], basis=None)
        if level != "overloaded":
            base["reasons"] = [f"{name} is {level} (simulated load {ld['load']:.2f}, below the overload threshold "
                               f"{C.OVERLOAD_L}); switching is not needed."]
            return base
        if not ctx["dish_ids"]:
            return dict(base, status="no_matched_dishes", reasons=[
                f"{name} is overloaded (simulated load {ld['load']:.2f}) but no visible dish could be matched to its menu, "
                "so no similar alternatives can be searched."])
        tries = [(ctx["dish_ids"], "all matched dishes")]
        if len(ctx["dish_ids"]) > 1:
            tries.append(([ctx["dish_ids"][0]], "first matched dish only"))
        rec = None
        for ids, basis in tries:
            rec = e.recommend(oid, ids, ctx["customer_area"], ctx["preference"], strict_diet=True,
                              veg_dish_ids=[d for d in ctx["veg_ids"] if d in ids])
            if rec["options"]:
                base["basis"] = basis
                break
        head = f"{name} is overloaded (simulated load {ld['load']:.2f}, kitchen wait about {kitchen_wait:.0f} min)."
        if not rec["options"]:
            return dict(base, status="no_suitable_alternative", reasons=[
                head, f"No other restaurant within range offers sufficiently similar dishes (similarity >= {C.MIN_SIMILARITY}) "
                      f"while staying below the safe load limit ({C.SAFE_L}) and saving at least {C.MIN_SAVING_MIN:.0f} minutes. "
                      "No alternative is recommended."])
        orig = ids
        alts = []
        for rank, o in enumerate(rec["options"], 1):
            sims = [e.index.sims(a)[e.index.pos[b["dish_id"]]] for a, b in zip(orig, o["dishes"])]
            pairs = [dict(visible_dish=e.dish_row.at[a, "name"], alternative_dish=b["name"], similarity=round(float(s), 2),
                          diet=e.dish_row.at[b["dish_id"], "diet_used"]) for a, b, s in zip(orig, o["dishes"], sims)]
            kw = round(e.kitchen_wait(o["outlet_id"]), 1)
            reasons = [
                "Similar dishes: " + "; ".join(f"'{p['visible_dish']}' -> '{p['alternative_dish']}' ({p['similarity']})" for p in pairs),
                f"Estimated delivery {o['eta_min']} min versus {rec['current']['eta_min']} min at {name}: saves about "
                f"{o['saving_min']} min (simulated).",
                f"Its kitchen would be at load {o['load_after']} after this order, below the safe limit {C.SAFE_L}; "
                f"kitchen wait now {kw} min.",
                (f"Price differs by Rs {o['price_diff']:+.0f}." if o["price_diff"] else "Same price."),
            ]
            if all(p["diet"] == "veg" for p in pairs) and (ctx["veg_ids"] or any(
                    e.dish_row.at[a, "diet_used"] == "veg" for a in orig)):
                reasons.append("Vegetarian dishes are only replaced by vegetarian dishes.")
            alts.append(dict(rank=rank, outlet_id=o["outlet_id"], name=o["name"], area=o["area"], similarity=o["similarity"],
                             dish_pairs=pairs, estimated_delivery_min=o["eta_min"], estimated_saving_min=o["saving_min"],
                             kitchen_wait_min=kw, load_after_order=o["load_after"], price_difference=o["price_diff"],
                             rating=o["rating"], incentive=o["incentive"], distance_km=o.get("distance_km"), reasons=reasons))
        return dict(base, status="alternatives_found", switch_recommended=True, alternatives=alts,
                    reasons=[head, f"{len(alts)} similar, less busy restaurant(s) found (basis: {base['basis']})."])
