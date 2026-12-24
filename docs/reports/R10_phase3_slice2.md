# R10 Phase 3 slice 2: item set and label set (with Part 1 compare_smoke, Part 3 external sets, decision F4)

Date: 2026-12-23. Rules: `docs/reports/R10_phase2c_plan.md` section 0c.
- **Snapshot:** `/mnt/c/Users/user/R10_2c_snapshots/3_slice2/` holds the originals and `NEW_FILES.txt`.
- **Off limits:** `r10-pilot-key`, `items_eval.jsonl`, `labels_eval.jsonl` and every `cqa_*eval*` file were not opened.
- **No real data:** no data file was read; the tests use small invented fixtures only.
- **No model, no database:** no real model or database was used.
- **Precondition:** slice 7 (judge version 4) was accepted, and its report was already written.

## Result

| Item | Label |
|---|---|
| Decision F4: the "literal alternative" text is removed from plan section 14 and marked decided (`VALIDATED` needs at least one `REAL_AGENT_OUTPUT` bad answer) | DONE; inspected with `grep`: no "literal E8" text remains; the plan has 964 lines |
| Part 1: `compare_smoke` accepts the human vocabulary, mapped explicitly; refuses a mixed file | TESTED AND PASSED (failing first: 6 failed) |
| Slice 2: item set, canonical hash (section 3.1), one source document per set, answer origin (3 values), blind view | TESTED AND PASSED (failing first: collection error) |
| Slice 2: risk assignment with its own hash (F2) | TESTED AND PASSED |
| Slice 2: claim labels from at least 2 annotators, resolutions, percentage agreement, Cohen's kappa with nullable status (F1), roll-up | TESTED AND PASSED |
| Slice 2: section 7 refusals for `items.json` and `labels.json` | TESTED AND PASSED |
| Part 3: external labelled sets give PILOT or INCONCLUSIVE evidence and the measured rates, never VALIDATED | TESTED AND PASSED (failing first: collection error) |
| Focused tests (`tests/validation`, `tests/pilot`, case isolation, claim support judge) | TESTED AND PASSED: `793 passed` |
| Ruff (CI gate F821; F401/F821/F841 on changed files), LF endings, no comments | TESTED AND PASSED |
| Full suite without `DATABASE_URL`, after the final change | TESTED AND PASSED: `3898 passed, 106 skipped in 583.83s` |
| `import_check` | TESTED AND PASSED: 282 of 282, `RESULT: OK` (276 before, plus 6 new modules) |
| Section 7.1 items 1 and 4 (study registration and `judge_outputs.json` parsing), `pilot.py`, storage | NOT DONE; not in this task's slice 2 list. Slice 3 takes the study, exposures and receipts as typed inputs |

## Part 1: `compare_smoke`

**What changed:**
- **Mapping:** `HUMAN_LABELS` maps `supported` → `SUPPORTED`, `contradicted` → `CONTRADICTED`, `not_mentioned` → `NOT_SUPPORTED`, and both `unclear` and `ambiguous` → `AMBIGUOUS`.
- **One vocabulary per file:** a file must use one vocabulary. A mix is refused with exit 2: "mixes the judge and the human vocabulary".
- **Exact matching:** labels are matched exactly. `Supported`, `NOT_MENTIONED`, `not mentioned` and `unsure` are refused.
- **Output:** the output names the vocabulary used.

**Tests:** 10 new tests (27 in total).

**Changed expectation:** one existing expectation changed. In `test_refusals_on_the_expected_file`, the case `{"T1-c1": "supported"}` in an otherwise judge-vocabulary file is still refused with exit 2. Its expected message changed from "unknown expected_label" to "mixes the judge and the human vocabulary", because `supported` is now a valid human label.

## Slice 2: what was built

The new modules are `validation/canonical.py`, `item_set.py`, `labels.py` and `strata.py`, documented in `docs/evaluation/judge_validation_registry.md`.

**Item set:**
- **Validation:** constructors validate everything, so an invalid item, item set, risk assignment or label set cannot be built.
- **Hash:** the item set hash follows section 3.1 exactly. A test rebuilds it with plain `json` and `hashlib`, and every item field binds it.

**Labels:**
- **Roll-up:** the label roll-up reuses slice 1's `answer_label`.
- **Kappa:** kappa is computed in exact fractions. It is undefined, with no division, when expected agreement is 1.
- **Strict parsing:** `label_set_from_payload` recomputes every derived value: disagreement flags, counts, roll-up, agreement and kappa. It refuses any value that differs.

**Refusals tested (section 7.1 items 2 and 3, 8.1 test 3):**
- missing, extra or duplicated item and claim ids; duplicate source documents; content hashes that don't match the text;
- unknown fields such as `expected_answer`, `model_label` or `judge_verdict`;
- a `label_origin` of model or judge; fewer than 2 annotators; missing or false isolation;
- unresolved disagreements, a resolution without a reference, or a resolution on an agreed claim;
- a missing percentage agreement or kappa status, or a kappa that contradicts its status;
- a wrong roll-up, or labels for another item set.

