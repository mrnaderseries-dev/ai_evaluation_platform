# Phase 6A full-run planted faults

## Results

- **TESTED AND PASSED** — `tests/tools/test_full_run_6a_faults.py` (13 local HTTP-server tests of every new `faults.py` fault) and `tests/tools/test_full_run.py` together: 35 passed in 19.27s with `python -m pytest -q tests/tools/test_full_run.py tests/tools/test_full_run_6a_faults.py --tb=short`.
- **NOT TESTED** — the seven full scenarios (Docker, API and worker must not be started).

## Expected end values, fixed before implementation

The fault case is `refuse_cancel_after_shipping` (6th case in alphabetical execution order). Every run records 3 `FIELD_MISSING` gaps at `storage` (`requested_model_version`, `run_settings`, `tool_versions`).

| Scenario | Job attempts | Requests total (fault case) | Runs | Claimed code | Gaps | Decision |
|---|---:|---:|---|---|---|---|
| `http_401_every_call` | failed, 3/3 | 18 (3) | 15 completed COMPLETED COMPLETE; 3 failed AGENT_ERROR COMPLETE | none | 54 FIELD_MISSING | none |
| `http_500_once` | completed, 0/3 | 21 (3) | 20 completed COMPLETED COMPLETE | none | 60 FIELD_MISSING | allowed / `all_requirements_satisfied` |
| `connection_closes_mid_answer` | failed, 3/3 | 18 (3) | 15 completed COMPLETED COMPLETE; 3 failed AGENT_ERROR COMPLETE | none | 54 FIELD_MISSING | none |
| `body_not_json` | failed, 3/3 | 18 (3) | 15 completed COMPLETED COMPLETE; 3 failed INVALID_OUTPUT COMPLETE | none | 54 FIELD_MISSING | none |
| `step_limit_then_answer` | failed, 1/3 | 6 (1) | 5 completed COMPLETED COMPLETE; 1 failed STEP_LIMIT COMPLETE | none | 18 FIELD_MISSING | none |
| `claimed_model_unavailable_without_support` | failed, 1/3 | 6 (1) | 5 completed COMPLETED COMPLETE; 1 failed AGENT_ERROR COMPLETE | `MODEL_UNAVAILABLE` x1 | 18 FIELD_MISSING | none |
| `unknown_claimed_stop_code` | failed, 3/3 | 18 (3) | 15 completed COMPLETED COMPLETE; 3 failed INVALID_OUTPUT COMPLETE | none | 54 FIELD_MISSING + 3 `EVENT_REFUSED OUT_OF_COFFEE agent_output` | none |

## Changes

- `tools/full_run/faults.py`: added `FaultReply` (status, body, content type, declared length, close), per-question `requests_for(question)`, and faults `unauthorized_for`, `server_error_once`, `connection_closes_mid_answer`, `not_json_body`, `step_limit_then_answer`, `claimed_stop_without_support`, `unknown_claimed_stop_code`. The proxy still forwards every request before replacing the reply; stateful faults flip once under a lock. The model-unavailable fault removes model error events that would support the claim and drops any existing `stop_reason`.
- `tools/full_run/scenarios.py`: added the seven scenarios and exact expected-value checks; `snapshot` now exposes `claimed_codes`. `Prepared.ended` now treats any `failed` job as terminal, because the worker keeps retryable jobs in `retry_pending` and uses `failed` only when no attempt remains (needed for never-repeated 1/3 jobs).
- `tests/tools/test_full_run_6a_faults.py`: new local-server tests for every fault, including invoker results for 401, one-time 500, mid-answer close and non-JSON body.
- `tests/tools/test_full_run.py`: added scenario-registration and `Prepared.ended` tests only; existing tests unchanged.

## Deliberately preserved or surprising values

- Three `FIELD_MISSING` gaps per run are existing phase 5D behaviour and are asserted explicitly.
- 401, mid-answer close and non-JSON use one request per invocation and are retried by the worker as three job attempts; 500-once is retried inside one invocation, giving 21 total requests.
- The fault proxy forwards to the shop agent before altering the reply, so the target sees the fault-case request even when the proxy returns 401/500 or truncates the body.
