# Phase 6A: three changes to decision rules 5.0.0

Date: 2026-12-29. No Git command, container, `full_run`, model call or key was used. No migration was needed, so nothing is BLOCKED.

## Results

- **Less evidence never gives a softer outcome.** 5.0.0 has one order: `BLOCKED`, `INCONCLUSIVE`, `REVIEW`, `ALLOWED`. The older versions keep theirs.
- **A:** a hole is always `INCONCLUSIVE`, unless something is `BLOCKED`.
- **B:** `tools` or `retrieval` UNKNOWN gives at most `REVIEW`, for every agent type. A candidate without a profile counts as UNKNOWN. Plans are unchanged.
- **C:** the decision shows what changed between the profiles. A check that is no longer selected gives at most `REVIEW` and is named.

| Check | Label |
|---|---|
| `tests/policy`, `planning`, `api`, `deployment`, `release` after the last source change, in parts, one process at a time: 1641 passed, 17 expected failures (`xfail`) | TESTED AND PASSED |
| Correction, tests first: 28 failed, among them the property test; all pass now | TESTED AND PASSED |
| Tests import from `C:\Users\user\aep-shop\src` | TESTED AND PASSED |
| Recorded-hash tests, not edited | TESTED AND PASSED |
| PostgreSQL, worker, tools and `full_run` | NOT TESTED |

## Expected outcomes

The first table was written before the code and corrected after your review. A property test adds a hole, an unknown run or a profile finding to every combination and checks that the outcome never moves toward `ALLOWED`.

"Hole" is an incomplete or contradictory run, or a version without run evidence. "Profile finding" is `tools` or `retrieval` UNKNOWN for the candidate, no candidate profile, a check that is no longer selected, or several of these.

| Runs | Profile finding | Other rules: ALLOWED | REVIEW | INCONCLUSIVE | BLOCKED |
|---|---|---|---|---|---|
| Complete | None | ALLOWED | REVIEW | INCONCLUSIVE | BLOCKED |
| Complete | Any | REVIEW | REVIEW | INCONCLUSIVE | BLOCKED |
| Hole | None or any | INCONCLUSIVE | INCONCLUSIVE | INCONCLUSIVE | BLOCKED |
| Unknown | None or any | REVIEW | REVIEW | INCONCLUSIVE | BLOCKED |
| Hole and unknown | None or any | INCONCLUSIVE | INCONCLUSIVE | INCONCLUSIVE | BLOCKED |

| Profile of baseline and candidate | Finding |
|---|---|
| Candidate: `tools` or `retrieval` UNKNOWN | Yes |
| Candidate: `planning`, `memory`, `multi_turn` or `multi_agent` UNKNOWN | No, limitation |
| Candidate: `tools` UNKNOWN, but tools are named | No, counts as YES |
| Baseline check no longer selected, also `tool_usage` replaced by `expected_actions` | Yes, names the check |
| New check, other capability, tool, effect or limit | No, shown |
| Candidate without a profile | Yes, comparison shown as unknown |
| Only the baseline without a profile | No, comparison shown as unknown |
| First release, no baseline version | No, nothing to compare |

## Tests that met the new rules

- **Expectation changed:** `test_a_failure_in_a_run_with_a_hole_still_counts` expected `REVIEW` and now expects `INCONCLUSIVE`, as you decided.
- **Ended in `REVIEW` without a profile, now store one:** `test_complete_runs_are_allowed` in `test_decision_semantics_5.py` (three rulesets) and in `test_run_evidence_release.py`, and `test_metrics_that_rest_on_claimed_events_are_named_and_change_nothing`. They are about complete runs and claimed metrics. Shared fixtures are unchanged.

A profile stored between the evidence and the decision stops the decision.

## Changed files

| File | Why |
|---|---|
| `policy/rule_catalog.py` | Two new rules, only in 5.0.0 |
| `policy/engine.py` | Checks both rules and holds the one outcome order of 5.0.0 |
| `planning/capability_profile.py` | Shares the check selection without changing a plan |
| `release/profile_comparison.py` (new) | Compares the two stored profiles |
| `release/run_evidence.py` | Puts the comparison into the evidence and the limitations |
| `tests/policy/test_run_rules_combinations.py` (new) | The first table and the property test |
| `tests/release/test_profile_comparison_release.py` (new) | The second table through the release service |
| `tests/policy/test_decision_semantics_5.py` | Four new rules in the exact list, the changed expectation, one profile |
| `tests/release/test_run_evidence_release.py` | Two tests store a profile |
| `tests/release/test_profile_plans_trigger.py` | Two tests with `retrieval` UNKNOWN now expect `review` |
| `tests/integration/test_postgres_profile_plan_decision.py` | Same new expectation; NOT TESTED |
| `docs/policy/rules.md`, `docs/policy/semantics_changelog.md` | Describe the rules and the change |
