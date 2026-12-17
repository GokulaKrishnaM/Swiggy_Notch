# Live Weather (Open-Meteo): Backend Report

## Idea in one line
When it rains, more people order and riders are slower. The backend already modelled rain (the demand forecast has a `rain` input and the simulation slows riders in rain), but rain was one fixed switch for the whole demo. Now each area can get its rain status from **live weather**.

## How it works
1. `app/weather.py` calls **Open-Meteo** (free, no API key for non-commercial use) once for all 36 areas in one request, and caches the answer for 10 minutes.
2. An area counts as raining when the last 15-minute precipitation is at least 0.3 mm or the weather code is drizzle, rain, showers or thunderstorm.
3. The engine uses `rain_at(area)` instead of the single flag:
   - **Demand forecast**: the restaurant area's rain goes into the ML model's existing `rain` input.
   - **Delivery time**: rain at the restaurant or the customer slows the rider (existing simulation rule).
4. If weather is missing for an area, that area uses the old demo setting. Nothing breaks.

## Modes
| Mode | How to turn on | What happens |
|---|---|---|
| `off` (default) | nothing | Exactly the old behaviour; no network calls. |
| `live` | `WEATHER_MODE=live` | Real weather from Open-Meteo. |
| `scenario` | `POST /weather/scenario {"condition": "heavy_rain"}` (admin key) | Demo: pretend it rains (all areas or a list). Overrides live until `DELETE /weather/scenario`. Always labelled "not real weather". |

Useful for the hackathon demo: it may not be raining on demo day, so the scenario shows the effect on demand.

## Endpoints
- `GET /weather`: mode, source, last fetch time, last error, raining areas, and the weather of every area.
- `GET /weather/{area}`: one area (`raining`, `intensity` light/moderate/heavy, `rain_rate_mm_per_h`, `description`, `temperature_c`, `rain_probability_next_3h`, `rain_expected_soon`, `fetched_at`, `age_s`, `stale`, `point_source`).
- `POST /weather/scenario`, `DELETE /weather/scenario`: admin only (same `ADMIN_API_KEY` as `/demo/*`).
- `/health` now has `weather` (`off|live|scenario`).
- `/demo/start` without an explicit `rain` follows the city weather (most areas raining or not) and reports `rain` and `rain_source`.
- `/monitor/...observations`: `congestion.weather` shows the weather at the restaurant and the customer, its source, and what the analysis used. `sources.weather` explains the label.

## Reliability
- 4 s timeout; after a failure no new call for 60 s (a dead API never slows every request).
- Old data is used for up to 1 hour, marked `stale: true`; after that the area falls back to the demo setting.
- Bad answers (HTTP errors, Open-Meteo `{"error": true}`, not JSON, wrong number of locations) are rejected and logged, never crash a request.

## Configuration
`WEATHER_MODE` (off|live), `WEATHER_URL`, `WEATHER_API_KEY` (only for Open-Meteo's commercial plan), `WEATHER_TIMEOUT_S` (4), `WEATHER_CACHE_S` (600), `WEATHER_STALE_MAX_S` (3600). No new Python package (uses `httpx`, already in requirements).

## Tests
- `tests/test_weather.py` (20 tests) uses a **mocked Open-Meteo** with the documented response format: parsing of single and multi-location answers, rain-intensity bands, one batched call, caching, refresh after 10 min, timeout / 500 / 400 / non-JSON failures with fallback and back-off, stale-data handling, no network in `off` mode, API key only when configured, all areas have a weather point, endpoints, admin protection, validation, partial-area scenario, demo start following the weather, live rain raising the forecast, heavy rain not reducing overload, monitor weather block present when on and absent when off.
- Smoke test: weather checks against a real server process (scenario mode).
- **The real Open-Meteo call could not be tested here** (the build workspace has no internet access). Run `python scripts/check_weather_live.py` on your machine once: it calls the real API and prints the weather of every area.

## Honest limits
- The size of the rain effect (how much demand goes up, how much riders slow down) comes from the **simulation**, not from real Swiggy data. Live weather makes the *input* real; the effect is still modelled.
- Rain is yes/no for the model. Light and heavy rain have the same effect; the intensity is shown but not used.
- Weather points in `data/weather_points.csv` are **approximate locality centres** written from general knowledge (`approx_locality`); 6 areas we could not place confidently use the Chennai city centre (`city_default`). Weather is only used per area, so a few km of error matters little, but please verify the file. Distances still use the synthetic coordinates.
- Weather is checked when a request arrives (no background job); a call after the cache time can take up to 4 s once.
- Open-Meteo's free tier is for non-commercial use. A real product needs its commercial plan (`WEATHER_API_KEY` and its customer URL) or another provider.
