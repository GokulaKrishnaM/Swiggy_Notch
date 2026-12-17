"""FastAPI app. Run:  uvicorn app.main:app --reload   then open http://127.0.0.1:8000/docs

Environment (see BACKEND_API_DOCUMENTATION.md):
    APP_ENV=dev|production   ADMIN_API_KEY=...   CORS_ORIGINS=https://a.com,https://b.com
    RATE_LIMIT_PER_MIN=300   AUTO_REBUILD_MODEL=1
"""
import json
import logging
import re
import secrets
import time

import pandas as pd
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from . import config as C
from .data_prep import build_tables, load_tables
from .engine import Engine, RequestError, hhmm
from .forecast import model_info
from .matching import RestaurantMatcher
from .weather import WeatherService
from .monitor import Analyzer, ObservationIn, SessionId, SessionManager, SessionStartIn
from .queue_priority import suggested_queue
from .simulator import generate_orders

log = logging.getLogger("api")
state: Dict[str, Any] = {}
IdStr = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_\-]{1,24}$")]
AreaStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


@asynccontextmanager
async def lifespan(app):
    if not C.DISHES_CSV.exists():
        build_tables()
    dishes, outlets, areas = load_tables()
    state["eng"] = Engine(dishes, outlets, areas)
    state["matcher"] = RestaurantMatcher(outlets, dishes)
    state["monitor"] = SessionManager()
    state["weather"] = WeatherService(pd.read_csv(C.DATA_DIR / "weather_points.csv"))
    state["eng"].weather_service = state["weather"]
    if state["eng"].model is None:
        log.warning("starting WITHOUT the forecast model: %s", state["eng"].model_error)
    yield


app = FastAPI(title="Load-Aware Restaurant Switch", version="0.2", lifespan=lifespan)

# ---- CORS: permissive only in dev; production needs an explicit CORS_ORIGINS list ----
if C.APP_ENV == "production":
    app.add_middleware(CORSMiddleware, allow_origins=C.CORS_ORIGINS, allow_credentials=False,
                       allow_methods=["GET", "POST", "DELETE", "OPTIONS"], allow_headers=["Content-Type", "X-API-Key"])
else:
    app.add_middleware(CORSMiddleware, allow_origins=C.CORS_ORIGINS or ["*"], allow_credentials=False,
                       allow_methods=["*"], allow_headers=["*"])

# ---- simple in-memory rate limiter (per client IP; use a reverse proxy / Redis for multi-process deployments) ----
_hits: Dict[str, deque] = defaultdict(deque)
_EXEMPT = ("/health", "/docs", "/openapi.json", "/redoc")


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    limit = C.RATE_LIMIT_PER_MIN
    if limit > 0 and request.url.path not in _EXEMPT and request.method != "OPTIONS":
        ip = request.client.host if request.client else "unknown"
        now, q = time.monotonic(), _hits[ip]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= limit:
            retry = max(1, int(60 - (now - q[0])))
            return JSONResponse({"detail": "Too many requests", "code": "rate_limited"}, status_code=429,
                                headers={"Retry-After": str(retry)})
        q.append(now)
    return await call_next(request)


@app.middleware("http")
async def monitor_body_limit(request: Request, call_next):
    """Monitoring requests carry small structured JSON; anything big (e.g. an image) is refused before parsing."""
    if request.url.path.startswith("/monitor") and request.method in ("POST", "PUT", "PATCH"):
        length = request.headers.get("content-length")
        if length is None:
            return JSONResponse({"detail": "Content-Length header is required", "code": "length_required"}, status_code=411)
        if not length.isdigit() or int(length) > C.MONITOR_MAX_BODY_BYTES:
            return JSONResponse({"detail": f"request body too large (limit {C.MONITOR_MAX_BODY_BYTES} bytes): send structured "
                                           "text only, never screenshots", "code": "body_too_large"}, status_code=413)
    return await call_next(request)


def reset_rate_limiter():
    _hits.clear()


# ---- errors: clear messages, never a stack trace ----
@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    """Same 422 shape as FastAPI's default. On /monitor routes the submitted value is NOT echoed back, so a rejected
    request never returns (or logs) whatever screen content it carried."""
    errors = exc.errors()
    if request.url.path.startswith("/monitor"):
        errors = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in errors]
    else:
        errors = json.loads(json.dumps(errors, default=str))
    return JSONResponse({"detail": errors}, status_code=422)


