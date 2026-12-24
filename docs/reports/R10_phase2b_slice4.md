# R10 Phase 2b slice 4: claim support judge fixes and pilot tools

Date: 2026-12-23. Rules: `docs/reports/R10_phase2c_plan.md` section 0c.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/2b_slice4/` holds originals of the three modified files and `NEW_FILES.txt`.
- **Off limits:** `docs/reports/R10_phase3_plan.md` was not touched, and `/mnt/c/Users/user/r10-pilot-key` was never opened.
- **No pilot content:** no item, claim, label or verdict was printed. Pilot files were inspected only for field names, types, header columns and row counts.
- **Unchanged:** no evaluator, metric, plan executor, policy, release path, migration or groundedness file changed.

## Result

| Item | Label |
|---|---|
| Part 1.1: UTF-8 payload; escaping of `<`, `>`, `&`, U+2028 and U+2029; unpaired surrogate refused before the call | TESTED AND PASSED (failing first) |
| Part 1.2: `RecursionError` and a `ValueError` without `msg`/`pos` become `ClaimSupportJudgeError` | TESTED AND PASSED (failing first) |
| Manifest identity changes (`claim_support/2`, new normalization name) | TESTED AND PASSED |
| Part 2A: runner `tools/pilot/run_claim_support.py` | TESTED AND PASSED (25 tests). Code was written before its tests; see below. |
| Part 2B: scorer `tools/pilot/score_claim_support.py` | TESTED AND PASSED (52 tests, failing first) |
| Focused suites: `tests/pilot`, `tests/evaluation`, `tests/cases/test_case_classification_isolation.py` | TESTED AND PASSED: `639 passed` |
| Ruff F821 CI gate; F401/F821/F841 on changed and new files | TESTED AND PASSED: `All checks passed!` |
| Full suite without `DATABASE_URL` (one run, after the final change) | **TESTED AND FAILED:** `1 failed, 3310 passed, 106 skipped in 1050.09s` |
| `python -m tools.packaging.import_check` | TESTED AND PASSED: 273 of 273 modules, `RESULT: OK` |
| Runner `--dry-run` on `/mnt/c/Users/user/r10-pilot/items.jsonl` | **FAIL** (see below) |
| Real-model behaviour, judge accuracy | NOT TESTED. No real model was called. |

### Full suite failure

The single failure is `tests/observability/test_benchmarks.py::test_http_middleware_overhead_is_reported_and_bounded`: `assert 1038652.0003279054 < 1000000`, which is HTTP middleware overhead of 1.04 ms against a 1 ms bound.
- **Cause:** a timing benchmark. `pyproject.toml` describes the `benchmark` marker as "the thresholds are generous and not a CI gate". This slice changed no observability, API or middleware code.
- **Flakiness:** run on its own three times, the file gave `4 passed`, `1 failed, 3 passed` and `4 passed`.
- **What was not done:** the threshold was not changed, and the full suite was not run a second time, because the task asked for one full run.
- **Coverage:** all 3310 other tests passed. That is 3222 before this slice, plus 12 judge tests and 77 pilot tests, minus one benchmark failure counted separately.

### Dry-run on the pilot items: FAIL

`--dry-run` exited with code 2. The runner's only refusal: `the input file line N ends with a carriage return`. The pilot `items.jsonl` uses CRLF line endings, and the runner refuses carriage returns. That is a fail-closed choice made in this slice, not a requirement from the task.
- **Diagnostic only, not the requested check:** a temporary LF-converted copy in the scratchpad, outside the repository, gave `dry-run: PASS`, so every item is otherwise valid.
- **Cleanup:** the copy was deleted, no output file was written, and the pilot file's SHA-256 was unchanged.
- **Owner decision:** either convert the pilot file to LF, or let the runner accept CRLF. If CRLF is accepted, the input hash remains a hash of the raw bytes.

### Known input difference for the scorer

`annotation_A.csv` and `annotation_B.csv` in the pilot folder have five columns: `item_id, claim_id, claim_text, label, note`. The task specifies seven for the labelling page, adding `late_note` and `saved_at`. The scorer requires the seven-column header, so it refuses those two files as they are. The scorer was not run on pilot data.

## Part 1: engine changes

- **Encoding:** `_encoded` now uses `ensure_ascii=False`, so Arabic and other non-ASCII text reaches the model as real characters. A table of escapes replaces `<`, `>`, `&`, U+2028 and U+2029 with `\uXXXX`.
- **Surrogates:** a surrogate code point in the question, answer, claim id, claim text or a context item is a `MISSING_INPUT` error raised before the model call.
- **Parsing:** `_parse` catches `json.JSONDecodeError` (message with position), `RecursionError` ("nested too deeply") and any other `ValueError`, such as the integer digit limit. All three become `ClaimSupportJudgeError` with `INVALID_OUTPUT`.
- **Identity:** `IMPLEMENTATION_VERSION` is now `claim_support/2`. The normalization `json_payload_escape_angle_brackets_and_ampersand` is replaced by `json_payload_utf8_escape_angle_brackets_ampersand_line_separators`. The prompt template is unchanged, so `PROMPT_TEMPLATE_HASH` is unchanged; the manifest hash changes.
- **Changed expected value:** one assertion in `tests/evaluation/test_claim_support_judge.py` hardcoded `"claim_support/1"`. It now expects `"claim_support/2"`, because the task required the version bump. No other existing assertion was changed.
- **New tests (12):**
  - Arabic text reaches the model as real characters;
  - U+2028 and U+2029 are escaped and decode back (this test passed before the change; it guards the requirement);
  - angle brackets and `&` stay escaped alongside real characters;
  - unpaired surrogates in five positions;
  - deep nesting, plain and inside a fence;
  - a long integer;
  - the normalization identity.
- **Failing first:** `12 failed, 119 passed`. After the change: `131 passed`.

## Part 2: pilot tools

The full description is in `docs/evaluation/pilot_tools.md`.

### Choices beyond the task text (fail closed)

**Runner input:**
- JSONL must be UTF-8 with no byte order mark and a final newline.
- Blank lines, carriage returns, duplicate keys, extra fields and duplicate `item_id` are refused.
- Every item is validated against the judge's input checks before the model is built. A real run refuses to start if any item fails.

**Runner retries and output:**
- Retry: 3 attempts in all, with a fixed 10 s pause, only for `EngineTransportError` with `provider_error` or `timeout`.
- Any other model exception stops the run with exit 1. Records already written are kept, and the exception's message is not printed.
- Messages from the model wrapper are not stored, because they can contain the endpoint URL; only the error type and failure kind are stored.
- Each item record stores the SHA-256 of every claim text, which is how the scorer detects changed claim text without a sixth input.
- Records are written ASCII-escaped, so a reply with a lone surrogate cannot break the file.

**Runner resume and dry-run:**
- `--resume` also refuses a different `tool_version`, an incomplete last line, unknown items, changed claims and a record after a final one.
- `--dry-run` passes without a configured model and says so: a dry-run never needs credentials. A real run refuses without one.

**Scorer:**
- The output must be outside the project and must not exist. The terminal shows only aggregate tables.
- Labels must match exactly (case and padding count).
- The risk map is a JSON object.
- A level with an empty denominator is `NOT DECIDED`, with no interval.
- Only the final row's `note` satisfies the note rule; `late_note` does not.
- A later judge record replaces an earlier transport failure for the same item. A second final record is refused.

### Fixed rules, as specified

- **Answer rules:** an answer is good when all final labels are supported. It is bad when any label is contradicted or not_mentioned; bad takes precedence over unclear. Any other answer is unclear and is left out of the rates, but counted separately.
- **Acceptance and outcome:** the judge accepts an answer only when every verdict is `SUPPORTED`. The outcome is `FAILS` when the Wilson 95% lower bound is above the limit, otherwise `NOT DECIDED`. No result means validated.
- **Judge errors:** in the main table they count as not accepted, with the error count per level shown on every row. A second table excludes those answers.
- **Kappa:** computed with exact fractions. It is `undefined: expected agreement is 1` without division.

### Tests

**Runner (25):**
- header and record contents;
- terminal content;
- output inside the project, existing output, and resume without an output;
- retry of transport failures and timeout with recorded attempts and pauses;
- exhausted retries;
- three kinds of unreadable reply, never retried;
- resume skipping finished items and re-running transport failures;
- resume refusing a different input hash, a different manifest hash and an incomplete last record;
- an unexpected exception stopping the run and resuming afterwards;
- dry-run with a model, without a model and on five invalid inputs;
- a missing final newline and a BOM;
- the API key never printed or stored, using the real `chat_model_from_environment` with `generate` patched.

The runner code was written before these tests, so they passed on their first run. To show they can fail, three bugs were planted one at a time in the live file and each was caught: unreadable replies repeated on resume (1 failed), the manifest check disabled (1 failed), no retry (2 failed). The file was restored byte-identical from a copy (`cmp` clean).

**Scorer (52):**
- Hand-calculated Wilson bounds: 2/10 (0.0567, 0.5098), 3/4 (0.3006, 0.9544), 3/5 (0.2307, 0.8824), 1/9 (0.0199, 0.4350) and 0/5 (0, 0.4345).
- FAILS versus NOT DECIDED at the limit, and an empty denominator.
- Kappa 49/69 = 0.7101 (observed 0.8, expected 0.31), kappa undefined at expected agreement 1, and kappa −1.
- The answer rule (7 cases), the mapping and the limits.
- The main and error-free tables on an invented two-level scenario, and agreement per level.
- Judge-versus-final per claim, BOM accepted, and the note rule.
- One test per refusal:
  - missing item, extra item in the judge output, missing item in the risk map;
  - missing claim, extra claim, judge claims differing;
  - empty label in each of A, B and final, and four unknown labels;
  - claim text changed between files, and changed since the judge run;
  - duplicate row and three wrong headers;
  - unknown risk level, three judge verdicts outside the vocabulary, a missing judge header, two final records;
  - output inside the project, and an existing output.
- Transport-failure supersession and transport-only items, and errors naming rows rather than content.

Failing first: `ImportError` (1 collection error). The first implementation run gave `9 failed, 68 passed`. Two causes:
- **Test bug:** six test helpers wrote judge JSONL with Windows newlines. The fix added `newline="\n"` to those helpers; no assertion changed.
- **Scorer wording:** the stdout header contained the word "validated", and the claim-difference message did not contain "claims differ". The scorer text was fixed.

After that, `77 passed` for both pilot files. Five bugs were planted in the scorer and each was caught: the upper bound used instead of the lower (2 failed), the bad-answer rule disabled (7), errors counted as accepted (1), the kappa guard disabled (4), the note rule disabled (1). The file was restored byte-identical.

Fixtures are invented: `tests/pilot/fixtures/items.jsonl` (three items, one in Arabic), with scorer data generated inside the test. No pilot data was copied into the repository.

## Not done

- No real model call.
- The scorer has not been run on pilot labels.
- Accepting CRLF and the five-column CSV layout are left for the owner to decide.

Work stopped here, as instructed.
