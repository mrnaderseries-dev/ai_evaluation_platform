# R10 Phase 2b slice 6: claim support judge version 3 (reason before verdict)

Date: 2026-12-23. Rules: `docs/reports/R10_phase2c_plan.md` section 0c.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/2b_slice6/` holds originals of the six modified files and `NEW_FILES.txt`.
- **Off limits:** `/mnt/c/Users/user/r10-pilot-key` was never opened. No pilot item was read or printed; `compare_smoke` hashes the pilot items file at runtime, which only its tests do.
- **No model:** no real model was called.

## Result

| Item | Label |
|---|---|
| 1. Reply entry `{reason, quote, verdict}`; prompt asks for that order, verdict last | TESTED AND PASSED (failing first) |
| 2. General rules in the prompt (calculation, date or limit comparison in the reason first; specific case under a general rule is supported; two-way wording or an open case is AMBIGUOUS); no copied examples | TESTED AND PASSED (failing first) |
| 3. Strict parsing: exactly three fields, non-blank text reason, over 600 characters an error; order not enforced, `verdict_last` recorded per claim and per item | TESTED AND PASSED (failing first) |
| 4. Reason stored in `ClaimJudgment` and the runner output; never changes a verdict | TESTED AND PASSED (failing first) |
| 5. Defaults 256 tokens per claim, limit 8192 (fits 30 claims: 32 + 256 × 30 = 7712); constructor accepts them | TESTED AND PASSED |
| 6. `claim_support/3`, `claim_support_verdicts/2`, new prompt hash; groundedness unchanged | TESTED AND PASSED: the three groundedness files have byte-identical SHA-256 to the pins, and the groundedness pin tests pass |
| 7. `tools/pilot/compare_smoke.py`; refuses an output whose input hash equals the pilot items hash; docs state smoke results may be used for tuning and never count as validation | TESTED AND PASSED (failing first) |
| Focused suites (`tests/evaluation/test_claim_support_judge.py`, `tests/pilot`) | TESTED AND PASSED: 149 + 51 + 60 + 13 |
| Ruff (F821 CI gate; F401/F821/F841 on changed files) | TESTED AND PASSED |
| Full suite without `DATABASE_URL`, after the final change | TESTED AND PASSED: `3685 passed, 106 skipped in 676.19s` |
| `import_check` | TESTED AND PASSED: 276 of 276, `RESULT: OK` |
| Whether version 3 judges better than version 2 on a real model | NOT TESTED; it needs a new smoke run on invented items |

## Changes

**Engine (`claim_support_judge.py`):**
- **Versions:** `IMPLEMENTATION_VERSION = "claim_support/3"`, `OUTPUT_SCHEMA_VERSION = "claim_support_verdicts/2"`. Prompt hash changed from `ab133f6d…2e52` (version 2), and a test pins that it differs.
- **Constants:** `MAX_TOKENS_PER_CLAIM = 256`, `MAX_TOKENS_LIMIT = 8192`, `MAX_REASON_CHARS = 600`; `max_reason_chars` is in the manifest decoding.
- **Prompt:** the four verdict definitions are unchanged. A "How to decide" block adds "reason first and give the verdict last" and the three general rules quoted in the docs. It states the 600-character reason limit and gives the reply shape with fields in the order reason, quote, verdict, "verdict last". It contains no number except 600 and no example.
- **Parser:**
  - entry fields are exactly `{reason, quote, verdict}`;
  - the reason must be a `str` that is not blank, and a reason longer than 600 characters is an error, never cut;
  - `verdict_last` is the parsed key order; the duplicate-key hook preserves order;
  - quote and verdict rules are unchanged.
- **Results:** `ClaimJudgment` gains `reason` and `verdict_last` as its last two fields. `ClaimSupportResult.verdict_last` is true only if the verdict came last for every claim.

**Runner:** `tool_version` is now `pilot_run_claim_support/3`. Every judgment in the output carries `reason` and `verdict_last`, and the item record carries `verdict_last`.

**`compare_smoke` (new):**
- **Inputs:** a runner output and a CSV with exactly `item_id, claim_id, expected_label, reason`. `expected_label` uses the judge verdict vocabulary, and the reason must not be blank.
- **Output:** a confusion table (rows are expected labels; columns are the four verdicts plus `UNREADABLE`), a count line, and `item_id/claim_id: expected X, judge Y` for each differing claim. A notice says smoke results may be used for tuning and never count as validation.
- **Refusals:**
  - pilot input: the output's `input_sha256` equals the SHA-256 of `--pilot-items`, by default `/mnt/c/Users/user/r10-pilot/items.jsonl`. The pilot file cannot be read: refused, because the check cannot be made;
  - missing or extra claims; an unresolved transport failure; two final records;
  - a bad header, a duplicate row, an unknown label or an empty reason.

## Existing test expectations changed (all required by the version 3 contract)

- `tests/evaluation/test_claim_support_judge.py`:
  - **Reply fixtures:** the `reply_for` helper and 19 literal reply entries gained a `reason` field. The malformed-entry list gained `{"verdict": "SUPPORTED", "quote": "Paris"}` (missing reason) next to the existing missing-verdict case, so each case still tests the defect it names.
  - **Versions:** `"claim_support/2"` became `"claim_support/3"`, `"claim_support_verdicts/1"` became `"claim_support_verdicts/2"`, and the decoding dictionary gained `max_reason_chars`.
  - **Setting test value:** the case `{"max_tokens_limit": 8192}` became `16384`, because 8192 is now the default and would show no change. This is the same kind of fix as slice 3.
- `tests/pilot/test_pilot_run_claim_support.py`:
  - **Reply helper:** `supported_reply` gained a `reason` field.
  - **Defaults:** the engine-defaults assertion changed from 128 / 4096 to 256 / 8192.

## Tests

- `tests/evaluation/test_claim_support_judge.py`: 9 new test functions (149 tests collected in the file):
  - the reason is stored, and never changes a verdict;
  - eight missing, empty, blank, non-text, too-long or extra-field cases;
  - exactly 600 characters accepted uncut;
  - the order is not enforced but recorded (per claim and per item);
  - prompt field order, the general rules and the reason limit;
  - no concrete example (digits, fixture texts);
  - the defaults fit 30 claims and the constructor accepts them;
  - a new prompt hash.
- `tests/pilot/test_pilot_run_claim_support.py`: 1 new test, for reason and `verdict_last` in the output, item level and per claim.
- `tests/pilot/test_pilot_compare_smoke.py` (13, new):
  - the table and the differing ids; the UNREADABLE column; a BOM;
  - pilot-hash refusal, without printing ids; a missing pilot file;
  - the default path;
  - four expected-file refusals; header, duplicate and empty-reason refusals;
  - incomplete output; an unresolved transport failure.

**Failing first:** `41 failed, 219 passed` for the judge and pilot suites; 1 collection error for `compare_smoke`. After the implementation: `260 passed` and `13 passed`.

**Planted bugs, each caught and each file restored byte-identical:**
- `verdict_last` always true (2 failed);
- no length check (1);
- blank reason accepted (2);
- pilot-hash check removed (2).

**Corrected during the slice:**
- **Wrong baseline:** my first version of the new prompt-hash test compared against the groundedness prompt hash. It now pins the version 2 claim-support hash, read from the live module before the engine was changed.
- **Shell mistake:** in that step, a failed command left an empty value that was substituted into the test line. The line was repaired, and checked, before any implementation.

## Fail-closed choices

- `expected_label` must be a judge verdict, not a human label.
- `compare_smoke` refuses when the pilot items file cannot be read.
- Every claim of an item with an unreadable reply counts as `UNREADABLE`.
- Partial runs are refused, not compared.
- The item-level `verdict_last` is true only if it holds for every claim.

## Not done

- No smoke run with version 3 on a real model.
- No change to the scorer, the groundedness judge, `validation/`, policy or release.

## Part 3: full-length context for long source documents

Added on request after the slice above was green.
- **Why:** the ContractNLI evaluation files have source documents of up to about 24000 characters. With the engine default `max_context_chars` of 6000, most items would be judged with `TRUNCATED_UNKNOWN` context.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/2b_slice6_part3/` holds the nine files as they were before Part 3, plus `NEW_FILES.txt`. There are no new files.
- **Off limits:** `items_eval.jsonl` and `labels_eval.jsonl` in `/mnt/c/Users/user/r10-external/` were not opened or printed. Only the directory listing (names and sizes) was read, to confirm the files exist. At runtime `compare_smoke` hashes `items_eval.jsonl`, and only its tests run it, on stand-in files.

