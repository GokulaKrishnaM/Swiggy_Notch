# Backend Fixes Report

Audit of the Load-Aware Restaurant Switch backend. Existing architecture, endpoints and field names are preserved;
all changes are listed below with root cause, files, and how each was verified. **Every number in this report was
produced by code that was actually executed** (see `BACKEND_TESTING_REPORT.md`). All performance numbers come from a
**simulation** and are not evidence of real-world performance.

## 1. Inspection summary

Inspected: all 9 modules in `app/` (config, data_prep, engine, forecast, geo, main, queue_priority, similarity,
simulator), `scripts/` (build_all, run_evaluation), `tests/`, `requirements.txt`, the generated tables in `data/`, the
model artifact in `models/`, and the saved evaluation output. Before changing anything the original model, tests and
saved evaluation were run; the kitchen model was probed with a script (8 identical orders at one instant).

## 2. Bugs identified

| # | Bug | Root cause | Evidence found during inspection |
|---|---|---|---|
| 1 | Kitchen reported idle while food was still being prepared; bursts got unrealistically fast ETAs | `free_at = start + service` (effort time) while `ready = start + max(service, prep)`. Occupancy ended long before the food was ready, so unlimited orders cooked in parallel and `pending` ignored in-flight orders | 8 identical orders at one instant: the kitchen counted as free after 7.1 min and its pending workload fell to zero, while all 8 orders were still being prepared until minute 12-18 |
| 2 | A recommendation could be accepted or rejected any number of times | `feedback()` had no request state; every call placed another order and incremented counters; no re-check that the offered alternative was still available | Old test even sent a second feedback to an already finished request and expected it to succeed |
| 3 | Evaluation reported accepted switches with zero saved minutes | `run_evaluation.py` incremented `stats["accepted"]` itself and never `est_saved_min`; accounting was duplicated outside the engine | Saved output: 511 accepted, `est_saved_min` = 0.0 |
| 4 | Forecast model problems were silent | Dependencies unpinned; no version metadata; engine silently fell back to a heuristic when the model was missing or unreadable | scikit-learn version warnings were reported by the project owner (not reproducible in the audit environment, where the model loaded cleanly); there was no clear error path |
| 5 | Forecast looked better than it is | Compared only against a weak baseline ("same as last 30 min"); lag features at the start of each day were dropped in training but are zero when serving | Added a stronger baseline: historical mean for the same outlet and time (see section 5) |
| 6 | Synthetic coordinates looked like real geography | Random points in a Chennai box, no flag, no validation, no way to supply real coordinates | `areas.csv` had only a boolean; API gave no indication |
| 7 | API validation and security gaps | `allow_origins=["*"]` always; no time-format validation (`"ab:cd"` raised ValueError -> 500); unbounded query limits; unsanitized IDs; no rate limit; demo endpoints open; duplicate dishes allowed | Found by reading the code; the new tests assert the corrected behaviour (the old failure modes were not executed) |
| 8 | Priority cooking queue performed worse than FIFO | The formula gives *higher* priority to longer-prep orders, and its waiting term saturates at 30 min (66% of orders at heavy kitchens had already waited longer), so ordering was decided by the other terms; no starvation guard; comparison used the old kitchen model | Ablation in section 6 |
| 9 | Minor: `recommend()` re-indexed a 6,267-row DataFrame per candidate; numpy scalars in some responses; stored requests grew without bound; order-id sequence not reset | Implementation details | Fixed together with the above |

## 3. Files modified