@app.exception_handler(RequestError)
async def request_error_handler(request: Request, exc: RequestError):
    return JSONResponse({"detail": exc.message, "code": exc.code}, status_code=exc.status_code)


@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "Internal server error", "code": "internal_error"}, status_code=500)


def eng() -> Engine:
    """The engine, with per-area rain synced from live weather / a scenario (no-op when weather is off)."""
    e = state["eng"]
    w = state.get("weather")
    if w is not None:
        e.area_rain = w.rain_map()
    return e


def require_admin(x_api_key: Optional[str] = Header(default=None)):
    """Guards /demo/*. Production: ADMIN_API_KEY must be configured and sent as X-API-Key."""
    key = C.ADMIN_API_KEY
    if not key:
        if C.APP_ENV == "production":
            raise HTTPException(503, "demo/admin endpoints are disabled: ADMIN_API_KEY is not configured")
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, key):
        raise HTTPException(401, "missing or invalid X-API-Key")


def require_monitor_key(x_api_key: Optional[str] = Header(default=None)):
    """Guards /monitor/*. Production: MONITOR_API_KEY must be configured and sent as X-API-Key."""
    key = C.MONITOR_API_KEY
    if not key:
        if C.APP_ENV == "production":
            raise HTTPException(503, "monitoring endpoints are disabled: MONITOR_API_KEY is not configured")
        return
    if not x_api_key or not secrets.compare_digest(x_api_key, key):
        raise HTTPException(401, "missing or invalid X-API-Key")


# ---------------- request / response models ----------------
class _Dishes(BaseModel):
    dish_ids: List[IdStr] = Field(min_length=1, max_length=5)

    @field_validator("dish_ids")
    @classmethod
    def unique(cls, v):
        if len(set(v)) != len(v):
            raise ValueError("dish_ids must not contain duplicates")
        return v


class RecommendIn(_Dishes):
    outlet_id: IdStr
    customer_area: AreaStr
    preference: Literal["balanced", "speed", "price", "quality"] = "balanced"


class OrderIn(_Dishes):
    outlet_id: IdStr
    customer_area: AreaStr
    client_order_id: Optional[IdStr] = None      # optional idempotency key: the same key never places two orders


class FeedbackIn(BaseModel):
    request_id: IdStr
    accepted: bool
    option_outlet_id: Optional[IdStr] = None


class AdvanceIn(BaseModel):
    minutes: float = Field(5, gt=0, le=120)


class DemoStartIn(BaseModel):
    start: str = "11:00"                    # HH:MM, 24-hour
    end: str = "15:00"
    rain: bool = True
    spike_outlets: int = Field(8, ge=0, le=30)

    @field_validator("start", "end")
    @classmethod
    def hhmm(cls, v):
        if not HHMM.match(v):
            raise ValueError("time must be HH:MM in 24-hour format, e.g. 11:30")
        return v

    @model_validator(mode="after")
    def order(self):
        h = lambda s: int(s[:2]) * 60 + int(s[3:])
        if not (0 < h(self.end) - h(self.start) <= 12 * 60):
            raise ValueError("end must be after start, with a window of at most 12 hours")
        return self


class Loose(BaseModel):
    model_config = ConfigDict(extra="allow")


class Health(Loose):
    status: str
    outlets: int
    dishes: int
    forecast_model: bool
    clock: str
    orders_placed: int


class Recommendation(Loose):
    request_id: str
    clock: str
    current: Dict[str, Any]
    options: List[Dict[str, Any]]
    should_switch: bool
    reason: str


class OrderOut(Loose):
    order_id: str
    outlet_id: str
    dish_ids: List[str]
    customer_area: str
    eta_min: float


class Metrics(Loose):
    requests: int
    suggested: int
    accepted: int
    rejected: int
    est_saved_min: float


def _check(outlet_id=None, dish_ids=None, area=None):
    e = eng()
    if outlet_id is not None and outlet_id not in e.outlets.index:
        raise HTTPException(404, f"unknown outlet {outlet_id}")
    for d in dish_ids or []:
        if d not in e.dish_row.index:
            raise HTTPException(404, f"unknown dish {d}")
        if outlet_id is not None and e.dish_row.at[d, "outlet_id"] != outlet_id:
            raise HTTPException(422, f"dish {d} does not belong to {outlet_id}")
    if area is not None and area not in e.areas.index:
        raise HTTPException(404, f"unknown area {area}")


