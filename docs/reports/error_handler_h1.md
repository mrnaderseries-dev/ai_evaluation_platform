# Error handler, slice H1: one code for every failed agent call

Date: 2026-12-29. No Git command, no real model call, no key read. No point is BLOCKED.

## 1. Results

- **Every error raised by the HTTP agent call now carries one code**, the HTTP status if there was one, and the number of attempts (`error.agent_failure`). The code is also logged.
- **Your suspicion was right.** When the server closes the connection, the raw Python error leaves `_post` uncaught, after one request and without a retry. It now carries a code. The error itself and the missing retry are unchanged.
- **Retries, stop reasons, statuses, stored data, hashes and decisions are unchanged.** The code is not stored.

| Failure | Code |
|---|---|
| Refused connection, DNS or certificate error | `CONNECTION_FAILED` |
| Connection closed or reset before or during the answer | `CONNECTION_LOST` |
| 401, 403, 407 | `AUTH_REJECTED` |
| 404, 410 | `ENDPOINT_NOT_FOUND` |
| 429 | `RATE_LIMITED` |
| 502, 503, 504 | `SERVICE_UNAVAILABLE` |
| Any other 5xx | `SERVER_ERROR` |
| Any other 4xx | `REQUEST_REJECTED` |
| No answer within the platform's time limit | `PLATFORM_TIMEOUT` |
| Not HTTP, not JSON, or a field of the wrong type | `INVALID_RESPONSE` |
| Everything else, also a redirect that is not followed (307) | `UNKNOWN` |

A known error status wins: a 503 whose body breaks off is `SERVICE_UNAVAILABLE`.

## 2. Old behaviour, measured before the change

| The server | Error | Stop reason | Requests |
|---|---|---|---|
| closes before the answer | `RemoteDisconnected` | `AGENT_ERROR` | 1 |
| resets before the answer | `ConnectionResetError` | `AGENT_ERROR` | 1 |
| closes inside the body, also of a 401 or 503 | `IncompleteRead` | `AGENT_ERROR` | 1 |
| closes inside the headers | `EvaluationExecutionError` (non-JSON body) | `INVALID_OUTPUT` | 1 |

The same script gave the same output after the change.

## 3. Limits

- **The worker's older log lines can contain text from the agent.** `_record_failure` logs the full error message, which holds up to 300 characters of the response body. The new log line does not. I left the old ones alone.
- A connection closed inside the headers gives `INVALID_RESPONSE`. Python reports it as an empty answer.
- Errors found after the call have no code: refused step events and `STEP_LIMIT`.

## 4. Changed files

| File | Why |
|---|---|
| `src/ai_eval_platform/evaluation/agent_failure.py`, new | The closed list and the pure function |
| `src/ai_eval_platform/evaluation/engines/http_invoker.py` | Counts attempts, attaches the code and logs it |
| `src/ai_eval_platform/evaluation/plan_executor.py` | One name added, so the code survives when the question is removed from an error |
| `tests/evaluation/test_agent_failure_codes.py`, new | 50 tests, most of them against a real local socket server |

## 5. Checks

| Check | Result | Label |
|---|---|---|
| New tests before the code | Import error: the module did not exist | Failed first, as required |
| New tests without the change in `plan_executor.py` | 1 failed, as it should | Failed first, as required |
| `tests/evaluation` | 1323 passed, 4 expected failures (`xfail`) | TESTED AND PASSED |
| `tests/worker` | 42 passed | TESTED AND PASSED |
| Packaging import check | OK | TESTED AND PASSED |
| 5 PostgreSQL tests in `tests/worker` | Skipped, no `DATABASE_URL` | NOT TESTED |
| Other test folders, `full_run` | Not run | NOT TESTED |
| Worker log lines (section 3) | Read only | INSPECTED ONLY |