| Item | Label |
|---|---|
| 1. `--max-context-chars` and `--max-context-items` on the runner, passed to the engine like the max-token flags; they appear in the manifest `preprocessing`, and `--resume` refuses a different value | TESTED AND PASSED (failing first) |
| 2. `--require-full-context`: refuses before any model call (no output file written), names only the item ids, works with `--dry-run` (`dry-run: FAIL`) | TESTED AND PASSED (failing first) |
| 2a. The check uses the engine's own truncation rule | TESTED AND PASSED (see below) |
| 3. `compare_smoke` also refuses an output whose `input_sha256` equals the SHA-256 of `/mnt/c/Users/user/r10-external/items_eval.jsonl` (`--eval-items`); an unreadable file is refused; a run on a tuning file is compared | TESTED AND PASSED (failing first) |
| Focused suites (judge 157, runner 57, compare 17, scorer 60) | TESTED AND PASSED: 291 |
| Ruff (CI gate and changed files), LF endings, no comments | TESTED AND PASSED |
| Groundedness files unchanged (SHA-256) | TESTED AND PASSED |
| Full suite without `DATABASE_URL`, after the final change | TESTED AND PASSED: `3703 passed, 106 skipped in 643.29s` |
| `import_check` | TESTED AND PASSED: 276 of 276, `RESULT: OK` |
| A real run on the ContractNLI files: does the model's context window fit a 24000-character prompt, and what does it cost in tokens? | NOT TESTED |