# ---------------- endpoints (paths, methods and field names unchanged) ----------------
@app.get("/health", response_model=Health)
def health():
    e = eng()
    return dict(status="ok", outlets=len(e.outlets), dishes=len(e.dishes), forecast_model=e.model is not None,
                clock=hhmm(e.now), orders_placed=len(e.orders), coordinate_mode=e.coordinate_mode,
                weather=state["weather"].active_source(),
                model_error=e.model_error, app_env=C.APP_ENV)


@app.get("/areas")
def areas():
    return list(eng().areas.index)


@app.get("/outlets")
def outlets(limit: Optional[int] = Query(None, ge=1, le=200)):
    """All outlets ranked by load (highest first): this feeds the restaurant dashboard."""
    return eng().overview(limit)


@app.get("/outlets/{outlet_id}/menu")
def menu(outlet_id: IdStr, limit: int = Query(50, ge=1, le=500)):
    _check(outlet_id)
    d = eng().dishes[eng().dishes.outlet_id == outlet_id].head(limit)
    return d[["dish_id", "name", "price_inr", "rating", "diet_used", "weight", "prep_min"]].fillna("").to_dict("records")


@app.get("/outlets/{outlet_id}/queue")
def queue(outlet_id: IdStr):
    """Suggested cooking order for orders still being prepared (restaurant can override)."""
    _check(outlet_id)
    e = eng()
    active = [o for o in e.orders if o["outlet_id"] == outlet_id and o["ready"] > e.now >= o["placed_at"]]
    return dict(outlet_id=outlet_id, clock=hhmm(e.now), orders=suggested_queue(active, e.now)[:25])


@app.get("/dishes/search")
def search(q: Annotated[str, Query(min_length=1, max_length=40)], limit: int = Query(20, ge=1, le=100)):
    d = eng().index.search(q.strip(), limit)
    return d[["dish_id", "outlet_id", "name", "price_inr", "diet_used"]].to_dict("records")


@app.post("/recommend", response_model=Recommendation)
def recommend(body: RecommendIn):
    _check(body.outlet_id, body.dish_ids, body.customer_area)
    e = eng()
    rec = e.recommend(body.outlet_id, body.dish_ids, body.customer_area, body.preference)
    rid = e.register_request(rec, body.outlet_id, body.dish_ids, body.customer_area)
    return dict(request_id=rid, clock=hhmm(e.now), **rec)


@app.post("/orders", response_model=OrderOut)
def place(body: OrderIn):
    _check(body.outlet_id, body.dish_ids, body.customer_area)
    return eng().place_order(body.outlet_id, body.dish_ids, body.customer_area, client_order_id=body.client_order_id)


@app.post("/feedback", response_model=OrderOut)
def feedback(body: FeedbackIn):
    """Decide a recommendation. 404 unknown id, 409 already decided / no longer available,
    410 expired, 422 invalid option."""
    return eng().feedback(body.request_id, body.accepted, body.option_outlet_id)


@app.get("/metrics", response_model=Metrics)
def metrics():
    e = eng()
    s = dict(e.stats)
    s["switch_rate_pct_of_suggestions"] = round(100 * s["accepted"] / s["suggested"], 1) if s["suggested"] else 0.0
    s["orders_placed"] = len(e.orders)
    s["overloaded_outlets_now"] = sum(1 for r in e.overview() if r["status"] == "overloaded")
    return s


@app.get("/forecast/metrics")
def forecast_metrics():
    out = json.loads(C.METRICS_PATH.read_text()) if C.METRICS_PATH.exists() else {}
    return dict(out, model_info=model_info())