**Blind view:** `blind_view` never contains the origin or the risk level.

## Part 3: external labelled sets (`validation/external.py`)

**Description:** `ExternalLabelSource` stores the source name and reference, licence, file hashes and the source's own labelling statement. It also fixes `annotation_rules_verifiable = false`. Its payload is strict and hashed.

**Evidence:** `external_evidence` gives the measured counts and rates:
- a pilot is `PILOT_REJECTED` on a breach and `PILOT_INCONCLUSIVE` otherwise;
- a confirmatory study is always `INCONCLUSIVE`;
- every result carries the finding `EXTERNAL_ANNOTATION_RULES_UNVERIFIABLE`.

**Never VALIDATED:** a test runs every level × kind × error count combination and never sees `VALIDATED`. In slice 3, an external label set passed to `judge_validated` gives `LABEL_EVIDENCE_INVALID`.

**Tests:** 16.

## Fail-closed choices recorded for the owner

1. **More than two annotators:** kappa is the mean of the pairwise Cohen's kappas (Light's kappa). It is undefined if any pair is undefined. For two annotators it is exactly Cohen's kappa.
2. **Exact agreement values:** agreement values in a payload must equal the recomputed float exactly, with no tolerance.
3. **Agreed claims:** a claim without disagreement must have `NOT_NEEDED`, no reference, and the agreed label as its final label.
4. **External confirmatory breach:** this gives `INCONCLUSIVE`, not `REJECTED`, because the external labels cannot be checked. The breach stays visible in the rates.
5. **Payload order:** items in a payload may come in any order. The hash sorts them, so the order does not change it.

## Existing test expectations changed

- **`test_refusals_on_the_expected_file`:** one expected message, described in Part 1.
- **`tests/validation/test_answer_outcomes.py::test_the_module_is_pure_and_has_no_caller`:** this test applies an import allowlist to every file in `validation/`.
  - **What I added:** the allowlist gained the pure standard-library modules `datetime`, `fractions`, `hashlib`, `itertools`, `json` and `typing`, plus the new sibling modules.
  - **What it still forbids:** every other import, and any import of the package from the runtime.
  - **Stricter new test:** the new `test_the_new_modules_are_pure` also forbids `open`, `print`, `eval` and `exec`, clock calls (`now`, `utcnow`, `today`, `time`, `monotonic`), `getenv` and `environ` in the new modules.

## Mutation checks (each file restored byte-identical)

These planted bugs were caught:
- one source document per set (1 failed);
- undefined kappa (2);
- mixed vocabularies (2);
- external confirmatory never validated (4).

One planted bug survived at first: disagreement needs resolution. That was a missing test case, so I added it, and the bug was then caught (1 failed).

## Follow-up task (same date): Part 2 addition and final verification

The second request repeated Part 2 and Part 3. Most of it was already done, as above:
- **Part 2 (`compare_smoke`):** the human vocabulary mapping and the mixed-file refusal.
- **Part 3:** slices 2 and 3, the external labelled sets, and decision F4.

So I only checked those parts again; `grep` confirms the F4 text is decided and no "literal E8" text remains. The new item was the ConditionalQA evaluation file.

| Item | Label |
|---|---|
| The evaluation-file refusal also covers `/mnt/c/Users/user/r10-external/cqa_items_eval.jsonl` | TESTED AND PASSED (failing first: 3 failed, after reordering the tests so a "last value wins" implementation could not pass) |
| Focused | TESTED AND PASSED: `1248 passed` |
| Full suite at the end | TESTED AND FAILED: `1 failed, 3919 passed, 106 skipped in 1343.59s`; the one failure is the accepted benchmark flake `tests/observability/test_benchmarks.py::test_http_middleware_overhead_is_reported_and_bounded`, threshold unchanged; rerun alone after the final change: `4 passed in 8.18s` |
| `import_check` | TESTED AND PASSED: 282 of 282, `RESULT: OK` |

**Changes:**
- **Defaults:** `DEFAULT_CQA_EVAL_ITEMS` and `DEFAULT_EVAL_FILES` (the ContractNLI and ConditionalQA evaluation items).
- **Flag:** `--eval-items` may be repeated, and the given paths replace the defaults.
- **Checks:** every file is hashed and compared, and an unreadable file is refused. Neither file is opened for anything but hashing; the tests use stand-in files.
- **Tests:** 4 new tests (31 in total).
- **Planted bug:** stopping after the first evaluation file failed 2 tests; the file was restored byte-identical.
- **No changed expectations:** no existing expectation changed. `DEFAULT_EVAL_ITEMS` is kept, and its test still passes.

Work stopped here, as instructed.