**How the check uses the engine's rule:**
- **Shared method:** `ClaimSupportJudge.judge` and the new public `truncation_for(answer=..., context=...)` use one private method, `_prepared`. It holds the context selection, the answer cut, `derive_context_state` and the `TruncationReport`, so there is one rule and no copy.
- **The runner's check:** `validate_items` already runs every item through the engine with a model that refuses to be called. With `--require-full-context` it then calls `truncation_for` on a judge built from the run's own settings.
- **Tests:**
  - `truncation_for` returns exactly what `judge` reports, for four settings;
  - it refuses what `judge` refuses;
  - a runner test replaces `truncation_for` and shows that the runner follows it.

**Changes:**
- **Engine:** `judge` is refactored onto `_prepared`, and `truncation_for` is new. Prompt, versions, manifest and hashes are unchanged, because truncation behaviour is unchanged.
- **Runner:** the two context flags and `--require-full-context`. The settings error message now names the context flags too. `tool_version` stays `pilot_run_claim_support/3`, because the output format did not change.
- **`compare_smoke`:** `DEFAULT_EVAL_ITEMS` and `--eval-items`. The existing tests now go through a helper that passes a stand-in `--eval-items` file. This is needed because the default path is the real evaluation file, and tests must not hash it.
- **Docs:** `pilot_tools.md` covers the new flags, the long-document note and the evaluation-set refusal. `claim_support_judge.md` covers `truncation_for`.

**Tests:**
- **Failing first:** `30 failed, 261 passed`. After the implementation: `291 passed`.
- **Added:**
  - judge: 8;
  - runner: 6 (context flags in the manifest and on resume, two invalid values, refusal naming ids, pass with no truncation and dry-run FAIL, the engine's own rule);
  - compare: 4 (evaluation-set refusal, unreadable file, default path, tuning file compared).
- **No changed expectations:** no existing expected value changed.

**Planted bugs, each caught and each file restored byte-identical:**
- truncation check disabled (3 failed);
- the flag not passed (3);
- the context flags not forwarded (5);
- the evaluation-set check removed (2);
- `truncation_for` using a different context than `judge` (4).

**Fail-closed choices:**
- With `--require-full-context`, a cut answer also counts as truncation.
- The refusal message lists all truncated ids, never item content.
- `compare_smoke` refuses if the evaluation-set file cannot be read.

Work stopped here, as instructed.
