# Backend Testing Report

Only checks that were actually executed are listed. Environment: Python 3.12.3, fastapi 0.168.1, pandas 3.0.6, numpy 2.5.4,
scikit-learn 1.9.1 (all pinned in `requirements.txt`). Raw pytest output: `reports/pytest_output.txt`.

## 1. Commands run and results

| Command | Result |
|---|---|
| `python -m pytest tests -W default -q` | **79 passed**, 1 warning, 133.7 s |
| `python scripts/smoke_test.py` (starts `uvicorn` in a fresh process, calls every endpoint and the accept / reject / duplicate workflow, scans the server log) | **23 / 23 checks passed**; log contains no warning, error or traceback |
| `python scripts/run_evaluation.py --no-sensitivity` then `--sensitivity-only` | completed; **all built-in consistency checks passed** (see section 4) |
| `python -W error scripts/build_all.py` (rebuild tables, history and model with warnings treated as errors) | completed without warnings |
| `python -W error -c "from app.forecast import load_model; load_model()"` (fresh process, also inside the test suite) | model loads cleanly |

The single pytest warning is a deprecation in the third-party test client (`starlette.testclient` using `httpx`); it is not raised by this code and was not suppressed.

## 2. Existing tests

The 7 original tests all pass. **One assertion was changed**, in `test_overload_gives_safe_options_and_feedback`: it sent a
second `/feedback` call to a request that had already been completed and expected 422. That only passed because the old code
allowed a request to be decided repeatedly (bug 2). The call now correctly returns 409 and the test asserts that; the original
intent (an invalid `option_outlet_id` returns 422) is still tested, on a fresh pending request. No test was deleted or weakened.

## 3. New tests (72) mapped to the requirements

| Requirement | Tests |
|---|---|
| 1. Kitchen occupancy | `test_station_busy_until_food_ready`, `test_pending_counts_orders_in_preparation`, `test_saturated_throughput_matches_nominal_capacity` |
| 2. Consecutive-order ETA | `test_consecutive_order_eta_is_monotonic_and_consistent` (preview equals what is placed; rider wait and food wait are consistent and only one can be non-zero; ETA never decreases), `test_preview_does_not_change_state` |
| 3. Duplicate feedback | `test_duplicate_feedback_is_rejected_and_counted_once`, `test_lifecycle_states`, `test_rejection_counts_once_and_places_original_order`, `test_expired_and_stale_recommendations`, `test_alternative_that_became_unsafe_is_refused` |
| 4. Duplicate order prevention | `test_idempotent_order_placement`, order-count assertions in the feedback tests |
| 5. Invalid recommendation ids | `test_unknown_and_malformed_request_ids`, `test_invalid_options_do_not_consume_the_request`, `test_accepting_when_nothing_was_offered_is_invalid` |
| 6. Invalid outlet / dish combinations | `test_invalid_outlet_dish_combinations` (10 cases) |
| 7. Synthetic vs real coordinates | `test_default_coordinates_are_synthetic_and_flagged`, `test_real_coordinates_used_only_when_complete`, `test_real_mode_exposes_distances`, `test_invalid_coordinates_rejected` (6 cases), `test_duplicate_or_missing_columns_rejected` |
| 8. Model loading | `test_model_loads_in_fresh_process_without_warnings`, `test_missing_model_gives_clear_error`, `test_corrupted_model_gives_clear_error`, `test_version_mismatch_is_reported_not_suppressed`, `test_engine_survives_missing_model_and_says_so`, `test_model_is_rebuilt_when_unusable` |
| 9. Forecast features | `test_training_table_shape_order_and_no_missing_values`, `test_features_never_use_the_future`, `test_lags_do_not_cross_days`, `test_serving_features_equal_training_features`, `test_time_based_split_and_baselines_reported` |
| 10. FIFO vs priority | `test_every_policy_serves_every_order_once`, `test_fifo_never_overtakes_and_metrics_are_sane`, `test_policies_are_compared_on_identical_orders`, `test_starvation_guard_bounds_waiting`, `test_priority_formula_ablation_is_reproducible`, `test_queue_endpoint_sorted_and_contains_fifo_rank` |
| 11. Evaluation consistency | `test_evaluation_accounting_is_consistent` (runs the real evaluation code on a 1.5 h scenario; includes the old bug check "accepted > 0 but saved minutes = 0"), `test_baseline_run_is_deterministic_and_state_is_reset`, `test_estimated_saving_is_recorded_on_acceptance` |
| 12. API validation and errors | `test_demo_start_validation` (8 cases), `test_demo_advance_validation` (4), `test_query_validation` (7), `test_error_responses_hide_internals`, `test_rate_limit`, `test_admin_protection`, `test_dev_mode_keeps_demo_open_without_a_key`, `test_cors_restricted_in_production_open_in_dev` (separate processes), `test_response_models_keep_the_existing_contract`, `test_all_original_routes_still_exist` |

No core logic is mocked. The only monkeypatching is of configuration values (rate limit, environment, file paths) and, in one test, a
function forced to raise in order to check that a 500 hides internals.

## 4. Evaluation script self-checks

`scripts/run_evaluation.py` stops with an `AssertionError` unless all of these hold for each scenario: baseline and system runs contain
the same orders in the same order; neither run modifies the input orders; no duplicate order ids; every request completes exactly once;
accepted + rejected = suggested; accepted = number of switched orders; estimated saved minutes = sum of the accepted switches (and is zero only
if nothing was accepted); every summary metric equals an independent pandas re-computation. State is reset between scenarios
(tested).

## 5. Problems found while testing

* Three of the new tests failed on their first run. All three were mistakes in the tests, not in the code, and were corrected: a chained comparison that used `pytest.approx`; a FIFO-rank assertion that ignored that the endpoint returns only 25 orders; a starvation scenario in which the "old" order started immediately and so never waited.
* The one real behaviour difference found by the old tests is the one described in section 2.

## 6. Not tested

Multi-process / multi-worker behaviour; load or latency under concurrent users; HTTPS and reverse-proxy deployment; the actual frontend
(not available to me, so compatibility is checked structurally: all original routes, methods and response fields are asserted); other operating
systems or Python versions; any real restaurant, order or coordinate data.

## 7. Reproduce

```
pip install -r requirements.txt
python scripts/build_all.py
python -m pytest tests -W default -q
python scripts/smoke_test.py
python scripts/run_evaluation.py
```


## Screen-monitoring update
Full suite 134 passed (79 earlier + 55 monitoring), smoke test 33/33. Details in BACKEND_MONITORING_REPORT.md.

## Live weather update
Full suite 154 passed (134 earlier + 20 weather, run with DeprecationWarning as error), smoke test 38/38 on a fresh server process. The real Open-Meteo endpoint was not reachable from the build workspace; it is covered by mocked tests and `scripts/check_weather_live.py`.
