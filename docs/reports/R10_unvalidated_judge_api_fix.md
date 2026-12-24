# R10 Step 2: `DecisionResponse.unvalidated_judge_metrics` for decisions recorded before Part D (2026-12-24)

## Change

Part D gave `DecisionResponse.unvalidated_judge_metrics` an empty-list default. For a decision recorded before Part D, the details have no such key, so the response read `[]`. That reads as "no unvalidated judge was used", which is false for an old decision that did use one.

Now:

| Stored `details["unvalidated_judge_metrics"]` | API field |
|---|---|
| key absent (decision recorded before Part D) | `null` |
| a list whose entries are all objects | that list (an empty list stays `[]`) |
| anything else: `null`, a string, an object, a number, or a list with a non-object entry | `null` |

Fail-closed choice, made without asking: a malformed stored value gives `null`. The old code silently dropped non-object entries. That could turn a damaged label list into a shorter list, or into `[]`.

No 2.0.0 or 3.0.0 outcome, rule, policy hash or stored detail changed. Only the API projection of the stored details changed.

## Files

Pre-change copies are in `/mnt/c/Users/user/R10_2c_snapshots/step2_api/`.

| File | Change |
|---|---|
| `src/ai_eval_platform/api/models.py` | `unvalidated_judge_metrics: list[dict[str, Any]] \| None = None` (was `= []`) |
| `src/ai_eval_platform/api/evaluations.py` | new `_unvalidated_judge_metrics(details)` implementing the table above |
| `tests/release/test_unvalidated_judge_labels.py` | see below |

## Tests

Changed test (an intended expectation change, listed with its reason):
- `test_an_older_decision_without_the_label_reports_an_empty_list` asserted `[]` for a decision without the key, which is exactly the behaviour this step forbids. It is replaced by `test_an_older_decision_without_the_label_reports_null_not_an_empty_list`, which asserts `None` on the model and `null` in the JSON dump.

New tests:
- `test_a_recorded_empty_label_list_reports_an_empty_list`: a key that is present gives a list;
- `test_a_malformed_label_value_reports_null_not_an_empty_list`: 4 cases (`None`, a string, an object, a number);
- `test_a_label_list_with_a_non_object_entry_reports_null_instead_of_hiding_it`.

The four existing tests for a present label (`test_a_2_0_0_decision_labels_groundedness_and_keeps_its_outcome`, `test_a_persisted_llm_judge_manifest_is_labelled_from_its_engine_kind`, `test_deterministic_metrics_are_never_labelled`, `test_a_3_0_0_decision_labels_groundedness_and_keeps_its_outcome`) are unchanged and pass.

## Verification

| Scenario | Label | Evidence |
|---|---|---|
| New and changed tests before the fix | TESTED AND FAILED (as intended) | 5 failed, 5 passed. The 5 failures were the null case for an old decision and the 4 malformed values. |
| Mixed-entry test before the fix | INSPECTED ONLY | It was added in the same edit as the fix, so it was never run against the old code. Reading the old code: it would have dropped the string entry and returned a one-entry list, so the test would have failed. |
| `tests/release/test_unvalidated_judge_labels.py` and `tests/api` after the fix | TESTED AND PASSED | 96 passed in 127.20 s |
| Ruff F401/F821/F841 on the three files | TESTED AND PASSED | `All checks passed!` |
| Full suite without `DATABASE_URL`, after the final change of Steps 1–3 | TESTED AND PASSED, except the accepted benchmark flake | 1 failed, 5963 passed, 118 skipped, 21 xfailed in 2140.79 s. The only failure is `test_http_middleware_overhead_is_reported_and_bounded`, which then passed three times in a row alone. Details are in `docs/reports/R10_semantics_4_slice2.md`. |
| `python -m tools.packaging.import_check` | TESTED AND PASSED | 290 modules, `RESULT: OK` |