| File | Change |
|---|---|
| `app/engine.py` | Station-based kitchen model, request lifecycle (PENDING -> ACCEPTED/REJECTED -> COMPLETED), availability re-check and expiry, idempotent order placement, forecast-model status, faster lookups, JSON-safe output |
| `app/forecast.py` | Version metadata, `load_model()` with clear `ModelLoadError`, rebuild path, stronger baseline, serving-consistent lag handling, documented leakage checks |
| `app/data_prep.py` | Coordinate source tracking, validation, optional real coordinates (`data/real_areas.csv`), all-or-nothing mode |
| `app/main.py` | Validation models, bounded parameters, error handlers (no tracebacks), CORS by environment, rate limiter, admin key for `/demo/*`, response models, `coordinate_mode` in responses |
| `app/queue_priority.py` | Station-consistent replay, fairness and tail metrics, starvation guard, ablation support, shortest-prep reference policy, `fifo_rank` field |
| `app/config.py` | Station, lifecycle, queue and deployment settings (environment variables) |
| `app/simulator.py` | `demand_scale` option (light-demand scenario) |
| `scripts/run_evaluation.py` | Uses the engine lifecycle, independent metric recomputation, hard consistency checks, three scenarios, ablation, sensitivity |
| `requirements.txt` | Exact versions pinned |
| `tests/test_api.py` | One assertion corrected (see testing report) |
| New | `tests/conftest.py`, `tests/test_backend_fixes.py` (72 tests), `scripts/smoke_test.py`, `reports/`, the four `BACKEND_*.md` files |
| Unchanged | `app/geo.py`, `app/similarity.py`, `scripts/build_all.py` |

## 4. Fixes explained

**Kitchen model (bug 1).** I did not simply set `free_at = ready`: that would make each kitchen strictly serial
(about 4 orders an hour) and destroy the capacity calibration. The intended assumption was that a kitchen cooks several
orders at once. The model now makes that explicit: each outlet has **S parallel stations**, an order occupies one
station *until its food is ready*, `duration = max(prep, weight * S / rate)`. `S` is calibrated per outlet (6-12, from the
menu) as the smallest value whose saturated throughput reaches 95% of the nominal capacity. Verified: saturated
throughput is 94-98% of nominal capacity (probe) and within 90-110% in a test; the 12th identical order at an
11-station outlet now waits for a free station (previously all started within 7 minutes); pending workload counts
orders still in preparation. Capacity-based load `L` keeps its formula, so thresholds keep their meaning.

**Request lifecycle (bug 2).** States PENDING -> (ACCEPTED | REJECTED) -> COMPLETED. All validation happens before any
state changes. A decided request returns **409**; an unknown id **404**; an option that was not offered, or accepting
when nothing was offered, **422**; an acceptance after 15 simulated minutes **410**; an alternative that is no longer
safe (load after > 0.8) or no longer faster by 8 min **409** and the request stays PENDING so it can still be rejected.
Counters change exactly once; `completed` was added. `POST /orders` accepts an optional `client_order_id` so retries never
place two orders.

**Evaluation accounting (bug 3).** The script now calls `engine.recommend / register_request / feedback`, the same path
as the API, so there is one place that counts. Hard checks stop the script on any inconsistency: identical order lists
in both runs, inputs unmodified, every request completed once, accepted + rejected = suggested, accepted = switched orders,
estimated saved minutes = sum over accepted switches, and an independent pandas re-computation of every metric.

**Model compatibility (bug 4).** `models/forecast_meta.json` records scikit-learn, numpy, pandas and Python versions and
the feature list. `load_model()` raises `ModelLoadError` with the reason for a missing file, a corrupted file, a
scikit-learn version mismatch (also if scikit-learn itself warns) or a feature mismatch; other warnings are re-emitted,
never silenced. At start-up the model is rebuilt automatically (`AUTO_REBUILD_MODEL=1`, a few seconds) or, if disabled,
the API starts in a clearly reported degraded mode (`/health` shows `forecast_model: false` and `model_error`).
`requirements.txt` pins exact versions.

**Coordinates (bug 6).** `areas.csv` now has `coord_source` (`synthetic`/`real`). Real coordinates are used only if
`data/real_areas.csv` (area, lat, lon) covers **every** area (mixing real and random points would give meaningless
distances); otherwise a warning is raised and the data stays synthetic. Latitude/longitude ranges, missing values and
duplicates are validated. The API reports `coordinate_mode`; with synthetic coordinates `options[].distance_km` is `null`.
No coordinates were invented.

