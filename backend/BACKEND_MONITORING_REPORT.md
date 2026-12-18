# Screen-Monitoring Companion: Backend Report

## What was added
The existing backend now accepts structured observations from a future Android companion and answers: which restaurant, which dishes, how congested, and whether a switch is worth suggesting. Nothing was rewritten: the kitchen model, ML forecast and recommender are reused.

| File | Change |
|---|---|
| `app/matching.py` (new) | Restaurant and dish matching (standard library only: spelling, incomplete names, ambiguity, branch choice, diet conflicts). |
| `app/monitor.py` (new) | Input validation and privacy rules, monitoring sessions, duplicate handling, expiry, congestion block, recommendation block. |
| `app/main.py` | 4 `/monitor/*` endpoints, body-size guard, API key check, a 422 handler that does not echo submitted values on `/monitor`. |
| `app/engine.py`, `app/similarity.py` | Optional strict-vegetarian mode (off by default). |
| `app/config.py` | Monitoring settings and matching thresholds. |

No new dependencies. No real data was invented: restaurants and dishes come from the existing dataset, workload and demand stay labelled simulated or ML prediction.

## How each requirement is met
- **Restaurant identification**: score = sequence similarity + word coverage; accept at 0.85 (0.80 with a clear lead), stricter (0.92) when OCR confidence is below 0.60; several equally good restaurants give `ambiguous`; poor scores give `unknown` or `low_confidence`. Multi-branch restaurants need the visible area or distinguishing dishes.
- **Dish identification**: only the identified outlet's own menu is searched; unmatched dishes are listed with a reason; a veg marker never matches a non-veg/egg dish.
- **Congestion**: existing kitchen simulation (load, pending work, kitchen wait) and the existing forecast (next 30 min demand), with the existing thresholds.
- **Alternatives**: existing recommender with strict veg; only alternatives that save time, stay under the safe load and are similar enough; reasons are written for each; otherwise `no_suitable_alternative` with the reason.
- **Sessions**: independent, random 24-byte ids, expire after 15 min idle (410, cannot be modified), tombstone then 404, stop is idempotent, duplicates and replays are not reprocessed, restaurant changes are logged.
- **Security**: no image/raw-text fields accepted, personal data patterns rejected, 64 KB body cap, API key (production without key = disabled), rejected requests do not echo content, existing admin key, rate limit and CORS unchanged.

## Tests actually run
| Run | Result |
|---|---|
| Full suite: `pytest -W error::DeprecationWarning` (79 existing + 55 new) | **134 passed** in 492 s (`reports/pytest_output.txt`) |
| `scripts/smoke_test.py` (fresh server process, real HTTP, 10 new monitor checks) | **33/33 passed**, server log clean (`reports/smoke_output.txt`) |

Existing tests were not removed or weakened. Coverage of the 14 required points (all in `tests/test_monitor.py`):
1 restaurant identification (case, typos, trailing spaces, incomplete name, branch by area) · 2 dish identification (noise, other restaurants' dishes, invented dishes) · 3 unknown restaurants (incl. real brands not in the dataset) · 4 ambiguous names and low-OCR strictness · 5 congestion · 6 demand prediction fields and source labels · 7 alternatives (safe load, saving, similarity, reasons) · 8 vegetarian safety · 9 no-alternative and no-matched-dish cases · 10 identical screens, `observation_id` replay, stale frames, restaurant change · 11 isolated sessions, sessions are not orders, session cap · 12 expiry, activity extending the session, stop, unknown session · 13 invalid input (raw-content fields, bad ranges, personal data, future time, oversize 413, missing length 411, no echo of content) · 14 existing endpoints and routes unchanged, API key and production mode.

Restaurant-name check (manual battery, 39 cases): all matched expectation, e.g. "Dominos Pizza" and "A2B" matched; "Pizza" and "Wow" ambiguous; "Starbucks", "Taj Mahal", "Kentucky Fried Chicken" unknown.

## Issues found while testing and fixed
- Error responses on `/monitor` echoed the rejected input (including a refused screenshot field). Fixed: not echoed.
- Session states were upper-case, unlike the rest of the API. Now `active/stopped/expired`.
- A test used a single-branch restaurant to test branch ambiguity; corrected the test, not the code.

## Remaining limitations
See `BACKEND_KNOWN_LIMITATIONS.md` (section "Screen-monitoring companion"). Main ones: workload and demand are simulated, identification is by name only, sessions are in memory, coordinates are synthetic, and nothing has been tried against a real phone or the real Swiggy app.
