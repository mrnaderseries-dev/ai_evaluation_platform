# R10 Phase 2b slice 5: pilot tools for a rate-limited real judge

Date: 2026-12-23. Rules: `docs/reports/R10_phase2c_plan.md` section 0c.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/2b_slice5/` holds originals of the six modified files and `NEW_FILES.txt`.
- **Off limits:** `/mnt/c/Users/user/r10-pilot-key` was never opened, and no pilot item, claim or verdict was printed.
- **No model:** no real model was called and no key was requested.

## Result

| Item | Label |
|---|---|
| 1. CRLF items accepted; raw-byte input hash; carriage return inside a line refused; mixed endings refused | TESTED AND PASSED (failing first) |
| 2. Scorer refuses an unresolved transport failure and a run with items lacking a result; only unreadable replies count as judge errors | TESTED AND PASSED (failing first) |
| 3a. `--requests-per-minute`, `--max-requests`, clean stop with exit 3 and resume | TESTED AND PASSED (failing first) |
| 3b. HTTP 429: `Retry-After` (seconds or HTTP date), fixed default and maximum wait, fixed attempt count, clean stop leaving the item without a result | TESTED AND PASSED (failing first) |
| 3c. `--max-tokens-base`, `--max-tokens-per-claim`, `--max-tokens-limit`; engine defaults kept | TESTED AND PASSED (failing first) |
| 3d. `finish_reason` recorded with every item | TESTED AND PASSED (failing first) |
| 3e. Fixed User-Agent `ai-eval-platform-judge-client/1` | TESTED AND PASSED (failing first) |
| 3f. `--limit-items N`; the smoke-test rule documented | TESTED AND PASSED (failing first) |
| Groundedness judge, results and manifest hash unchanged | TESTED AND PASSED: pinned hash `a0bd1f80…65e8` checked with the real chat model; the existing groundedness tests pass |
| Focused suites (`tests/pilot`, `tests/evaluation`, and the case isolation tests) | TESTED AND PASSED |
| Ruff (F821 CI gate; F401/F821/F841 on changed files) | TESTED AND PASSED |
| Full suite without `DATABASE_URL`, after the final change | TESTED AND PASSED: `3653 passed, 106 skipped in 750.12s` (this run covers Part 2 as well) |
| `import_check` | TESTED AND PASSED: 276 of 276, `RESULT: OK` |
| `--dry-run` on `/mnt/c/Users/user/r10-pilot/items.jsonl` | **PASS** (exit 0; no output written; the pilot file's SHA-256 is unchanged) |
| Behaviour against Groq or any real host | NOT TESTED |

The full suite was run twice. The first run (`1 failed, 3652 passed`) found a Part 2 problem, described in `R10_phase3_slice1.md`. The second run, after that fix, is the result above. The known benchmark flake did not occur in either run.

## Changes

### `openai_compatible.py` (the smallest change; CRLF line endings kept)

- **User-Agent:** `USER_AGENT = "ai-eval-platform-judge-client/1"` is sent as the `User-Agent` header on every request. The client has no header setting, so "if none is set" always applies.
- **HTTP error details:** an HTTP error now carries `status_code` and `retry_after` (the raw `Retry-After` header, or `None`) on the existing `EngineTransportError`. The message and failure kind are unchanged.
- **Finish reason:** `OpenAICompatibleChatModel.last_finish_reason` is reset at the start of each `generate`, and set from the first choice's `finish_reason` when it is a string. It is set before the empty-content check, so a reply cut off with empty content still reports `length`.
- **Groundedness identity:** nothing here enters a manifest. `model_identity` reads only `model` and `provider_host`. A new test pins the groundedness manifest hash with a real `OpenAICompatibleChatModel`.

### Runner (`tool_version` `pilot_run_claim_support/2`)

**Input and flags:**
- **Line endings:** LF or CRLF, consistent per file. A mixed file is refused, and so is a carriage return inside a line. The hash is of the raw bytes.
- **Request gate:** a gate wraps the model. It paces requests at 60/R seconds, counts every attempt as one request, and raises a clean stop before the request that would exceed `--max-requests`. It passes `model` and `provider_host` through, so the manifest equals that of the bare model.
- **Token flags:** the three max-token flags go to the engine and so into the manifest. An inconsistent value is exit 2 before any call. With different values, `--resume` refuses the manifest hash.
- **`--limit-items N`:** the first N input items only. The header keeps the full item count.

**Rate limits and records:**
- **429:** the runner waits `Retry-After` (seconds or HTTP date), or 60 s if the header is missing. It allows at most 4 requests per item. It stops cleanly (exit 3) if more than 120 s is requested, or on the fourth 429. That item gets no record, and `--resume` repeats it.
- **Records:** each 429 attempt is recorded as `rate_limited` with the wait the host asked for. Every item record gets `finish_reason`. The header records the rate-limit constants.
- **Exit 3:** a new exit code for a clean, incomplete stop. Choice: exit 0 would let automation mistake an unfinished run for a finished one.

### Scorer

- **Error records:** an error record must be `invalid_output` (counted as a judge error) or a transport failure. Any other kind is refused.
- **Transport failures:** a transport failure without a later final record makes the run incomplete, and it is refused.
- **Missing results:** a header item count larger than the items with a result is also refused as incomplete.

## Existing test expectations changed

- `tests/pilot/test_pilot_score_claim_support.py::test_an_item_whose_only_record_is_a_transport_failure_counts_as_a_judge_error` was replaced by `test_refuses_a_run_with_an_unresolved_transport_failure`. Requirement 2 reverses that rule. No other existing assertion changed.
- The runner's `TOOL_VERSION` changed from `/1` to `/2`. No existing test hardcoded it.

## Tests

**New and changed tests:**
- `tests/evaluation/test_openai_compatible_rate_limits.py` (11, new) uses a small loopback HTTP server inside the test file. The shared `stub_inference_server.py` was not changed. Coverage: 429 status and `Retry-After`; no `Retry-After`; no status on a socket failure; four `finish_reason` cases; reset after a failure; kept with empty content; User-Agent; the groundedness hash pin.
- `tests/pilot/test_pilot_run_claim_support.py`: 25 tests became 50. Coverage:
  - CRLF, a carriage return inside a line, mixed endings;
  - pacing, max-requests stop and resume, every attempt counting;
  - 429: seconds, default wait, HTTP date, more than the maximum wait, repeated 429;
  - `Retry-After` parsing;
  - token flags in the engine and the manifest, resume refusal, defaults, six invalid limits;
  - `finish_reason` `length`;
  - `--limit-items`.
- `tests/pilot/test_pilot_score_claim_support.py`: 52 tests became 60. Coverage: two transport kinds refused; a stopped run refused; four non-unreadable error kinds refused; only unreadable replies counted as errors; CRLF judge output.

**Failing first:**
- Transport tests: `9 failed, 2 passed`.
- Runner: `24 failed, 26 passed`.
- Scorer: `7 failed`. One of the new tests, CRLF judge output, passed already, because the scorer shares the runner's line reader.

**After implementation:** `233 passed` (transport and judge suites), and `110 passed` (pilot).

**Planted bugs, each caught and each file restored byte-identical:**
- scorer unresolved check disabled (2 failed);
- no pacing (1);
- no maximum-wait stop (1);
- CRLF not stripped (3).

## Fail-closed choices

- Mixed line endings are refused.
- A `Retry-After` longer than 120 s stops the run instead of waiting less than the host asked.
- An unparseable `Retry-After` uses the fixed 60 s default.
- Socket failures and other HTTP statuses keep the slice-4 rule: 3 attempts, then an error record, which the scorer now refuses until it is resumed.
- `--max-requests` and `--requests-per-minute` count retries as requests.
- `--limit-items` writes nothing to show the run is partial; the scorer's completeness rule refuses it.

## Not done

- No call to Groq or any real host.
- The scorer has not been run on pilot labels.
- The five-column annotation CSVs in the pilot folder are still refused by the scorer, as reported in slice 4.

Work stopped here, as instructed.