**API (bug 7).** See `BACKEND_API_DOCUMENTATION.md`. Summary: strict ID patterns, unique dish ids, `HH:MM` validation with
a maximum 12 h window, bounded `limit`/`q`, JSON errors without traces, per-IP rate limit (429 + `Retry-After`),
`X-API-Key` for `/demo/*` (mandatory in production), CORS restricted to `CORS_ORIGINS` in production and open in dev.

**Queue (bug 8).** See section 6.

## 5. Forecast verification

* **No target leakage**: tests change every arrival from time *t* onward by +1000 and confirm the features at *t* are unchanged while the target moves by exactly 2000; lags never cross days; the first window of a day has zero lags (as when serving).
* **Temporal split**: train days 0-20, test days 21-27 (asserted in code and test); the saved model is refit on all days for serving.
* **Feature consistency**: a test rebuilds the live feature row from engine state and compares all 15 features with the training row.

| Model (test days) | MAE (weight units / 30 min) | R2 |
|---|---|---|
| Forecast model | 8.252 | 0.725 |
| Baseline: same as last 30 min | 12.239 | 0.376 |
| Baseline: historical mean, same outlet and time | 8.556 | 0.696 |
| *Before the audit, for reference* | 8.488 (vs 12.597 last-30 baseline) | 0.72 (vs 0.365) |

**Honest reading:** against the stronger baseline the model's gain is small (MAE 8.252 vs 8.556). The history is
simulated from smooth hourly profiles plus Poisson noise, so this shows the model learns the simulator, **not** real demand.

## 6. Queue priority: findings (not manipulated)

Replaying identical orders at the 10 heavily loaded kitchens (stress day, 12:30-13:30):

| Policy | Avg pickup delay (min) | P90 (min) | Longest queue wait (min) | Orders overtaken (%) |
|---|---|---|---|---|
| fifo | 48.52 | 75.86 | 60.42 | 0.0 |
| priority (current) | 51.21 | 83.12 | 73.65 | 35.46 |
| priority without prep term | 48.54 | 75.48 | 60.17 | 5.73 |
| wait term only | 48.52 | 75.86 | 60.42 | 0.0 |
| shortest-prep-first (reference) | 43.84 | 82.82 | 79.71 | 46.63 |

* **FIFO had an equal or lower average pickup delay than the priority formula in every load band** (priority beat FIFO on average at 1/69 outlets). At light load all policies are practically identical. In the moderate band (4 outlets) the priority queue was marginally better at P90 (33.77 vs 34.12 min) but worse on average, longest wait and fairness.
* **Why:** the formula gives longer-prep dishes *higher* priority; removing that term makes it match FIFO (48.54 vs 48.52 min). Its waiting term saturates at 30 min and 66.0% of orders at heavy kitchens had already waited longer, so the remaining terms decided the order: some orders were overtaken repeatedly (longest wait 73.65 vs 60.42 min under FIFO).
* **Starvation guard:** `priority_guarded` serves any order that waited more than 25 min first. It bounds the wait (tested) and ends up about 0.2 min above FIFO on average, so it does not beat it.
* **Shortest-prep-first** (reference) lowers the *average* (43.84) but worsens P90, the longest wait and fairness: a lower average alone would hide an unfair policy.
* **Decision:** the formula was kept (so policies stay comparable), the endpoint now applies the guard and returns `fifo_rank`, and the documentation recommends FIFO unless a better policy is demonstrated.

## 7. Before / after evaluation

**Important:** the corrected kitchen model changes the *baseline* too. Without the system the stress-day average delivery time rises from
55.2 to 61.2 min, because the old model let bursts of orders cook unrealistically in parallel (it underestimated delivery times by about 6.0 min on this day).
Compare "without" and "with" **within the same model**, not across columns of different models.

**Before the audit (original code, stress day, 4878 orders)**

