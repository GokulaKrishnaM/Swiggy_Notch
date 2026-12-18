# Backend API Documentation

Base URL (local): `http://127.0.0.1:8000` - interactive docs at `/docs`. All bodies are JSON.
Every existing endpoint, method, request field and response field is unchanged; additions are marked **new**.

## Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `APP_ENV` | `dev` | `production` restricts CORS and requires the admin key for `/demo/*` |
| `ADMIN_API_KEY` | empty | Secret for `/demo/*`, sent as header `X-API-Key`. Production without it: demo endpoints return 503. In dev with a key set, the key is enforced too |
| `CORS_ORIGINS` | empty | Comma-separated allowed origins. Dev: empty means any origin. Production: only the listed origins (empty = none) |
| `RATE_LIMIT_PER_MIN` | `300` | Requests per minute per client IP (`0` disables). `/health` and `/docs` are exempt |
| `AUTO_REBUILD_MODEL` | `1` | Rebuild the forecast model at start-up if it is missing, corrupted or built with another scikit-learn version |

Start: `uvicorn app.main:app --reload` (single worker: state is in memory).

## Errors

All errors are JSON: `{"detail": "...", "code": "..."}` (validation errors use FastAPI's standard `detail` list). Stack traces are never returned; they are logged server-side.

| Status | When |
|---|---|
| 401 | Missing / wrong `X-API-Key` on `/demo/*` |
| 404 | Unknown outlet, dish, area or request id |
| 409 | Request already decided (`already_processed`); alternative no longer available (`recommendation_unavailable`) |
| 410 | Recommendation older than 15 simulated minutes (`recommendation_expired`) |
| 422 | Invalid input: ids must match `[A-Za-z0-9_-]{1,24}`, 1-5 unique dishes that belong to the outlet, `preference` in `balanced|speed|price|quality`, bad times, out-of-range numbers, an option that was not offered |
| 429 | Rate limit exceeded (`Retry-After` header) |
| 503 | Production without `ADMIN_API_KEY` on `/demo/*` |
| 500 | Unexpected error: `{"detail": "Internal server error", "code": "internal_error"}` |

## Request lifecycle

`POST /recommend` creates a request in state **PENDING**. `POST /feedback` decides it once: accepted or rejected, the order is placed, and the
request becomes **COMPLETED** (`request_status`, with `decision` = `ACCEPTED` or `REJECTED`). Any further feedback returns 409. Accepting is only
possible within 15 simulated minutes and while the alternative is still safe (load after <= 0.8) and still at least 8 minutes faster; otherwise
409/410 is returned and the request stays PENDING so it can still be rejected.

## Endpoints

| Method and path | Purpose |
|---|---|
| `GET /health` | Status, counts, simulated clock, `forecast_model`, **new** `coordinate_mode`, `model_error`, `app_env` |
| `GET /areas` | List of delivery areas |
| `GET /outlets?limit=` | All outlets ranked by load (`limit` 1-200). Fields: `outlet_id, name, area, capacity, load, status, pending_weight, forecast30, kitchen_wait_min` |
| `GET /outlets/{outlet_id}/menu?limit=` | Dishes (`limit` 1-500). Missing ratings are returned as `""` (kept for compatibility) |
| `GET /outlets/{outlet_id}/queue` | Suggested cooking order for orders in preparation; **new** `fifo_rank`, `waiting_min` per order |
| `GET /dishes/search?q=&limit=` | Dish search (`q` 1-40 chars, `limit` 1-100) |
| `POST /recommend` | `{outlet_id, dish_ids[1-5], customer_area, preference}` -> request id, current outlet status and up to 3 alternatives |
| `POST /feedback` | `{request_id, accepted, option_outlet_id}` -> the placed order |
| `POST /orders` | `{outlet_id, dish_ids, customer_area}` + **new** optional `client_order_id` (same key never places two orders) |
| `GET /metrics` | Suggestion counters (**new** `completed`) |
| `GET /forecast/metrics` | Model error vs baselines, **new** `model_info` (library versions, training time) |
| `POST /demo/start` | Admin. `{start, end, rain, spike_outlets}`, times `HH:MM`, window 1 min - 12 h |
| `POST /demo/advance` | Admin. `{minutes}` 0-120 |

### Additive changes to existing responses

* `/health`: `coordinate_mode`, `model_error`, `app_env`
* `/recommend`: `coordinate_mode`; each option has `distance_km` (a number only when `coordinate_mode` is `real`, otherwise `null`)
* `/feedback` and `/orders` (order record): `cook_min`, and for decided requests `request_id`, `request_status`, `decision`, `est_saving_min`
* `/metrics`: `completed`; `/forecast/metrics`: new baseline fields and `model_info`

### Behaviour changes to be aware of (migration notes)

1. **ETAs are larger and more realistic** under load because kitchens now stay occupied until food is ready. Do not hard-code expected minutes.
2. `/feedback` on a request that was already decided now returns **409** instead of placing another order.
3. `/feedback` with `accepted: true` and no valid `option_outlet_id` returns **422** (as before for an invalid id); expired or unavailable alternatives return 410 / 409. Frontends should offer a fresh `/recommend` after these.
4. In production, `/demo/*` needs `X-API-Key`; CORS is limited to `CORS_ORIGINS`. In dev nothing is required.
5. Inputs are stricter (id patterns, unique dishes, bounded limits and times): invalid values that were silently accepted before now return 422.
6. A frontend that shows distances must treat `distance_km: null` as "unknown" (synthetic coordinates).

## Examples (captured from the running API)

`GET /health`
```json
// HTTP 200
{
  "status": "ok",
  "outlets": 72,
  "dishes": 6267,
  "forecast_model": true,
  "clock": "11:00",
  "orders_placed": 0,
  "coordinate_mode": "synthetic",
  "model_error": null,
  "app_env": "dev"
}
```

`GET /outlets?limit=2`
```json
// HTTP 200
[
  {
    "outlet_id": "O068",
    "name": "The Good Bowl",
    "area": "Chromepet",
    "capacity": 29,
    "load": 7.92,
    "status": "overloaded",
    "pending_weight": 324.7,
    "forecast30": 134.5,
    "kitchen_wait_min": 153.0
  },
  {
    "outlet_id": "O030",
    "name": "House of Idlies",
    "area": "Thyagaraya Nagar",
    "capacity": 34,
    "load": 5.23,
    "status": "overloaded",
    "pending_weight": 220.7,
    "forecast30": 134.9,
    "kitchen_wait_min": 91.1
  }
]
```

`POST /recommend` (`preference: "speed"`; one option shown). The ETAs are large because this demo outlet was hit by the simulated demand spike.
```json
// HTTP 200
{
  "request_id": "R00001",
  "clock": "13:25",
  "current": {
    "outlet_id": "O068",
    "name": "The Good Bowl",
    "load": 7.92,
    "status": "overloaded",
    "eta_min": 177.0,
    "price": 239.0
  },
  "options": [
    {
      "outlet_id": "O033",
      "name": "KFC",
      "area": "Chromepet",
      "dishes": [
        {
          "dish_id": "D02141",
          "name": "Smoky Red Grilled Chicken - 2 pc",
          "price": 248.57
        }
      ],
      "similarity": 0.6,
      "price": 249.0,
      "price_diff": 10.0,
      "rating": 4.0,
      "eta_min": 24.0,
      "saving_min": 153.0,
      "load_after": 0.57,
      "incentive": "Free delivery",
      "score": 0.681,
      "distance_km": null
    }
  ],
  "should_switch": true,
  "reason": "Kitchen is overloaded, similar faster options found.",
  "coordinate_mode": "synthetic"
}
```

`POST /feedback` accepting the option
```json
// HTTP 200
{
  "order_id": "A00001",
  "outlet_id": "O033",
  "dish_ids": [
    "D02141"
  ],
  "customer_area": "Chromepet",
  "eta_min": 24.0,
  "placed_at": 805.0,
  "weight": 4.0,
  "prep": 22.0,
  "price": 248.57,
  "load_at_placement": 0.5048682013238339,
  "start": 805.0,
  "ready": 827.0,
  "rider_arrival": 816.0,
  "pickup": 827.0,
  "delivered": 829.0,
  "kitchen_wait": 0.0,
  "rider_wait": 11.0,
  "food_wait": 0.0,
  "cook_min": 22.0,
  "switched": true,
  "from_outlet": "O068",
  "request_id": "R00001",
  "est_saving_min": 153.0,
  "request_status": "COMPLETED",
  "decision": "ACCEPTED"
}
```

`POST /feedback` again for the same request
```json
// HTTP 409
{
  "detail": "request R00001 was already COMPLETED (order A00001)",
  "code": "already_processed"
}
```

`POST /feedback` with an unknown request id
```json
// HTTP 404
{
  "detail": "unknown request_id R99999",
  "code": "unknown_request"
}
```

`POST /demo/start` with an invalid time
```json
// HTTP 422
{
  "detail": [
    {
      "type": "value_error",
      "loc": [
        "body",
        "start"
      ],
      "msg": "Value error, time must be HH:MM in 24-hour format, e.g. 11:30"
    }
  ]
}
```

`GET /metrics` after one accepted switch
```json
// HTTP 200
{
  "requests": 1,
  "suggested": 1,
  "accepted": 1,
  "rejected": 0,
  "est_saved_min": 153.0,
  "completed": 1,
  "switch_rate_pct_of_suggestions": 100.0,
  "orders_placed": 2598,
  "overloaded_outlets_now": 25
}
```

`GET /outlets/{id}/queue` (two orders shown)
```json
// HTTP 200
{
  "outlet_id": "O068",
  "clock": "13:25",
  "orders": [
    {
      "order_id": "S01598",
      "priority": 1.0,
      "start_cooking_by": 805.0,
      "prep": 25.0,
      "rider_arrival": 772.804396778311,
      "placed_at": 762.8881877740127,
      "fifo_rank": 21,
      "waiting_min": 42.1
    },
    {
      "order_id": "S00958",
      "priority": 0.982,
      "start_cooking_by": 805.0,
      "prep": 22.0,
      "rider_arrival": 745.8212228063355,
      "placed_at": 732.8017710871997,
      "fifo_rank": 1,
      "waiting_min": 72.2
    }
  ]
}
```

`GET /forecast/metrics`
```json
// HTTP 200
{
  "train_days": "0-20",
  "test_days": "21-27",
  "train_rows": 89208,
  "test_rows": 29736,
  "mae_model": 8.252,
  "mae_baseline_last30": 12.239,
  "mae_baseline_same_time_mean": 8.556,
  "r2_model": 0.725,
  "r2_baseline_last30": 0.376,
  "r2_baseline_same_time_mean": 0.696,
  "note": "Trained and tested on SIMULATED order history: this does not establish real-world accuracy.",
  "model_info": {
    "sklearn": "1.9.1",
    "numpy": "2.5.4",
    "pandas": "3.0.6",
    "python": "3.12.3",
    "features": [
      "w0",
      "w1",
      "w2",
      "w3",
      "sum2",
      "sum4",
      "hour",
      "hsin",
      "hcos",
      "dow",
      "weekend",
      "rain",
      "event",
      "capacity",
      "rho"
    ],
    "seed": 42,
    "trained_at": "2026-12-16T03:29:12+00:00"
  }
}
```


---

# Screen-monitoring companion API (`/monitor/*`)

A future Android companion reads the Swiggy screen on the phone, extracts **text only**, and sends structured observations here. The backend identifies the restaurant and dishes, checks the kitchen congestion, and returns whether a switch is worth suggesting. A *monitoring session* is **not a food order**: it never places an order and never changes `/metrics` or `/health.orders_placed`.

## What the companion may send (and what is refused)

Allowed fields only (anything else gives 422): `restaurant_name`, `area`, `dishes[] {name, price, diet_marker}`, `rating`, `observed_at`, `ocr_confidence`, `observation_id` (optional retry key).
Refused with 422: any field named like `image`, `screenshot`, `frame`, `video`, `base64`, `raw_text`, `ocr_text`, `full_text`, `screen_text`; e-mail addresses and long digit runs (card/phone-like) inside names; rating outside 0–5; OCR confidence outside 0–1; timestamps more than 5 min in the future or more than 60 s before the session started; more than 40 dishes. Bodies above 64 KB get 413 and a body without `Content-Length` gets 411, both before parsing. A 422 never echoes the submitted value. Nothing but the structured fields is kept, and screenshots can never be stored because the API has no field that accepts them.

## Endpoints

| Method and path | Purpose |
|---|---|
| `POST /monitor/sessions` | Start a session. Body `{customer_area?, preference?}` (`balanced|speed|price|quality`). 201 with `session_id` (24-byte random token; keep secret). |
| `POST /monitor/sessions/{id}/observations` | Send one observation; returns the full analysis (below). |
| `GET /monitor/sessions/{id}` | Status, `expires_in_s`, counters, current restaurant, restaurant changes, latest analysis. |
| `DELETE /monitor/sessions/{id}` | Stop the session (idempotent). The last analysis stays readable until the session is forgotten. |

Auth: `X-API-Key` must equal `MONITOR_API_KEY` when that variable is set. With `APP_ENV=production` and no key configured the endpoints answer 503 (disabled). The global rate limit and CORS settings apply as for other routes.

Session errors: 404 unknown or forgotten, **410 expired (cannot be modified)**, 409 stopped, 422 invalid, 429 too many sessions or observations, 413/411 body size. Sessions expire after `MONITOR_SESSION_TTL_S` (default 900 s) of inactivity; an expired session is remembered for `MONITOR_TOMBSTONE_S` (600 s), then it is 404.

## Response of `POST .../observations`

| Field | Meaning |
|---|---|
| `observation_status` | `processed`, `duplicate` (same screen content as the last one: nothing is re-matched, congestion is refreshed only if the simulated clock moved) or `ignored_stale` (older than one already processed). A repeated `observation_id` returns the stored answer with `idempotent_replay: true`. |
| `current_restaurant` | The session's current restaurant (`outlet_id`, `name`, `area`, `since_sequence`). It changes only after the new restaurant is identified; three unidentifiable frames in a row clear it. History is in `GET` as `restaurant_changes`. |
| `restaurant` | `identified`, `status` (`matched`, `ambiguous`, `low_confidence`, `unknown`, `branch_ambiguous`, `branch_not_found`), `outlet_id`, `name`, `match_score`, `match_confidence`, `basis` (`single_branch`, `visible_area`, `dish_evidence`), `closest`, `candidates`, `rating_check`, `message`. Only `matched` is analysed. Unknown or unclear restaurants are reported, never forced onto a similar one. |
| `dishes` | `matched` (with `dish_id`, confidence, diet), `ambiguous`, `unmatched` (with reason and closest). Candidates come only from the identified outlet's own menu. A veg marker never matches a non-veg or egg dish. |
| `congestion` | `level` (`quiet|normal|busy|overloaded`), `simulated` (load, pending work, kitchen wait, estimated delivery of the visible dishes), `ml_prediction` (predicted demand for the next 30 min and its ratio to capacity), `thresholds`. |
| `recommendation` | `status` (`not_needed`, `no_matched_dishes`, `no_suitable_alternative`, `alternatives_found`, `restaurant_not_identified`), `switch_recommended`, `alternatives[]` (name, area, `similarity`, `dish_pairs`, estimated delivery and saving, kitchen wait, `load_after_order`, price difference, `reasons`), `reasons`. Alternatives must save at least `MIN_SAVING_MIN`, stay below load 0.8 after the order and reach similarity 0.35. Vegetarian dishes are only replaced by dishes labelled veg. |
| `sources` | Legend for the four information kinds: `observed` (from the screen), `dataset` (restaurant/menu tables), `simulated` (kitchen workload), `ml_prediction` (forecast model). Each block carries its own `source` label. |
| `warnings` | e.g. unmatched dishes, no `customer_area` given, coordinates synthetic. |

A captured example is in `reports/monitor_examples.json`.

## Configuration added

`MONITOR_API_KEY`, `MONITOR_SESSION_TTL_S` (environment); thresholds in `app/config.py`: `MATCH_ACCEPT` 0.85, `MATCH_REVIEW` 0.60, `MATCH_AMBIGUITY_MARGIN` 0.07, `OCR_LOW` 0.60, `MATCH_ACCEPT_LOW_OCR` 0.92, `DISH_ACCEPT` 0.82, `MONITOR_MAX_SESSIONS` 500, `MONITOR_MAX_OBSERVATIONS` 2000 per session, `MONITOR_MAX_BODY_BYTES` 65536.

## Compatibility

All earlier endpoints and fields are unchanged. `POST /recommend` gained two optional internal arguments (`strict_diet`, `veg_dish_ids`) in the engine, off by default. On `/monitor/*` only, validation errors omit the echoed `input`.


---

# Weather API

See BACKEND_WEATHER_REPORT.md for the design. Summary:

| Method and path | Auth | Purpose |
|---|---|---|
| `GET /weather` | none | Mode, source, fetch time, last error, raining areas, per-area weather. |
| `GET /weather/{area}` | none | Weather of one area (404 unknown area). |
| `POST /weather/scenario` | admin key | Body `{"condition": "clear|light_rain|moderate_rain|heavy_rain", "areas": [...] (optional)}`. 422 bad condition or extra fields, 404 unknown area. |
| `DELETE /weather/scenario` | admin key | Clear the scenario. |

Additive fields: `/health.weather`; `/demo/start` returns `rain` and `rain_source` (`request|default|live|scenario`); monitoring responses get `congestion.weather` and `sources.weather` when weather is on. With `WEATHER_MODE=off` and no scenario, every existing response is unchanged except these additive fields. Production CORS now also allows `DELETE` (needed by `DELETE /monitor/sessions/{id}` and `DELETE /weather/scenario`).
