# Known Limitations

These are the limits of the current backend. None of them was hidden or tuned away.

## Data is simulated
* **Orders, kitchen capacity, outlet popularity, rider availability and customer behaviour are all simulated.** Only the menu (dishes, prices, prep/effort estimates, ratings) comes from the supplied Chennai file, and the effort and prep values in it are themselves estimates.
* All evaluation numbers (delivery time, switch rate, saved minutes) describe the simulation. They are **not** evidence that real customers or restaurants would behave this way.
* The "customer accepts a suggestion" probability is an assumption (default 0.7 willingness). Results depend on it: the stress-day improvement ranges from 9.1 min (0.3) to 17.4 min (1.0).
* The simulator does not let customers abandon orders or restaurants pause them, so the busiest demo outlets can reach multi-hour queues (an example in the API documentation shows a 177-minute ETA). Real platforms throttle before that.
* Even the "normal" simulated day is congested (about 27% of orders are placed at a kitchen the model considers overloaded). The demand level (`rho`) is a calibration choice, not a measurement. The "light" scenario shows the behaviour when demand is half as high (system rarely acts).

## Forecast
* The model is trained and tested on simulated history that is a smooth hourly profile plus Poisson noise. It beats the "last 30 minutes" baseline clearly but beats the "historical mean for the same outlet and time" baseline only slightly (MAE 8.25 vs 8.56). Real demand (weather, events, promotions) is not captured.
* The model depends on the scikit-learn version it was trained with; see `forecast_meta.json`. A mismatch triggers a rebuild or a clearly reported degraded mode (a simple heuristic).

## Kitchen and delivery model
* A kitchen is modelled as S parallel stations (calibrated from the menu) with FIFO assignment. Real kitchens have shared equipment, staffing changes, batching and priorities that are not modelled.
* Riders: one rider is assumed dispatched at order time and arrives after a time that depends only on a simulated per-area rider count; there is no rider supply/demand model, batching or multi-order trips.
* Travel time uses a straight-line distance x 1.3 and two speed levels; no real road network or live traffic.
* Dish similarity is based on name text and tags (type, cuisine, diet, spice, price band). Diet labels marked low-confidence are treated as unknown; allergens are **not** modelled, so this must never be presented as allergen-safe substitution.

## Coordinates
* Area coordinates are **synthetic** (random points inside a Chennai-sized box) unless a complete `data/real_areas.csv` is supplied. Distances and travel times derived from synthetic coordinates are not real distances; the API reports `coordinate_mode` and returns `distance_km: null` in that case.
* No restaurant-level coordinates exist or were invented; locations are per area.

## Priority cooking queue
* In the simulation, FIFO was at least as good as the priority formula on average pickup delay in every load band and better on fairness; the guarded variant is about the same as FIFO. The endpoint is kept for compatibility and returns `fifo_rank`; FIFO is recommended unless a better policy is shown on real data.

## API and operations
* All state (kitchens, requests, counters) is in memory and per process: run one worker; a restart resets the demo. There is no database.
* Customer endpoints (`/recommend`, `/orders`, `/feedback`) have no user authentication; only `/demo/*` is protected, with a single shared key. Requests are not tied to a user, so any client that knows a request id can decide it.
* The rate limiter is in-memory and per IP; behind a proxy it sees the proxy's address unless the proxy layer handles client IPs.
* `GET /outlets/{id}/menu` returns `""` for a missing rating (a type inconsistency kept for frontend compatibility).
* The clock is simulated (`/demo/*`); orders placed through `/orders` use that clock, not real time.
* Frontend compatibility was verified structurally (routes, methods, field names) and not against the real frontend, which I did not have.

## Not done
No load testing, no multi-worker support, no persistence, no real data integration, no allergen or calorie logic, no authentication beyond the admin key.


## Screen-monitoring companion

- **Name-based identification only.** The restaurant is found from the visible name (plus optional area or dishes). There is no restaurant ID on screen, so a restaurant missing from the 52-name dataset is reported as unknown, which is the intended outcome. Very short or generic names ("Pizza", "Wow") are reported as ambiguous.
- **Branches.** For restaurants with several branches the screen must show the area, or the visible dishes must separate the branches. Otherwise the answer is `branch_ambiguous` and no analysis is made. Only 2 of 13 multi-branch restaurants share identical menus.
- **Dishes** are matched by text similarity within one menu. Renamed or newly added dishes show as unmatched; they are never guessed. Prices only help the match slightly because dataset prices are the scraped ones.
- **The kitchen workload is simulated.** The backend does not know the real queue of any restaurant. The "congestion", "kitchen wait" and "predicted demand" are model outputs from simulated orders and a forecast trained on simulated history, and are labelled that way. They show the idea working; they are not measurements.
- **Vegetarian safety depends on the labels.** With a veg marker (or a veg-labelled dish) only dishes labelled `veg` are suggested. Dishes with unknown diet (about 23% of the menu) are never offered as replacements for a veg dish. Allergens and calories are not modelled.
- **Coordinates are synthetic**, so distances and travel times for alternatives are approximate (`coordinate_mode` is returned).
- **Sessions live in memory** of one worker: they are lost on restart and not shared between workers. Session expiry is checked on each request, not by a background timer.
- **OCR quality is the companion's job.** The backend only uses the confidence value to be stricter (below 0.60 it needs a closer name match). Text that is wrong but looks like another dataset restaurant can still be matched; the score and `match_confidence` are returned so the companion can ask the user.
- **Identical screens** are recognised by content, so a repeat with only a different OCR confidence is treated as a duplicate.
- No real Swiggy data or API is used; nothing here has been tested against a real phone or app.


## Live weather
- The real Open-Meteo call was not tested in the build workspace (no internet). It is tested against a mocked API; run `python scripts/check_weather_live.py` once on a connected machine.
- Weather makes the rain *input* real; the *effect* of rain on demand and rider speed is still from the simulation.
- Rain is yes/no in the model; intensity is reported only.
- Weather lookup points are approximate (6 areas use the city centre). Open-Meteo's free tier is non-commercial.