| Metric | Without | With |
|---|---|---|
| Average delivery time (min) | 55.2 | 39.9 |
| 90th percentile (min) | 103.4 | 56.2 |
| Late > 45 min (%) | 50.9 | 39.0 |
| Average rider wait (min) | 20.9 | 6.9 |
| Suggestions accepted / rejected | | 511 / 594 |
| Estimated saved minutes (**bug**) | | 0.0 |

**After the audit - stress day (4878 orders; rain, demand spike at 8 popular outlets)**

| Metric | Without system | With system |
|---|---|---|
| Average delivery time (min) | 61.2 | 45.7 |
| 90th percentile delivery (min) | 112.2 | 67.3 |
| Orders delivered after 45 min (%) | 61.0 | 50.9 |
| Average rider wait (min) | 26.9 | 12.7 |
| Average kitchen wait (min) | 17.1 | 3.0 |
| Orders placed at an overloaded kitchen | 1949 | 1237 |

Suggestions: 1226; accepted 551, rejected 675; switch rate 11.3% of orders.
Estimated saved: 18168.0 min in total (33.0 per accepted switch).
Average improvement across **all** orders (same customer, with vs without): **15.5 min**.
(The per-switched-order realized figure, 78.0 min, is larger than the estimate because it also contains the shorter queues the system created for later orders; it is not a like-for-like estimate and should not be quoted as the headline.)

**After the audit - normal day (3933 orders)**

| Metric | Without system | With system |
|---|---|---|
| Average delivery time (min) | 43.3 | 39.3 |
| 90th percentile delivery (min) | 64.8 | 57.9 |
| Orders delivered after 45 min (%) | 43.2 | 35.0 |
| Average rider wait (min) | 15.4 | 12.3 |
| Average kitchen wait (min) | 3.4 | 0.4 |
| Orders placed at an overloaded kitchen | 1050 | 634 |

Switch rate 6.0%; average improvement across all orders 4.0 min.

**After the audit - light day, half the demand (1932 orders)**

| Metric | Without system | With system |
|---|---|---|
| Average delivery time (min) | 40.9 | 40.0 |
| 90th percentile delivery (min) | 58.5 | 57.4 |
| Orders delivered after 45 min (%) | 36.8 | 34.9 |
| Average rider wait (min) | 12.4 | 12.2 |
| Average kitchen wait (min) | 0.2 | 0.0 |
| Orders placed at an overloaded kitchen | 227 | 141 |

Switch rate 3.1%; average improvement across all orders 0.9 min (the system rarely needs to act, as intended).

**Sensitivity to the assumed customer willingness to switch (stress day)**

| Willingness | Switch rate | Avg delivery with system (min; without = 61.2) | Improvement over all orders (min) |
|---|---|---|---|
| 0.3 | 5.9% | 52.0 | 9.1 |
| 0.7 (default) | 11.3% | 45.7 | 15.5 |
| 1.0 | 13.9% | 43.8 | 17.4 |

The results were not tuned: the corrected model made both the baseline and the system slower, and the improvement is of the same size as before
(15.3 min before, 15.5 min after on the stress day).

## 8. Deployment considerations

* Run **one worker process** (`uvicorn app.main:app --workers 1`): kitchen state, requests and the rate limiter are in memory. Restarting loses the demo state.
* Set `APP_ENV=production`, `ADMIN_API_KEY=<secret>`, `CORS_ORIGINS=https://your-frontend`. Without a key the demo endpoints are disabled (503) in production.
* Put the API behind HTTPS and a reverse proxy; the rate limiter keys on the connecting IP (the proxy's IP unless forwarded headers are handled by the proxy layer).
* Install from the pinned `requirements.txt`; when scikit-learn changes, run `python scripts/build_all.py` (or leave `AUTO_REBUILD_MODEL=1`).
* Monitor `GET /health` (`forecast_model`, `model_error`, `coordinate_mode`).
* For real use: replace simulated capacity/orders/coordinates with real feeds (see `BACKEND_KNOWN_LIMITATIONS.md`).
