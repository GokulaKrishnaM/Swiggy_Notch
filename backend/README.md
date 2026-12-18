# Load-Aware Restaurant Switch: backend

Predicts when a restaurant kitchen is about to be overloaded and offers the customer a similar,
faster restaurant (customer decides). Menu data is real (Chennai); orders, kitchen capacity,
area coordinates and rider availability are SIMULATED.

## Run
    pip install -r requirements.txt
    python scripts/build_all.py          # tables + 28 days of simulated history + forecast model
    uvicorn app.main:app --reload        # API docs at http://127.0.0.1:8000/docs
    python scripts/run_evaluation.py     # with / without comparison, 3 scenarios (about 4 min)
    python scripts/smoke_test.py         # fresh-process check of every endpoint
    python -m pytest -q tests

## Key formulas (app/engine.py)
    rate r = capacity / 15                       weight units cooked per minute
    pending(t) = sum over stations of max(0, free_at - t) * r / S
    load L = (pending + F30) / (2 * capacity)    F30 = forecast arrivals in next 30 min
    overloaded if L >= 1.0 | busy if L >= 0.7
    S parallel stations per outlet; an order holds a station until the food is ready:
    duration = max(prep, weight * S / r); ready = start + duration
    delivered = max(ready, rider_arrival) + travel
    score = w1*similarity + w2*price + w3*rating + w4*headroom + w5*speed
    safe limit: an alternative is offered only if L_after <= 0.8

## Endpoints
    GET  /outlets                 all outlets ranked by load (restaurant dashboard)
    GET  /outlets/{id}/menu       dish ids for an outlet
    GET  /outlets/{id}/queue      suggested cooking order (restaurant can override)
    POST /recommend               {outlet_id, dish_ids, customer_area, preference}
    POST /feedback                {request_id, accepted, option_outlet_id}
    POST /orders                  place an order directly
    GET  /metrics                 suggestions, accepted, rejected, est. minutes saved
    POST /demo/start, /demo/advance   stress-day demo: clock + background orders
    GET  /forecast/metrics        model vs baseline error

## Screen-monitoring companion (for a future Android app)
`POST /monitor/sessions`, `POST /monitor/sessions/{id}/observations`, `GET` and `DELETE /monitor/sessions/{id}`. The companion sends structured text it read from the Swiggy screen (restaurant name, visible dishes, prices, rating, time, OCR confidence), never images. The backend identifies the restaurant and dishes, reports simulated congestion plus the ML demand forecast, and suggests safe alternatives with reasons. See BACKEND_API_DOCUMENTATION.md and BACKEND_MONITORING_REPORT.md. Code: `app/matching.py` (restaurant and dish matching), `app/monitor.py` (sessions and analysis).

## Live weather (optional)
`WEATHER_MODE=live uvicorn app.main:app` uses real rain from Open-Meteo per area for the demand forecast and rider speed. For demos: `POST /weather/scenario {"condition": "heavy_rain"}`. Check the real connection with `python scripts/check_weather_live.py`. See BACKEND_WEATHER_REPORT.md.

## Production settings
    APP_ENV=production ADMIN_API_KEY=<secret> MONITOR_API_KEY=<secret> CORS_ORIGINS=https://your-frontend uvicorn app.main:app --workers 1
See BACKEND_API_DOCUMENTATION.md for all settings, errors and examples.

## Documentation and checks
- BACKEND_FIXES_REPORT.md: bugs, root causes, fixes, before/after results
- BACKEND_TESTING_REPORT.md: what was run and what passed
- BACKEND_API_DOCUMENTATION.md: endpoints, errors, migration notes
- BACKEND_KNOWN_LIMITATIONS.md: what this backend does not do
- BACKEND_WEATHER_REPORT.md: live weather: modes, endpoints, tests, limits
- BACKEND_MONITORING_REPORT.md: the screen-monitoring companion: design, tests, results
- python scripts/smoke_test.py starts the API in a fresh process and checks every endpoint

## Honest limits (short version)
All order, capacity and coordinate data is simulated; results are not real-world evidence. Area coordinates are
synthetic unless data/real_areas.csv is provided. FIFO cooking order was at least as good as the priority queue in the simulation.