@app.post("/demo/start", dependencies=[Depends(require_admin)])
def demo_start(body: DemoStartIn = DemoStartIn()):
    """Reset the clock and load a stress day (spike at the most popular outlets)."""
    e = eng()
    h = lambda s: int(s[:2]) * 60 + int(s[3:])
    t0, t1 = h(body.start), h(body.end)
    top = e.outlets.sort_values("rho", ascending=False).index[:body.spike_outlets].tolist()
    ev = {o: (12.5 * 60, 14 * 60) for o in top}
    rain, rain_source = body.rain, "request" if "rain" in body.model_fields_set else "default"
    if "rain" not in body.model_fields_set and state["weather"].active_source() != "off":
        city = state["weather"].city_raining()          # simulated customers follow the real / scenario weather
        if city is not None:
            rain, rain_source = city, state["weather"].active_source()
    e.reset(now=t0, dow=3, rain=rain, event_outlets=ev)
    orders = generate_orders(e.outlets.reset_index(), e.dishes, e.areas.reset_index(), t0, t1, dow=3,
                             rain=rain, event_outlets=top)
    e.load_stream(orders)
    return dict(clock=hhmm(e.now), stream_orders=len(orders), spiked_outlets=top, rain=bool(rain), rain_source=rain_source)


@app.post("/demo/advance", dependencies=[Depends(require_admin)])
def demo_advance(body: AdvanceIn = AdvanceIn()):
    e = eng()
    n = e.advance(body.minutes)
    ov = [r for r in e.overview() if r["status"] == "overloaded"]
    return dict(clock=hhmm(e.now), orders_added=n, overloaded=len(ov), worst=ov[:5])


# ---------------- screen-monitoring companion (monitoring sessions; NOT food orders) ----------------
def _check_area(area):
    if area is not None and area not in eng().areas.index:
        raise HTTPException(404, f"unknown area {area}")


@app.post("/monitor/sessions", status_code=201, dependencies=[Depends(require_monitor_key)])
def monitor_start(body: SessionStartIn = SessionStartIn()):
    """Start a monitoring session. Keep `session_id` secret: it is the only handle to the session's data."""
    _check_area(body.customer_area)
    mgr = state["monitor"]
    s = mgr.start(body.customer_area, body.preference)
    return dict(session_id=s.id, state=s.state, expires_in_s=C.MONITOR_SESSION_TTL_S, customer_area=s.customer_area,
                preference=s.preference, created_at=s.created_wall.isoformat())


@app.post("/monitor/sessions/{session_id}/observations", dependencies=[Depends(require_monitor_key)])
def monitor_observe(session_id: SessionId, body: ObservationIn):
    """Send one structured observation (text extracted from the screen, never images)."""
    return state["monitor"].observe(session_id, body, Analyzer(eng(), state["matcher"]))


@app.get("/monitor/sessions/{session_id}", dependencies=[Depends(require_monitor_key)])
def monitor_get(session_id: SessionId):
    """Session status, current restaurant, restaurant changes and the latest analysis."""
    return state["monitor"].view(session_id)


@app.delete("/monitor/sessions/{session_id}", dependencies=[Depends(require_monitor_key)])
def monitor_stop(session_id: SessionId):
    """Stop a session (idempotent). The last analysis stays readable until the session is forgotten."""
    mgr = state["monitor"]
    mgr.stop(session_id)
    return mgr.view(session_id)


# ---------------- live weather (Open-Meteo) ----------------
class ScenarioIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    condition: Literal["clear", "light_rain", "moderate_rain", "heavy_rain"]
    areas: Optional[List[AreaStr]] = Field(None, max_length=50)      # default: every area


@app.get("/weather")
def weather_all():
    """Weather status for every area: source (off | live | scenario), rain, intensity, data age."""
    w = state["weather"]
    eng()
    return dict(w.summary(), areas=[w.area(a) for a in sorted(w.area_point)])


@app.get("/weather/{area}")
def weather_area(area: str):
    w = state["weather"]
    if area not in w.area_point:
        raise HTTPException(404, f"unknown area {area}")
    return w.area(area)


@app.post("/weather/scenario", dependencies=[Depends(require_admin)])
def weather_scenario(body: ScenarioIn):
    """Demo only: pretend it is raining (or clear) in some or all areas. Overrides live weather until cleared."""
    w = state["weather"]
    bad = [a for a in (body.areas or []) if a not in w.area_point]
    if bad:
        raise HTTPException(404, f"unknown area(s): {', '.join(bad[:5])}")
    w.set_scenario(body.condition, body.areas)
    eng()
    return w.summary()


@app.delete("/weather/scenario", dependencies=[Depends(require_admin)])
def weather_scenario_clear():
    state["weather"].clear_scenario()
    eng()
    return state["weather"].summary()
