# Phase 5: an agent version lists its evaluation metrics

Date: 2026-12-27. No Git command was run and no key was read. No migration and no rule change was needed.

## 1. Results

- **An agent version can list its metrics in `requested_metrics`.** A wrong name is refused at registration with HTTP 422, and the message lists the known names.
- **`exact_match` is required only if it is listed.** The 22 exported cases can now get a decision without it.
- **Without the list nothing changes.** All recorded plan hashes, evaluator set hashes, metric values and decisions of 2.0.0, 3.0.0 and 4.0.0 are the same. The recorded-hash tests were not edited.
- **The 22 cases are `inconclusive` today**, because 7 of them still declare no `answer_text`. With all 22 declared, the result is `ALLOWED`.

| Scenario in `full_run`, default rules | `answer_text` measured | Decision |
|---|---|---|
| `exported_cases_listed_metrics`: the file as exported | 15 of 22 | `inconclusive` |
| `exported_cases_all_declared`: missing declarations added by the tool | 22 of 22 | `ALLOWED` |
| `exported_cases_one_undeclared`: one declaration removed | 21 of 22 | `inconclusive` |

Counts are the same for both versions. The expected counts and decision come from the file, so the first scenario becomes `ALLOWED` by itself when the seven declarations arrive and pass. The declarations added by the tool are the scripted answers; they test the path, not the agent.

## 2. Know before you use it

1. **4.0.0 cannot allow a release without `exact_match`.** It counts a case as resolved only if `exact_match` verified it (`cases/evidence.py`). The result is `inconclusive`, `case_risk_coverage_insufficient`. Changing this changes a rule.
2. **3.0.0 needs a ruleset that gates the listed metrics.** A ruleset that gates `exact_match` answers `blocked`, `statistical_gate_configuration_invalid`. With a matching ruleset, the release can be allowed.
3. **A different list alone starts no evaluation.** The list says how to measure, so it does not count as a change of the agent. The trigger answers "No change was detected".
4. **The list of the new version decides for both versions.** The baseline is measured with the same metrics.
5. **Names in `capabilities` no longer request anything**, and they are not checked. An agent registered that way must be registered as a new version with the list.
6. **A known metric can still be unavailable in a deployment**, for example `claim_support` without a judge. Registration accepts it.

## 3. The problem, shown on the old code

Two tests passed on the old code: a misspelled `answer_txt` gave a `ready` plan without any notice, and `exact_match` was required whatever was requested. The new tests were then written. 27 of the first 34 failed on the old code. Of the other 7, three are the recorded hashes, and four refused the then unknown field for another reason.

## 4. Design

| Point | Choice |
|---|---|
| Request | Its own field, `requested_metrics`. A misspelled field name is refused too |
| Storage | In the existing `config` of the agent version, sorted. Sending it inside `config` is refused, so there is one way in |
| Refused | Unknown, repeated or empty entry, and an empty list |
| Same version sent again | The list is compared. A different one gives HTTP 409 and names the field |
| Wrong list already in the database | Refused at the trigger with HTTP 409 and a `METRIC_NOT_AVAILABLE` gap |
| Without `exact_match` | The `answer_correctness` requirement is left out, and the plan says so in its limitations |
| Where | `planning/requested_metrics.py`, used by the planner and both triggers. `strategies.py` is back to its state before phase 5 |

## 5. Test files

- New: `tests/api/test_requested_metrics_registration.py` and `tests/release/test_decisions_without_exact_match.py`. Both names are unique under `tests/`.
- Changed: in `tests/planning/test_requested_metrics.py`, the tests that used capabilities now use the list. The recorded hashes and their test are unchanged.
- Changed: `tests/tools/test_full_run.py` has tests for the calculated counts and the new scenarios.

Last line of `python -m pytest --collect-only -q` on the whole repository: `7922 tests collected in 12.01s`.

## 6. Verification

| Check | Result | Label |
|---|---|---|
| `tests/release`, `planning`, `orchestration`, `tools`, `api`, `routing` | 906 passed | TESTED AND PASSED |
| Recorded hashes of 2.0.0, 3.0.0 and 4.0.0 | Same values, part of the run above | TESTED AND PASSED |
| Registration, integration and trace tests on PostgreSQL | 33 passed | TESTED AND PASSED |
| `full_run`: `complete` and the five scenarios with exported cases | 6 of 6 as expected; `complete` has the same fingerprint as phase 5D (`532b0445…`) | TESTED AND PASSED |
| `full_run`: the six fault scenarios | 5 of 6. `event_missing` still ends in a wrong `ALLOWED`, the known gap from phase 5D (rule 5.0.0) | TESTED AND FAILED |
| Import of every module from the built wheel | Part of `tests/test_package_imports.py` | TESTED AND PASSED |
| Whole repository collected | 7922 tests, no error | TESTED AND PASSED |
| `ALLOWED` for the exported file as it is | Seven cases declare no `answer_text`; `examples/` may not be changed here | BLOCKED |
| `ALLOWED` under 4.0.0 without `exact_match` | Needs a rule change, see section 2 | BLOCKED |
| `docs/contracts`, `monitoring/behavior`, `tools/conformance` unchanged, no new code comments | Compared with a copy | INSPECTED ONLY |
| Real model, Kafka, Linux, the other test folders | | NOT TESTED |
